---
source: project/decisions/0006-durable-agent-turns.md
source_hash: faca2c97480f
---
# 0006. Turni dell'agente durevoli

Stato: Accettata il 2026-12-27. Issue: #73.

## Contesto

Oggi un turno dell'agente gira come task asyncio dentro l'handler del WebSocket
(`app/services/agent_session.py`, `app/api/routes/v1/agent.py`). Il turno vive e muore con la
connessione:

- Una disconnessione annulla il turno (`AgentSession.shutdown`). Un ricaricamento della pagina,
  un cambio di rete o un riavvio dell'API fanno perdere la risposta, e i token già spesi
  vengono comunque addebitati.
- Una domanda di chiarimento attende su un future in memoria per
  `AGENT_ASK_USER_TIMEOUT_SECONDS` (600 secondi). Non può ricevere risposta da un'altra
  connessione e tiene aperto il turno.
- LangGraph e Deep Agents tengono il loro stato in un `MemorySaver` creato per connessione, con
  un thread id casuale. Un'approvazione di uno strumento si perde con la connessione.
- Nessun altro processo può leggere un turno. Un endpoint SSE per le chiavi API, una seconda
  replica dell'API e i bot di canale (oggi non generati) non hanno nulla a cui iscriversi.
- L'ammissione è fatta di due transazioni: `usage_limits.admit_turn` conferma l'avvio del turno
  in una sessione di sistema, il prompt è confermato nella sessione della richiesta, e un
  commit fallito ritira l'avvio a posteriori (`_TurnStart`).
- La quota giornaliera conta i turni per utente; una chiave API non ne ha.

