---
source: project/decisions/0006-durable-agent-turns.md
source_hash: e12f38a8ceba
---
# 0006. Turni dell'agente durevoli

Stato: Proposta. Issue: #73.

## Contesto

Oggi un turno dell'agente gira come task asyncio dentro l'handler del WebSocket
(`app/services/agent_session.py`, `app/api/routes/v1/agent.py`). Il turno vive e muore con la
connessione:

- Una disconnessione annulla il turno (`AgentSession.shutdown`). Un ricaricamento della pagina,
  un cambio di rete o il riavvio della replica dell'API fanno perdere la risposta, e i token già
  spesi vengono comunque addebitati.
- Una domanda di chiarimento attende su un future in memoria per
  `AGENT_ASK_USER_TIMEOUT_SECONDS` (600 secondi). Non può ricevere risposta da un'altra
  connessione e tiene aperto il turno.
- LangGraph e Deep Agents tengono il loro stato in un `MemorySaver` creato per connessione, con
  un thread id casuale. Un'approvazione di uno strumento si perde con la connessione.
- Nessun altro processo può leggere un turno. Un endpoint SSE per le chiavi API, una seconda
  replica dell'API e i bot di canale (oggi non generati) non hanno nulla a cui iscriversi. Lo
  stato dell'ingestione attraversa già i processi con Redis pub/sub e SSE
  (`app/services/rag_status.py`), senza rilettura.

