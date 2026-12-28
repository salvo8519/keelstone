---
source: project/architecture.md
source_hash: a765d8ae10e5
---
# Mappa dell'architettura e piano di consolidamento

Questa pagina è la mappa di un progetto generato a uso del maintainer: i suoi livelli, che cosa
ogni livello può chiamare, dove vive ogni regola trasversale, ogni regola che il database
applica con il test che la dimostra, e un inventario misurato del codice duplicato e del codice
morto. Si chiude con il piano della issue #108, che consolida la piattaforma prima della beta.

La descrizione di un progetto generato rivolta agli utenti è in
[Architettura di un progetto generato](../concepts/architecture.md). Questa pagina è per chi
modifica il template, persona o agente.

!!! note "Fonti e misure"
    I percorsi che iniziano con `app/`, `alembic/` o `tests/` sono sotto `template/backend/`;
    `frontend/` è `template/frontend/`; gli altri percorsi partono dalla radice del repository.
    Indicano il sorgente Jinja senza il suffisso `.jinja`. I numeri di riga si riferiscono al
    commit `06fc011`. I conteggi sono stati misurati su cinque render di quel commit (valori
    predefiniti; `ai_framework=pydantic_deep`; `ai_framework=langgraph`;
    `task_backend=celery`; `task_backend=arq`) e, per i rami Jinja, su ogni combinazione
    valida delle domande che cambiano il contesto (6.336 contesti). Il metodo di ogni misura è
    indicato con il suo risultato, così che la si possa ripetere.

## Livelli di un progetto generato

Una richiesta attraversa i livelli dall'alto in basso. Un livello chiama i livelli sotto di
sé, mai quelli sopra, e il database applica le proprie regole qualunque cosa faccia il codice
sopra di esso.

```mermaid
flowchart TB
  FE[Frontend: route, componenti, client generato] -->|HTTPS, JWT o cookie, X-Organization-Id| R
  R[Route HTTP: app/api/routes/v1] --> D[Dipendenze e principal: app/api/deps.py]
  D --> S[Servizi: app/services]
  R --> S
  A[Agenti e strumenti: app/agents] --> S
  W[Worker e pianificazioni: app/worker] --> S
  S --> RP[Repository: app/repositories]
  RP --> DB[(PostgreSQL con row level security: app/db/tenancy.py)]
  S -->|system_session con motivo| DB
  S --> O[Outbox: app/services/outbox.py]
  O --> W
```

| Livello | Dove | Responsabilità | Può chiamare | Non deve chiamare |
| --- | --- | --- | --- | --- |
| Frontend | `frontend/src/routes`, `frontend/src/components`, `frontend/src/lib`, `frontend/src/client` (generato) | Schermate composte da componenti condivisi; sessione e organizzazione attiva solo in `lib/session.ts` | Il client API generato | L'API a mano, altre origini |
| Route HTTP | `app/api/routes/v1/*.py`, `app/api/router.py` | Validare, delegare, restituire; un file per risorsa | Dipendenze, servizi | Repository, SQL |
| Dipendenze e principal | `app/api/deps.py` | Chi agisce (utente, API key, workload), l'organizzazione attiva, ruoli e scope; lega il principal alla transazione | Servizi, i binder di `app/db/tenancy.py` | Regole di business |
| Servizi | `app/services/` (moduli piatti, o pacchetti per i domini spessi: `rag/`, `email/`) | Regole di business, eccezioni di dominio, audit, eventi di outbox | Repository, `app/core`, la sessione di sistema con un motivo | Route, `app/api` |
| Repository | `app/repositories/` | Accesso ai dati, un modulo per tabella; `flush`, mai `commit` | SQLAlchemy | Servizi |
| Regole del database | `app/db/tenancy.py`, `alembic/versions/k*.py` | Row level security, privilegi di colonna, funzioni di sicurezza, trigger, grant | Niente sopra | |
| Worker e pianificazioni | `app/worker/` (`taskiq_app.py`, `celery_app.py`, `arq_app.py`, `tasks/`, `limits.py`) | Eseguire task e job periodici con limiti | Servizi, `system_session`, `worker_engine` | Route |
| Agenti e strumenti | `app/agents/` (un assistente per framework, `tools/`, `usage.py`) | Turni dell'agente, strumenti con gli scope del chiamante, aggancio della misura dei consumi | Servizi | Repository, SQL |
| Core | `app/core/` | Impostazioni, primitive di sicurezza, log, telemetria, problemi, i18n | La libreria standard e le librerie di terze parti | Servizi, route |

Il blocco F aggiunge a questa mappa un processo, il worker dei turni (decision record
[0006](decisions/0006-durable-agent-turns.md)). È indipendente dal backend di task: prende in
carico i turni dell'agente da PostgreSQL, esegue l'agente con il principal del turno associato
per singolo task, e aggiunge gli eventi a un Redis Stream per turno. Chiama i servizi e gli
agenti, come i worker qui sopra. L'API non esegue più un turno: lo ammette, e le sue route
WebSocket e SSE si sottoscrivono al flusso. Un passaggio tra agenti resta dentro il worker dei
turni, nel segmento che delega, e non attraversa alcuna coda.

#### Il worker dei turni

Nel template dalla #129: `app/worker/turn_worker.py` (`python -m app.worker.turn_worker`) e
`app/services/turns.py`. Il suo agente è quello del progetto (`app/agents/turn_agent.py`):
Pydantic AI dalla #130; per gli altri framework `no_agent`, che fa fallire un turno preso in
carico con `turn_failed`, fino alle loro slice. Gira in ogni stack Compose e nei manifest Kubernetes
dalla #131 (`docs/it/concepts/turn-worker.md` di un progetto generato).

- **Presa in carico.** `LISTEN` sul canale `keelstone_turns`, su una connessione del login
  applicativo, e un poll ogni secondo; il poll da solo basta. Un processo esegue al più `AGENT_TURN_WORKER_CONCURRENCY` turni insieme (un
  conteggio dei suoi task). Il limite di `AGENT_TURN_ORGANIZATION_CONCURRENCY` turni in
  esecuzione per organizzazione è letto alla presa in carico senza lock: protegge l'equità, e
  worker che prendono in carico nello stesso istante possono superarlo, per un momento, del
  numero di worker meno uno.
- **Fencing.** Il lease dura 30 secondi ed è rinnovato ogni 10; ogni scrittura nomina il
  tentativo della presa in carico, e una scrittura che non cambia alcuna riga ferma il turno.
  Un turno preso in carico non viene mai eseguito di nuovo. Uno stop richiesto prima che
  l'agente parta, o chiavi già tenute da un altro scrittore, chiudono o lasciano il turno
  senza alcuna chiamata all'agente.
- **Un run per segmento.** Un segmento è un run AG-UI. Il suo `runId` è derivato dall'id del
  turno e dal numero del segmento (`segment_run_id` in `app/core/turns.py`, un UUID versione
  5), quindi il `parentRunId` di una continuazione si calcola e nessun run id viene salvato.
  Un run id è un identificatore, non un segreto: chi può leggere un turno può calcolarlo.
  `threadId` è la conversazione; ogni evento porta `turnId` e `segment` nei metadata, scritti
  in un solo punto da chi scrive lo stream, e chi legge aggiunge `seq`.
- **Opzioni.** `TurnOptions` (`app/core/turns.py`) è l'unica definizione di ciò che contiene
  `agent_turn_data.options`: modello, livello di ragionamento (`thinking_effort`, il nome del
  contratto del client), knowledge base, lingua e il contesto di traccia della richiesta.
  L'ammissione le salva (`usage_limits.admit_turn` riceve un `TurnOptions`) e il worker le
  legge in una sessione di sistema; opzioni
  che non si possono leggere fanno fallire il turno prima che il suo agente parta. Lo span di
  un turno continua la traccia della richiesta che lo ha ammesso.
- **La risposta salvata.** Il worker legge il testo, il ragionamento e le chiamate agli
  strumenti di un segmento dagli eventi che scrive (`Transcript` in
  `app/services/turn_events.py`), qualunque framework li abbia prodotti, e li salva come un
  solo messaggio con la scrittura terminale: completo quando il turno è completato, incompleto
  altrimenti. Il testo salvato è la concatenazione dei delta di testo dello stream. Le fonti
  di una risposta da knowledge base sono il risultato della sua chiamata allo strumento
  `search_documents`; non esiste una tabella separata. Una chiamata a uno strumento che non è
  mai tornata viene salvata come fallita, senza argomenti troncati; argomenti che non sono un
  oggetto JSON vengono salvati come `{}`. Un turno chiuso dalla scansione viene letto dal suo
  stream con la stessa regola (`streamed_transcript`), quindi salva anche il ragionamento e le
  chiamate agli strumenti, per intero o per nulla. Una volta finito un segmento, niente di ciò
  che il suo agente dice entra nella risposta o nello stream: un agente abbandonato non può
  rendere il testo salvato diverso da quello trasmesso. Il worker registra un evento nella
  risposta prima di aggiungerlo allo stream, quindi la risposta salvata non dice mai meno
  dello stream; un'aggiunta annullata mentre è in corso (il budget di tempo, uno stop, un
  lease perso) conta come evento perso, l'evento terminale lascia un buco, e chi legge si
  risincronizza sulla risposta salvata.
