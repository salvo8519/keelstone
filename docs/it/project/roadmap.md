---
source: project/roadmap.md
source_hash: 4865e08da423
---
# Roadmap

Questa pagina descrive a che punto è Keelstone, le regole architetturali che seguono i prossimi
rilasci e il lavoro pianificato per il rilascio 0.2.0. Viene rivista all'inizio di ogni rilascio.

## A che punto è la 0.1.0

Le fondamenta ci sono e sono verificate: isolamento dei tenant garantito dalla row-level
security di PostgreSQL, API key governate, contratto API versionato e controllato in CI, sessioni
a rotazione con rilevamento del riuso, inglese e italiano, aggiornamenti con Copier e manifesti
Kubernetes.

Il prodotto sopra le fondamenta non è ancora completo:

- Il livello agentico e il retrieval hanno API complete, ma il frontend non ha schermate di
  chat né di documenti.
- Le API key sono governate ma non aprono ancora le rotte di business, quindi il sistema di un
  cliente non può integrarsi con esse.
- Le sessioni non hanno un registro né una durata massima assoluta.
- Log e trace non riportano il tenant, la sessione o la conversazione, e il consumo del modello
  non è misurato per tenant.
- Un'ingestione di documenti fallita risulta completata.

Il rilascio 0.2.0 chiude questa distanza prima di aggiungere ampiezza.

## Modello di interazione

Una piattaforma che serve sia persone in chat sia sistemi gestionali offre tre corsie di
interazione, ognuna con il suo contratto. La scelta dipende da quanto dura il lavoro, da chi sta
aspettando e da cosa succede se la connessione cade.

| Corsia | Quando | Contratto | Esempi |
| --- | --- | --- | --- |
| Richiesta e risposta | Lavoro breve, con durata che non cresce con l'input (circa 2 secondi al 99° percentile) | `200` o `201` con il risultato, timeout dichiarato | Anagrafiche, letture, cambi di ruolo |
| Lavoro asincrono | Lavoro lungo o proporzionale all'input, batch, tutto ciò che deve sopravvivere a un riavvio | `202 Accepted` con l'indirizzo di una risorsa lavoro, stato interrogabile, notifica a fine lavoro | Import da ERP, ingestione di molti documenti, reindicizzazione, export |
| Flusso interattivo | Una persona aspetta e legge mentre il sistema produce | Eventi tipizzati, il primo entro poche centinaia di millisecondi | Turni di chat, passaggi tra agenti |

La logica di business sta una sola volta, nel livello dei servizi. La corsia è solo il modo in
cui quella logica viene esposta: lo stesso import gira in modo sincrono per dieci righe e come
lavoro per diecimila, con una sola implementazione.

### Lavori asincroni

Il progetto segue i pattern per le operazioni di lunga durata di Google AIP-151 e delle linee
guida REST di Microsoft.

- **Una risorsa lavoro in PostgreSQL**, sotto row-level security: tipo, stato (`queued`,
  `running`, `succeeded`, `failed`, `partially_succeeded`, `cancelled`), avanzamento, il
  principal che l'ha avviato (utente o API key), l'identificativo di trace e un riepilogo degli
  errori. PostgreSQL è la fonte di verità; la coda dei task è il trasporto, alimentata
  dall'outbox esistente, quindi un lavoro accettato non si perde mai tra la risposta e la coda.
- **Invio idempotente**: `POST` con `Idempotency-Key` obbligatoria. Un invio ripetuto
  restituisce lo stesso lavoro.
- **Input grandi fuori dalla richiesta**: il client carica un file (NDJSON o CSV) sull'object
  storage tramite un URL firmato e avvia un lavoro che lo referenzia.
- **Esito per riga**: un lotto di diecimila righe con dodici errori termina come
  `partially_succeeded`, con le dodici righe disponibili per la correzione.
- **Elaborazione a blocchi con checkpoint**: un worker che si ferma riprende dall'ultimo blocco
  confermato.
- **Equità tra tenant**: un limite di concorrenza per organizzazione e classi di coda separate
  per il lavoro interattivo e per il batch.
- **Notifica**: un webhook firmato a fine lavoro, consegnato tramite l'outbox; uno stream di
  stato via SSE per le interfacce; il polling come ripiego. I lavori si possono annullare.
- **Conservazione**: risultati e righe d'errore scadono dopo un periodo configurabile.

