---
source: concepts/turn-worker.md
source_hash: 5b2e71e2c3e2
---
# Worker dei turni

Il worker dei turni esegue i turni degli agenti. L'API ammette un turno e le sue route WebSocket e
SSE leggono gli eventi del turno; il worker prende il turno da PostgreSQL, esegue l'agente e
scrive gli eventi in uno Stream di Redis. È un solo processo asyncio, indipendente dalla coda
dei task, e gira come servizio a sé con ogni coda dei task.

```bash
python -m app.worker.turn_worker
```

## Avvio e arresto

- **Avvio.** Il worker rifiuta un database indietro rispetto al suo codice, come l'API e i
  worker dei task, poi attende i nuovi turni (`LISTEN`) con il login applicativo e interroga il
  database ogni secondo.
- **Presa in carico.** Un processo esegue `AGENT_TURN_WORKER_CONCURRENCY` turni alla volta.
  Un'organizzazione esegue `AGENT_TURN_ORGANIZATION_CONCURRENCY` turni alla volta su tutti i
  worker.
- **Lease.** Un turno preso in carico tiene un lease di 30 secondi, rinnovato ogni 10. Un worker
  che muore lascia un lease che scade; lo sweep, ogni 5 secondi, chiude il turno come
  `turn_interrupted`. Un turno preso in carico non viene mai eseguito di nuovo.
- **Arresto.** Un segnale di terminazione (`SIGTERM`, `SIGINT`) ferma le prese in carico; i
  turni in esecuzione terminano. Un agente che ignora la cancellazione viene lasciato indietro
  dopo il tempo di grazia della cancellazione (5 secondi), e il processo esce senza di lui.

Lease, interrogazione, sweep e tempo di grazia della cancellazione sono costanti di
`app/core/turns.py`.

## Impostazioni

I valori predefiniti sono nel [riferimento delle impostazioni](../reference/settings.md).

| Impostazione | Effetto |
| --- | --- |
| `AGENT_TURN_TIME_BUDGET_SECONDS` | Tempo di esecuzione di un turno, sommato sui suoi segmenti; poi `turn_timeout` |
| `AGENT_TURN_QUEUE_TIMEOUT_SECONDS` | Un turno non preso in carico entro questo tempo fallisce con `turn_not_started` |
| `AGENT_TURN_WORKER_CONCURRENCY` | Turni che un processo worker esegue alla volta |
| `AGENT_TURN_ORGANIZATION_CONCURRENCY` | Turni in esecuzione di un'organizzazione, su tutti i worker |
| `AGENT_TURN_SUBSCRIBERS_PER_PROCESS` | Sottoscrizioni ai turni che un processo dell'API serve alla volta; oltre questo numero una sottoscrizione è rifiutata con `503` e `Retry-After` |
| `AGENT_TURN_SUBSCRIBERS_PER_PRINCIPAL` | Tra queste, le sottoscrizioni di un utente o di una linea di chiavi API in un processo; oltre questo numero lo stesso rifiuto, così un client non può prendere la capacità degli altri. Deve essere minore di `AGENT_TURN_SUBSCRIBERS_PER_PROCESS`, altrimenti l'API non si avvia |

Il tetto per principal lascia due limiti. Tutte le credenziali di workload di un'organizzazione
senza chiave API condividono un solo conteggio. Il tetto è per principal, non per
organizzazione, quindi molti membri o molte chiavi di una stessa organizzazione possono ancora
riempire insieme il tetto di un processo. Un tetto per organizzazione è stato valutato e non
scelto per la beta (2026-12-28).

## Periodo di grazia

Un deploy o un arresto attende i turni in esecuzione. Il periodo di grazia del worker,
`stop_grace_period` in Compose e `terminationGracePeriodSeconds` in Kubernetes, è il budget di
tempo più il tempo di grazia della cancellazione più un margine per la seconda attesa e le
ultime scritture. Un turno ancora in esecuzione quando scade viene fermato con il processo, e lo
sweep lo chiude come `turn_interrupted`.

I manifest impostano `AGENT_TURN_TIME_BUDGET_SECONDS` sul worker accanto al suo periodo di
grazia. Per cambiare il budget, cambiate i due valori insieme in `docker-compose.yml`,
`docker-compose.dev.yml`, `docker-compose.prod.yml` e `kubernetes/deployment.yaml`;
`backend/tests/test_turn_worker_deployment.py` fallisce quando non concordano.