- **Messaggi incompleti nell'API.** Ogni risposta che restituisce un messaggio dice se è
  incompleto: `MessageRead`, `MessageReadSimple` e i messaggi di un link pubblico hanno
  `status` (`ReadMessageStatus` in `app/schemas/conversation.py`), e l'export delle
  conversazioni marca ogni messaggio. Un client che ricostruisce una cronologia dall'API
  lascia fuori quelli incompleti. Il campo è additivo nel contratto, facoltativo con il
  default `complete`: un client generato prima legge le stesse risposte e lo ignora. A
  Pydantic Deep viene dato un percorso per un archivio della cronologia (`messages.json`);
  alla versione fissata niente scrive quel file, e un test fallisce se una release inizia a
  farlo.
- **Pydantic AI sul worker.** `app/agents/turn_agent.py` esegue l'assistente per un segmento.
  Gli eventi sono quelli di `pydantic_ai.ui.ag_ui.AGUIEventStream`; `TurnEventStream` ne
  cambia solo i bordi: il run inizia con l'evento del segmento, e non scrive né `RUN_FINISHED`
  né `RUN_ERROR`, che sono la scrittura terminale del worker. Il `RUN_ERROR` della libreria
  porta il testo dell'eccezione; qui l'errore viene sollevato al worker una volta chiusi i
  messaggi aperti, e il turno finisce con un codice. Il prompt e la cronologia sono i messaggi
  completi della conversazione, letti attraverso le sessioni del segmento; il modello, il
  livello di ragionamento, le knowledge base e la lingua sono quelli di `TurnOptions`, e
  l'agente dice al worker quale modello ha girato (`ran_model`), salvato sul messaggio. Uno
  strumento legge e scrive PostgreSQL solo attraverso `ctx.deps.sessions`, che finiscono con
  il segmento, quindi uno strumento di un turno scaduto non scrive nulla; uno strumento che
  apre una connessione propria è fuori da questa garanzia, e lo sono anche la capacità di
  memoria, i toolset MCP e la deep research: il template rifiuta di generarli con Pydantic AI
  (`_post_gen.py`, `tests/test_render.py`), e nessuno viene dato a un turno. Degli eventi del
  risultato di uno strumento passa solo il risultato di quella chiamata prodotto dalla
  libreria (non la vista di un'app MCP, perché il client MCP è rifiutato), e un evento custom
  passa solo come evento custom: uno
  strumento non può chiudere né far fallire il run, mettere parole o ragionamento nella
  risposta, o sovrascrivere il risultato di un'altra chiamata. Nessuna firma del provider
  (`REASONING_ENCRYPTED_VALUE`) viene trasmessa. Qualunque framework abbia scritto lo stream,
  `Transcript` tiene il testo e il ragionamento dei messaggi aperti in quel momento (un inizio
  li ha aperti, nessuna fine li ha chiusi), scarta un delta fuori dal suo messaggio, e tiene il
  primo risultato di una chiamata. La libreria prosegue il testo dopo un ragionamento in un
  messaggio che non ha mai aperto (FunctionModel, Mistral), e riapre un messaggio prima di una
  chiamata a uno strumento: `TurnEventStream` apre ogni messaggio una volta sola, apre quel
  messaggio prima del suo delta (con un id nuovo se quello è già chiuso) e lo chiude quando lo
  chiude la libreria o con lo stream, così un client costruisce un messaggio per id e la
  risposta salvata è quella trasmessa. Il modello di `TurnOptions` è uno di `AI_AVAILABLE_MODELS`
  (`model_offered` in `app/core/turns.py`, la stessa regola della route WebSocket):
  l'ammissione rifiuta un altro modello, e il worker fa fallire un turno salvato con uno.
  `ask_user` risponde che non si può chiedere a nessuno fino alle attese durevoli.
  L'aspettativa salvata degli eventi è `tests/data/pydantic_ai_turn_events.json`. La route
  WebSocket esegue ancora i propri turni finché non ammette quelli durevoli (#132).
- **Consumo.** Le chiamate al modello di un segmento sono misurate sotto l'id del turno e
  scritte prima della scrittura terminale, quelle ancora in corso stimate. La misurazione del
  turno poi si chiude: una chiamata riportata da un agente abbandonato non viene scritta una
  seconda volta, e una nuova chiamata di quell'agente non ha chi la paga e viene rifiutata
  (`usage_unattributed_call`, motivo `turn_ended`).
- **Budget di tempo.** A `AGENT_TURN_TIME_BUDGET_SECONDS`, sommato sui segmenti, l'esecuzione
  viene annullata e il turno finisce con `turn_timeout`. Un agente che ignora l'annullamento
  viene abbandonato dopo cinque secondi (`turn_agent_abandoned`): tiene il suo posto nel
  processo finché non finisce, perché il limite conta gli agenti vivi. Perde il suo principal,
  quindi una sessione del login applicativo che apre non vede nulla, e le connessioni del suo
  segmento, le cui transazioni aperte vengono annullate; lo stream lo rifiuta. Il codice che
  apre una propria connessione al database, con credenziali proprie, è fuori da questa
  garanzia. Un arresto lo annulla di nuovo, aspetta un momento, poi registra
  `turn_worker_abandoned_agents` ed esce senza di lui: un agente che ignora ogni annullamento
  non tiene in vita il processo.
- **Ordine dei lock.** Ogni scrittore di un turno e della sua conversazione blocca prima il
  turno, poi la conversazione (`app/core/turns.py`): il worker e lo sweep bloccano la riga, poi
  salvano la risposta; una richiesta chiama `admit_turn` prima di salvare il prompt
  (`admit_prompt`). Un'ammissione aspetta fino a tre secondi un turno che sta finendo, la cui
  riga è tenuta mentre l'evento finale viene scritto su Redis, e fallisce con un errore
  ritentabile se Redis resta fermo più a lungo. Le eliminazioni seguono lo stesso ordine: tutto
  ciò che elimina o modifica conversazioni blocca prima i loro turni, con
  `app_security.lock_turns` (`agent_turn_repo.lock_of_conversations`); una richiesta, il cui
  login non può bloccare un turno, con `app_security.lock_conversation_turns`, solo per il
  proprietario della conversazione (`agent_turn_repo.lock_for_deletion`).
- **Principal.** Riletto a ogni presa in carico e associato nel task del turno. Se non è più
  in vigore, il turno finisce `cancelled` con `principal_revoked`, senza alcuna chiamata
  all'agente.
- **Sweep.** Ogni cinque secondi, ed esposto per l'API (`end_expired`): lease scaduti
  (`turn_interrupted`), attese scadute e turni mai presi in carico entro
  `AGENT_TURN_QUEUE_TIMEOUT_SECONDS` (`turn_not_started`, con l'avvio del turno ritirato). La
  risposta di un turno il cui worker non c'è più è ricostruita dal suo Redis Stream e salvata
  come messaggio incompleto, intera o per niente: se lo stream non c'è più, non è leggibile, o
  contiene più testo, ragionamento, argomenti e risultati degli strumenti di
  `SWEEP_TRANSCRIPT_MAX_CHARACTERS`, non viene salvato alcun messaggio
  (`turn_sweep_transcript_dropped`). Quel limite è una protezione della memoria dello sweep,
  che tiene in memoria ciò che ricostruisce, non un limite di una risposta: il worker di un
  segmento salva senza di esso. Un turno
  che non si riesce a chiudere viene registrato nei log (`turn_sweep_failed`) e non ferma gli
  altri. Una continuazione rimessa in coda dopo un'attesa non ha ancora un timeout di coda
  (#134).
- **Arresto.** Un segnale di terminazione ferma le prese in carico; i turni in esecuzione
  finiscono e il processo esce.
- **Deploy** (#131). Una replica con la strategia `Recreate` su Kubernetes. Il periodo di grazia
  del worker (`stop_grace_period`, `terminationGracePeriodSeconds`) è il budget di tempo più il
  tempo di grazia della cancellazione più un margine, `turn_worker_grace_seconds` di
  `copier.yml`; i manifest fissano `AGENT_TURN_TIME_BUDGET_SECONDS` del worker alla stessa
  fonte.
- **Segreti** (#131). Il worker riceve `turn_worker_secrets` di `copier.yml`, e un worker in
  deploy verifica solo quelli (`APP_PROCESS=turn_worker`, `TURN_WORKER_SECRETS`); non riceve
  `SECRET_KEY`, `AUDIT_PSEUDONYM_KEY`, il provider e-mail né i segreti dei client OAuth e del
  single sign-on (`OIDC_PROVIDERS`), e su un worker in deploy una lettura di `SECRET_KEY`
  solleva un errore. Ogni punto di ingresso verifica per primo il suo processo
  (`require_process` in `app/core/config.py`). I riferimenti nei log sono calcolati con
  `LOG_REFERENCE_KEY`, che riceve. Un worker in deploy decifra i segreti salvati solo con
  `DATA_ENCRYPTION_KEYS` e `CHANNEL_ENCRYPTION_KEY` (`app/core/crypto.py`). Lo stack Compose di
  produzione trattiene gli altri segreti di `backend/.env` con valori vuoti; Kubernetes passa
  solo le chiavi elencate del Secret e il login proprietario. `tests/test_turn_worker_deployment.py`
  confronta ogni manifest, e le impostazioni lette dal codice del worker, con la lista; un
  setting che contiene un modello con un campo segreto conta come segreto.

### Violazioni dei livelli misurate

Una scansione AST del render predefinito ha trovato dieci import, in tre gruppi, contrari alla
tabella. Diventano errori quando esiste il test del contratto dei livelli della fetta 3.

| Import | Dove | Perché conta |
| --- | --- | --- |
| I servizi importano il livello API | `app/services/agent.py:42`, `app/services/agent_session.py:58` (e altre due volte nello stesso file, `:1959`, `:2619`): `from app.api.deps import get_conversation_service` | Un servizio dipende dal cablaggio di FastAPI; i worker che importano il servizio importano il livello HTTP |
| Il core importa servizi | `app/core/config.py:1135` (`app.services.rag.config`), `app/core/user_content.py:25` (`app.services.file_storage`) | Le impostazioni non si caricano senza il pacchetto del servizio RAG |
| Le dipendenze importano repository | `app/api/deps.py:255`, `:480`, `:897`, `:973` | La risoluzione di organizzazione e utente salta il livello dei servizi |

## Dove vive ogni aspetto trasversale

| Aspetto | Python | Database | Test che lo tengono |
| --- | --- | --- | --- |
| Principal e legame con l'organizzazione | `app/api/deps.py`: `get_current_user` (`:369`, lega a `:388`), `get_active_organization` (`:483`, lega a `:501`), `resolve_active_organization` (`:508`), i gemelli WebSocket `get_current_user_ws` (`:718`) e `get_active_organization_ws` (`:844`), le API key `authenticate_api_key` (`:1061`, `bind_service` a `:1101`); `app/db/tenancy.py`: `Principal`, `bind_user`, `bind_organization`, `bind_service`, il listener `after_begin` (`:1833`) e il middleware `PrincipalScope`; nome dell'header `ORGANIZATION_HEADER` in `app/services/session.py:49` e in `frontend/src/lib/session.ts` | Impostazioni locali alla transazione `app.current_user_id`, `app.current_organization_id`, `app.current_principal`, `app.current_scopes`, `app.current_api_key`, `app.current_api_key_lineage`, lette da `current_user_id()`, `current_organization_id()`, `is_service()` | `test_a_request_without_principal_sees_nothing`, `test_a_request_without_an_organization_reaches_no_organization_or_personal_data`, `tests/test_tenant_isolation.py`, `tests/test_agent_principal.py` |
| Ruoli e regole di sola lettura | Insiemi di ruoli in `app/db/models/organization.py` (`ORG_WRITER_ROLES`, `ORG_MANAGER_ROLES`); controlli in `app/api/deps.py` (`RoleChecker` `:416`, `RequireOrgRole` `:565`), `app/services/member.py` (`require_writer` `:62`, `read_only_refusal` `:53`) e le copie elencate tra le duplicazioni | I predicati `has_org_role()`, `_org_writer` e `_MEMBERSHIP_MANAGER` in `app/db/tenancy.py` | `test_a_viewer_reads_the_organization_content_and_does_not_change_it`, `test_a_viewer_writes_no_file_object_or_rating_in_the_organization`, `test_an_admin_manages_members_and_viewers_only`, `tests/test_rbac_teams.py` |
| Scope e lineage delle API key | `app/core/api_keys.py` (formato, hash, `Scope`, `SCOPES`), `app/services/api_key.py` (ciclo di vita), `app/repositories/api_key.py` (`continue_lineage`), `app/api/deps.py` (`require_key_scopes`, `Caller`, `caller_with` `:1219`, gli alias `ReadsConversations` e simili) | `key_holds()`, `key_reaches()`, `KEY_CREATES`, i trigger della lineage, `api_keys.lineage_id` e `conversations.api_key_lineage_id` congelate | `test_an_api_key_reaches_no_more_than_its_scopes`, `test_an_api_key_reaches_only_the_conversations_it_created`, `test_a_key_continues_a_lineage_of_its_organization_by_a_rotation_only`, `tests/test_api_key_routes_postgres.py` |
| Funzioni di sistema e grant | `app/db/session.py`: `system_session(reason)` (36 chiamate in 15 moduli del render predefinito), `worker_engine`, `worker_sessions` | `SYSTEM_FUNCTIONS` (revocate al login applicativo), `REVOKE EXECUTE ... FROM PUBLIC`, `GRANT EXECUTE ... TO <ruolo tenant>` in `segregation_statements` | `test_only_the_application_login_executes_the_security_functions`, `test_organization_lock_migration_and_its_downgrade` |
| Trigger | Dichiarati come stringhe in `app/db/tenancy.py` (`_membership_triggers_statement`, `_key_lineage_triggers_statement`, `_key_period_triggers_statement`, `_key_max_age_trigger_statement`, `_project_member_trigger_statement`, `_session_version_statement`, `_non_decreasing_statement`) | Dodici istruzioni `CREATE TRIGGER`, `app/db/tenancy.py:1599` fino a `:1707` | Vedi il catalogo sotto |
| Eventi di outbox ed e-mail | `app/services/outbox.py` (`enqueue` `:159`, consegna, potatura), `app/services/account_emails.py` (tipi di e-mail), `app/services/vector_cleanup.py`, `app/services/organization_deletion.py`, `app/worker/tasks/outbox_tasks.py`, `app/services/email/` (provider, modelli) | `outbox_events` chiusa al login applicativo; due scrittori SQL inseriscono eventi direttamente: `queue_workspace_removal` (`app/db/tenancy.py:1250`) e `queue_key_creator_notices` (`:1336`) | `tests/test_outbox_postgres.py` (33 test), `tests/test_outbox_worker.py`, `tests/test_email_delivery.py` |
| Passi di conservazione | `app/services/usage_metering.py` (`maintain` `:372`, `_retain` `:437`: partizioni dei consumi, totali giornalieri, sessioni concluse, conversazioni di lineage di chiavi concluse), `app/services/outbox.py` (potatura), `app/services/account_deletion.py` (purge), `app/worker/tasks/storage_tasks.py` (pulizia dello storage), `app/services/rag/stale_jobs.py` (job rimasti a metà) | Tabella di lease `retention_runs`, chiusa | `tests/test_usage_postgres.py`, `test_pruning_counts_the_retention_from_when_an_event_finished`, `tests/test_rag_stale_jobs_postgres.py`, `tests/test_account_deletion_postgres.py` |
| Registrazione dei task e limiti | Un modulo per famiglia di task sotto `app/worker/tasks/`, ciascuno scritto tre volte (Taskiq, Celery, ARQ); pianificazioni in `app/worker/tasks/schedules.py` (Taskiq), `app/worker/celery_app.py:53` (`beat_schedule`), `app/worker/arq_app.py` (`functions`, `cron_jobs`); limiti in `app/worker/limits.py` | Nessuno | `tests/test_worker_taskiq.py`, `tests/test_task_dispatch.py`, `tests/test_rag_time_limits.py`, `tests/test_schedule_timezone.py` |
| Misura dei consumi | `app/services/usage_metering.py` (conteggio per turno e per chiamata, scritture in sessioni di sistema), `app/agents/usage.py`, `app/repositories/usage_events.py`, `app/services/usage_report.py`, `app/services/usage_limits.py` (budget e quota dei nuovi turni, avvii dei turni, avvisi sul budget) | `usage_events`, `usage_daily`, `turn_starts`, `budget_warnings` in sola lettura per il login applicativo | `tests/test_usage_postgres.py`, `tests/test_usage_reads_postgres.py`, `tests/test_budget_warnings_postgres.py` |
| Turni dell'agente e loro eventi (pianificato: blocco F, decision record 0006) | Oggi `app/services/agent_session.py` e `app/api/routes/v1/agent.py` eseguono un turno dentro l'handler del WebSocket. Nel template: il registro degli eventi (`app/services/turn_events.py`, #128) e il worker dei turni (`app/worker/turn_worker.py`, `app/services/turns.py`, #129: presa in carico, lease, scansione, budget di tempo, il principal di ogni turno; #130: un run per segmento, la risposta salvata con ragionamento e chiamate agli strumenti, consumo misurato sotto l'id del turno, Pydantic AI come primo framework), gli altri framework non ancora sul worker. Pianificato: un servizio dei turni che ammette, annulla e risponde; i framework sul worker; WebSocket e SSE come sottoscrittori | Nel template da `k0050` (#126): `agent_turns` in sola lettura per il login applicativo, `agent_turn_data` chiusa, `messages.turn_id` e `messages.status` (i messaggi incompleti restano fuori dalla cronologia inviata al modello), stati, transizioni e codici di errore in `app/core/turns.py`, le scritture con fencing in `app/repositories/agent_turn.py`. Da `k0051` (#127): la funzione definer `app_security.admit_turn` (`app/db/tenancy.py`) contiene la regola di budget e quota e ammette un turno nella transazione del suo prompt; `app/services/usage_limits.py` legge i limiti e la chiama | `tests/test_agent_turns_postgres.py`, `tests/test_turn_admission_postgres.py`, `tests/test_turn_events.py`, `tests/test_turn_worker_postgres.py` e i test dei turni di `tests/test_segregation_postgres.py`; poi i test indicati dalle slice del decision record 0006 |
| Riservatezza dei log | `app/core/log_privacy.py`, `app/core/logging.py` (oscuramento, record JSON), `app/core/telemetry_context.py`, `app/core/audit.py`, `app/worker/telemetry.py` | Tabella di audit in sola aggiunta | `tests/test_log_trap.py`, `tests/test_file_names_out_of_logs.py`, `tests/test_audit_secrets.py`, `tests/test_model_repr.py` |
| Impostazioni | `app/core/config.py` (96 impostazioni nel render predefinito), `app/core/secret_rules.py`, `.env.example`, decision record 0005 | Nessuno | `tests/test_settings.py`, `tests/test_production_settings.py` |

## Regole di sicurezza del database

Ogni regola che segue è dichiarata in `app/db/tenancy.py` e applicata da
`segregation_statements(tables)`. Una migrazione che cambia una regola chiama di nuovo
`segregation_statements`, quindi la migrazione nella colonna "Installata da" è la prima che
applica la regola; ogni migrazione di regole successiva (`k0006`, `k0008`, `k0010`, `k0012`,
`k0013`, `k0015`, da `k0020` a `k0028`) la applica di nuovo. Conteggi sul render Pydantic
Deep, il più grande: 27 tabelle con policy, 78 policy, 46 funzioni di sicurezza, 17 trigger (letti dal
catalogo di uno schema costruito da `segregation_statements`, alla #126).

### Ruoli, grant e privilegi di colonna

| Regola | Scopo | Tabelle | Installata da | Test |
| --- | --- | --- | --- | --- |
| Ruolo tenant `<slug>_tenant`, `NOLOGIN NOBYPASSRLS`; privilegi predefiniti revocati (`role_statements`) | Il login applicativo non può aggirare le policy; una tabella creata dopo resta chiusa | Tutte | `k0004` | `test_tables_created_later_stay_closed_to_the_application` |
| Login applicativo (`login_statements`, `_ROLE_NAME`), password come verificatore SCRAM (`password_statement`) | Un login senza proprietà; nessuna password nel testo dell'istruzione | Ruoli | `k0004` | `test_the_application_login_name_cannot_carry_sql`, `test_any_password_creates_a_working_application_login`, `tests/test_rotate_database_passwords.py` |
| Schema di sicurezza `app_security`: `EXECUTE` revocato a `PUBLIC`, concesso al ruolo tenant, revocato di nuovo per `SYSTEM_FUNCTIONS` | Le funzioni definer girano con i diritti del proprietario: solo il login applicativo le chiama, e mai quelle di sistema | Funzioni | `k0004`; `SYSTEM_FUNCTIONS` da `k0023` | `test_only_the_application_login_executes_the_security_functions` |
| `GRANT EXECUTE` su `audit_detail_strings(jsonb)` | L'indice di audit si usa senza il diritto di `PUBLIC` | `app_admin_audit_logs` | `k0015` | `test_the_application_login_writes_entries_without_the_right_of_public` |
| `CLOSED_TABLES`: row level security senza policy, ogni privilegio revocato (l'unico elenco delle tabelle senza policy; `UNISOLATED_TABLES` è uscita con la fatturazione a crediti, #108) | Nessuna richiesta legge o falsifica migrazioni, eventi di outbox, lease della conservazione o il contenuto dei turni dell'agente | `alembic_version`, `outbox_events`, `retention_runs`, `agent_turn_data` | `k0004`, `k0011`, `k0022`, `k0050` | `test_read_only_and_closed_tables_grant_the_application_login_no_more`, `test_every_closed_table_is_closed_after_an_upgrade`, `test_the_application_login_cannot_read_or_write_the_outbox`, `test_a_grant_by_mistake_still_shows_the_application_login_no_event`, `test_every_table_has_policies_or_a_reason_to_be_closed` (nei due sensi) |
| `READ_ONLY_TABLES`: solo `SELECT` | Consumi, avvii dei turni, avvisi sul budget e turni dell'agente non si falsificano | `usage_events`, `usage_daily`, `turn_starts`, `budget_warnings`, `agent_turns` | `k0022`, `k0028`, `k0029`, `k0050` | `test_read_only_and_closed_tables_grant_the_application_login_no_more`, `test_usage_is_read_by_the_admins_of_its_organization_only`, `test_a_partition_created_by_the_task_is_not_readable_by_the_application_login`, `test_usage_limits_migration_and_its_downgrade`, `test_budget_warnings_migration_and_its_downgrade` |
| `UNCHANGEABLE_TABLES`: nessun privilegio `UPDATE` e nessuna policy di `UPDATE` (un'unica regola con `UNDELETABLE_TABLES` e `READ_ONLY_TABLES`, `_withheld`) | Nessuna richiesta modifica un messaggio: chi ha una condivisione in modifica non può spostare il messaggio di un altro in una propria conversazione ed eliminarlo, né riscriverne uno perché un testo inventato sembri una risposta del modello | `messages` | `k0050` | `test_a_message_is_written_once_and_never_changed_by_a_request`, `test_read_only_and_closed_tables_grant_the_application_login_no_more` |
| `HIDDEN_COLUMNS` | Gli hash delle password si leggono solo in sessioni di sistema; così la sessione dell'amministratore di un turno in impersonificazione, e la chiave di idempotenza di un turno con l'hash della sua richiesta | `users.hashed_password`, `agent_turns.actor_session_id`, `agent_turns.idempotency_key`, `agent_turns.request_hash` | `k0004`, `k0050`, `k0051` | `test_password_hashes_are_hidden_from_the_application`, `test_a_turn_is_read_with_its_conversation_and_its_data_by_no_request`, `test_turn_admission_migration_and_its_downgrade` |
| `FROZEN_COLUMNS`: `UPDATE` concesso su ogni altra colonna | Proprietario, tenant, posizione e permessi di una riga si fissano alla creazione o dal sistema | 14 tabelle, 63 colonne | `k0004` e la migrazione che aggiunge ciascuna colonna | 47 colonne attaccate da un test; **17 senza test**: `users.oauth_provider`, `users.external_user_id`, `users.purge_started_at`, `chat_files.user_id`, `chat_files.organization_id`, `chat_files.stored_object_id`, `stored_objects.user_id`, `stored_objects.previous_backend`, `stored_objects.previous_key`, `rag_documents.knowledge_base_id`, `rag_documents.collection_name`, `projects.container_name`, `projects.volume_name`, `user_sessions.created_at`, `user_sessions.last_seen_at`, `user_sessions.user_agent`, `user_sessions.ip_prefix` |
| `NON_DECREASING_COLUMNS` (trigger `refuse_decrease`) | Sessioni concluse e link annullati non tornano; il token di fencing, i segmenti e i numeri di sequenza di un turno solo crescono | `users.token_epoch`, `users.magic_link_epoch`, `agent_turns.attempt`, `agent_turns.segment`, `agent_turns.last_seq` | `k0009`, `k0050` | `test_a_user_cannot_revive_ended_sessions_or_change_the_address`, `test_a_turn_counts_claims_segments_and_running_time_by_the_database_clock` |

Il conteggio delle colonne congelate è un limite inferiore di ciò che manca: una colonna conta
come provata quando una funzione di test aggiorna la sua tabella e assegna la colonna, cosa che
alcuni aggiornamenti incidentali in sessioni di sistema soddisfano.

### Policy per tabella

| Tabella | La regola in una riga | Installata da | Test |
| --- | --- | --- | --- |
| `users` | Legge sé e i co-membri; aggiorna sé | `k0004` | `test_a_user_cannot_grant_itself_privileges`, `test_password_hashes_are_hidden_from_the_application` |
| `organizations` | Leggono i membri in vigore; il creatore la legge fino al primo membro; owner e admin aggiornano nell'organizzazione attiva (budget e quota compresi, `k0028`); gli owner eliminano; nessun inserimento personale o già popolato | `k0004`, `k0021`, `k0023`, `k0025` | `test_organizations_and_members_are_visible_to_members_only`, `test_a_creator_becomes_owner_once_and_cannot_come_back`, `test_a_personal_organization_is_made_by_the_system_only` |
| `organization_members` | Non le API key; gli owner gestiscono tutti, gli admin solo member e viewer; il creatore diventa primo owner una volta | `k0004`, `k0021` | `test_nobody_joins_an_organization_by_writing_a_membership`, `test_an_admin_manages_members_and_viewers_only`, `tests/test_member_suspension_postgres.py` |
| `invitations`, `api_keys` | Owner e admin dell'organizzazione; nessuna cancellazione di chiavi (`UNDELETABLE_TABLES`, `k0026`) | `k0004` | `test_api_keys_and_invitations_need_owner_or_admin`, `test_a_manager_cannot_delete_and_reinsert_a_key_to_escape_its_expiry` |
| `conversations` | Nell'organizzazione attiva; l'autore, le condivisioni, o la lineage della API key che l'ha creata; creano i writer; `conversation_access` decide le modifiche | `k0004`, `k0012`, `k0023`, `k0024` | `test_conversations_are_private_to_their_author_even_in_the_same_organization`, `test_a_conversation_is_read_in_its_organization_only`, `test_conversations_cannot_be_created_for_someone_else_or_another_organization`, `test_an_api_key_reaches_only_the_conversations_it_created` |
| `conversation_shares` | Scritte dal proprietario della conversazione, solo verso membri attivi della sua organizzazione | `k0004`, `k0021` | `test_a_share_grants_nothing_outside_the_conversations_organization`, `test_a_share_cannot_be_moved_to_a_conversation_its_author_does_not_own` |
| `messages`, `tool_calls` | Seguono la conversazione; una richiesta inserisce solo messaggi completi e senza turno e non ne aggiorna nessuno (`UNCHANGEABLE_TABLES`); elimina il proprietario della conversazione | `k0004`, `k0050` | `test_a_message_is_written_once_and_never_changed_by_a_request`, `test_nobody_writes_into_another_users_conversation`, `test_tool_calls_and_documents_are_written_only_with_write_access` |
| `message_ratings` | La propria valutazione di un messaggio leggibile; scritta solo dai writer | `k0004`, `k0023` | `test_a_viewer_writes_no_file_object_or_rating_in_the_organization` |
| `chat_files` | Chi carica prima dell'allegato, poi il messaggio; quelli personali solo nell'organizzazione personale | `k0004`, `k0023` | `test_an_attached_file_follows_its_conversation`, `test_personal_resources_are_reached_in_the_personal_organization_only` |
| `user_slash_commands` | Il loro utente | `k0004` | `test_slash_commands_belong_to_their_user` |
| `stored_objects` | Il proprietario, i membri dell'organizzazione nell'organizzazione attiva, le API key per i documenti con uno scope; chiave derivata da proprietario e id | `k0005`, `k0023`, `k0024` | `test_stored_objects_are_visible_to_their_owner_only`, `test_an_own_object_cannot_point_at_another_owners_bytes`, `test_a_stored_object_is_not_created_as_a_storage_migration` |
| `knowledge_bases` | Per ambito (personale, organizzazione, applicazione); modificano i writer; nessuna predefinita creata da una richiesta | `k0004`, `k0006`, `k0008` | `test_knowledge_bases_follow_their_scope`, `test_a_knowledge_base_keeps_its_scope_owner_and_collection`, `test_two_knowledge_bases_cannot_share_a_collection` |
| `rag_documents` | Seguono la loro knowledge base; le API key aggiungono documenti con `knowledge:write` | `k0004`, `k0006`, `k0024` | `test_a_document_cannot_be_planted_in_another_tenants_knowledge_base`, `test_an_api_key_reaches_no_more_than_its_scopes` |
| `sync_sources`, `sync_logs` | Leggono i membri, modificano i writer, quelle di una knowledge base personale restano private; mai le API key | `k0004`, `k0006` | `test_a_viewer_reads_the_organization_content_and_does_not_change_it`, `test_a_personal_knowledge_base_keeps_its_documents_and_sources_private` |
| `user_sessions` | Il loro utente le legge e le conclude | `k0020` | `test_sessions_are_read_and_ended_by_their_user_only` |
| `projects`, `project_members` (solo Pydantic Deep) | Membri in vigore dell'organizzazione secondo il ruolo nel progetto, mai sopra il ruolo nell'organizzazione | `k0023` | `test_a_project_is_reached_in_its_organization_by_its_members_in_force`, `test_a_viewer_of_the_organization_is_at_most_a_viewer_of_its_projects`, `test_project_members_hold_a_member_role_and_are_checked_by_managers_only` |
| `usage_events`, `usage_daily`, `turn_starts`, `budget_warnings` | Leggono owner e admin | `k0022`, `k0028`, `k0029` | `test_usage_is_read_by_the_admins_of_its_organization_only`, `test_members_viewers_suspended_admins_and_other_organizations_read_nothing`, `test_warnings_are_read_by_the_admins_of_the_organization_and_written_by_the_platform_only` |
| `agent_turns` | Letti con la conversazione (`conversation_access`), da una API key solo i turni della sua lineage; scritti solo dalla piattaforma, un nuovo turno attraverso `app_security.admit_turn`, che prende il principal dalla transazione | `k0050`, `k0051` | `test_the_principal_of_a_turn_comes_from_the_transaction_and_from_no_argument`, `test_a_turn_is_read_with_its_conversation_and_its_data_by_no_request`, `test_an_api_key_reaches_only_the_turns_of_its_lineage`, `test_the_application_login_writes_no_turn` |
| `app_admin_audit_logs` | Solo inserimento, con l'utente che agisce o l'organizzazione della chiave che agisce | `k0004`, `k0020` | `test_the_audit_log_is_append_only_for_the_application`, `test_only_the_system_writes_audit_entries_without_an_actor` |
| `organization_creations` | Solo inserimento, della propria creazione; la piattaforma conta ed elimina | `k0031` | `test_the_application_login_cannot_read_or_change_the_record`, `test_deleting_organizations_does_not_free_the_limit` |

Ogni tabella ha almeno un test. `test_every_table_has_policies_or_a_reason_to_be_closed`
fallisce quando una tabella dei modelli non è in nessuna delle dichiarazioni.

### Funzioni di sicurezza

Tutte nello schema `app_security`, create da `_functions(schema)`. Le funzioni "definer"
girano come il proprietario, con `search_path = pg_catalog, <schema>, pg_temp`.

| Funzione | Tipo | Scopo | Test |
| --- | --- | --- | --- |
| `current_user_id`, `current_organization_id`, `is_service`, `current_api_key_id`, `current_api_key_lineage` | Invoker | Leggono il principal dalla transazione | `test_a_request_without_principal_sees_nothing` |
| `key_holds`, `key_reaches` | Invoker | Scope e lineage della chiave che agisce | `test_an_api_key_reaches_no_more_than_its_scopes`, `test_an_api_key_reaches_only_the_conversations_it_created` |
| `in_organization`, `has_org_role`, `shares_organization`, `own_personal_organization`, `acting_personally`, `created_organization`, `knowledge_base_collection` | Definer | Predicati di appartenenza delle policy, solo membri in vigore | I test delle policy sopra; `test_a_suspended_member_reaches_nothing_of_the_organization` |
| `conversation_access`, `conversation_base_access`, `conversation_member`, `attached_object`, `conversation_project_role` | Definer | Chi legge o modifica una conversazione e i suoi file | `test_shared_conversations_are_readable_not_writable_with_view_permission`, `test_an_attached_file_follows_its_conversation` |
| `project_role`, `project_role_of`, `project_organization_member` | Definer | Ruoli nei progetti (Pydantic Deep) | `test_a_viewer_of_the_organization_is_at_most_a_viewer_of_its_projects` |
| `lock_organization`, `lock_own_membership`, `lock_conversation_member` | Definer, volatile | Serializzano le modifiche alle appartenenze | `test_two_exits_of_one_organization_decide_one_after_the_other`, `test_two_exits_that_wait_on_each_other_do_not_deadlock`, `test_organization_lock_migration_and_its_downgrade` |
| `drop_shares_outside_organization`, `drop_unread_kept_conversations` | Definer, volatile | Pulizia dopo la fine di un'appartenenza | `test_shares_and_links_end_with_the_membership`, i test `test_a_kept_conversation_goes_when_*` |
| `hand_over_projects`, `queue_workspace_removal`, `drop_project_members_outside_organization`, `organization_successor`, `drop_project_shares_of`, `queue_key_creator_notices` | Solo sistema (`SYSTEM_FUNCTIONS`) | Fine di un'appartenenza: successione, passaggio dei progetti, eventi di outbox | `test_a_removed_owner_hands_projects_over_and_does_not_get_them_back`, `test_a_project_passes_to_the_oldest_owner_of_the_organization`, `test_the_owners_are_told_when_the_creator_of_keys_in_force_leaves_or_is_demoted` |

`is_member` e `has_members`, che nessuna policy chiamava, sono state tolte con la #108
(`k0030`). Le migrazioni usano il loro testo congelato (`app/db/retired_functions.py`): `k0021`
le crea, il downgrade di `k0030` le ricrea con i loro privilegi, e il downgrade di `k0021` scrive
`has_members`, che la sua regola legge.

Le funzioni dei progetti si creano in ogni render, anche dove non esiste nessuna tabella dei
progetti; controllano `to_regclass` a runtime (`app/db/tenancy.py`, `project_tables_missing`).
In quattro dei cinque render misurati sono SQL che nessun insieme di risposte raggiunge.

### Trigger

| Trigger | Tabella ed evento | Scopo | Installato da | Test |
| --- | --- | --- | --- | --- |
| `keelstone_token_epoch_ends_sessions` (`end_user_sessions`) | `users`, dopo l'aggiornamento di `token_epoch` | Alzare la versione di sessione conclude le righe del registro | `k0020` | `test_raising_the_session_version_ends_every_row`, `test_the_migrated_users_table_guards_its_sessions` |
| `keelstone_<column>_never_decreases` (`refuse_decrease`) | `users`, prima dell'aggiornamento di `token_epoch`, `magic_link_epoch`; `agent_turns`, prima dell'aggiornamento di `attempt`, `segment`, `last_seq` | Versione di sessione, epoca dei link e contatori di un turno solo crescono | `k0009`, `k0050` | `test_a_user_cannot_revive_ended_sessions_or_change_the_address`, `test_a_turn_counts_claims_segments_and_running_time_by_the_database_clock` |
| `keelstone_turn_status_follows_the_state_machine` (`refuse_turn_transition`) | `agent_turns`, prima dell'inserimento e dell'aggiornamento di `status`; scatta sempre, come i trigger dei contatori di questa tabella (`ENABLE ALWAYS`) | Un turno è ammesso in coda con tentativo, segmento e sequenza a 0, e un cambio di stato che non è una transizione del decision record 0006 è rifiutato, per ogni login e in modalità replica. La funzione è creata con la tabella e rimossa dal downgrade | `k0050` | `test_a_turn_is_admitted_queued_at_attempt_zero_with_counters_that_are_not_negative`, `test_the_rules_of_a_turn_hold_for_a_session_in_replica_mode`, `test_every_transition_of_the_record_is_accepted_and_every_other_pair_is_refused` |
| `keelstone_membership_end_drops_shares` | `organization_members`, dopo l'eliminazione | Toglie ciò che un membro uscente lascia senza più concedere nulla | `k0021` | `test_shares_and_links_end_with_the_membership`, `test_a_kept_conversation_goes_when_its_last_reader_leaves` |
| `keelstone_first_membership_populates` (`mark_populated`) | `organization_members`, dopo l'inserimento | Segna l'organizzazione come popolata | `k0021` | `test_a_removed_creator_neither_reads_nor_rejoins_the_organization` |
| `keelstone_demotion_notifies_owners` | `organization_members`, dopo l'aggiornamento di `role` (con l'e-mail) | Avvisa i gestori quando il creatore di chiavi è declassato | `k0024` | `test_the_owners_are_told_when_the_creator_of_keys_in_force_leaves_or_is_demoted`, `test_repeated_demotions_send_one_notice_a_day_per_owner` |
| `keelstone_key_lineage_of_organization` | `api_keys`, prima dell'inserimento | Una nuova chiave continua una lineage solo per rotazione | `k0024` | `test_a_key_continues_a_lineage_of_its_organization_by_a_rotation_only` |
| `keelstone_key_deletion_locks_lineage`, `keelstone_lineage_end_drops_conversations` | `api_keys`, prima e dopo l'eliminazione | L'ultima chiave di una lineage porta via le sue conversazioni | `k0024` | `test_concurrent_deletions_of_the_last_keys_of_a_lineage_delete_its_conversations` |
| `keelstone_key_max_age_loosened_by_owner` | `organizations`, prima dell'aggiornamento di `api_key_max_age_days` | Solo un owner alza o toglie la durata massima delle chiavi | `k0025` | `test_an_administrator_tightens_the_maximum_key_age_and_only_an_owner_loosens_it`, `test_key_policy_migration_and_its_downgrade` |
| `keelstone_key_issued_within_policy` | `api_keys`, prima dell'inserimento | Una chiave inserita da una persona è creata adesso e scade nel futuro, entro la durata più lunga e la durata massima della sua organizzazione | `k0026` | `test_a_manager_cannot_delete_and_reinsert_a_key_to_escape_its_expiry`, `test_key_period_bounds_migration_and_its_downgrade` |
| `keelstone_key_revocation_kept` | `api_keys`, prima dell'aggiornamento di `revoked_at` | Una revoca resta o si anticipa soltanto | `k0026` | `test_a_revoked_key_stays_revoked` |
| `keelstone_project_member_end_drops_shares` | `project_members`, dopo l'eliminazione | Un ex membro del progetto non tiene condivisioni né link | `k0023` | `test_a_link_of_a_project_chat_ends_with_its_creator_project_role`, `test_a_viewer_or_a_former_project_member_writes_nothing_in_a_project_chat` |

### SQL costruito per formattazione di stringhe

`app/db/tenancy.py` costruisce ogni istruzione con f-string e `str.replace`. I valori
interpolati sono costanti del codice (nomi di tabelle, colonne, ruoli e funzioni, valori di
scope, valori di enum), il nome dello schema dal contesto della migrazione, e nome e password
del login del deployment.

| Origine del valore | Dove | Protezione oggi | Rischio |
| --- | --- | --- | --- |
| Costanti del codice (tabelle, colonne, ruoli, scope, valori di enum) | Ovunque; quotate a mano in sei punti (`:351`, `:455`, `:891`, `:1206`, `:1686`, `:1720`) | Nessuna necessaria finché i valori sono letterali | Basso: una costante futura con un apice rompe l'SQL; un'iniezione richiede una modifica al codice |
| Lo schema di sicurezza, scritto `@` e sostituito (`_resolve`, `str.replace('"@"', ...)`) | `table_statements`, `_functions` | Lo schema viene dalla migrazione (`public` in pratica) | Basso; il segnaposto `@` corrisponderebbe anche a una `@` dentro un letterale di una regola |
| Nome del login `POSTGRES_APP_USER` | `login_statements`, `password_statement` | Espressione regolare `_ROLE_NAME`, provata | Basso |
| Password | `password_statement` | Mai nel testo: un verificatore SCRAM calcolato in Python | Basso |
| Privilegi di colonna | `_column_statements` | `quote_ident` e `format('%I')` dentro PL/pgSQL | Basso |
| Regole di downgrade riscritte sul testo (`without_key_owners`, `without_projects`, `ACTIVE_ORGANIZATION_K0022`, `.replace` in `k0012`, `k0021`, `k0023`) | `app/db/tenancy.py:237`, `:478`, `:496`; 17 riferimenti nelle migrazioni | Test di alcuni downgrade | **Medio**: un cambio del testo di un predicato fa smettere in silenzio la sostituzione, e il downgrade applica la regola di head. È la fonte principale dei difetti introdotti dalle correzioni. |

## Duplicazione e codice morto

### Rami Jinja e file che nessun insieme di risposte raggiunge

Metodo: ogni `if`, `elif` ed `else` dei 487 file Jinja è stato valutato sulle 6.336
combinazioni valide delle domande che cambiano il contesto (`web_frontend`, `task_backend`,
`ai_framework`, `llm_provider`, `vector_database`, `ci_provider`, `kubernetes`, `logfire`,
`languages`), con ogni variabile calcolata di `copier.yml` e di `copier/vstorm.yml`. Un ramo è
morto quando la sua condizione è falsa in ogni contesto.

| Misura | Risultato |
| --- | --- |
| Rami valutati | 3.923 (18 non decidibili: variabili di ciclo) |
| Rami morti | 1.128 |
| Righe dentro rami morti | 17.950 su 148.217 righe del template (12,1%) |
| File morti per intero | 41 |
| Variabili di `copier/vstorm.yml` fisse a falso in ogni insieme di risposte | 80 |
| File backend del template che nessuno dei cinque render misurati produce | 130 su 580 (alcuni sono pacchetti con la sola docstring che l'hook di post-generazione rimuove per scelta) |

Le condizioni morte più grandi, per righe: `use_telegram or use_slack` 2.524; `enable_billing`
1.766; `use_sqlmodel` 1.578; `enable_webhooks and use_database` 936; `enable_admin_panel` 884;
`enable_billing and enable_credits_system` 862; `enable_billing and enable_teams` 702;
`use_all_pdf_parsers` 558; `enable_charts` 414; `use_prefect` 372; `include_example_crud` 366;
`enable_rag and enable_google_drive_ingestion` 351; `use_delegated_auth` 338. L'`else` delle
opzioni fisse a vero (`not enable_teams`, `not use_jwt`, `not use_postgresql`) aggiunge 685
righe.

Tra i file morti per intero ci sono i canali di chat (`app/services/channels/*`, `app/api/routes/v1/slack_webhook.py`, `telegram_webhook.py`, `channels.py`, i tre modelli `channel_*`, `app/core/channel_crypto.py`, `app/commands/channel.py`), il CRUD di esempio (route, modello, repository, schema, servizio `items`, migrazione `0021`), i connettori e le sorgenti RAG per Google Drive e S3, `app/services/rag/image_describer.py`, gli strumenti dell'agente `chart_tool.py`, `fetch_url.py`, `web_search.py`, `app/services/agent_invocation.py`, `app/worker/prefect_app.py`, `app/worker/tasks/cleanup_tasks.py` ed `email_tasks.py`, le migrazioni `0019`, `0020`, `0026`, e i loro test. Per la maggior parte è codice upstream dietro opzioni che `FIXED_OPTIONS` in `scripts/upstream/build_vstorm_context.py` spegne.

### Moduli generati che nessuno importa

Metodo: un grafo degli import di ogni render (import AST più riferimenti come stringa nei file
di configurazione); i moduli dei comandi sono raggiunti dalla scoperta di
`app/commands/__init__.py`.

| Modulo | Render | Nota |
| --- | --- | --- |
| `app/worker/background/__init__.py` (`fire_and_forget`) | Tutti e cinque | Il ripiego in processo per un progetto senza coda di task; ogni insieme di risposte ne ha una |
| `app/agents/utils.py` | Pydantic Deep | Importato solo dagli altri assistenti |

### Funzioni e classi mai chiamate

Metodo: vulture 2.16 con confidenza 60% su `app`, `cli`, `alembic` e `tests` del render
predefinito, ignorando i decoratori di route, task, comandi, validatori e fixture (129
risultati), poi ogni nome cercato in tutti e cinque i render. Vulture riporta il 60% per ogni
funzione inutilizzata, quindi ogni risultato qui sotto è stato confermato dalla ricerca: nessuno
è referenziato in nessun render.

| Dove | Mai chiamato |
| --- | --- |
| `app/core/sanitize.py` (upstream) | `sanitize_html`, `sanitize_filename`, `sanitize_string`, `sanitize_email`, `sanitize_numeric`, `escape_sql_like` |
| `app/core/exceptions.py` | `DatabaseError`, `InternalError` |
| `app/schemas/base.py`, `app/schemas/user.py` | `BaseResponse`, `ErrorResponse`, `serializable_dict`, `UserInDB` |
| `app/services/email/` | `EmailProviderError`, `EmailUnsubscribedError`, `EmailSuppressedError`, `send_newsletter_welcome` |
| Repository | `chat_file.sum_size_for_user`, `conversation_share.user_has_access`, `invitation.expire_stale`, `knowledge_base.get_documents_count`, `member.has_owner`, `member.list_orgs_for_user`, `rag_document.sum_filesize_for_org` |
| Servizi | `knowledge_base.create_default_for_org`, `message_rating.get_message_ratings`, `rag/ingestion.from_settings`, `rag/retrieval.retrieve_by_document` (due definizioni), `rag/vectorstore.is_addressable_collection_name`, `usage_metering.current_turn` (`:186`) |
| Agenti e comandi | `agents/assistant.run_agent` (`:516`), `commands/rag._tenant` (`:329`) |
| Keelstone | `app/db/tenancy.current_principal` (`:1806`), `worker/background.fire_and_forget` |
| Dipendenze (`app/api/deps.py`) | `RequireOwner` (`:587`); `require_api_scopes` (`:1128`) è usato solo dai test. `get_current_active_superuser`, `CurrentSuperuser` e `CurrentAppAdmin` sono stati tolti con la #108 |

In totale 33 nomi sono definiti e mai usati in nessun render, più cinque alias delle
dipendenze. Il file di regole dei progetti generati, `template/.claude/rules/api-conventions.md`,
e `docs/en/concepts/tenancy-and-api-keys.md` insegnano `require_api_scopes`, che nessuna route
usa (le route usano `caller_with`): un agente che segue lo schema documentato scrive codice su
un percorso che nessuna route prende.

### Impostazioni

Metodo: ogni campo di `Settings` in `app/core/config.py` cercato fuori dalla sua
dichiarazione, in ogni render. Tutte le 96 impostazioni del render predefinito (102 con
Pydantic Deep) sono lette: nove sono lette solo dentro `config.py`, dalle proprietà che
costruiscono gli URL del database e di Redis, le impostazioni RAG e `default_thinking_effort`,
che altri moduli leggono. Nessuna impostazione morta; il decision record 0005 regge.

### Schemi ripetuti

| Schema | Copie | Dove |
| --- | --- | --- |
| "I viewer sono in sola lettura" | 9 | `app/services/member.py:70` (`require_writer`), `app/services/knowledge_base.py:492`, `app/services/conversation_share.py:89`, `app/services/agent.py:550`, `app/services/project.py:118`, `:373`, `app/api/deps.py:871`, `app/repositories/member.py:103`, SQL `_org_writer` (`app/db/tenancy.py:354`) |
| "Un admin gestisce solo member e viewer" | 4 | `app/services/member.py:20` (`_ADMIN_ASSIGNABLE_ROLES`), `app/services/invitation.py:33` (`_ADMIN_INVITABLE_ROLES`), `app/db/tenancy.py:320` (`_MEMBERSHIP_MANAGER`, ruoli come letterali), `frontend/src/lib/organizations.ts:68` |
| Ruoli dell'organizzazione scritti come letterali SQL mentre esistono `ORG_MANAGER_ROLES` e `OrgRole` | 6 righe | `app/db/tenancy.py:317`, `:321`, `:322`, `:546`, `:547`, `:549` (`ARRAY['owner', 'admin']`, `ARRAY['owner']`, `ARRAY['admin']`, `('member', 'viewer')`) |
| Amministratore della piattaforma | 1 fonte dalla #108 | Erano due: il ruolo (`is_platform_admin`) e la colonna `is_app_admin` (`_require_app_admin`). La colonna e il controllo parallelo non ci sono più (`k0030`); `User.has_role` legge il ruolo |
| Risoluzione del principal per HTTP e WebSocket | 2 ciascuna | `get_current_user` e `get_current_user_ws`; `get_active_organization` e `get_active_organization_ws` (`app/api/deps.py:369`, `:718`, `:483`, `:844`) |
| `SECURITY DEFINER SET search_path` scritto in linea invece di `definer_clause` | 12 | `app/db/tenancy.py:918`, `:946`, `:1161`, `:1188`, `:1215`, `:1232`, `:1244`, `:1266`, `:1317`, `:1330`, `:1357`, `:1380` (`definer_clause` copre solo `LANGUAGE sql`) |
| `CREATE TRIGGER` scritto a mano, con la propria guardia "la colonna esiste" | 9 | Da `app/db/tenancy.py:1599` a `:1707` |
| Elenchi di funzioni tenuti accanto alle definizioni | 3 | `SYSTEM_FUNCTIONS`, `KEY_LINEAGE_FUNCTIONS`, i nomi di funzione in `test_migrations.py:660` |
| Quotatura SQL di un elenco di letterali | 6 | `app/db/tenancy.py:351`, `:455`, `:891`, `:1206`, `:1686`, `:1720` |
| Funzione "tabelle che esistono" nelle migrazioni | 7 | `k0004:27`, `k0006:46`, `k0008:34`, `k0011:66`, `k0021:78`, `k0023:143`, `k0024:91` |
| Un task scritto una volta per backend | 97 rami per backend in 25 moduli di `app/` | `app/worker/tasks/rag_tasks.py` (13 rami), `storage_tasks.py` (9), `rag_sweep_tasks.py` (6), `retention_tasks.py`, `outbox_tasks.py`, `account_deletion_tasks.py` (5 ciascuno), `app/services/rag_sync.py` (6), `sync_source.py`, `rag_document.py` (4 ciascuno) |
| Costanti di accodamento | 2 copie ciascuna | `ENQUEUE_TIMEOUT` a `outbox_tasks.py:27` e `account_deletion_tasks.py:27`; `PUBLISH_RETRY_POLICY` a `outbox_tasks.py:59` e `account_deletion_tasks.py:48`; `enqueue_drain` ed `enqueue_purge` tre volte ciascuna |
| Pianificazioni | 3 copie di ciascuna | Da `app/worker/tasks/schedules.py:35` a `:80`, da `app/worker/celery_app.py:53` a `:105`, da `app/worker/arq_app.py:108` a `:125`. Erano già divergenti: l'avviso di credito basso girava ogni quattro ore su Celery e ogni ora su ARQ (codice morto, tolto con la fatturazione a crediti in #108, ma la divergenza era reale) |
| Scrittori di eventi di outbox | 2 linguaggi | `enqueue` in Python (`app/services/outbox.py:159`) e `INSERT INTO outbox_events` in SQL (`app/db/tenancy.py:1250`, `:1336`): tipi e chiavi di idempotenza sono scritti in entrambi |
| Passi di conservazione | 5 pianificazioni, 1 lease | Solo `usage_metering.maintain` prende il lease `retention_runs`; potatura dell'outbox, purge degli account, pulizia dello storage e pulizia dei job RAG hanno pianificazioni proprie. La conservazione di sessioni e lineage delle chiavi vive nel modulo della misura dei consumi |

## Piano di consolidamento

Il piano esegue la issue #108 in fette verticali di circa 800 righe modificate. Ogni fetta è
verde sulla matrice di render e tiene verdi le suite esistenti: sono il contratto di
comportamento. Il contratto della segregazione è: `test_segregation_postgres.py`,
`test_migrations.py`, `test_member_suspension_postgres.py`,
`test_account_deletion_postgres.py`, `test_organization_deletion_postgres.py`,
`test_api_key_routes_postgres.py`, `test_api_keys_postgres.py`,
`test_invitations_postgres.py`, `test_usage_postgres.py`, `test_usage_reads_postgres.py`,
`test_outbox_postgres.py`, `test_kb_authorization.py`, `test_tenant_isolation.py`,
`test_rag_tenancy.py`, `test_schema_equivalence_postgres.py`, sul render predefinito e su
quello Pydantic Deep.

L'ordine mette prima le guardie, così ogni fetta successiva ne è controllata; toglie il codice
morto prima dei refactoring, così spostano meno codice; e mette il refactoring di sicurezza
dietro un test golden dell'SQL che genera.

| Fetta | Obiettivo | File | Contratto di comportamento | Livello di rischio |
| --- | --- | --- | --- | --- |
| 1. Mappa (questa pagina) | La mappa, il catalogo, l'inventario e il piano | `docs/en/project/architecture.md`, edizione italiana, navigazione | `just check`, `just docs` | Small |
| 2. Guardia di raggiungibilità | Uno strumento e un test che elencano, sullo spazio delle risposte: rami Jinja che nessun contesto raggiunge, file del template che nessun render produce, moduli generati che nessuno importa, impostazioni che nessuno legge. I risultati di oggi vanno in una baseline che può solo ridursi | Nel repository: `scripts/reachability.py`, `tests/test_reachability.py`, `tests/reachability_baseline.toml`, `justfile` | `just test` | Small (strumenti) |
| 2a. Equivalenza degli schemi (aggiunta dopo la #111, che ha trovato una migrazione che non concedeva al login dell'applicazione una colonna nuova) | I test di sicurezza costruiscono lo schema con `create_all` e `segregation_statements`; la produzione esegue le migrazioni. Un test costruisce un database in ciascun modo e confronta, per il ruolo tenant e il login dell'applicazione, privilegi di tabella e di colonna, proprietari, row level security, policy, regole di riscrittura, trigger, le funzioni dello schema di sicurezza (argomenti, definer, impostazioni, privilegi, corpi), i privilegi di ogni schema, colonne, default e vincoli, e stampa un diff dei due cataloghi. Nessuna partizione di `usage_events` può avere privilegi per l'applicazione. Solo differenze dichiarate, ciascuna con il suo motivo e verificata come ancora necessaria: `EXCEPTIONS` (`alembic_version`, le partizioni mensili di `usage_events`) e `ONE_WAY_DEFAULTS` (id e contatori); ogni altro default si confronta nei due versi, quindi i modelli dichiarano i default lato server di ruoli, ambiti e flag. Lo stesso catalogo verifica che fare il downgrade dell'ultima migrazione e poi di nuovo l'upgrade dia quello di un upgrade da zero. Gira nel cancello delle pull request ogni volta che cambiano una migrazione, le regole, un modello o lo schema dei test, sul progetto predefinito e su quello Pydantic Deep | `template/backend/tests/test_schema_equivalence_postgres.py`, `tests/postgres.py` (`create_segregated_schema`), `app/db/models/*` (default lato server), `scripts/affected.py` (`RULES`), `tests/test_generated.py`, la guida ai test | Contratto della segregazione; il test fallisce su un grant o una policy dimenticati | Security |
| 3. Fuori il codice morto | Togliere ciò che elenca la fetta 2, un'area alla volta (una pull request ciascuna: fatturazione e crediti; canali di chat; strumenti dell'agente e opzioni RAG upstream; altre opzioni spente; i 33 nomi inutilizzati e i cinque alias). I rami upstream spenti si potano nell'import upstream (`scripts/upstream/`), così una risincronizzazione riapplica la potatura invece di andare in conflitto. Un test del contratto dei livelli (un test AST: le route non importano repository, i servizi non importano `app.api`, il core non importa servizi) | `scripts/upstream/*`, `template/backend/app/**`, `template/_post_gen.py`, `PROVENANCE.md`, la baseline di raggiungibilità | Matrice di render, `test_upstream_remnants.py`, `just test-affected`; la baseline si riduce fino a vuota | Substantial |
| 4. SQL golden delle regole | Un test che genera `segregation_statements(tutte le tabelle)` e `removal_statements` per le risposte predefinite e per Pydantic Deep e li confronta con file versionati; ogni cambio di una regola si vede in revisione come differenza di SQL | `template/backend/tests/test_rules_sql.py`, `template/backend/tests/rules/*.sql` (generati), un target `make rules-sql` | Contratto della segregazione | Security |
| 5. Divisione di tenancy | `app/db/tenancy.py` diventa il pacchetto `app/db/tenancy/`: `principal.py` (chi agisce, binder, listener, middleware), `predicates.py` (il linguaggio delle policy e i predicati condivisi), `rules/` (un modulo per risorsa: identità, organizzazioni, conversazioni, contenuti, conoscenza, sessioni, consumi, audit, progetti), `columns.py` (congelate, nascoste, non decrescenti), `functions.py`, `triggers.py`, `roles.py` (ruoli, login, SCRAM), `registry.py` (raccoglie le dichiarazioni, emette le istruzioni). `__init__.py` mantiene ogni nome pubblico, quindi nessun import cambia. Uno spostamento puro, in due pull request (funzioni e trigger; poi le policy) | `template/backend/app/db/tenancy/*`, `PROVENANCE.md` | SQL golden identico byte per byte; contratto della segregazione | Security |
| 6. Le dichiarazioni generano l'SQL | `SecurityFunction` (nome, argomenti, tipo restituito, linguaggio, volatilità, definer, solo sistema) emette il `CREATE`, la clausola definer e i grant: spariscono le 12 clausole in linea e `SYSTEM_FUNCTIONS`. `Trigger` (nome, tabella, momento, eventi, funzione, colonne richieste) emette il `CREATE TRIGGER` con la guardia. I letterali dei ruoli vengono da `ORG_MANAGER_ROLES` e `ORG_WRITER_ROLES` attraverso un'unica funzione di quotatura. (Le funzioni inutilizzate `is_member` e `has_members` sono state tolte con la #108.) Test generati: ogni colonna congelata (chiude le 17 senza test), ogni funzione di sistema, ogni tabella chiusa e in sola lettura | `app/db/tenancy/*`, `tests/test_segregation_postgres.py` (casi generati), SQL golden | L'SQL golden cambia solo dove la pull request lo dichiara; contratto della segregazione | Security |
| 7. Migrazioni delle regole | Uno schema per le migrazioni che cambiano regole: la migrazione applica le regole come generate alla sua revisione, congelate in un file versionato (`alembic/rules/<revision>.sql`, scritto da un comando), e il suo downgrade applica il file della revisione di regole precedente. I trasformatori di testo (`without_key_owners`, `without_projects`, `ACTIVE_ORGANIZATION_K0022`, `.replace` nelle migrazioni) spariscono per le nuove migrazioni; quanto convertire all'indietro è una decisione del maintainer. Un test per ogni migrazione di regole: upgrade, downgrade, e confronto del catalogo della fetta 2a (che oggi verifica solo l'ultima revisione) con lo stato catturato prima. Un'unica funzione `existing_tables()` sostituisce sette copie | `alembic/versions/k*.py`, `alembic/rules/`, `app/db/migration_rules.py`, `tests/test_migrations.py` | `test_migrations.py`, contratto della segregazione | Security |
| 8. Primitive di accesso | Un modulo di accesso all'organizzazione: gli insiemi di ruoli (writer, gestori, assegnabili da un admin) e `require_role(capability)`, usati da dipendenze, servizi e predicati SQL; sostituiti i nove controlli sui viewer e le quattro copie dei ruoli assegnabili; un solo predicato di amministratore della piattaforma; un solo risolutore per i principal HTTP e WebSocket; i servizi smettono di importare `app.api.deps` | `app/services/access.py` (nuovo), `app/api/deps.py`, `app/services/{member,invitation,knowledge_base,conversation_share,agent,agent_session,project}.py`, `frontend/src/lib/organizations.ts` | `test_rbac_teams.py`, `test_services_members.py`, `test_kb_authorization.py`, `test_conversation_write_access.py`, contratto della segregazione | Security |
| 9. Primitiva dei task | Una dichiarazione per task (`@task(name, limits, retries, schedule)`) generata una volta per backend da un'unica macro Jinja: spariscono i 97 rami per backend, le tre tabelle di pianificazione e le costanti di accodamento duplicate. I limiti restano in `app/worker/limits.py` | `app/worker/tasks/*`, `app/worker/{taskiq_app,celery_app,arq_app}.py`, `template/_includes/task.jinja` | `test_worker_taskiq.py`, `test_task_dispatch.py`, `test_rag_time_limits.py`, `test_schedule_timezone.py`, `test_outbox_worker.py` sui tre backend | Substantial |
| 10. Primitive di outbox e conservazione | Un registro `OutboxKind` (tipo, handler, orizzonte dei tentativi, chiave di idempotenza) letto dallo scrittore Python e dagli scrittori SQL, che chiamano un'unica funzione `app_security.enqueue_event` invece di inserire righe. Un registro `RetentionStep` (nome, impostazione, passo) eseguito da un unico task di manutenzione sotto il lease `retention_runs`; la conservazione di sessioni e lineage esce da `usage_metering.py` | `app/services/outbox.py`, `app/services/retention.py` (nuovo), `app/services/usage_metering.py`, `app/db/tenancy/functions.py` | `test_outbox_postgres.py`, `test_usage_postgres.py`, `test_account_deletion_postgres.py`, SQL golden | Security |
| 11. Guida agli schemi per gli agenti | Una sezione "Patterns" di AGENTS.md (repository e progetto generato) con un'implementazione di riferimento per primitiva, e skill sotto `.agents/skills/`: aggiungere una risorsa (modello, regole, test delle policy), aggiungere un task, un tipo di outbox, un passo di conservazione, una route aperta alle API key. I file di regole dei progetti generati insegnano `caller_with`, non `require_api_scopes`. Mirror rigenerati con `scripts/sync_agents.py` | `AGENTS.md`, `template/AGENTS.md`, `.agents/skills/*`, `template/.claude/rules/*` | `just check` (mirror degli agenti) | Small |
| 12. Prova d'uso e cancello di rilascio | Il progetto predefinito usato come lo userebbe un utente, con una nuova funzionalità costruita solo componendo primitive; la suite end-to-end e il cancello di rilascio completo su `main`; risultati corretti o registrati. Chiude la #108 | Solo i risultati | Cancello di rilascio | Substantial |

### Decisioni per il maintainer

- Rami upstream morti: potarli al momento dell'import (proposta: la risincronizzazione continua
  a funzionare e `PROVENANCE.md` registra una regola invece di molte modifiche), oppure
  cancellarli a mano da `template/`.
- Migrazioni delle regole: convertire ogni migrazione `k` esistente in file di regole
  congelati, oppure applicare lo schema dalla prossima migrazione di regole e lasciare la
  storia com'è (proposta: la seconda, con il test della fetta 7 eseguito su tutte).
- `is_member` e `has_members`: toglierle in head, oppure tenerle finché un downgrade le legge.
  Deciso: tolte, con downgrade esatti (fatto, `k0030`, testo congelato in
  `app/db/retired_functions.py`).
- Amministratore della piattaforma: il ruolo, la colonna `is_app_admin`, o entrambi richiesti.
  Deciso: il ruolo è l'unica fonte; la colonna se ne va, con una migrazione dei dati (fatto,
  `k0030`).