La decisione 0002 ha fissato il formato sul filo (AG-UI, numeri di sequenza, Redis Streams). È
accettata e non ancora implementata: il WebSocket invia ancora i nomi di evento dell'upstream e
`ag-ui-protocol` non è installato. Il blocco F (#73) richiede flussi riprendibili, un endpoint
SSE per le chiavi API e un budget di tempo per turno. Il frontend non ha ancora una schermata
di chat.

Fatti verificati su un progetto generato da `main` (versioni bloccate alla data di cutoff
delle dipendenze):

- Taskiq 0.13.0 con taskiq-redis 1.2.4: il broker è una lista letta con `BRPOP`
  (`PollingListQueueBroker`). Un messaggio preso da un worker che muore è perso. Celery gira con
  `task_acks_late` e `task_reject_on_worker_lost`; ARQ riprova un job il cui worker si è
  fermato. I tre backend non danno la stessa garanzia di consegna.
- Pydantic AI 2.82.0: uno strumento solleva `CallDeferred(kind="question")` o
  `ApprovalRequired`, l'esecuzione termina con un risultato `DeferredToolRequests`, e
  un'esecuzione successiva prosegue con `message_history` e `deferred_tool_results`.
  `ModelMessagesTypeAdapter` serializza la cronologia dei messaggi. L'adattatore AG-UI è in
  `pydantic_ai.ui.ag_ui`.
- LangGraph 1.3.4 con langgraph-checkpoint 4.4.1, Deep Agents 0.7.53: `interrupt()` e
  `Command(resume=...)` richiedono un checkpointer. `langgraph-checkpoint-postgres` 3.3.0 si
  risolve alla data di cutoff; usa psycopg 3, crea le proprie tabelle con `setup()` e offre
  `adelete_thread`.
- Le sessioni per event loop (`LoopSessions`, `declare_home_loop`), l'ammissione del turno con
  budget e quota (`usage_limits.admit_turn`, `turn_starts`) e la misura per chiamata al modello
  (`usage_metering.metered_turn`) esistono e restano.

## Opzioni

1. **Tenere il turno nel processo dell'API e staccarlo dalla connessione.** Il task sopravvive
   a una disconnessione e gli eventi passano da Redis. Un riavvio o un deploy dell'API uccide
   comunque ogni turno in corso, una replica non si può svuotare e le attese restano in memoria.
2. **Un job durevole per turno, con un flusso di eventi dal vivo.** Il turno è una riga in
   PostgreSQL e un task su una coda dedicata; il worker scrive gli eventi in un Redis Stream;
   ogni trasporto è un sottoscrittore.
3. **Un motore di esecuzione durevole** (Temporal, DBOS, Hatchet o Prefect, che Pydantic AI
   supporta in `pydantic_ai.durable_exec`). Riesegue un'esecuzione dopo un crash, ma aggiunge
   un servizio o un secondo sistema di task a ogni progetto generato, e copre un solo framework.
4. **Interrogare a intervalli la risorsa job del blocco C.** Durevole, ma la risposta arriva a
   scatti, non token per token, cosa che la corsia interattiva della roadmap esclude.

## Decisione

Opzione 2. Il turno è durevole; ciò che l'utente vede resta un flusso. Il database tiene lo
stato e il risultato, la coda è solo un trasporto e il Redis Stream è solo una vista.

### Esecuzione

- **Una risorsa turno.** Una nuova tabella `agent_turns` (intervallo di migrazioni
  `k0050`-`k0059`, riservato qui al blocco F) tiene una riga per turno: organizzazione,
  conversazione, principal (utente, oppure chiave API con la sua discendenza; la sessione
  dell'amministratore per un'impersonificazione), stato, tentativo, scadenza del lease, ultimo
  numero di sequenza, chiave di idempotenza, opzioni del turno (modello, sforzo, basi di
  conoscenza, lingua), contesto di tracciamento, dati dell'attesa, codice d'errore e marche
  temporali. Il suo id è l'id del turno di log, span, `turn_starts` ed eventi di utilizzo, e il
  `runId` della 0002.
- **Tenancy.** La tabella è sotto row level security. Un principal legge un turno quando può
  leggere la sua conversazione (`conversation_access`, che copre già condivisioni e discendenze
  delle chiavi). Il login applicativo legge soltanto: ogni scrittura è fatta dal servizio dei
  turni in una sessione di sistema con una motivazione, dopo che il servizio ha autorizzato il
  chiamante, come per `turn_starts`. Una richiesta non può falsificare uno stato o un principal.
- **Ammissione e accodamento.** Resta l'ordine di oggi: limite di frequenza, poi una
  transazione che verifica appartenenza e accesso, salva il prompt, ammette il turno per budget
  e quota e ora inserisce anche il turno come `queued`. Dopo il commit l'API invia un task che
  porta l'id del turno e nient'altro. La riga è l'outbox: se l'API si ferma tra il commit e
  l'invio, la scansione periodica invia di nuovo il task.
- **Una coda dedicata.** I turni girano sulla coda `agent_turns` del backend di task scelto,
  servita da un proprio processo worker, così ingestione, sincronizzazione ed e-mail non
  ritardano mai una chat e non ne vengono mai bloccate. Taskiq: una seconda istanza di broker
  su una propria lista. Celery: una coda instradata e un worker avviato per essa. ARQ: una
  seconda classe worker con un proprio nome di coda. L'esecutore è una sola funzione nello
  strato dei servizi; le tre registrazioni restano sottili.
- **Idempotenza e consegna.** La consegna è almeno una volta e l'esecuzione al più una volta
  per tentativo. Un worker prende in carico un turno con un solo aggiornamento condizionale
  (da `queued` a `running`, tentativo più uno, un lease di 30 secondi rinnovato ogni 10). Un
  task duplicato non trova nulla da prendere e termina. La garanzia viene dal database, quindi
  è la stessa sui tre backend. Un client può inviare una chiave di idempotenza
  (`Idempotency-Key` su HTTP, `client_turn_id` sul WebSocket); un invio ripetuto restituisce lo
  stesso turno. Una conversazione ha al più un turno non terminale (un indice unico parziale);
  un secondo prompt è rifiutato con `turn_in_progress`.
- **Macchina a stati.** Gli stati terminali sono `completed`, `failed` e `cancelled`.

| Da | A | Quando |
| --- | --- | --- |
| `queued` | `running` | Un worker prende in carico il turno |
| `queued` | `failed` (`turn_not_started`) | Non preso in carico entro il tempo massimo in coda; l'avvio del turno è ritirato |
| `queued` | `cancelled` | Fermato prima che un worker lo prendesse; l'avvio del turno è ritirato |
| `running` | `completed` | La risposta e le sue chiamate a strumenti sono salvate |
| `running` | `waiting_for_user` | L'esecuzione è terminata con domande o approvazioni; il suo stato è salvato |
| `running` | `failed` | Un errore, il budget di tempo (`turn_timeout`), oppure un lease scaduto dopo la pubblicazione di eventi (`turn_interrupted`) |
| `running` | `queued` | Il lease è scaduto prima che fosse pubblicato un evento, e sono stati fatti meno di tre tentativi |
| `running` | `cancelled` | Il comando di arresto |
| `waiting_for_user` | `queued` | Una risposta è stata accettata: la continuazione |
| `waiting_for_user` | `cancelled` | Il comando di arresto, oppure l'attesa è scaduta (`ask_user_timeout`) |

- **Crash del worker e deploy.** Un worker che riceve un segnale di terminazione smette di
  prendere turni e lascia girare i propri per un periodo di grazia; un turno ancora in corso
  allo scadere termina come `turn_interrupted`. Un worker che muore lascia un lease che scade;
  la scansione periodica (un task pianificato, ogni 30 secondi) applica la tabella qui sopra. Un
  turno che ha già pubblicato eventi non viene rieseguito dal sistema: una seconda esecuzione
  ripeterebbe chiamate a strumenti con effetti e addebiterebbe due volte la stessa risposta. Il
  client riceve un errore stabile e ripetibile e l'utente invia di nuovo il prompt. Il testo
  prodotto prima del guasto è salvato (vedi Eventi).
- **Budget di tempo.** `AGENT_TURN_TIME_BUDGET_SECONDS` limita il tempo che un turno passa in
  esecuzione; il tempo in attesa dell'utente non conta. Lo applica il worker, e il limite del
  task nel backend è il budget più un margine. Uno strumento che può superare il budget avvia un
  job del blocco C e ne restituisce l'id (roadmap, invariata).
- **Scartato.** Un broker Redis Stream per Taskiq (`RedisStreamBroker`): riconsegna, ma solo su
  Taskiq, e non copre l'intervallo tra commit e invio. L'outbox transazionale come trasporto:
  un secondo passaggio prima del primo token.

### Eventi

- **Protocollo.** Gli eventi sono quelli della 0002 (AG-UI, eventi personalizzati Keelstone).
  Il worker è l'unico scrittore del flusso di un turno,
  `agent:turn:<organization>:<turn>:events`.
- **Numeri di sequenza.** Il numero di sequenza è l'id della voce del flusso (`<n>-0`), contato
  da 1 per l'intero turno, continuazioni comprese. Redis rifiuta un id non maggiore dell'ultimo,
  quindi un worker che ha perso il lease non può scrivere nel flusso del suo successore.
  L'ultimo numero è copiato nella riga del turno a ogni cambio di stato.
- **Raggruppamento dei delta.** I delta consecutivi di testo, ragionamento e argomenti di
  strumento della stessa parte sono uniti in un solo evento, emesso ogni 50 millisecondi, a
  2.000 caratteri, o prima di qualunque altro evento. Il raggruppamento unisce e non scarta né
  taglia mai: la concatenazione dei delta è uguale al testo salvato, e un test lo verifica. Un
  turno scrive al più 20 eventi delta al secondo.
- **Conservazione.** Un flusso non viene sfoltito finché il suo turno non è terminale; la sua
  dimensione è limitata dal budget di tempo e dalla frequenza di raggruppamento. Scade per
  intero: 15 minuti dopo uno stato terminale, alla fine dell'attesa per un turno in attesa.
  Questo precisa la 0002, che teneva gli eventi solo per il budget di tempo. Un sottoscrittore
  che chiede un flusso che non esiste più, o che Redis ha perso, riceve `keelstone.resync` e
  ricarica la conversazione dall'API.
- **Salvato o solo trasmesso.** PostgreSQL tiene ciò che deve sopravvivere: il prompt (prima
  che il turno sia accodato), la riga del turno, la risposta finale con le sue chiamate a
  strumenti, il ragionamento e le citazioni, i dati dell'attesa e gli eventi di utilizzo. Un
  turno che fallisce o viene fermato salva il testo che ha prodotto come messaggio incompleto
  collegato al turno, così un ricaricamento mostra ciò che l'utente ha già letto e pagato. I
  delta e gli eventi del ciclo di vita sono solo trasmessi. Se Redis non è disponibile il turno
  si completa comunque e salva la sua risposta; si perde solo la vista dal vivo.
- **Log.** Log e span portano l'id del turno, i numeri di sequenza, i tipi di evento, i
  conteggi, le durate e i codici d'errore, mai testo, argomenti o risposte. Il messaggio del
  task non porta contenuto.

### Consegna

- **Sottoscrittori.** Il WebSocket e l'endpoint SSE leggono il flusso da Redis, quindi
  qualunque replica dell'API serve qualunque turno e non servono sessioni vincolate a una
  replica. Un sottoscrittore riceve gli eventi successivi al suo ultimo numero di sequenza, poi
  quelli dal vivo. Il server chiude una sottoscrizione dopo un evento terminale o un evento di
  attesa.
- **Ripresa.** SSE: l'id dell'evento è il numero di sequenza e una riconnessione invia
  `Last-Event-ID`. WebSocket: un frame `subscribe` con l'id del turno e l'ultimo numero di
  sequenza. Il client scarta un evento di cui ha già il numero.
- **Endpoint.** `POST /conversations/{id}/turns` crea un turno: `202` con la risorsa turno,
  oppure il flusso di eventi stesso quando il client accetta `text/event-stream`.
  `GET /turns/{id}/events` sottoscrive, `GET /turns/{id}` legge lo stato,
  `POST /turns/{id}/cancel` e `POST /turns/{id}/answers` sono il canale di ritorno su HTTP.
- **Autorizzazione.** Una sottoscrizione è verificata all'apertura e ogni 30 secondi, come il
  flusso dell'ingestione (0003): la sessione o la chiave API è in vigore, l'organizzazione è
  quella attiva e il principal può leggere la conversazione. Una chiave API ha bisogno di
  `agent:run` per creare un turno e di `conversations:read` per sottoscrivere, e raggiunge solo
  i turni della sua discendenza. La chiave del flusso non viene mai presa dal client. Il worker
  lega il principal della riga del turno (`bind_user`, `bind_organization`, `bind_service`)
  prima di eseguire, così gli strumenti leggono sotto la stessa row level security di una
  richiesta, e verifica di nuovo alla presa in carico e a ogni continuazione che il membro o la
  chiave sia ancora in vigore.
- **Capacità.** Un sottoscrittore tiene una connessione Redis bloccante da un pool proprio, con
  un tetto per processo; oltre il tetto una sottoscrizione è rifiutata con `503` e
  `Retry-After`. Un lettore multiplato per processo è il passo successivo se i test di carico
  raggiungono il tetto.

### Attese

Una domanda all'utente e un'approvazione di uno strumento terminano il job. Il turno diventa
`waiting_for_user`, il suo stato è salvato, e non resta occupato alcun worker né alcuna
connessione. La risposta è autorizzata come un turno (appartenenza, accesso, ambiti della
chiave), salvata, e accoda una continuazione dello stesso turno. Un'attesa scade dopo
`AGENT_WAIT_EXPIRES_SECONDS`.

| Framework | Attesa | Come è salvato lo stato |
| --- | --- | --- |
| Pydantic AI | Domande e approvazioni | Strumenti differiti della libreria. `ask_user` solleva `CallDeferred(kind="question")`, uno strumento protetto solleva `ApprovalRequired`; l'esecuzione termina con `DeferredToolRequests`. La cronologia dei messaggi (`ModelMessagesTypeAdapter`) e le chiamate in sospeso sono salvate nella riga del turno; la continuazione passa `message_history` e `deferred_tool_results` |
| LangGraph | Domande | `interrupt()` e `Command(resume=...)` con `AsyncPostgresSaver` (`langgraph-checkpoint-postgres`) al posto di `MemorySaver`. LangGraph riesegue dall'inizio il nodo interrotto, quindi il codice prima di `interrupt()` non ha effetti propri |
| Deep Agents | Approvazioni (`interrupt_on`) | Lo stesso checkpointer; le decisioni del frame `resume` di oggi diventano la risposta dell'attesa |
| LangChain, Pydantic Deep (sperimentali) | Nessuna | I turni girano come job e trasmettono il flusso. Nessuna attesa durevole nella 0.2.0; la documentazione lo dice |

Il thread del checkpoint è il turno, non la conversazione: la cronologia viene ancora dai
messaggi della conversazione, e il checkpoint e la cronologia dei messaggi salvata sono
eliminati quando il turno è terminale. Le tabelle del checkpoint sono create dalle migrazioni
proprie della libreria, eseguite da una migrazione Alembic, in uno schema proprio che il login
applicativo non può raggiungere; il worker le legge in una sessione di sistema per un turno che
ha preso in carico. Scrivere un checkpointer su SQLAlchemy è stato scartato: quello della
libreria è mantenuto dall'upstream.

### Annullamento

Il comando di arresto imposta `cancel_requested_at` nella riga del turno e pubblica su un
canale Redis. Il worker che esegue il turno ascolta il canale e legge il flag a ogni rinnovo
del lease, quindi un arresto ha effetto subito nel caso normale ed entro 10 secondi senza
Redis. Il worker annulla poi l'esecuzione tra due eventi, scrive l'evento terminale e salva la
risposta parziale. Le chiamate al modello fatte prima dell'arresto sono addebitate; una
chiamata fermata durante lo streaming è stimata, come oggi. Un turno fermato prima di qualunque
chiamata al modello è ritirato dalla quota giornaliera; ogni altro turno fermato conta come uno.

### Misura, budget e limiti di frequenza

Invariati per posizione e significato. I limiti di frequenza sono verificati dall'API prima
dell'ammissione. Budget e quota ammettono il turno e registrano un solo avvio di turno, nella
transazione del prompt. Le chiamate al modello sono misurate nel worker, sotto l'id del turno.
Una continuazione è lo stesso turno: non registra un secondo avvio e le sue chiamate si sommano
allo stesso turno. Un turno è contato una volta, qualunque sia il numero di tentativi, attese e
sottoscrittori.

### Migrazione

- **WebSocket.** `/ws/agent` mantiene percorso, autenticazione e codici di chiusura. Un frame
  `message` ora ammette un turno e vi si sottoscrive; una disconnessione non ferma più il
  turno. Gli eventi del server diventano AG-UI, come deciso dalla 0002. Frame del client:
  `message`, `subscribe`, `stop`, `ask_user_response`, e `tool_decisions` al posto del `resume`
  di Deep Agents, il cui nome si confonderebbe con la ripresa di un flusso.
- **Compatibilità.** Il frontend generato non ha un client di chat, quindi nel template non si
  rompe nulla. Un progetto che ha scritto un proprio client sugli eventi dell'upstream lo cambia
  una volta; le note di rilascio portano una tabella dai vecchi eventi ai nuovi. Non viene
  distribuito uno strato di compatibilità: terrebbe in vita due protocolli per client che nel
  template non esistono.
- **Ordine.** Un framework passa all'esecutore durevole nella propria slice; fino ad allora
  mantiene il percorso di oggi, e la documentazione del rilascio elenca che cosa supporta
  ciascun framework.
- **La schermata di chat del blocco F** usa un solo modulo client (`frontend/src/lib`): crea un
  turno, sottoscrive, si riconnette con l'ultimo numero di sequenza ed espone ai componenti lo
  stato del turno (`queued`, `running`, `waiting_for_user`, terminale). I bot di canale, quando
  saranno generati, creano i turni attraverso lo stesso servizio e leggono lo stesso flusso.

## Aggiunte al modello delle minacce

| Minaccia | Mitigazione | Test |
| --- | --- | --- |
| Un sottoscrittore legge un turno di un'altra organizzazione, conversazione o chiave | Autorizzazione dal database alla sottoscrizione e ogni 30 secondi; la chiave del flusso è costruita dal server | Un membro di un'altra organizzazione, un membro senza accesso e una chiave di un'altra discendenza ricevono `404` |
| Una richiesta falsifica un turno, uno stato o un principal | Il login applicativo legge soltanto `agent_turns`; il task porta solo l'id | Il login applicativo non può inserire né aggiornare un turno |
| Una risposta falsificata o ripetuta fa proseguire un turno | La risposta è autorizzata come un turno e accettata una volta, con un aggiornamento condizionale su `waiting_for_user` | Una seconda risposta e una risposta di un altro membro sono rifiutate |
| Un worker agisce con più diritti del chiamante | Il principal è legato dalla riga del turno; membro e chiave sono verificati alla presa in carico e a ogni continuazione | Una chiave revocata mentre il turno è in coda non esegue alcuna chiamata al modello |
| Contenuto delle conversazioni in Redis | I flussi scadono; Redis è privato e autenticato come oggi; nessun contenuto nei log né nei messaggi dei task | Il test trappola dei log gira su un intero turno |

## Slice

Ogni slice è una pull request di circa 800 righe modificate al massimo. Si usano ovunque
risposte del modello registrate; nessuna slice richiede un modello reale nel cancello delle
pull request.

| # | Slice e obiettivo | Criteri di accettazione e test | Dipende da | Livello |
| --- | --- | --- | --- | --- |
| 1 | Risorsa turno: `agent_turns`, policy, repository, transizioni di stato | Ogni transizione della tabella e nessun'altra; un solo turno in corso per conversazione; la chiave di idempotenza restituisce lo stesso turno. Test su PostgreSQL: letture tra organizzazioni e tra discendenze rifiutate, il login applicativo non può scrivere, due prese in carico concorrenti danno un solo vincitore | 0006 accettata | Security |
| 2 | Registro degli eventi: scrittore, lettore, numeri di sequenza, raggruppamento, scadenza | I delta uniti sono uguali al testo completo (test di proprietà); uno scrittore superato è rifiutato; rilettura dopo un numero; `keelstone.resync` dopo la scadenza e dopo un riavvio di Redis | Nessuna | Substantial |
| 3 | Esecutore sulla coda dedicata, Pydantic AI: presa in carico, lease, principal, budget di tempo, eventi AG-UI, risultato salvato; registrazione su Taskiq, Celery e ARQ | Un turno avviato dal servizio si completa in un worker con i suoi eventi e il suo messaggio; un task duplicato non esegue nulla; l'utilizzo è scritto prima dello stato terminale. Iniezione di guasti: il worker ucciso a metà turno termina come `turn_interrupted` con il testo parziale; ucciso prima del primo evento viene rieseguito una volta | 1, 2 | Security |
| 4 | Recupero e deployment: la scansione periodica, l'arresto ordinato, il worker dei turni in Compose e Kubernetes | Un turno in coda il cui task è andato perso viene inviato di nuovo; un turno mai preso in carico fallisce e il suo avvio è ritirato; un worker fermato durante un deploy finisce il suo turno entro il periodo di grazia. Matrice di rendering sui tre backend | 3 | Substantial |
| 5 | Consegna su WebSocket e arresto: ammissione, `subscribe`, annullamento | Un client che si riconnette a metà turno riceve il resto senza buchi né ripetizioni; due repliche dell'API: il turno parte su una ed è letto sull'altra; una disconnessione non ferma il turno; un arresto addebita le chiamate fatte e salva il testo parziale; la sottoscrizione di un membro sospeso si chiude | 3 | Security |
| 6 | HTTP e SSE per le chiavi API: creazione, eventi con `Last-Event-ID`, stato, annullamento | Una chiave esegue l'agente su SSE e riceve gli stessi eventi del browser (confrontati evento per evento); ambiti e discendenza per route; `Idempotency-Key`; route nel contratto dell'API | 5 | Security |
| 7 | Attese durevoli, Pydantic AI: domande e approvazioni differite, risposte, scadenza | Una domanda posta su una connessione riceve risposta su un'altra, dopo un riavvio del worker; la continuazione è lo stesso turno e un solo avvio di turno; un'attesa scaduta annulla il turno; un membro rimosso nel frattempo non può rispondere | 5 | Substantial |
| 8 | LangGraph e Deep Agents sull'esecutore, con il loro adattatore AG-UI (`ag-ui-langgraph` valutato prima di scrivere un adattatore) | I test delle slice 3 e 5 passano su entrambe le risposte; l'utilizzo di un turno è contato una volta | 3 | Substantial |
| 9 | Checkpointer PostgreSQL e attese per LangGraph e Deep Agents; `MemorySaver` rimosso | Un'approvazione data dopo un riavvio del worker fa proseguire il turno; i checkpoint sono eliminati con il turno; il login applicativo non può leggere lo schema dei checkpoint | 7, 8 | Security |
| 10 | Modulo client della chat e schermata di chat di base | Playwright: un turno arriva token per token; un ricaricamento a metà turno mostra il resto della risposta; un errore mostra un nuovo tentativo. Componenti da `frontend/src/components` con i token del tema | 5 | Substantial |
| 11 | Schermata di chat: domande, approvazioni, arresto, stato di riconnessione; screenshot | Playwright: una domanda con risposta dopo un ricaricamento; un arresto; la connessione persa e ritrovata. `scripts/screenshots.py` aggiunge la chat in inglese e in italiano, tema chiaro e scuro; `docs/assets/showcase.png` mostra un turno di chat con le fonti | 7, 10 | Substantial |
| 12 | Suite di rilascio e documentazione: iniezione di guasti sullo stack di produzione, pagina operativa, riferimento del protocollo, nota di migrazione | Cancello di rilascio, due repliche dell'API e due worker dei turni: un worker ucciso a metà turno, una riconnessione del client, un riavvio di Redis e un riavvio progressivo dell'API terminano ciascuno nello stato documentato. Pagine in italiano e frammenti delle note di rilascio | Tutte | Substantial |

Le slice 1 e 2 procedono in parallelo; 4, 5 e 8 in parallelo dopo la 3; 6, 7 e 10 dopo la 5.

## Domande aperte per il maintainer

1. **Nuovo tentativo automatico dopo un crash.** Raccomandato: rieseguire solo un turno che non
   ha pubblicato alcun evento; altrimenti fallire con un errore ripetibile. L'alternativa, la
   riesecuzione da un checkpoint, esiste solo per LangGraph e ripete le chiamate a strumenti.
2. **Valori di tempo.** Valori predefiniti raccomandati: 300 secondi di esecuzione per turno,
   24 ore per un'attesa (600 secondi oggi), 60 secondi in coda prima di `turn_not_started`,
   15 minuti di conservazione del flusso dopo la fine.
3. **Risposte parziali.** Raccomandato: salvare il testo di un turno fallito o fermato come
   messaggio incompleto. Aggiunge ai messaggi un riferimento facoltativo al turno, che modifica
   la 0001.
4. **Un secondo driver di database.** Il checkpointer di LangGraph richiede psycopg 3 accanto
   ad asyncpg, e tabelle di proprietà della libreria in uno schema chiuso, solo sulle risposte
   LangGraph e Deep Agents. Raccomandato: accettare, per la ragione data in Attese.
5. **Framework sperimentali.** Raccomandato: LangChain e Pydantic Deep ricevono l'esecutore e
   il flusso in una slice successiva del blocco, senza attese durevoli; la chat di progetto di
   Pydantic Deep, legata a un container, resta sulla propria connessione nella 0.2.0 e lo dice.

## Conseguenze

- Un ricaricamento, un cambio di rete, un deploy dell'API o una seconda replica non fanno più
  perdere una risposta. La fa perdere solo la morte del worker che esegue un turno, e termina
  in un errore dichiarato.
- A una domanda si può rispondere ore dopo e da un altro dispositivo, senza tenere occupato un
  worker.
- Un progetto generato esegue un processo in più, il worker dei turni, e Redis diventa
  necessario per la vista dal vivo di una chat, non per il suo risultato.
- Il primo token attraversa una coda: un giro su Redis e una presa in carico. La slice 3 misura
  il tempo al primo evento, e la suite di rilascio conserva la misura.
- Ogni trasporto, il browser, le chiavi API e più avanti i bot di canale, è un sottoscrittore
  dello stesso flusso, quindi un nuovo trasporto non aggiunge codice dell'agente.
- La 0001 guadagna una tabella e un intervallo di migrazioni; la 0002 guadagna la regola di
  conservazione qui sopra; la 0003 guadagna le minacce qui sopra. La roadmap e la mappa
  dell'architettura sono aggiornate quando questa decisione è accettata.