## Deploy

- **Compose.** Il servizio `turn_worker` di ogni stack. `make prod` e `make prod-local` lo
  avviano con l'API.
- **Kubernetes.** Il Deployment `<name>-turn-worker`, una replica con la strategia `Recreate`:
  un deploy ferma il vecchio pod, che termina i suoi turni entro il periodo di grazia, prima che
  il nuovo prenda in carico turni. Un deploy dell'API chiude le connessioni dei client; i turni
  proseguono nel worker, e i client riprendono quando l'API torna disponibile. Più repliche
  dell'API e più worker dei turni sono previsti dal progetto, non dai manifest predefiniti.
- **PgBouncer.** `LISTEN` non funziona dietro PgBouncer in modalità transaction.
  L'interrogazione sì: un nuovo turno viene preso in carico entro un secondo.

## Valkey

Una sola istanza Valkey contiene gli stream degli eventi dei turni, le sessioni e i contatori
dei limiti di frequenza dell'API, la coda del backend dei task e i suoi risultati, e la cache.

- **Limite e politica.** Gli stack Compose eseguono Valkey con un limite di memoria
  (`VALKEY_MAXMEMORY`, valore predefinito e file da cui Compose lo legge in `ENV_VARS.md`) e
  `maxmemory-policy noeviction`.
- **Un'istanza piena** non rimuove nulla e rifiuta ogni comando che richiede memoria (`ZADD`,
  `SET NX EX`, `LPUSH` e le scritture degli stream) con un errore `OOM`. Allora:
  - accesso e nuova autenticazione rispondono `503`: il loro limite di frequenza fallisce in
    modo chiuso; le altre route passano senza essere contate;
  - la rotazione dei refresh token e l'uscita rispondono `503` `SESSION_STORE_UNAVAILABLE`;
  - i task non possono essere accodati: broker, backend dei risultati e ARQ condividono
    l'istanza;
  - la cache non scrive nulla;
  - il registro degli eventi rifiuta le scritture dei turni in esecuzione, che terminano e
    vengono salvati in PostgreSQL; chi li segue ricarica la conversazione (`keelstone.resync`).

  Una politica che rimuove chiavi cancellerebbe invece chiavi a caso: quelle dei turni in
  esecuzione, delle sessioni e dei contatori.
- **Il controllo all'avvio.** Il worker legge `INFO memory`. Un worker in deploy rifiuta di
  avviarsi con una politica diversa da `noeviction`, e con `maxmemory 0`: senza limite
  `noeviction` non si applica mai, e l'istanza cresce finché l'out-of-memory killer la termina e
  ogni chiave va persa. `maxmemory 0` è il valore predefinito di Valkey, quindi un Valkey
  avviato senza configurazione viene rifiutato. Una password sbagliata o una connessione
  rifiutata vengono rifiutate anch'esse: sono un errore di configurazione. Una risposta mancante
  o illeggibile viene registrata come avviso (`stream_memory_unknown`), e un worker in sviluppo
  dà solo un avviso (`stream_memory_evicts`, `stream_memory_unlimited`,
  `stream_memory_unreachable`).
- **Servizi gestiti.** ElastiCache, Azure Cache for Redis e Memorystore usano per impostazione
  predefinita `volatile-lru`: un worker in deploy li rifiuta finché il parameter group (o
  l'equivalente) non imposta `noeviction`.
- **Kubernetes.** I manifest non eseguono Valkey: date all'istanza che gestite, o al servizio
  gestito, un limite di memoria e `noeviction` (vedete il commento della ConfigMap).
- **Dimensionamento.** Sommate:
  - gli stream degli eventi: uno stream vive finché il suo turno è in esecuzione e per 15
    minuti dopo che termina o resta in attesa; la sua dimensione è circa il testo della
    risposta più qualche centinaio di byte per evento (i suoi metadati), e un turno scrive al
    massimo 20 eventi di delta al secondo. Contate i turni di 15 minuti nel vostro picco;
  - le sessioni e i contatori dei limiti di frequenza;
  - i task in coda, i loro risultati finché scadono, e la cache.

  Tenete il limite ben sotto la memoria del container: Valkey esegue un fork per gli snapshot
  RDB, e le pagine copiate in scrittura del fork contano sullo stesso container (256M nello
  stack di produzione). Misurate uno stream reale con
  `MEMORY USAGE agent:{<organization>:turn:<turn>}:events` e l'istanza con `INFO memory`.

## Segreti

Il worker riceve i login del database, Redis, i provider di modelli, embedding e strumenti, il
vector store, l'object storage, `DATA_ENCRYPTION_KEYS` (le credenziali salvate degli strumenti
MCP), `CHANNEL_ENCRYPTION_KEY` (per decifrare i valori scritti prima delle chiavi dei dati),
`LOG_REFERENCE_KEY` (i riferimenti ai valori nei suoi log) e i token di osservabilità. Non
riceve la chiave di firma dei token `SECRET_KEY`, `AUDIT_PSEUDONYM_KEY`, il provider e-mail né i
segreti dei client OAuth e del single sign-on (`OIDC_PROVIDERS`).