### Chat e passaggi tra agenti

- **Un turno è durevole, la sua risposta è un flusso.** Il decision record
  [0006](decisions/0006-durable-agent-turns.md) separa le due cose. Il turno è una riga in
  PostgreSQL, ammessa in una sola transazione con il suo prompt e la sua quota, ed eseguita da
  un worker dei turni dedicato, indipendente dal backend di task. Ciò che la persona legge resta
  un flusso di eventi, token per token. Un ricaricamento, un cambio di rete o un riavvio
  dell'API non fanno quindi perdere alcuna risposta; un turno il cui worker muore termina in un
  errore dichiarato, con il testo parziale conservato, e non viene mai eseguito una seconda
  volta.
- **I passaggi avvengono nello stesso processo, dentro il worker dei turni.** Dentro un turno,
  l'agente principale delega a un agente specialista come se chiamasse un tool: lo specialista
  gira nello stesso processo e nello stesso segmento del turno, e i suoi eventi sono aggiunti al
  flusso del turno con la stessa sequenza. La coda sta davanti al turno, mai tra gli agenti. Una
  coda tra agenti metterebbe una presa in carico, con la sua latenza, prima di ogni delega, e
  dividerebbe una risposta su più flussi, ciascuno con il proprio proprietario e la propria
  sequenza, che la ripresa per numero di sequenza non può seguire. Il consumo di token si somma
  sul turno, quindi la misurazione per tenant resta esatta. Gli specialisti indipendenti girano
  in parallelo, e nessuno sopravvive al proprio segmento.
- **Un protocollo di eventi, due trasporti.** Gli eventi sono AG-UI (decision record 0002),
  scritti dal worker dei turni su un Redis
  Stream per turno; un segmento di un turno è una run AG-UI. Il WebSocket serve il browser, che
  ha bisogno di un canale di ritorno (stop, risposte alle domande di chiarimento, decisioni sui
  tool); i Server-Sent Events servono le integrazioni con API key, perché sono una normale
  richiesta HTTP che attraversa i proxy aziendali. Entrambi sono sottoscrittori dello stesso
  flusso, quindi qualunque replica dell'API serve qualunque turno.
- **Un budget di tempo per turno.** Limita il tempo di esecuzione sommato sui segmenti di un
  turno; l'attesa della persona non conta. Un tool che può superarlo avvia un lavoro asincrono
  e restituisce il suo identificativo; la chat mostra l'avanzamento e il risultato quando
  arriva.
- **Flussi ripristinabili.** Gli eventi di un turno hanno un numero di sequenza, quindi un client
  che si riconnette riprende dall'ultimo evento ricevuto, con `Last-Event-ID` su SSE e un frame
  `subscribe` su WebSocket. A un client che non può riprendere viene detto di ricaricare la
  conversazione.
- **Domande e approvazioni non tengono occupato nulla.** Una domanda di chiarimento o
  l'approvazione di un tool chiudono il segmento e ne salvano lo stato. Nessun worker e nessuna
  connessione restano impegnati, la risposta può arrivare ore dopo da un altro dispositivo, e un
  nuovo prompt sostituisce una domanda dimenticata.
- **I flussi lunghi sono lavori, non chat.** I flussi che durano ore o attendono
  un'approvazione umana conservano il loro stato nel database e riprendono.

### Adattatori di integrazione

Il template non include adattatori per singoli prodotti ERP. Include il telaio su cui un
progetto ne scrive uno:

- **Un contratto del connettore**: capacità dichiarate (lettura, scrittura, eventi),
  autenticazione, paginazione, mappatura dei campi verso il modello interno e limiti di frequenza
  del sistema remoto.
- **Ogni sincronizzazione gira come lavoro**, e ne eredita idempotenza, esito per riga, ripresa,
  equità e notifica.
- **Credenziali cifrate per organizzazione** con le chiavi a rotazione esistenti; chiamate in
  uscita protette dal DNS rebinding.
- **Un connettore CSV e REST generico** con i suoi test, come implementazione di riferimento.
- **Un solo meccanismo**: le sorgenti di sincronizzazione delle basi di conoscenza diventano
  connettori dello stesso tipo.

## Rilascio 0.2.0