La decisione 0002 ha fissato il formato sul filo (AG-UI, numeri di sequenza, Redis Streams). È
accettata e non ancora implementata. Il blocco F (#73) richiede flussi riprendibili, un
endpoint SSE per le chiavi API e un budget di tempo per turno. Il frontend non ha ancora una
schermata di chat.

### Componenti

Le versioni sono quelle di un progetto generato da `main` alla data di cutoff delle dipendenze
(0004). La fine del supporto non è stata verificata per nessuno di essi; la controlla la
revisione mensile della roadmap.

| Componente | Versione | Fonte | Uso |
| --- | --- | --- | --- |
| PostgreSQL | 16 (`postgres:16-alpine`) | Progetto PostgreSQL | Stato dei turni, presa in carico con `SKIP LOCKED`, `LISTEN`/`NOTIFY` |
| asyncpg | 0.32.0 | MagicStack, PyPI | `add_listener` su una connessione dedicata |
| Valkey | 9 (`valkey/valkey:9-alpine`) | Progetto Valkey | Flussi, script, chiavi di un turno |
| redis-py | 8.2.1 | Redis, PyPI | Client del worker e dell'API |
| pydantic-ai-slim | 2.82.0 | Pydantic, PyPI | Strumenti differiti, `pydantic_ai.ui.ag_ui` |
| ag-ui-protocol | 1.0.0 (oggi non installato; risolto tramite l'extra `ag-ui`, da fissare) | AG-UI, PyPI | Tipi di evento; `RunStartedEvent` ha `run_id`, `parent_run_id` e `metadata` |
| langgraph, langgraph-checkpoint | 1.3.4, 4.4.1 | LangChain, PyPI | `interrupt()`, `InMemorySaver` (`aget_tuple`, `aput`, `aput_writes`, `serde`) |
| deepagents, langchain | 0.7.53, 1.7.0 | LangChain, PyPI | `interrupt_on` tramite `HumanInTheLoopMiddleware` |

I backend di task sono stati misurati e non si usano per i turni: il broker di Taskiq legge una
lista con `BRPOP` e perde un messaggio preso da un worker che muore; Celery e ARQ danno altre
garanzie; un processo prefork di Celery esegue un turno alla volta.

## Opzioni

1. **Tenere il turno nel processo dell'API e staccarlo dalla connessione.** Un riavvio dell'API
   uccide comunque ogni turno in corso, e le attese restano in memoria.
2. **Un turno durevole in PostgreSQL, eseguito da un worker dedicato, con un flusso di eventi
   dal vivo.**
3. **Il turno come task di Taskiq, Celery o ARQ.** Tre garanzie di consegna, tre
   registrazioni, e un intervallo tra il commit e l'invio che richiede una scansione.
4. **Un motore di esecuzione durevole** (Temporal, DBOS, Hatchet o Prefect, supportati da
   `pydantic_ai.durable_exec`). Un nuovo servizio in ogni progetto, per un solo framework.
5. **Interrogare a intervalli la risorsa job del blocco C.** La risposta arriva a scatti, non
   token per token.

## Decisione

Opzione 2. Il turno è durevole; ciò che l'utente vede resta un flusso. PostgreSQL tiene lo
stato e il risultato ed è l'unico arbitro di chi possiede un turno. Il Redis Stream è una
vista.

### Dati

- **`agent_turns`** (intervallo di migrazioni `k0050`-`k0059`, riservato qui al blocco F): id,
  organizzazione, conversazione (`ON DELETE CASCADE`), principal (utente, oppure discendenza
  della chiave API; la sessione dell'amministratore per un'impersonificazione;
  `ON DELETE SET NULL` per l'utente), stato, `attempt`, `segment`, scadenza del lease, ultimo
  numero di sequenza, secondi di esecuzione, id, tipo e scadenza dell'attesa, richiesta di
  annullamento, codice d'errore, marche temporali. Non contiene contenuto. Un principal legge
  un turno quando può leggere la sua conversazione (`conversation_access`). Il login
  applicativo la legge soltanto.
- **`agent_turn_data`**, una riga per turno: opzioni (modello, sforzo, basi di conoscenza,
  lingua, contesto di tracciamento), domande e risposte di un'attesa, e lo stato necessario per
  proseguire. È una tabella chiusa (`CLOSED_TABLES`): il login applicativo non raggiunge nulla,
  quindi un membro con una condivisione in sola lettura non legge mai da essa domande, risposte
  o argomenti di strumenti. Il servizio dei turni la legge in una sessione di sistema dopo aver
  verificato che il chiamante può scrivere nella conversazione.
- **`attempt` e `segment`.** `segment` conta le esecuzioni di un turno: 0, poi una in più per
  ogni continuazione dopo un'attesa. `attempt` conta le prese in carico ed è il token di
  recinzione.
- **Messaggi.** `messages` guadagna `turn_id` (`ON DELETE SET NULL`) e `status` (`complete`,
  `incomplete`). Il testo di un turno fallito o fermato è salvato come messaggio incompleto. Un
  messaggio incompleto è mostrato all'utente e mai inviato al modello come cronologia, così
  nessun testo tagliato raggiunge un prompt. Questo modifica la 0001.

### Ammissione

L'ammissione è una sola transazione sulla sessione della richiesta, ed è una porta a senso
unico:

1. Il servizio verifica il limite di frequenza, poi salva il prompt sotto row level security,
   come oggi.
2. Chiama `app_security.admit_turn`, una funzione definer che il login applicativo può
   eseguire. La funzione riceve la conversazione, la chiave di idempotenza con l'hash del corpo
   della richiesta, e i limiti della piattaforma; legge il principal e l'organizzazione dalla
   transazione (`current_user_id()`, `current_organization_id()`, la discendenza della chiave),
   che quindi non possono essere falsificati dai dati di una richiesta. Precisazione (revisione
   di sicurezza di #127): un login applicativo compromesso è fuori dal modello di minaccia, come
   per tutta la row level security del template; in profondità, il mese e il giorno sono quelli
   dell'orologio del database, e la discendenza di una chiave è contata solo finché la chiave
   della transazione è utilizzabile in quella discendenza e organizzazione (non ancora
   revocata, compreso il periodo di tolleranza di una rotazione, e non scaduta; revisione di
   sicurezza di #162: un'altra chiave utilizzabile della discendenza non sostituisce una chiave
   revocata). I limiti della piattaforma sono argomenti
   forniti dall'applicazione: un rischio accettato nello stesso modello di fiducia del
   principal, perché sono configurazione dell'applicazione e non hanno una fonte nel database.
   Sotto il lock dell'organizzazione applica le
   regole qui sotto, registra l'avvio del turno, inserisce il turno come `queued` con tentativo
   0 e senza lease, scrive le sue opzioni e chiama `pg_notify`.
3. Il commit rende visibili insieme il prompt, l'avvio del turno, il turno e la notifica. Un
   rifiuto annulla tutto; `withdraw_turn` non serve più.

Precisazione (revisione di sicurezza di #129): i passi 1 e 2 avvengono nell'ordine inverso,
nella stessa transazione. La funzione blocca il turno aperto della conversazione, e il worker e
lo sweep bloccano un turno prima di salvarne la risposta, che aggiorna la conversazione: ogni
scrittore blocca prima il turno, poi la conversazione, altrimenti una richiesta e la fine di un
turno si aspettano a vicenda. Un'ammissione aspetta un turno che sta finendo per tre secondi al
massimo, perché la riga è tenuta mentre l'evento finale viene scritto su Redis; se Redis resta
fermo più a lungo, l'ammissione fallisce con un errore che il client può ritentare.

Regole della funzione, nell'ordine:

- **Idempotenza.** Una chiave vale per il principal e l'organizzazione, e scade dopo 24 ore. La
  stessa chiave con lo stesso corpo restituisce lo stesso turno; con un altro corpo è rifiutata
  (`idempotency_key_reused`).
- **Un turno per conversazione.** Un turno `queued` o `running` rifiuta un nuovo prompt con
  `turn_in_progress`. Un turno `waiting_for_user` è sostituito quando il nuovo prompt viene
  dallo stesso principal: diventa `cancelled` con motivo `superseded` nella stessa transazione.
  Un altro principal riceve `turn_in_progress`. Una domanda dimenticata quindi non blocca mai
  una conversazione.
- **Budget e quota**, come oggi, con l'aggiunta di una quota giornaliera di turni per
  discendenza di chiave API, dato che le chiavi non ne avevano. La regola passa da Python
  (`usage_limits.admit_turn`) a questa funzione e ha una sola fonte, in `app/db/tenancy.py`. I
  limiti sono impostazioni, lette in un solo punto e passate alla funzione; i test confrontano
  ciò che la funzione ammette e rifiuta con i valori configurati.
- **Pressione sulla coda.** Più turni in coda della soglia dell'organizzazione portano a un
  rifiuto con `429`; più della soglia della piattaforma a un rifiuto con `503`. Entrambi
  portano `Retry-After`.

Scartati: una policy di inserimento per il login applicativo più `admit_turn` sulla stessa
sessione (`turn_starts` è in sola lettura per quel login, quindi una funzione definer serve
comunque); una sola sessione di sistema per l'intera ammissione (il prompt non sarebbe più
scritto sotto row level security, che oggi rifiuta un turno che il database rifiuta).

### Esecuzione

- **Il worker dei turni.** Un solo processo asyncio, indipendente dal backend di task, avviato
  come servizio a sé. Dichiara il proprio loop principale, tiene una connessione dedicata in
  ascolto sul canale di notifica, e interroga il database ogni secondo come riserva. `LISTEN`
  non funziona dietro PgBouncer in modalità transazione; l'interrogazione sì, con al più un
  secondo di ritardo.
- **Presa in carico.** `UPDATE agent_turns SET status = 'running', attempt = attempt + 1,
  lease ... WHERE id = (SELECT id ... WHERE status = 'queued' ... ORDER BY created_at FOR
  UPDATE SKIP LOCKED LIMIT 1)`. La query interna salta le organizzazioni che eseguono già il
  loro limite di turni, così un tenant non può prendere ogni posto. Un semaforo limita i turni
  di un processo.
- **Recinzione.** Ogni scrittura del worker è condizionata a `(id, attempt, status =
  'running')`. Il messaggio finale, lo stato terminale, i secondi di esecuzione e l'ultimo
  numero di sequenza sono una sola transazione. Un aggiornamento che non cambia alcuna riga
  significa che il worker non possiede più il turno: si ferma e non scrive altro. Lease e
  scadenze sono calcolati con `now()` di PostgreSQL, mai con l'orologio di un worker. Il lease
  dura 30 secondi ed è rinnovato ogni 10.
- **Macchina a stati.** Gli stati terminali sono `completed`, `failed` e `cancelled`.

| Da | A | Quando |
| --- | --- | --- |
| `queued` | `running` | Un worker prende in carico il turno |
| `queued` | `failed` (`turn_not_started`) | Non preso in carico entro il tempo massimo in coda; l'avvio del turno è ritirato |
| `queued` | `cancelled` | Fermato prima di una presa in carico; l'avvio del turno è ritirato |
| `running` | `completed` | La risposta e le sue chiamate a strumenti sono salvate |
| `running` | `waiting_for_user` | Il segmento è terminato con domande o approvazioni |
| `running` | `failed` | Un errore, il budget di tempo (`turn_timeout`), oppure un lease scaduto (`turn_interrupted`) |
| `running` | `cancelled` | Il comando di arresto |
| `waiting_for_user` | `queued` | Una risposta è stata accettata; `segment` più uno |
| `waiting_for_user` | `cancelled` | Il comando di arresto, un nuovo prompt (`superseded`), un'attesa scaduta (`ask_user_timeout`), oppure un principal non più in vigore (`principal_revoked`) |

- **Nessun nuovo tentativo automatico.** Un turno preso in carico non viene mai rieseguito dal
  sistema. Un worker che muore lascia un lease che scade, e il turno termina come
  `turn_interrupted` con il testo parziale salvato: una seconda esecuzione ripeterebbe chiamate
  a strumenti con effetti e addebiterebbe due volte la risposta. Un turno mai preso in carico
  resta `queued` ed è preso alla prossima interrogazione; nulla si può perdere tra il commit e
  un invio, perché non c'è alcun invio.
- **La scansione** è un task interno di ogni worker dei turni: lease scaduti, attese scadute, e
  turni in coda oltre il tempo massimo. L'API applica la stessa funzione al turno che un
  sottoscrittore sta leggendo, così un turno termina anche quando nessun worker è vivo. Chi
  esegue una transizione terminale scrive l'evento terminale (vedi Eventi).
- **Budget di tempo.** `AGENT_TURN_TIME_BUDGET_SECONDS` limita il tempo di esecuzione di un
  turno, sommato sui suoi segmenti in `running_seconds`; l'attesa non conta. Una continuazione
  riceve ciò che resta. Il lavoro che non ci sta, la ricerca approfondita compresa (oggi non
  generata), è un job del blocco C che lo strumento avvia e di cui restituisce l'id; non è mai
  un turno con un budget più grande.
- **Nulla gira durante un'attesa.** Ogni task figlio di un segmento, subagenti compresi, è
  terminato o è stato annullato prima che il segmento finisca.
- **Arresto.** A un segnale di terminazione il worker smette di prendere turni e lascia finire
  i propri. `stop_grace_period` in Compose e `terminationGracePeriodSeconds` in Kubernetes sono
  il budget di tempo più un margine; un turno ancora in corso allo scadere termina come
  `turn_interrupted`.

### Eventi

- **Protocollo.** Gli eventi sono quelli della 0002. Un segmento è una run AG-UI: il suo
  `runId` è nuovo, il suo `parentRunId` è la run del segmento precedente, `threadId` è la
  conversazione, e l'id del turno, il segmento e il numero di sequenza sono nei metadati
  dell'evento. Questo modifica la 0002, dove la run era il turno. Precisazione (#130): il
  `runId` è un UUID versione 5 dell'id del turno e del numero del segmento, quindi il
  `parentRunId` si calcola e nessun run id viene salvato. Un run id è un identificatore, non un
  segreto: chi può leggere un turno può calcolarlo. Le chiavi dei metadati sono `turnId`,
  `segment` e `seq`.
- **Chiavi**, tutte sotto `agent:{<organization>:turn:<turn>}:`: `events` (il flusso), `owner`,
  `seq` e `cancel`. Le parentesi graffe sono un hash tag: le chiavi di un turno stanno in un solo
  slot, quindi lo script gira anche su un Redis Cluster.
- **Scrive un solo script.** Ogni aggiunta è uno script Lua che verifica che `owner` contenga
  il token del chiamante e che `cancel` non esista, incrementa `seq` e aggiunge la voce con
  l'id `<seq>-0`. Il token di un worker è il suo tentativo. Chi vince una transizione terminale
  in PostgreSQL (la scansione, l'API, un tentativo più recente) prende `owner` e scrive
  l'evento terminale con lo stesso script. Un worker che ha perso il turno è quindi rifiutato
  in Redis oltre che in PostgreSQL, e i numeri di sequenza hanno una sola fonte.
  Precisazione: i token sono interi che possono solo crescere. Un vincitore diverso dal worker
  del segmento usa il tentativo più uno. Prendere le chiavi rifiuta un token più basso, o lo
  stesso quando il suo segmento è finito, così un worker la cui presa in carico arriva in
  ritardo non scrive nulla. Prendere le chiavi cancella anche `cancel`, perché la presa in carico
  in PostgreSQL ha già letto il flag di stop.
- **La scrittura terminale.** Chi esegue una transizione di attesa o terminale (il worker, la
  scansione, l'API) blocca la riga del turno con `SELECT ... FOR UPDATE` e la condizione di
  fencing, prende le chiavi se non è il worker, scrive l'evento finale in Redis mentre tiene il
  blocco, e poi registra lo stato e l'ultimo numero di sequenza, compreso quello dell'evento
  finale, in un'unica transazione. Un subscriber che legge in PostgreSQL un turno concluso trova
  quindi il suo evento finale in Redis. Una lettura che termina con il turno concluso e il client
  all'ultimo numero della riga si chiude; un client più indietro senza un evento finale da
  leggere riceve `keelstone.resync`. Una lettura non bloccante copre una fine registrata mentre
  il subscriber era in attesa. Rischio residuo: se la transazione fallisce dopo la scrittura in
  Redis, la vista live ha mostrato una fine non salvata; la scansione conclude il turno più
  tardi, e una sottoscrizione successiva legge quella fine o si risincronizza dalla riga. Dopo un
  resync il client legge il turno da PostgreSQL e si iscrive di nuovo solo se è ancora in
  esecuzione; non riprova in ciclo.
- **Raggruppamento dei delta.** I delta consecutivi di testo, ragionamento e argomenti di
  strumento della stessa parte sono uniti in un solo evento, emesso ogni 50 millisecondi, a
  2.000 caratteri, o prima di qualunque altro evento. Il raggruppamento unisce e non scarta né
  taglia mai: la concatenazione dei delta è uguale al testo salvato. Un turno scrive al più 20
  eventi delta al secondo. Precisazione: ogni parte ha il suo buffer, e i buffer sono emessi
  insieme, al più 20 volte al secondo, un evento per parte a ogni emissione; i 2.000 caratteri
  fanno emettere solo quando quel ritmo lo consente. L'emissione forzata prima di un altro
  evento è fuori dal ritmo.
- **Conservazione.** Un flusso non viene mai sfoltito. Le sue chiavi scadono per intero 15
  minuti dopo che il turno entra in un'attesa o in uno stato terminale, e la scadenza è rimossa
  quando parte una continuazione. Una continuazione le cui chiavi sono scadute fa ripartire
  `seq` dall'ultimo numero della riga del turno. Precisazione: invece di nessuna scadenza, un
  segmento in esecuzione dà alle sue chiavi una scadenza di sicurezza (il tempo di budget
  rimasto, un margine e la conservazione), rinnovata a ogni scrittura, così le chiavi di un turno
  il cui evento terminale non è mai stato scritto scadono comunque. Il worker prende le chiavi
  subito dopo la presa in carico.
- **Memoria.** Valkey gira con un limite di memoria e la policy `noeviction`. Un'istanza piena
  non elimina nulla e rifiuta ogni comando che richiede memoria (`ZADD`, `SET NX EX`, `LPUSH`,
  le scritture dei flussi) con `OOM`: accesso e nuova autenticazione rispondono `503` (il loro
  limite di frequenza fallisce in modo chiuso) mentre le altre route passano senza essere
  contate; la rotazione dei refresh token e l'uscita rispondono `503`
  `SESSION_STORE_UNAVAILABLE`; i task non possono essere accodati (broker, backend dei
  risultati e ARQ condividono l'istanza); la cache non scrive nulla; un turno in esecuzione si
  completa senza vista dal vivo, con la risposta in PostgreSQL, e i suoi sottoscrittori si
  risincronizzano. Un flusso che manca per un altro motivo (una scadenza, un riavvio senza
  persistenza) dà ai sottoscrittori `keelstone.resync`. Un worker dei turni in deploy rifiuta
  di avviarsi con una policy diversa da `noeviction` e con `maxmemory 0` (nessun limite, il
  valore predefinito di Valkey: l'istanza crescerebbe finché l'out-of-memory killer la
  termina); i servizi gestiti con `volatile-lru` predefinito (ElastiCache, Azure, Memorystore)
  richiedono una modifica del parameter group. La pagina operativa indica il dimensionamento:
  flussi, sessioni e contatori, code e risultati dei task, la cache, e il fork degli snapshot
  RDB entro la memoria del container.
- **Salvato o solo trasmesso.** PostgreSQL tiene il prompt, il turno, la risposta finale o
  incompleta con le sue chiamate a strumenti, il ragionamento e le citazioni, i dati
  dell'attesa e gli eventi di utilizzo. I delta e gli eventi del ciclo di vita sono solo
  trasmessi.
- **Log.** Log e span portano l'id del turno, il tentativo, il segmento, i numeri di sequenza,
  i tipi di evento, i conteggi, le durate e i codici d'errore, mai testo, argomenti o risposte.
  La notifica porta solo l'id del turno.

### Consegna

- **Sottoscrittori.** Il WebSocket e l'endpoint SSE leggono il flusso, quindi qualunque replica
  dell'API serve qualunque turno e non servono sessioni vincolate a una replica. Il server
  chiude una sottoscrizione dopo un evento terminale o un evento di attesa.
- **Ripresa.** SSE invia il numero di sequenza come id dell'evento e una riconnessione invia
  `Last-Event-ID`; il WebSocket invia un frame `subscribe` con l'id del turno e l'ultimo
  numero. Il server confronta quel numero con l'ultimo id generato del flusso. Se il client è
  più avanti, o il flusso manca mentre il turno non è terminale, risponde `keelstone.resync` e
  il client ricarica la conversazione. Altrimenti legge con un solo `XREAD BLOCK` dal numero
  del client, che restituisce l'arretrato e poi le voci dal vivo senza alcuna finestra tra i
  due. Il blocco dura pochi secondi; tra un blocco e l'altro il server legge lo stato del
  turno. Server e client rifiutano entrambi un buco: un evento il cui numero non è l'ultimo più
  uno provoca una nuova sottoscrizione.
- **Endpoint.** `POST /conversations/{id}/turns` crea un turno: `202` con la risorsa turno,
  oppure il flusso di eventi quando il client accetta `text/event-stream`.
  `GET /turns/{id}/events` sottoscrive, `GET /turns/{id}` legge lo stato e la domanda aperta,
  `POST /turns/{id}/cancel` e `POST /turns/{id}/answers` sono il canale di ritorno.
- **Autorizzazione di un sottoscrittore.** Verificata all'apertura della sottoscrizione e ogni
  30 secondi, come per il flusso dell'ingestione (0003): la sessione o la chiave è in vigore,
  l'organizzazione è quella attiva, il principal può leggere la conversazione. Una chiave API
  ha bisogno di `agent:run` per creare un turno e di `conversations:read` per sottoscrivere, e
  raggiunge solo i turni della sua discendenza. La chiave del flusso è costruita dal server.
- **Il principal nel worker.** Ogni turno gira in un proprio task asyncio e lega lì il
  principal della sua riga (`bind_user`, `bind_organization`, `bind_service`), così gli
  strumenti leggono sotto la row level security di una richiesta e due turni di uno stesso
  processo non condividono mai un principal. A ogni presa in carico, la prima e ogni
  continuazione, il worker rilegge dal database che il membro sia in vigore, che la discendenza
  della chiave abbia una chiave utilizzabile con i suoi ambiti attuali, e che la sessione di un
  amministratore che impersona sia in vigore. Altrimenti il turno termina come
  `principal_revoked` e non viene fatta alcuna chiamata al modello. Un turno già in esecuzione
  finisce il suo segmento, come stabilisce la 0003.
- **Capacità.** Un sottoscrittore tiene una connessione bloccante da un pool proprio, con un
  tetto per processo; oltre il tetto una sottoscrizione è rifiutata con `503` e `Retry-After`.
  Entro il tetto del processo, un tetto per principal, contato nel processo: l'utente per una
  persona (tutte le sue sessioni insieme), la linea della chiave per una chiave API e
  l'organizzazione per una credenziale di servizio senza chiave. Un solo client non può tenere tutte le
  sottoscrizioni di un processo; oltre il tetto lo stesso rifiuto, e la riga di log dice quale
  tetto è stato raggiunto (decisione del 2026-12-28). Le impostazioni rifiutano un tetto per
  principal non minore del tetto del processo, e una sottoscrizione senza principal associato è
  rifiutata come non trovata prima di essere contata. Restano due residui. Tutte le credenziali
  di workload di un'organizzazione senza chiave condividono un solo conteggio. Il tetto è per
  principal, quindi molti membri o chiavi di una stessa organizzazione possono ancora riempire il
  tetto di un processo; un tetto per organizzazione è stato valutato e non scelto per la beta
  (2026-12-28).

### Attese

Una domanda all'utente e un'approvazione di uno strumento terminano il segmento. Il turno
diventa `waiting_for_user`, il suo stato è salvato in `agent_turn_data`, e non resta occupato
alcun worker né alcuna connessione. Ogni attesa ha un id. Una risposta lo nomina, è autorizzata
come un turno e deve venire dal principal del turno; è accettata una volta con un aggiornamento
condizionale, e una risposta identica ripetuta restituisce il primo risultato. Un'attesa scade
dopo `AGENT_WAIT_EXPIRES_SECONDS`.

| Framework | 0.2.0 | Come è salvato lo stato |
| --- | --- | --- |
| Pydantic AI | Domande e approvazioni | Strumenti differiti della libreria: `ask_user` solleva `CallDeferred(kind="question")`, uno strumento protetto solleva `ApprovalRequired`, l'esecuzione termina con `DeferredToolRequests`. La cronologia dei messaggi (`ModelMessagesTypeAdapter`) e le chiamate in sospeso sono salvate; la continuazione passa `message_history` e `deferred_tool_results` |
| Deep Agents | Approvazioni (`interrupt_on`) | L'ultima `CheckpointTuple` del `MemorySaver` del turno (checkpoint e `pending_writes`) è serializzata con il `serde` della libreria e salvata. La continuazione costruisce un nuovo `MemorySaver`, ripristina la tupla con `aput` e `aput_writes`, e riprende con `Command(resume=...)`. Il thread è il turno |
| LangGraph | Nessuna attesa | Gira sul worker dei turni e trasmette il flusso. Oggi non ha uno strumento per le domande |
| LangChain (sperimentale) | Nessuna attesa | Passa al worker dei turni con l'adattatore di LangGraph in una slice successiva alle sedici qui sotto. Fino ad allora mantiene il percorso e gli eventi di oggi |
| Pydantic Deep (sperimentale) | Nessuna attesa | La sua chat di progetto è legata a un container e resta sulla propria connessione nella 0.2.0; la documentazione lo dice |

- **Nessun nuovo driver.** `langgraph-checkpoint-postgres` è stato scartato: richiede psycopg 3,
  un terzo driver accanto ad asyncpg e psycopg2, e tabelle di proprietà di una libreria. Il suo
  uso si riconsidera quando LangGraph avrà bisogno di attese.
- **Riesecuzione in LangGraph.** Un grafo ripreso riesegue dall'inizio il nodo interrotto,
  quindi gli strumenti che in quel nodo erano già terminati girano di nuovo. Le approvazioni di
  Deep Agents dell'agente principale sono sollevate da `HumanInTheLoopMiddleware` nel suo passo
  `after_model`, prima che giri qualunque strumento di quel passo, quindi il passo ripreso non
  ripete alcun effetto. Un'approvazione sollevata dentro un subagente interrompe il passo degli
  strumenti del genitore e ne ripeterebbe gli strumenti paralleli: nella 0.2.0 `interrupt_on` è
  applicato solo all'agente principale, e un test verifica che uno strumento con un effetto
  giri una sola volta attraverso un'approvazione.
- **Deserializzazione.** La tupla salvata è letta con la lista di tipi ammessi del
  serializzatore e senza il ripiego su pickle. Lo stato è eliminato quando il turno è
  terminale.

### Annullamento

Il comando di arresto imposta `cancel_requested_at` sul turno e la chiave `cancel` in Redis. Lo
script che aggiunge gli eventi controlla la chiave, quindi il worker viene a sapere
dell'arresto al suo evento successivo; legge anche il flag nel database a ogni rinnovo del
lease, il che copre un turno silenzioso o un Redis non disponibile (10 secondi al massimo). Il
worker annulla l'esecuzione, salva la risposta parziale come messaggio incompleto e scrive
l'evento terminale. Le chiamate al modello fatte prima dell'arresto sono addebitate; una
chiamata fermata durante lo streaming è stimata, come oggi. La quota giornaliera è restituita
solo per il passaggio da `queued` a `cancelled`; un turno preso in carico conta come uno.

Precisazione (decisione del maintainer, 2026-12-28, #132): solo il principal che ha avviato il
turno può fermarlo, come per le risposte alle attese. Un altro editor della conversazione
riceve il rifiuto di un turno che non esiste, lo stesso di chi non ha accesso. La richiesta
imposta il flag attraverso la funzione definer `app_security.request_turn_stop`, che legge il
principal dalla transazione; il login dell'applicazione continua a non poter scrivere il flag.
Il flag viene confermato prima di ogni altra cosa, e un worker non prende mai in carico un turno
che lo porta. Un turno `queued` o `waiting_for_user` viene poi chiuso come `cancelled` in una
sessione di sistema, con il lock della sua riga; a quello in esecuzione l'arresto arriva
attraverso la chiave `cancel`. Un turno che l'arresto non ha potuto chiudere viene chiuso come
`cancelled` dallo sweep.

### Misura, budget e limiti di frequenza

Invariati nel significato. I limiti di frequenza sono verificati dall'API prima
dell'ammissione. Budget e quota ammettono il turno e registrano un solo avvio di turno, ora
nella transazione di ammissione. Le chiamate al modello sono misurate nel worker sotto l'id del
turno, e scritte prima che il turno sia terminale. Una continuazione non registra un secondo
avvio. Un turno è contato una volta, qualunque sia il numero di segmenti e di sottoscrittori.

### Eliminazione e conservazione

- L'eliminazione di un'organizzazione o di un account annulla i suoi turni non terminali, nella
  stessa transazione, e accoda un evento di outbox che elimina le loro chiavi in Redis; le
  chiavi hanno il prefisso dell'organizzazione perché l'evento possa nominarle.
- I turni sono eliminati con la loro conversazione. I turni di un utente eliminato su una
  conversazione che resta (una condivisa) restano senza la persona, come i suoi messaggi.
- Un turno terminale non tiene contenuto: la sua riga in `agent_turn_data` è eliminata alla
  transizione terminale. I turni terminali sono eliminati dal task giornaliero di conservazione
  dopo `AGENT_TURN_RETENTION_DAYS`; i loro messaggi restano.

Precisazione (revisione di sicurezza di #145, #137): un'eliminazione segue l'ordine dei lock
dell'Ammissione. Una conversazione eliminata porta con sé i suoi turni, e la purga di un account
modifica le conversazioni che tiene e poi toglie la persona dai loro turni: prima la
conversazione, poi il turno, il che andava in deadlock con la fine di un turno. Tutto ciò che
elimina o modifica conversazioni blocca prima i loro turni, nell'ordine dei loro id, con una sola
istruzione (`app_security.lock_turns`): la richiesta che elimina una conversazione,
l'eliminazione di un'organizzazione, la purga di un account, l'eliminazione dell'ultima chiave di
un lineage, la rimozione delle conversazioni che nessuno legge più e il task di conservazione. Il
login applicativo non può bloccare un turno, quindi una richiesta chiama
`app_security.lock_conversation_turns`, che blocca solo i turni di una conversazione di cui il
chiamante è proprietario. Anche i turni terminali sono bloccati: la loro conservazione elimina
un turno e poi lo toglie dai suoi messaggi, mentre una conversazione eliminata elimina i suoi
messaggi e poi i suoi turni. Rischio residuo: un turno ammesso e concluso mentre l'eliminazione
di una singola conversazione è tra i due lock può ancora andare in deadlock con essa;
l'eliminazione fallisce e può essere ripetuta, e nessuna risposta va persa. L'eliminazione di
un'organizzazione lo esclude, perché tiene la riga dell'organizzazione, a cui un nuovo turno fa
riferimento; la purga di un account lo esclude solo nelle organizzazioni di cui l'account fa
ancora parte. Una conversazione creata da una chiave API nomina quella chiave e perde il nome
con essa (`ON DELETE SET NULL`), il che blocca la conversazione: un trigger su `api_keys` blocca
i turni di quelle conversazioni prima che la chiave sia eliminata, qualunque cosa la elimini
(revisione di sicurezza di #149). Le conversazioni eliminate con il loro
progetto non sono coperte: la chat di progetto non ha turni durevoli nella 0.2.0.

Precisazione (#137): un solo tipo di evento di outbox rimuove le chiavi (`turns.remove_keys`).
L'eliminazione di un'organizzazione nomina l'organizzazione, e il worker trova le sue chiavi dal
loro prefisso con `SCAN`; su un Redis Cluster una scansione legge un solo nodo, quindi lì il
worker ha bisogno di un client cluster. La purga di un account nomina i turni che ha annullato.
Un trigger su `agent_turns` nomina ogni turno eliminato con la sua conversazione le cui chiavi
possono esistere ancora (non terminale, o terminato entro il budget di tempo, il margine di
scadenza e la conservazione dello stream: la scadenza che le chiavi mantengono quando la
scrittura finale fallisce), così anche una conversazione eliminata da una richiesta non lascia
nulla in Redis. Un turno annullato
da un'eliminazione finisce come `principal_revoked`; uno mai eseguito restituisce il suo avvio.
Una volta rimosse le chiavi, un worker che scrive ancora nel turno è rifiutato dallo script di
append, che non trova un proprietario.

### Operatività

- **Metriche**: turni in coda ed età del più vecchio, turni in esecuzione per organizzazione,
  tempo dall'ammissione alla presa in carico e al primo evento, durata dei segmenti, stati
  terminali per codice d'errore, lease scaduti, scritture rifiutate (recinzione), scritture sul
  flusso fallite, sottoscrittori, risincronizzazioni, ammissioni rifiutate per pressione sulla
  coda. Precisazione (#131): l'API calcola le metriche da PostgreSQL quando l'endpoint delle
  metriche viene letto, dopo il controllo del suo token; le organizzazioni compaiono come il
  massimo di turni che una esegue e il numero di quelle al limite, mai come etichetta; la durata
  è il tempo di esecuzione dei turni terminati (`running_seconds`, senza coda e attese). Il tempo
  al primo evento (dall'ammissione e dalla presa in carico), le risincronizzazioni, le scritture
  sul flusso rifiutate e fallite e le ammissioni rifiutate per pressione sulla coda sono righe di
  log strutturate, non metriche: PostgreSQL non le contiene, e un contatore vivrebbe in uno dei
  vari processi dell'API, di cui una raccolta ne legge uno. I sottoscrittori vengono misurati con
  le fette di WebSocket e SSE (#132, #133).
- **Log**: una riga per transizione con turno, tentativo, segmento e codice.
- **Segreti.** Il worker dei turni riceve i login del database, Redis, i fornitori dei modelli,
  il database vettoriale e lo storage a oggetti. Non riceve le chiavi di firma dei token, il
  fornitore di e-mail né i segreti dei client OAuth; il suo manifest elenca ciò che riceve e un
  test confronta l'elenco con ciò che il suo codice legge.
- **Il deployment così com'è.** I manifest Kubernetes eseguono una replica per carico di lavoro
  con la strategia `Recreate`. Un deploy dell'API chiude quindi ogni connessione, i turni
  proseguono nel worker dei turni, e i client riprendono quando l'API è tornata. Un deploy del
  worker dei turni aspetta i suoi turni fino al periodo di grazia. Più repliche dell'API e più
  worker dei turni sono supportati dal disegno e provati nella suite di rilascio, non dai
  manifest predefiniti.

### Migrazione

- **WebSocket.** `/ws/agent` mantiene percorso, autenticazione e codici di chiusura. Un frame
  `message` ammette un turno e vi si sottoscrive; una disconnessione non ferma più il turno.
  Gli eventi del server diventano AG-UI. Frame del client: `message`, `subscribe`, `stop`,
  `ask_user_response`, e `tool_decisions` al posto del `resume` di Deep Agents.
- **Compatibilità.** Il frontend generato non ha un client di chat, quindi nel template non si
  rompe nulla. Un progetto con un proprio client lo cambia una volta; le note di rilascio
  portano una tabella dai vecchi eventi ai nuovi. Non viene distribuito uno strato di
  compatibilità.
- **Ordine.** Un framework passa al worker dei turni nella propria slice e fino ad allora
  mantiene il percorso e gli eventi di oggi. La schermata di chat parla solo il nuovo
  protocollo, quindi funziona con un framework una volta integrata la slice di quel framework.
- **La schermata di chat del blocco F** usa un solo modulo client (`frontend/src/lib`): crea un
  turno, sottoscrive, riprende con l'ultimo numero di sequenza ed espone ai componenti lo stato
  del turno. I bot di canale, quando saranno generati, creano i turni attraverso lo stesso
  servizio.

## Aggiunte al modello delle minacce

| Minaccia | Mitigazione | Test |
| --- | --- | --- |
| Un sottoscrittore legge un turno di un'altra organizzazione, conversazione o chiave | Autorizzazione dal database alla sottoscrizione e ogni 30 secondi; chiave del flusso costruita dal server | Un membro di un'altra organizzazione, un membro senza accesso e una chiave di un'altra discendenza ricevono `404` |
| Un membro con una condivisione in sola lettura legge domande, risposte o argomenti di strumenti | `agent_turn_data` è chiusa; il servizio richiede l'accesso in scrittura | Un membro con condivisione in lettura legge lo stato del turno e nessuno dei suoi dati, in SQL e su HTTP |
| Una richiesta falsifica un turno, uno stato o un principal | Il login applicativo legge soltanto `agent_turns`; `admit_turn` prende il principal dalla transazione | Il login applicativo non può inserire né aggiornare un turno; un argomento principal falsificabile non esiste |
| Una risposta falsificata o ripetuta fa proseguire un turno | La risposta nomina l'attesa, viene dal principal del turno ed è accettata una volta | Una seconda risposta, una risposta a un'attesa vecchia e una risposta di un altro membro sono rifiutate |
| Una continuazione gira con diritti terminati | Appartenenza, ambiti della chiave, sessioni e impersonificazione sono riletti a ogni presa in carico | Una chiave revocata o ristretta, una sessione revocata e un'impersonificazione terminata durante un'attesa terminano ciascuna il turno senza chiamate al modello |
| Un worker che ha perso un turno vi scrive | Recinzione in PostgreSQL e nello script di aggiunta | Il lease viene fatto scadere mentre il worker è vivo, la scansione termina il turno, il commit del worker e il suo evento successivo non cambiano nulla |
| Due turni di un worker condividono un principal | Il principal è legato per task | Due turni intrecciati di organizzazioni diverse leggono ciascuno solo le proprie righe |
| Un tenant o una chiave prende tutta la capacità | Limite di turni in esecuzione per organizzazione alla presa in carico, quota per discendenza di chiave, rifiuto per pressione sulla coda | Il turno di una seconda organizzazione è preso in carico mentre la prima è al suo limite; `429` e `503` con `Retry-After` |
| Il contenuto sopravvive a un'organizzazione o a un account eliminati | Annullamento nella transazione di eliminazione, evento di outbox per le chiavi Redis, cascata dalle conversazioni | Dopo un'eliminazione non resta alcun turno, alcuna riga di dati e alcuna chiave dell'organizzazione |
| Contenuto delle conversazioni in Redis e nei log | Chiavi con scadenza; nessun contenuto nei log né nelle notifiche | Il test trappola dei log gira su un intero turno |

## Slice

Ogni slice è una pull request di circa 800 righe modificate al massimo, con risposte del
modello registrate o finte. L'iniezione di guasti nel cancello delle pull request è
deterministica: un test fa scadere un lease o un'attesa nel database e chiama la scansione. Le
uccisioni reali di processi e i riavvii di Redis girano nel cancello di rilascio.

| # | Slice e obiettivo | Criteri di accettazione e test | Dipende da | Livello |
| --- | --- | --- | --- | --- |
| 1 | Tabelle dei turni: `agent_turns`, `agent_turn_data`, colonne dei messaggi, policy, permessi, transizioni recintate | Ogni transizione della tabella e nessun'altra; letture rifiutate tra organizzazioni e tra discendenze; il login applicativo non scrive nulla e non legge alcuna riga di dati; un membro con condivisione in lettura legge solo lo stato; i messaggi incompleti restano fuori dalla cronologia del modello | 0006 accettata | Security |
| 2 | Ammissione in una transazione: `admit_turn`, idempotenza, sostituzione, quota per discendenza, pressione sulla coda, notifica | Prompt, avvio del turno e turno sono confermati o annullati insieme; stessa chiave e stesso corpo restituiscono lo stesso turno, un altro corpo è rifiutato; un nuovo prompt sostituisce il turno in attesa dello stesso principal e un altro principal riceve `turn_in_progress`; una discendenza di chiave oltre la quota è rifiutata; `429` e `503` con `Retry-After` | 1 | Security |
| 3 | Registro degli eventi: script di aggiunta, proprietario, sequenza, raggruppamento, conservazione, lettura di ripresa | I delta uniti sono uguali al testo completo (test di proprietà); uno scrittore senza il token del proprietario è rifiutato; un client più avanti del flusso e un flusso vivo mancante ricevono `keelstone.resync`; nessuna voce è persa o ripetuta attorno a una ripresa; scadenza dopo un'attesa e rimozione alla continuazione | Nessuna | Substantial |
| 4 | Worker dei turni con un agente finto: presa in carico, notifica e interrogazione, concorrenza, lease, scansione, budget di tempo, risultato recintato, principal per task | Un turno si completa con i suoi eventi e il suo messaggio; la sola interrogazione prende in carico un turno; un'organizzazione al suo limite non ne blocca un'altra; il budget è sommato sui segmenti; lease scaduto mentre il worker è vivo, scansione, il commit del worker non cambia nulla; un turno oltre il tempo massimo in coda fallisce e il suo avvio è ritirato; due turni intrecciati di due organizzazioni restano separati | 1, 3 | Security |
| 5 | Pydantic AI sul worker: adattatore AG-UI, run per segmento, risposte salvate e incomplete, misura | Le risposte registrate producono gli eventi AG-UI attesi con `parentRunId` e metadati; l'utilizzo è scritto prima dello stato terminale; un segmento fallito salva un messaggio incompleto | 4 | Substantial |
| 6 | Deployment e operatività: il servizio in Compose e Kubernetes, periodi di grazia, segreti, metriche, pagina operativa | Matrice di rendering; lo stack parte con il worker dei turni; il test dei segreti; metriche esposte; `LISTEN` dietro PgBouncer documentato | 4 | Substantial |
| 7 | Consegna su WebSocket e arresto | Un client che si riconnette a metà turno riceve il resto senza buchi né ripetizioni; un turno ammesso su un'istanza dell'API è letto su un'altra; una disconnessione non ferma il turno; un arresto salva il testo parziale, addebita le chiamate fatte e non restituisce quota; la sottoscrizione di un membro sospeso si chiude | 2, 5 | Security |
| 8 | HTTP e SSE per le chiavi API | Una chiave esegue l'agente su SSE e riceve gli stessi eventi del WebSocket, confrontati uno per uno; `Last-Event-ID`; ambiti e discendenza su ogni route; route nel contratto dell'API | 2, 3, 5 | Security |
| 9 | Attese durevoli, Pydantic AI | Una domanda posta su una connessione riceve risposta su un'altra dopo un riavvio del worker; un solo avvio di turno per l'intero turno; risposte idempotenti per attesa; un'attesa scaduta annulla; una chiave revocata o ristretta, una sessione revocata e un'impersonificazione terminata fermano la continuazione | 7 | Security |
| 10 | LangGraph sul worker, senza attese (`ag-ui-langgraph` valutato prima di scrivere un adattatore) | I test delle slice 5 e 7 passano sulla risposta LangGraph; utilizzo contato una volta | 5 | Substantial |
| 11 | Deep Agents sul worker, approvazioni salvate dal checkpoint | Un'approvazione data dopo un riavvio del worker fa proseguire il turno; uno strumento con un effetto gira una sola volta attraverso un'approvazione; lo stato salvato è letto con la lista di tipi ammessi ed eliminato con il turno; `interrupt_on` solo sull'agente principale | 9, 10 | Substantial |
| 12 | Eliminazione e conservazione | L'eliminazione di organizzazione e account annulla i turni e rimuove le loro chiavi Redis; cascata dalle conversazioni; i turni di un utente eliminato su una conversazione condivisa restano senza la persona; il task di conservazione elimina i vecchi turni terminali | 4 | Security |
| 13 | Chat, parte 1: modulo client, elenco delle conversazioni e thread, portati dall'upstream | Playwright: un turno arriva token per token; un ricaricamento a metà turno mostra il resto. Funziona con i framework già sul worker; gli altri lo dichiarano | 7 | Substantial |
| 14 | Chat, parte 2: chiamate a strumenti, fonti, scelta del modello, errori con nuovo tentativo | Playwright: le citazioni di una risposta da una base di conoscenza; un turno interrotto mostra il suo testo parziale e un nuovo tentativo. Componenti da `frontend/src/components` con i token del tema | 13 | Substantial |
| 15 | Chat, parte 3: domande, approvazioni, arresto, riconnessione; screenshot | Playwright: una domanda con risposta dopo un ricaricamento; un nuovo prompt sostituisce una domanda; un arresto. `scripts/screenshots.py` aggiunge la chat in inglese e in italiano, tema chiaro e scuro; `docs/assets/showcase.png` mostra un turno di chat con le fonti | 9, 14 | Substantial |
| 16 | Suite di rilascio e documentazione | Cancello di rilascio con due repliche dell'API e due worker dei turni: un worker ucciso a metà turno, una riconnessione del client, un riavvio di Redis e un riavvio dell'API terminano ciascuno nello stato documentato; tempo al primo evento registrato. Riferimento del protocollo, nota di migrazione, pagine in italiano, frammenti delle note di rilascio | Tutte | Substantial |

Le slice 1 e 3 procedono in parallelo. Dopo la 4: 5, 6 e 12. Dopo la 5: 7, 8 e 10.

## Deciso dal maintainer

- Un worker dei turni dedicato, indipendente dal backend di task.
- Nessun nuovo tentativo automatico di un turno preso in carico.
- Risposte parziali salvate come messaggi incompleti, fuori dalla cronologia del modello.
- Nessun nuovo driver di database; approvazioni di Deep Agents tramite il checkpoint esportato;
  LangGraph senza attese nella 0.2.0.
- Valori di tempo: 300 secondi di esecuzione per turno, 24 ore per un'attesa, 60 secondi in
  coda, 15 minuti di conservazione del flusso.

- L'ammissione come funzione definer `app_security.admit_turn`. La regola di budget e quota
  passa da Python a SQL, con una sola fonte per la regola e per i limiti, e test che
  confrontano la funzione con i valori configurati. È la porta a senso unico di questa
  decisione.
- I nuovi limiti, ciascuno un'impostazione con questo valore predefinito: 20 turni per processo
  worker, 5 turni in esecuzione per organizzazione, 200 turni al giorno per discendenza di
  chiave API, soglie di coda di 20 per organizzazione e 200 per la piattaforma, 30 giorni di
  conservazione dei turni terminali. I valori sono stime, da tarare sull'uso reale.
- Valkey con un limite di memoria e `noeviction`: un'istanza piena rifiuta le nuove scritture,
  e un turno perde solo la vista dal vivo.
- Framework sperimentali: LangChain passa al worker dei turni con l'adattatore di LangGraph in
  una slice successiva, senza attese; la chat di progetto di Pydantic Deep resta legata alla
  propria connessione nella 0.2.0, e la documentazione lo dice. Precisazione (#132):
  `admit_turn` rifiuta una conversazione di un progetto, con il rifiuto di una conversazione
  che il chiamante non può scrivere.
- Il comando di arresto: solo il principal che ha avviato un turno lo ferma (Annullamento).

Nessuna domanda di questa decisione è aperta.

## Conseguenze

- Un ricaricamento, un cambio di rete o un riavvio dell'API non fanno più perdere una risposta.
  La morte del worker che esegue un turno lo termina in un errore dichiarato, con il testo
  parziale conservato.
- A una domanda si può rispondere ore dopo e da un altro dispositivo, e non blocca mai la sua
  conversazione.
- Un progetto generato esegue un processo in più. I backend di task restano invariati e non
  sono usati dalla chat. Redis serve per la vista dal vivo di una chat, non per il suo
  risultato.
- Il primo token aspetta una notifica e una presa in carico, invece di nulla. La slice 4 lo
  misura e la suite di rilascio conserva la misura.
- Le regole di budget e quota passano a SQL, dove sono atomiche con il turno.
- Ogni trasporto è un sottoscrittore dello stesso flusso, quindi uno nuovo non aggiunge codice
  dell'agente.
- La 0001 guadagna due tabelle, due colonne dei messaggi e un intervallo di migrazioni; la 0002
  guadagna la run per segmento e la regola di conservazione; la 0003 guadagna le minacce qui
  sopra. La roadmap e la mappa dell'architettura sono state aggiornate con la sua
  accettazione.