- `APP_PROCESS=turn_worker`, impostato dai suoi manifest, fa sì che un worker in deploy verifichi
  solo i segreti che riceve (`TURN_WORKER_SECRETS` in `app/core/config.py`). Ogni punto di
  ingresso verifica per primo il suo processo (`require_process`): l'API, i worker dei task, gli
  scheduler e la riga di comando si avviano solo con `api`, il worker dei turni solo con
  `turn_worker`.
- Su un worker in deploy ogni lettura di `SECRET_KEY` solleva un errore: il suo valore lì
  sarebbe quello predefinito pubblicato.
- Un worker in deploy decifra i segreti salvati solo con `DATA_ENCRYPTION_KEYS` e
  `CHANNEL_ENCRYPTION_KEY`, mai con `SECRET_KEY` o con un valore predefinito di sviluppo
  (`app/core/crypto.py`). Un valore che nessuna chiave del worker apre solleva
  `UndecryptableSecret`; va ricifrato sull'API con `rotate_secret`.
- **Compose.** Lo stack di produzione dà al worker `backend/.env` con ogni altro segreto
  impostato a un valore vuoto, che le impostazioni leggono come non impostato. Gli stack di
  sviluppo gli danno `backend/.env` intero, come a ogni processo, quindi in sviluppo il worker
  verifica e decifra come l'API.
- **Kubernetes.** Il worker legge la ConfigMap e, dal Secret, solo le chiavi della sua lista e
  il login proprietario `POSTGRES_USER`. La ConfigMap non contiene segreti: `OIDC_PROVIDERS`,
  che porta i segreti dei client, va nel Secret.

`backend/tests/test_turn_worker_deployment.py` confronta ogni manifest con la lista, e le
impostazioni lette dal codice del worker con la lista.

## L'agente

Il worker esegue l'agente del progetto, `app/agents/turn_agent.py`.

- **Pydantic AI** gira sul worker. I suoi eventi sono eventi AG-UI, un run per ogni segmento di
  un turno; il prompt e la cronologia sono i messaggi completi della conversazione. Un turno
  che fallisce finisce con un codice (`turn_failed`, `turn_timeout`): il testo di un errore non
  viene mai scritto nello stream.
- **Gli altri framework** non girano ancora sul worker: un progetto generato con uno di essi
  tiene i suoi turni nell'handler del WebSocket, e un turno preso in carico dal worker
  fallisce con `turn_failed`.
- **Strumenti e database.** Uno strumento dell'agente legge e scrive PostgreSQL solo attraverso
  `ctx.deps.sessions`, le sessioni del segmento. Il worker le chiude con il segmento, quindi
  uno strumento di un turno scaduto o fermato non scrive nulla. Uno strumento che apre una
  connessione propria è fuori da questa garanzia: non scriverne. Il risultato di uno strumento
  porta solo il proprio risultato: gli eventi AG-UI che uno strumento restituisce o emette
  vengono scartati, quindi uno strumento non può chiudere il turno né mettere parole nella
  risposta.
- **Eventi custom.** Un evento custom che uno strumento emette (`ctx.emit`) arriva nello stream
  così com'è, come evento `CUSTOM`. Il suo valore è dello strumento, non parole
  dell'assistente, e non viene salvato con la risposta: un client non deve mai mostrare il
  valore di un `CUSTOM` come testo dell'assistente.
- **Modelli.** Un turno esegue solo un modello di `AI_AVAILABLE_MODELS`, o `AI_MODEL` quando
  non ne nomina nessuno. Un turno salvato con un altro modello, per esempio uno ritirato nel
  frattempo, fallisce con `turn_failed`.