Obiettivo: la promessa del template è visibile e mantenuta. Un cliente accede, carica documenti
in una base di conoscenza, chatta con l'agente, collega un sistema gestionale con una API key, e
l'operatore vede costi ed errori per cliente.

| Blocco | Contenuto | Dipende da | Dimensione |
| --- | --- | --- | --- |
| A. Correzioni e decisioni di progetto ([#68](https://github.com/salvo8519/keelstone/issues/68)) | Stato di errore reale per le ingestioni fallite, con test dei percorsi d'errore; numero reale di chunk; OCR e reranker cablati o rimossi; nessun testo di eccezione inviato ai client; timeout sulle domande di chiarimento; rimozione dei residui upstream inutilizzati; guida ai connettori allineata al codice; controlli di tipo nella matrice del template. Un avvio reale dei container. Decisioni scritte prima del codice: il modello dati delle nuove tabelle con intervalli di migrazione riservati per blocco, il protocollo di eventi (proprio o AG-UI) e il threat model del rilascio. Un insieme di valutazione di base per il retrieval (hit rate, recall e mean reciprocal rank a k). Correzioni di sicurezza emerse dall'analisi della concorrenza: clonazione delle sorgenti di sincronizzazione tra organizzazioni, protezione SSRF con indirizzo fissato, suffissi delle collection di 12 byte. Lo stack Compose avviato in CI; workflow GitHub analizzati con zizmor | Nessuno | S-M |
| B. Identità operativa ([#69](https://github.com/salvo8519/keelstone/issues/69)) | Tenant, utente, sessione e conversazione su ogni riga di log e span; identificativi di turno sul WebSocket; contesto di trace propagato ai worker; span GenAI sul percorso OpenTelemetry; un registro delle sessioni in PostgreSQL con Redis come cache, durata assoluta e di inattività, elenco e revoca per dispositivo; consumo di token misurato per tenant, indipendente dal billing, con conservazione e partizionamento degli eventi d'uso; quote e budget per organizzazione | A | M-L |
| C. Integrazioni: API, lavori, adattatori ([#70](https://github.com/salvo8519/keelstone/issues/70)) | API key sulle rotte di conversazioni, basi di conoscenza e retrieval; tool dell'agente autorizzati in base agli scope della chiave chiamante; la risorsa lavoro generica; webhook firmati in uscita; il contratto del connettore con un connettore di riferimento; rate limit su letture e upload; il contratto API enterprise: problem details dichiarati nell'OpenAPI, errori di validazione uniformi, un catalogo dei codici d'errore, header `Deprecation` e `Sunset` con una policy scritta, un changelog delle API, ETag, header `RateLimit`, un solo formato di paginazione | A | L |
| D. Shell applicativa ([#71](https://github.com/salvo8519/keelstone/issues/71)) | Componenti riusabili, costruiti quando li richiedono le schermate di basi di conoscenza e chat: una tabella dati con ordinamento, filtri, selezione e azioni massive; un pannello di dettaglio; breadcrumb; una command palette; una sidebar raggruppata per modulo; una dashboard con indicatori; un centro notifiche per i lavori asincroni. Gestione completa di membri e inviti. Conformità WCAG 2.2 AA verificata con axe nei test end-to-end | A | M-L |
| E. Basi di conoscenza ([#72](https://github.com/salvo8519/keelstone/issues/72)) | Impostazioni di parsing e chunking per base di conoscenza, registrate su ogni documento; reindicizzazione come lavoro; anteprima dei chunk prima dell'embedding; ricerca ibrida vera; limite di dimensione per il chunking per titoli; schermate per basi di conoscenza, upload e stato dell'ingestione. Ogni modifica al retrieval misurata sull'insieme di valutazione; fedeltà delle risposte aggiunta all'insieme, misurata da un modello giudice (spostata da A: costa chiamate al modello e non è deterministica, e conta quando cambia il retrieval) | A, D, lavori di C | M-L |
| F. Chat ([#73](https://github.com/salvo8519/keelstone/issues/73)) | Schermate di chat portate dal template upstream; turni durevoli eseguiti da un worker dei turni dedicato (decision record 0006, sedici slice); passaggi tra agenti nello stesso processo, dentro il worker dei turni; un protocollo di eventi su WebSocket e SSE; un endpoint SSE per l'agente con API key; un budget di tempo per turno; flussi ripristinabili; domande e approvazioni che sopravvivono a un riavvio; citazioni strutturate, domande di chiarimento e scelta del modello. Test con risposte del modello registrate e una piccola suite con un modello reale | B, C, D, E | L |
| G. Cancello di rilascio ([#74](https://github.com/salvo8519/keelstone/issues/74)) | Un uso reale della piattaforma come utente; test end-to-end estesi a chat, documenti e lavori; CI verde sui progetti generati; README e documentazione aggiornati | Tutti | S |

```mermaid
flowchart LR
  A[A. Correzioni e decisioni] --> B[B. Identità operativa]
  A --> C[C. Integrazioni]
  A --> D[D. Shell applicativa]
  A --> E[E. Basi di conoscenza]
  D --> E
  C --> E
  C --> F[F. Chat]
  D --> F
  E --> F
  B --> F
  B --> G[G. Cancello di rilascio]
  F --> G
```

A viene per primo: è piccolo, rimuove difetti che altrimenti resterebbero sotto le nuove
schermate e fissa le decisioni che i blocchi paralleli condividono. B, C e D procedono poi in
parallelo, perché toccano aree diverse. La prima fetta visibile arriva presto: D, E e F partono
con una fetta sottile (un upload in una base di conoscenza e una chat di base, portati
dall'upstream) che arriva su `main` subito dopo A; i blocchi poi la approfondiscono. G chiude il
rilascio.

## Rimandato alla 0.3.0

- Identità enterprise: autenticazione a più fattori, single sign-on per organizzazione con
  dominio obbligatorio, SCIM, un key ring per i segreti, claim `aud` e `iss`.
- Un audit trail completo che i clienti possono interrogare ed esportare.
- Operazioni: un chart Helm, il frontend e un job di migrazione su Kubernetes, scalabilità,
  backup e ripristino, immagini pubblicate.
- Capacità agentiche upstream (memoria, MCP, ricerca web), una alla volta, ciascuna con i suoi
  test.
- Milvus, TypeScript 7, guardrail e valutazione degli agenti.

## Come la roadmap resta aggiornata

La roadmap viene rivista rispetto al mercato con una cadenza fissa, così registra dove Keelstone
deve essere avanti e non descrive mai un mercato che si è spostato.

- **Revisione mensile**, il primo giorno del mese: cambiamenti dei due template upstream rispetto
  ai commit di `PROVENANCE.md`, analisi dei template comparabili e di ciò che si aspettano i
  clienti enterprise, e una valutazione con punteggio da sette punti di vista (ingegneria del
  software, architettura dei dati, architettura AI, ingegneria AI, uso di business, esperienza
  utente, sicurezza e operations). Il risultato è una issue, "Roadmap review YYYY-MM", con
  etichetta `roadmap-review`, con rilievi e proposte. Le correzioni di sicurezza upstream vengono
  prima di tutto.
- **Decisione del maintainer**: le proposte accettate diventano task nelle issue dei blocchi,
  cambi di milestone o nuove decisioni di progetto; questa pagina cambia nella stessa pull
  request.
- **Pianificazione del rilascio**: all'inizio di ogni rilascio l'ultima revisione è l'input del
  milestone, insieme a un'analisi completa della concorrenza.

Ultima revisione: 2026-12-19.

## Come viene realizzata la roadmap

Il blocco è l'unità di pianificazione; la fetta verticale è l'unità di consegna. Le scelte di
progetto condivise si registrano prima, come [decisioni di progetto](https://salvo8519.github.io/keelstone/project/decisions/) (in inglese).

- Ogni blocco è una issue nel milestone del rilascio, con obiettivo, criteri di accettazione,
  elenco dei task, decisioni sui dati e threat model, scritti prima del codice.
- Ogni pull request è una fetta completa e utilizzabile di circa 800 righe modificate al
  massimo, esclusi file generati, file di lock e traduzioni. Si unisce non appena è verde,
  quindi un ramo vive per una fetta, non per un blocco. Le prime pull request di un blocco fanno
  riferimento alla issue, l'ultima la chiude.
- Dentro una fetta, ogni task è un commit con test locali mirati. Il cancello locale gira prima
  della pull request; la revisione gira una volta per pull request, secondo il livello di rischio
  di `AGENTS.md`.
- Le fette di livello Security restano piccole e separate dalle altre.
- I blocchi paralleli usano gli intervalli di migrazione riservati nel blocco A.