- **Allegati.** I file della chat allegati a un prompt vengono collegati al prompt quando il
  turno viene ammesso, nella stessa transazione. Un file di un'altra persona, uno caricato in
  un'altra organizzazione, uno già allegato a un messaggio o uno che non esiste rifiuta il turno
  con `attachment_not_available`, e non viene salvato nulla. Un prompt allega al massimo 100
  file (`too_many_attachments`), di 50 MB in tutto al massimo (`too_many_attachment_bytes`). La
  route WebSocket applica gli stessi limiti e non collega nessun file già allegato.
  L'agente li legge come la route WebSocket: il testo estratto da un file viene aggiunto al
  prompt, un'immagine viene inviata al modello così com'è. Sono input del modello, mai eventi
  dello stream, e mantengono il proprio ciclo di vita: la conservazione di un turno li lascia
  con il prompt.
- **Un file resta con il suo messaggio.** Una volta allegato, chi lo ha caricato non lo sposta
  su un altro messaggio, non lo stacca e non lo cancella; il file segue il suo messaggio. Per
  usarlo di nuovo, l'utente lo carica di nuovo. Lo garantisce il database: chi ha caricato un
  file modifica solo un file non allegato a nessun messaggio, e lo collega solo a un messaggio
  di una conversazione in cui può scrivere.
- **Il contenuto di un file è input dell'utente.** Il testo di un file allegato, e un'immagine,
  arrivano al modello come il prompt, con la stessa fiducia: un file può contenere istruzioni
  pensate per guidare l'agente (prompt injection). Trattalo come input dell'utente che lo ha
  allegato: gli strumenti dell'agente agiscono solo con i diritti di quell'utente, e un file non
  ne concede di più.
- **Il WebSocket.** Con Pydantic AI, `/ws/agent` ammette ogni prompt come turno durevole e
  consegna gli eventi AG-UI del turno; una disconnessione chiude la sottoscrizione e non ferma
  mai il turno, e un client riprende dall'ultimo numero di sequenza ricevuto. Un prompt richiede
  un testo: dei file senza testo sono rifiutati con `empty_message`.
- **Non ancora.** Dal worker l'agente non può fare una domanda all'utente.

## Messaggi incompleti

Un turno che fallisce o viene fermato conserva il testo che ha prodotto come messaggio
incompleto. Chi legge lo vede; non viene mai inviato a un modello come cronologia.

- **Dove lo dice l'API.** Ogni risposta che restituisce un messaggio porta `status`, `complete`
  o `incomplete`: i messaggi di `GET /api/v1/conversations/{id}` e
  `GET /api/v1/conversations/{id}/messages`, la risposta di
  `POST /api/v1/conversations/{id}/messages`, l'ultimo messaggio nell'elenco delle
  conversazioni dell'amministratore, e i messaggi di un link pubblico
  (`GET /api/v1/conversations/shared/{token}`).
- **L'export.** Anche `GET /api/v1/conversations/export` porta `status` su ogni messaggio. Il
  contratto dell'API non lo mostra: lì l'export è descritto come un elenco di oggetti liberi.
- **Un client che ricostruisce una cronologia**, per inviarla a un proprio modello o a un altro
  sistema, lascia fuori i messaggi il cui `status` è `incomplete`: il loro testo è stato
  tagliato.
- **Compatibilità.** Il campo è facoltativo nel contratto e ha come default `complete`. Un
  client generato prima legge le stesse risposte e ignora il campo.

## Fermare un turno

Solo la persona o la chiave API che ha avviato un turno può fermarlo (`stop_turn` in
`app/services/turns.py`). A chiunque altro, compreso un altro editor della conversazione, viene
detto che il turno non esiste. Fermare un turno già terminato non cambia nulla.

- **Prima il flag.** L'arresto imposta `cancel_requested_at` attraverso la funzione del
  database `app_security.request_turn_stop` e lo conferma; da quel momento nessun worker prende
  in carico il turno.
- **Un turno in coda** termina subito come `cancelled`, e il suo avvio di turno viene
  restituito: non conta nella quota giornaliera. **Un turno in attesa** termina subito come
  `cancelled` anch'esso.
- **A un turno in esecuzione** l'arresto arriva attraverso Redis, e il turno si ferma al suo
  evento successivo. Con Redis non disponibile, il worker legge il flag al rinnovo successivo
  del lease, entro 10 secondi. Il suo testo parziale viene salvato come messaggio incompleto,
  le chiamate al modello che ha fatto sono addebitate, e conta come un turno della quota. Un
  arresto che arriva dopo l'ultimo evento della risposta lascia che il turno si completi.
- **Un turno che l'arresto non ha potuto chiudere** (il database ha fallito nel frattempo)
  conserva il suo flag, e lo sweep lo chiude come `cancelled`. L'arresto lo dice
  (`StopOutcome.DEFERRED`): fino ad allora la conversazione ha ancora un turno in corso.
- **Un turno in esecuzione il cui worker è morto** termina come `turn_interrupted` alla
  scadenza del lease, che l'arresto sia stato richiesto o no: l'interruzione viene contata e
  registrata nei log.

## Metriche e log

L'API calcola le metriche dei turni da PostgreSQL quando Prometheus legge l'endpoint delle
metriche, dopo il controllo del suo token (`PROMETHEUS_AUTH_TOKEN`): nessuna porta e nessun
segreto propri, e nessun contatore tenuto da un worker. Una lettura serve le raccolte dei
cinque secondi successivi (`TURN_METRICS_CACHE_SECONDS`), e una sola lettura alla volta è in
corso. Le misure recenti coprono gli ultimi cinque minuti (`TURN_METRICS_WINDOW_SECONDS`, in
`app/core/turns.py`); i turni terminati vengono letti tramite un indice di `finished_at`
(migrazione `k0054`). Una lettura che attende più di `TURN_METRICS_STATEMENT_TIMEOUT_MS` (un
lock, un database lento) termina, e la raccolta risponde con `agent_turn_metrics_up 0` prima di
un normale timeout di raccolta.

| Metrica | Significato |
| --- | --- |
| `agent_turns_queued` | Turni in attesa di un worker dei turni |
| `agent_turns_queued_oldest_age_seconds` | Età del turno in coda più vecchio |
| `agent_turns_running`, `agent_turns_waiting` | Turni che un worker esegue; turni in attesa dell'utente |
| `agent_turns_lease_expired` | Turni in esecuzione con lease scaduto, non ancora chiusi dallo sweep |
| `agent_turns_running_per_organization_max` | Il massimo di turni che un'organizzazione esegue |
| `agent_turns_organizations_at_running_limit` | Organizzazioni che eseguono `AGENT_TURN_ORGANIZATION_CONCURRENCY` turni |
| `agent_turn_claim_delay_seconds{quantile}` | Tempo dall'ammissione alla presa in carico dei primi segmenti, 0,5 e 0,95, recente |
| `agent_turn_running_seconds{quantile}` | Tempo di esecuzione dei turni terminati (`running_seconds`, sommato sui segmenti, senza il tempo in coda o in attesa), 0,5 e 0,95, recente |
| `agent_turns_ended{status,error_code}` | Turni terminati di recente; i lease scaduti terminano come `turn_interrupted` |
| `agent_turn_metrics_up` | 0 quando l'ultima lettura di PostgreSQL è fallita; l'endpoint risponde comunque |

Nessuna etichetta nomina un'organizzazione: una serie per organizzazione crescerebbe con i
tenant e copierebbe i loro id nel sistema di monitoraggio. L'organizzazione più carica e il
numero di quelle al limite rispondono alla domanda di equità. Le etichette di
`agent_turns_ended` vengono dalle liste chiuse di stati e codici di errore.

Il tempo al primo evento, le ammissioni rifiutate, i resync e le scritture dello stream
rifiutate o fallite sono righe di log, una riga strutturata ciascuna, non metriche: PostgreSQL
non le contiene, e un contatore vivrebbe in un solo processo (l'API esegue più processi Uvicorn,
e una raccolta ne legge uno). Le righe nominano il turno, mai la sua organizzazione.

| Riga di log | Scritta da | Campi |
| --- | --- | --- |
| `turn_first_event` | il worker, al primo evento di un segmento | `turn_id`, `seconds_since_claim`, e `seconds_since_admission` per un primo segmento |
| `turn_admission_refused` | l'API, per ogni ammissione rifiutata | `reason`: `organization_queue_full` e `platform_queue_full` sono la pressione della coda |
| `turn_resync` | l'API, per ogni sottoscrittore a cui invia `keelstone.resync` | `turn_id`, `reason` |
| `turn_stop_requested` | l'API, per ogni arresto che registra | `turn_id`, `state`, `principal` (`person` o `key`), `impersonated` |
| `turn_stop_deferred` | l'API, per un arresto lasciato allo sweep | `turn_id`, `error_type` |
| `turn_event_write_refused`, `turn_event_write_failed` | lo scrittore di un segmento | `turn_id`, `mode`, `reason` o `error` |
| `turn_event_write_error` | lo scrittore di un segmento, per un errore che non prevedeva | `turn_id` e lo stack trace |
| `turn_sweep_transcript_dropped` | la pulizia, per una trascrizione che non ha potuto conservare | `turn_id`, `reason` |
| `turn_subscription_opened` | l'API, quando un sottoscrittore supera i suoi controlli | `turn_id`, `transport`, `subscribers` |
| `turn_subscription_closed` | l'API, quando una sottoscrizione termina | `turn_id`, `transport`, `reason`, `duration_seconds`, `subscribers` |
| `turn_subscription_refused` | l'API, per una sottoscrizione rifiutata all'apertura | `transport`, `reason`: `process_capacity` o `principal_capacity` (il limite raggiunto), oppure `not_found` con `turn_id` |
| `turn_subscription_check_unavailable` | l'API, per un controllo fallito durante una sottoscrizione | `turn_id`, `error_type` |
| `turn_channel_frame_refused` | l'API, per un frame WebSocket rifiutato prima di ogni lettura | `code`: `invalid_frame` o `frame_too_large` |
| `turn_channel_unavailable` | l'API, per una sottoscrizione o un arresto via WebSocket che non è stato possibile controllare | `turn_id`, `error_type` |

`seconds_since_admission` confronta l'orologio del worker con quello del database, e include
ogni tentativo precedente del segmento fallito prima del suo primo evento.

I sottoscrittori di un processo sono contati nelle sue righe di log (`subscribers`, dopo la
variazione; `transport` è `websocket` per il WebSocket dell'agente), non in una metrica: ogni processo dell'API ha il proprio limite
(`AGENT_TURN_SUBSCRIBERS_PER_PROCESS`) e il proprio pool di connessioni Redis per loro. Il
`reason` di una sottoscrizione chiusa è `ended` (dopo un evento terminale o di attesa), `resync`
(il client ha ricevuto `keelstone.resync`), `access_revoked` (la sessione, l'appartenenza o
l'accesso alla conversazione sono terminati; controllati ogni 30 secondi, e la riga del turno tra
due letture bloccanti e ogni 50 eventi), `check_unavailable` o `client_gone`.

Ogni transizione è una riga: `turn_admitted` (in coda), `turn_claimed` (in esecuzione) e
`turn_ended` con `from`, `to` e `code` (un'attesa o una fine). `turn_admitted` e `turn_ended`
sono scritte prima del commit della loro transazione, quindi un rollback successivo lascia una
riga per una modifica non salvata. Due eccezioni: la cancellazione di una conversazione, di
un'organizzazione o di un account annulla i suoi turni aperti con una riga sola,
`turns_cancelled_by_deletion` con il loro numero; e un turno in attesa che un nuovo prompt della
stessa persona sostituisce termina dentro `admit_turn`, in PostgreSQL, senza una riga propria
(è contato in `agent_turns_ended{error_code="superseded"}`).

## Limiti noti

- La chat di progetto di Pydantic Deep resta legata alla propria connessione: l'ammissione
  rifiuta una conversazione di un progetto come una che il chiamante non può scrivere, senza
  dire che esiste.
- Il limite di turni in esecuzione per organizzazione viene letto alla presa in carico senza
  lock. Worker che prendono in carico nello stesso istante possono superarlo del numero di
  worker meno uno, per un momento.
- Un worker Taskiq avviato con l'`APP_PROCESS` sbagliato non esce: il suo supervisore riavvia i
  processi figli, che si fermano di nuovo al controllo, quindi nessun task viene eseguito. La
  protezione delle migrazioni si comporta allo stesso modo.
- Flower e un Alembic lanciato a mano non chiamano `require_process`. Nessuno dei due gira con
  l'ambiente del worker dei turni: Flower riceve solo il broker, e le migrazioni girano con il
  login proprietario dell'API.
- `LOG_REFERENCE_KEY` è una chiave a sé: un ambiente in deploy la rifiuta se uguale a
  `SECRET_KEY`, ad `AUDIT_PSEUDONYM_KEY` o a una chiave di cifratura dei dati.
