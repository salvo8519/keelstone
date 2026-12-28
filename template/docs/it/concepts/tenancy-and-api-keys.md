<!-- i18n source: concepts/tenancy-and-api-keys.md source_hash: f0084a553132 -->
# Tenancy e API key

I progetti Keelstone servono più organizzazioni con un solo deploy. Questa pagina spiega come
i loro dati restano separati e come gli altri sistemi ottengono l'accesso.

## Organizzazioni e organizzazione attiva

Ogni utente ha un'organizzazione personale e può appartenere ad altre, con un ruolo: owner,
admin, member o viewer. Il frontend permette di scegliere l'organizzazione attiva; ogni
richiesta la porta nell'header `X-Organization-Id`, e il backend verifica l'appartenenza prima
di usarla. Una richiesta che non ne indica nessuna agisce nell'organizzazione personale
dell'utente: ogni richiesta agisce in una sola organizzazione.

| Ruolo | Nell'organizzazione |
| --- | --- |
| Owner | Tutto ciò che fa un admin, e assegna o trasferisce il ruolo owner. |
| Admin | Gestisce membri e viewer, inviti e API key, e lavora come un member. |
| Member | Apre conversazioni e usa la chat con l'agente, crea progetti e modifica le knowledge base dell'organizzazione. |
| Viewer | Solo lettura ovunque: legge ciò che gli è condiviso e le knowledge base dell'organizzazione, e non scrive nulla. La chat con l'agente rifiuta un viewer all'apertura (codice di chiusura `4003`) e a ogni turno; creare una conversazione, un messaggio, una valutazione, una condivisione o un link, o caricare un file risponde `403` con il codice `READ_ONLY`, anche in una conversazione scritta prima; il database rifiuta le stesse scritture. Un viewer non rinomina, non archivia e non elimina nemmeno le sue conversazioni: la cancellazione dei suoi dati personali passa dalla cancellazione dell'account. |

Il database separa i tenant in base all'appartenenza e all'organizzazione attiva: le richieste
di un utente leggono le righe dell'organizzazione attiva, come membro attivo, e le sue risorse
personali solo quando l'organizzazione attiva è quella personale (vedi sotto). Una transazione
che non lega alcuna organizzazione non legge né le une né le altre. L'organizzazione
attiva decide anche dove vanno i nuovi dati e cosa elencano le schermate. Le API key agiscono
solo per la loro organizzazione.

## Segregazione delle organizzazioni

Le organizzazioni restano separate come le società in un ERP: nulla è condiviso tra
organizzazioni, un utente che appartiene a due organizzazioni è un membro distinto in ciascuna,
e paga sempre l'organizzazione per ciò che vi si fa. Il decision record 0003 del progetto
Keelstone chiama questo principio "organization segregation". Ne discende che:

- Una conversazione di un'organizzazione è letta e scritta solo da membri attivi di
  quell'organizzazione, e solo mentre la richiesta agisce in essa (la sua organizzazione
  attiva). Il suo autore compreso: un membro delle organizzazioni A e B non legge una
  conversazione di A mentre agisce in B, e un membro sospeso o rimosso non legge alcuna
  conversazione di A. Lo impone la sicurezza a livello di riga, per la conversazione e per i
  suoi messaggi, chiamate ai tool e valutazioni.
- Una conversazione si condivide solo con un membro attivo della sua organizzazione. Una
  condivisione con un utente che non lo è non concede nulla, ed è rifiutata quando viene
  creata. Ogni conversazione appartiene a un'organizzazione.
- `GET /api/v1/conversations/shared-with-me` elenca solo le conversazioni condivise con
  l'utente nell'organizzazione attiva. Il WebSocket della chat agisce nell'organizzazione
  indicata quando viene aperto (`organization_id` nell'handshake), e vi crea le sue
  conversazioni. Un handshake che indica un'organizzazione di cui l'utente non è membro viene
  chiuso con il codice 4004 (`Organization not available`), uno in cui l'accesso dell'utente è
  sospeso con il codice 4005 (`Membership suspended`). Un membro rimosso o sospeso dopo
  l'handshake non esegue altri turni in essa (`organization_not_available`,
  `membership_suspended`), e nemmeno un turno in pausa su una domanda dell'agente o su
  un'azione in attesa, quando il client risponde o lo riprende; anche una sessione terminata
  chiude la connessione in quel momento.
- Le risorse personali stanno nell'organizzazione personale dell'utente e si raggiungono solo
  quando la richiesta agisce in essa: le knowledge base personali (con i loro documenti, le
  sorgenti di sincronizzazione e i vettori), gli oggetti personali e i file di chat caricati lì.
  Agendo in un'altra organizzazione l'utente non ne vede nessuna, quindi non fanno da ponte tra
  organizzazioni. Una knowledge base personale si crea solo nell'organizzazione personale
  (altrove `400`).
- Knowledge base, documenti, sorgenti di sincronizzazione e oggetti di un'organizzazione li
  raggiungono i suoi membri attivi mentre è l'organizzazione attiva, e le sue API key.
- Un file di chat (`POST /api/v1/files/upload`) si carica nell'organizzazione attiva: il suo
  contenuto è salvato come oggetto di quell'organizzazione, o come oggetto personale
  nell'organizzazione personale, e finché non è allegato a un messaggio si legge solo lì.
- Un file allegato a un messaggio appartiene dove sta il messaggio: si legge solo attraverso il
  messaggio, quindi un membro sospeso o rimosso dall'organizzazione, compreso chi lo ha
  caricato, non lo legge più. Chi ha caricato un file personale allegato prima di questa regola
  ne legge ancora il contenuto con il messaggio.
- Un file resta con il messaggio a cui è allegato. Chi lo ha caricato lo collega solo finché
  non è allegato a nessun messaggio, e solo a un messaggio di una conversazione in cui può
  scrivere; un file allegato non viene spostato, staccato o cancellato da chi lo ha caricato, e
  segue il suo messaggio. Per riusarlo, l'utente lo carica di nuovo.
- Un progetto della risposta `pydantic_deep` appartiene all'organizzazione in cui è creato. Il
  proprietario e i membri del progetto lo raggiungono solo lì, come membri attivi di
  quell'organizzazione, e solo i membri di quell'organizzazione diventano membri del progetto
  (altrimenti `400`). Un ruolo di progetto non supera mai il ruolo nell'organizzazione: un viewer
  dell'organizzazione non crea progetti ed è al massimo viewer di ogni progetto, anche dei suoi
  (solo lettura: niente chat con l'agente, nessuna modifica, nessun nuovo membro; `403`). Quando
  un'appartenenza finisce (una rimozione, un'uscita, la purge di un account), il membro esce dai
  progetti dell'organizzazione, e ogni progetto che possedeva passa, se dentro c'è qualcun altro,
  all'owner non sospeso più anziano dell'organizzazione con un account attivo (qualcuno che può
  gestirlo), o in sua mancanza al successore dell'organizzazione se è almeno member; altrimenti
  (nessun altro dentro, o nessuno rimasto che possa gestirlo) viene eliminato con le sue
  conversazioni, comprese quelle di chi è stato tolto dal progetto ma è ancora nell'organizzazione. Se viene
  aggiunto di nuovo non ritrova nulla, una sospensione conserva tutto, e due uscite dalla stessa
  organizzazione si decidono una dopo l'altra. Una conversazione di progetto segue il ruolo nel
  progetto (sola lettura per un viewer, nulla senza un ruolo, anche per il suo autore): si continua
  solo nella chat del progetto, che agisce nell'organizzazione indicata all'apertura, continua solo
  una conversazione di quel progetto e controlla il ruolo a ogni turno, quindi a un membro reso
  viewer o tolto mentre la chat è aperta il turno successivo viene rifiutato prima che l'agente
  parta e nulla viene addebitato. L'API risponde `403` alla modifica di un viewer e `404` a chi non
  ha un ruolo, a un progetto sconosciuto o di un'altra organizzazione, anche quando si crea una
  conversazione in un progetto. Una condivisione o un link pubblico di una conversazione di
  progetto funziona solo finché il suo autore ha un ruolo nel progetto: uscire dal progetto, o
  cederlo, elimina quelli che ha creato, e il membro che riceve il progetto conserva i suoi. Il container e il volume di un progetto prendono il nome dal suo id
  (`pd-<id>`, `pd-vol-<id>`), mai scelto da un client.
- Un'organizzazione personale la crea il sistema, una per utente; nessuno rende personale
  un'organizzazione né cambia di chi è.
- Un link pubblico di una conversazione funziona solo finché il suo autore è membro attivo
  dell'organizzazione della conversazione: una sospensione lo ferma, un ripristino lo riattiva.
  Creazione e revoca di un link sono registrate nell'audit (`conversation.link.created`,
  `conversation.link.revoked`), con chi agisce, l'organizzazione e l'indirizzo della richiesta.
  Owner e admin elencano i link dell'organizzazione, una pagina alla volta (`GET /api/v1/orgs/{org_id}/links`, con il
  titolo della conversazione e l'autore, mai i messaggi) e revocano qualsiasi link
  (`DELETE /api/v1/orgs/{org_id}/links/{id}`), anche dalla schermata delle organizzazioni.
- Il token di un link pubblico si mostra una sola volta, al suo autore, nella risposta che lo
  crea (`share_token`). Il database conserva solo il suo hash con chiave (HMAC-SHA256 con
  `SECRET_KEY`, lo schema delle API key), quindi una copia della tabella, un backup o una replica
  non aprono alcun link; l'elenco delle condivisioni e la pagina di un link non lo restituiscono
  mai. La migrazione `k0027` sostituisce con il loro hash i token dei link esistenti, che quindi
  continuano a funzionare; il suo downgrade elimina i link pubblici, da creare di nuovo. Ruotare
  `SECRET_KEY` invalida tutti i link pubblici. L'upgrade va eseguito con la `SECRET_KEY` del
  deploy: con un'altra chiave i link esistenti smettono di funzionare. La migrazione registra nel
  log quanti token ha convertito.
- Quando un'appartenenza finisce, per qualunque via (una rimozione, l'uscita, l'eliminazione di
  un account), le condivisioni con quell'utente e i link pubblici che ha creato
  nell'organizzazione vengono eliminati dal database nella stessa transazione; una
  condivisione in creazione in quel momento blocca l'organizzazione e poi l'appartenenza che
  indica, nell'ordine in cui le bloccano una rimozione e un'eliminazione, quindi la fine la
  attende e la elimina. Se due modifiche dovessero comunque attendersi a vicenda, il database ne
  ferma una e l'API risponde `409` con il codice `DATABASE_CONFLICT`, da ritentare. Una sospensione li conserva: tornano a valere quando viene revocata.
- Un'organizzazione non viene eliminata, né lasciata senza membri, come effetto collaterale: il
  suo ultimo membro non può uscire (`400`, codice `ORGANIZATION_LAST_MEMBER`) e trasferisce la
  proprietà o elimina esplicitamente l'organizzazione. Chi la crea la vede e ne diventa il primo
  owner solo finché non ha mai avuto membri: un creatore rimosso in seguito non può né leggerla
  né aggiungersi di nuovo.

**L'aggiornamento alla regola delle risorse personali non sposta dati tra organizzazioni.** La
migrazione che l'ha introdotta (`k0023`) assegna ogni knowledge base personale esistente, con i
suoi documenti e le sorgenti di sincronizzazione che la alimentano, all'organizzazione personale
del proprietario, ovunque fosse stata creata, e ogni conversazione senza organizzazione
all'organizzazione personale del suo autore: ora ogni conversazione ne ha una. Le conversazioni
conservate di autori eliminati e senza organizzazione non hanno lettori e seguono la regola qui
sotto; se resta un'altra conversazione senza organizzazione, l'aggiornamento si ferma e ne indica
il numero. I file di chat caricati prima restano personali.

**L'aggiornamento a questa regola è irreversibile per alcune righe.** La migrazione che l'ha
introdotta (`k0021`) elimina le condivisioni e i link pubblici che già attraversavano
un'organizzazione, e poi le conversazioni conservate dopo l'eliminazione del loro autore rimaste
senza alcun lettore (`drop_unread_kept_conversations`). Un downgrade non le ripristina: fai un
backup del database prima di aggiornare.

## Sospendere un membro

Una sessione dà accesso a tutte le organizzazioni del suo utente, ed è il client a scegliere
l'organizzazione in cui la sessione nasce: per questo owner e admin di un'organizzazione non
chiudono le sessioni dei membri. Sospendono invece l'accesso di un membro alla propria
organizzazione: `POST /api/v1/orgs/{org_id}/members/{user_id}/suspend`, e `.../resume` per
restituirlo. La schermata dei membri offre entrambe le azioni a chi può usarle.

- Il rifiuto è immediato: ogni richiesta con quell'organizzazione attiva risponde `403` con il
  codice `MEMBERSHIP_SUSPENDED`, la sicurezza a livello di riga non concede a un'appartenenza
  sospesa alcuna riga dell'organizzazione, quindi il turno successivo di una chat aperta in una
  conversazione di quell'organizzazione non trova la conversazione, e un flusso di eventi di
  indicizzazione di quell'organizzazione si chiude entro 30 secondi
  (`STREAM_ACCESS_RECHECK_SECONDS`). Il frontend mantiene l'utente collegato.
- Le altre organizzazioni del membro, compresa quella personale, e le sue sessioni restano
  invariate.
- I ruoli sono quelli della rimozione di un membro: un owner sospende qualsiasi membro, un admin
  membri e viewer; nessuno sospende sé stesso; un owner sospeso non conta come owner, quindi
  l'ultimo owner in vigore non può essere sospeso né rimosso, e la proprietà non si trasferisce
  a un membro sospeso.
- Ogni sospensione e ogni ripristino sono registrati nell'audit (`member.suspended`,
  `member.resumed`) con l'autore, il membro, l'organizzazione e l'indirizzo della richiesta. Un
  membro sospeso può comunque lasciare l'organizzazione.
- Le API key appartengono all'organizzazione, non al membro che le ha create: restano attive
  quando il loro autore viene sospeso o rimosso, così i sistemi che servono continuano a
  funzionare. Le risposte di una sospensione e di una rimozione elencano le chiavi create dal
  membro che ancora autenticano (`api_keys`), e la schermata dei membri le mostra, a owner e
  admin, con l'azione che revoca ciascuna.

## Isolamento nel database

È il database stesso a imporre la separazione, così un filtro dimenticato nel codice non può
esporre le righe di un altro tenant.

**Due login.** `POSTGRES_USER` è proprietario delle tabelle ed esegue le migrazioni. Le
richieste usano un secondo login, `POSTGRES_APP_USER`, creato dalle migrazioni: non possiede le
tabelle, non può aggirare la row level security e agisce tramite un ruolo ristretto.

**Chi agisce, in ogni transazione.** L'autenticazione stabilisce il principal della richiesta,
e ogni transazione del login applicativo lo scrive in impostazioni locali alla transazione:

| Principal | Impostato da | Vede |
| --- | --- | --- |
| Utente | un JWT o una sessione | le proprie righe, quelle delle sue organizzazioni, le persone con cui condivide un'organizzazione |
| Organizzazione | l'organizzazione attiva, dopo la verifica dell'appartenenza | dove vengono scritti i nuovi dati, e l'unica organizzazione le cui righe la richiesta raggiunge; le risorse personali solo quando è l'organizzazione personale dell'utente |
| Servizio | una API key | i dati della sua organizzazione, non le conversazioni private dei membri; non può gestire le chiavi |
| Nessuno | nessuna autenticazione | niente: le policy falliscono in modo chiuso |

**Policy per tabella e comando.** I punti principali:

- una conversazione è privata del suo autore, salvo condivisione, solo con membri attivi della
  sua organizzazione, e si raggiunge solo nella sua organizzazione; owner e admin di
  un'organizzazione vedono gli aggregati (uso dei tool, valutazioni), mai le chat dei membri; un
  viewer non scrive in nessuna conversazione, qualunque cosa conceda una condivisione;
- i ruoli sono verificati anche nel database: solo owner e admin gestiscono API key, membri e
  inviti; un admin gestisce solo membri e viewer, il ruolo owner lo assegna un owner, e chi
  crea un'organizzazione ne diventa owner una sola volta; un'appartenenza sospesa non conta;
- i viewer leggono le knowledge base, i documenti e le sorgenti di sincronizzazione di
  un'organizzazione; owner, admin e membri li modificano. Un documento si scrive solo con una
  knowledge base che l'utente può modificare, nella collezione di quella knowledge base,
  qualunque organizzazione indichi la riga;
- i documenti e le sorgenti di sincronizzazione di una knowledge base si leggono con la
  knowledge base, non con l'organizzazione registrata sulla riga: quelli di una knowledge base
  personale restano al suo proprietario, anche se un caricamento registra l'organizzazione
  attiva. Una sorgente di sincronizzazione alimenta solo una knowledge base che il suo autore
  può modificare;
- ciò che una riga concede non può essere riscritto dal login applicativo: i privilegi di
  colonna mantengono come sono stati creati il ruolo e il flag di amministratore di un utente,
  l'autore, l'organizzazione e il flag di demo pubblica di una conversazione, e l'autore di una
  condivisione. Né una riga può essere creata con ciò che concede solo il sistema: una
  conversazione non nasce come demo pubblica, una knowledge base come predefinita, un oggetto
  archiviato come migrazione di storage in corso;
- le tabelle sono aperte al login applicativo una alla volta, con le loro policy: una tabella
  creata in seguito da una migrazione resta chiusa finché una migrazione non la segrega. Lo
  store pgvector crea la tabella di ogni collezione con la sua policy (vedi Knowledge base e
  vettori). Solo il login proprietario crea oggetti nello schema: il privilegio CREATE è revocato
  a ogni altro ruolo, senza contare sul default di PostgreSQL 15;
- l'audit log è in sola aggiunta per l'applicazione: una voce indica il proprio autore e
  l'applicazione non può leggerla, modificarla o cancellarla.

**Sessioni di sistema.** Il lavoro che non ha ancora un utente o attraversa più tenant usa il
login proprietario tramite `system_session(reason)`, e ogni uso è registrato con la sua
motivazione sul logger `app.db.system`: accesso, registrazione e ricerche per token,
l'amministrazione della piattaforma (dopo la verifica dell'admin, con il suo nome), la riga di
comando e i worker in background. I worker agiscono su più organizzazioni per costruzione,
quindi il loro codice filtra in modo esplicito.

**Test.** Le policy sono elencate in `app/db/tenancy.py`. Un test fallisce quando una tabella non
è coperta da una policy né chiusa con una motivazione, così una nuova tabella non può essere
dimenticata. I test di attacco girano su un PostgreSQL reale con il login applicativo: nessun
principal, un altro utente, un'altra organizzazione, un membro contro i dati di un owner,
scritture falsificate e una API key.

**Limiti.** Il principal è impostato dall'applicazione sulla propria connessione. Un'SQL
injection nel login applicativo potrebbe cambiare quelle impostazioni e agire come qualcun
altro; la difesa è quella che il codice già segue (SQLAlchemy con parametri vincolati, nessuna
SQL costruita dall'input). Un contesto firmato dall'applicazione e verificato nel database
eliminerebbe questo limite ed è un possibile passo futuro.

## Knowledge base e vettori

Una knowledge base è personale (solo il proprietario, nella sua organizzazione personale), di
un'organizzazione (i suoi membri, in quell'organizzazione) o
dell'applicazione (tutti gli utenti). Chi legge una knowledge base non è chi la modifica: una
personale la modifica il proprietario, una di un'organizzazione i suoi owner, admin e membri,
e quelle dell'applicazione solo gli amministratori della piattaforma, attraverso la sessione di
sistema, perché ogni tenant le legge. Una collezione appartiene a una sola knowledge base (un
indice univoco), e le colonne che ne decidono il tenant (scope, organizzazione, proprietario,
collezione) non possono essere modificate dal login applicativo.

Una ricerca supera due barriere:

1. **Quali collezioni.** Una ricerca raggiunge solo le collezioni delle knowledge base che
   l'utente vede nell'organizzazione attiva; a qualsiasi altro nome risponde che non esiste.
   L'agente risolve le sue collezioni sul server a partire dalla conversazione, mai dal modello
   o dal client, e scarta un'organizzazione di cui l'utente non è più membro.
2. **Quali vettori.** Ogni vettore porta il tenant della sua knowledge base (`user:<id>`,
   `org:<id>` o `app`) e ogni ricerca dichiara i tenant del suo lettore (`user:<id>` solo
   nell'organizzazione personale del lettore): un filtro in Qdrant
   (un indice di tenant, il pattern di multitenancy di Qdrant), una clausola `WHERE` in
   pgvector. Una ricerca senza lettore non restituisce nulla. Solo la riga di comando, per
   l'amministrazione, può cercare in tutti i tenant.

Qdrant non ha row level security, quindi queste due barriere sono tutto ciò che ha. Con
pgvector il confine è il database, come per ogni altra lettura di dati di un tenant:

- ogni collezione è una tabella (`vectors_<collezione>`) che il login proprietario crea con la
  row level security e una policy: il login applicativo legge un vettore solo se il suo tenant è
  uno che il principal che agisce può leggere, con la regola delle knowledge base (una personale
  nell'organizzazione personale del proprietario, una di un'organizzazione ai suoi membri in
  vigore e alle sue chiavi con `knowledge:read`, quelle dell'applicazione a ogni principal
  autenticato). Non scrive alcun vettore. Lo store verifica la policy della tabella a ogni
  creazione, quindi una collezione eliminata e ricreata da un altro processo la riceve di nuovo;
  una tabella con il nome di una collezione che il login proprietario non possiede è rifiutata,
  mai aperta;
- una ricerca di una richiesta o di un turno dell'agente legge attraverso il login applicativo,
  con il principal della richiesta o del segmento del turno. Un filtro falsificato o dimenticato
  dall'applicazione non la allarga, e un agente il cui segmento è finito non legge nulla;
- ingestione ed eliminazione girano nei worker e nel lavoro di sistema con il login
  proprietario, dopo che l'applicazione ha verificato il diritto di modificare la knowledge base;
- tre letture restano sul login proprietario per scelta, e non sono ricerche di un tenant: la
  riga di comando (tutti i tenant, nessuno che agisce), le route dell'amministrazione della
  piattaforma sotto `/rag` (statistiche delle collezioni ed elenchi dei documenti, dopo il
  controllo di amministratore) e l'elenco delle collezioni (solo i nomi delle tabelle, nessun
  vettore), che l'agente legge in ogni turno che cerca in tutte le sue collezioni;
- una migrazione mette sotto la stessa policy le collezioni create prima di questa regola.

Eliminare un documento ne elimina i vettori, ed eliminare una knowledge base ne elimina i
documenti e la collezione: il contenuto eliminato non è più recuperabile. Un documento
eliminato mentre è in ingestione non ha ancora vettori; il worker rimuove i vettori che ha
scritto quando trova il documento eliminato. La sincronizzazione
locale (`POST /rag/sync/local`) legge solo dentro `RAG_LOCAL_SYNC_ROOT` e alimenta solo le
knowledge base dell'applicazione; senza questa impostazione è rifiutata in staging e
produzione.

## API key

Un'organizzazione può creare chiavi per altri sistemi. Owner e amministratori le gestiscono
nella pagina API keys o su `/api/v1/api-keys`.

| Proprietà | Come funziona |
| --- | --- |
| Formato | `key_` e 12 caratteri (il prefisso, mostrato nell'interfaccia) seguiti da un segreto |
| Conservazione | Solo un HMAC del segreto con la `SECRET_KEY` del server; il token è mostrato una volta |
| Scope | Ogni chiave ha un insieme di scope (sotto); una route aperta alle chiavi ne richiede uno, anche nel database |
| Scadenza | 7, 30, 60 o 90 giorni, una data personalizzata entro 3650 giorni, o nessuna dove l'organizzazione non fissa una durata massima |
| Durata massima | Facoltativa, per organizzazione (90, 180 o 365 giorni, o un numero personalizzato da 1 a 3650); limita la scadenza delle chiavi create e ruotate da quel momento |
| Rotazione | Una chiave sostitutiva con gli stessi scope e la stessa discendenza, con la stessa durata di prima o una nuova scadenza; la vecchia funziona per la sovrapposizione scelta (nessuna, 1 ora, 24 ore, 7 giorni, o un numero di ore personalizzato fino a 7 giorni) |
| Promemoria | Con l'e-mail, owner e amministratori in carica con un indirizzo verificato sono avvisati 7 giorni e 1 giorno prima che una chiave scada, con un'e-mail al giorno che elenca le chiavi; gli avvisi su un'organizzazione vanno solo a un indirizzo che il titolare ha confermato, perché chiunque può registrare un indirizzo |
| Revoca | Immediata |
| Limiti | Le richieste sono limitate per chiave e per organizzazione |
| Audit | Creazione, rotazione e revoca sono registrate con il membro che ha agito; un uso rifiutato con la chiave come autore |
| Consumi | Le chiamate al modello di una chiave sono contate per la sua organizzazione, con la chiave su ogni riga |

Una richiesta autenticata da una chiave agisce come principal di servizio dell'organizzazione
della chiave, sotto row level security come una richiesta di un utente, con gli scope della
chiave nella transazione. Una chiave appartiene alla sua organizzazione, non al membro che l'ha
creata: continua a funzionare quando quel membro è sospeso, rimosso, diventa viewer o lascia
l'organizzazione. Sospensione, rimozione e cambio di ruolo elencano le chiavi create dal membro, e
l'elenco delle chiavi dice per ciascuna se il creatore è ancora un membro attivo
(`creator_in_force`), perché un owner o un amministratore decida. Quando chi ha creato chiavi
ancora valide lascia l'organizzazione di sua iniziativa, o viene declassato sotto il ruolo di
amministratore, gli owner e gli amministratori attivi, tranne il membro che ha fatto la modifica,
ricevono un'email con l'elenco delle chiavi (con l'email abilitata, attraverso la outbox
transazionale, entro un minuto), al massimo una al giorno per creatore e tipo di modifica; l'email
dice se al momento dell'invio il creatore è ancora membro, e non parte se nel frattempo le chiavi
sono state revocate o sono scadute, se il creatore gestisce di nuovo l'organizzazione o se il
destinatario non la gestisce più. Un avviso non inviato per uno di questi motivi torna dovuto se
la stessa modifica si ripete nello stesso giorno. I suoi diritti sono i suoi scope, mai di più. Un'eccezione: finché la
cancellazione dell'account del creatore è programmata, la chiave è sospesa; un annullamento la
riattiva, la cancellazione definitiva la elimina.

Le chiavi di una stessa organizzazione sono isolate tra loro: una chiave legge, elenca e scrive
solo le conversazioni della sua integrazione, quindi la chiave dell'integrazione HR non vede
quelle della contabilità. L'integrazione è la discendenza della chiave (`api_keys.lineage_id`):
una nuova chiave ne inizia una propria, e una rotazione la passa alla sostituta, così ogni chiave
della discendenza, prima e dopo una rotazione e chiunque l'abbia fatta, condivide le stesse
conversazioni (`conversations.api_key_lineage_id`; `conversations.api_key_id` conserva la chiave
che ha creato ciascuna). Una chiave continua solo una discendenza della propria organizzazione. Le
persone dell'organizzazione, owner e amministratori compresi, non leggono alcuna conversazione di
una chiave, così come i membri non leggono le conversazioni private degli altri. Ruotare una
chiave dà al nuovo segreto l'intera storia di quell'integrazione: la rotazione, registrata
nell'audit come `rotated` con il membro che l'ha fatta, è il modo in cui un owner o un
amministratore raggiunge le conversazioni di una chiave. Quando viene eliminata l'ultima chiave
di una discendenza (la cancellazione definitiva del suo creatore), le sue conversazioni vengono
eliminate con essa ([ciclo di vita dei dati](data-lifecycle.md)). Una credenziale di workload non
è una chiave e le rotte delle conversazioni la rifiutano (403).
`GET /api/v1/api-keys/introspect` restituisce gli scope concessi alla chiave (`granted_scopes`) e
quelli con cui agisce (`scopes`, con quelli che implicano).

### Rotazione, durata massima e promemoria

Una rotazione rinnova la chiave: la sostitutiva ha la durata della chiave che sostituisce,
contata dalla rotazione (una chiave di 90 giorni ruotata è una nuova chiave di 90 giorni; una
chiave senza scadenza resta senza), così un'integrazione che ruota in tempo non si ferma mai.
L'owner o l'amministratore può invece dare alla sostitutiva una nuova scadenza, come per una
chiave nuova: la route di rotazione rinnova quando il corpo non contiene `expires_at`, e applica
quella indicata altrimenti (null per nessuna). La vecchia chiave continua a funzionare per la
sovrapposizione scelta, una delle scelte predefinite di `ROTATION_GRACE_CHOICES` in
`app/core/api_keys.py` o un numero intero di minuti fino a `MAX_ROTATION_GRACE` (l'interfaccia lo
chiede in ore): nessuna per una chiave compromessa, altrimenti quanto basta ai sistemi che la
usano per passare alla nuova. La route di rotazione rifiuta un valore fuori da questi limiti
(`422`). La finestra di rotazione indica la scadenza che avrà la sostitutiva
(`renewed_expires_at` nell'elenco delle chiavi per la stessa durata) e avverte che senza
sovrapposizione i sistemi che usano la chiave si fermano subito.

L'interfaccia propone i periodi come GitHub e GitLab: scelte predefinite e un valore
personalizzato, con la data risultante e il limite in vigore sotto il campo. Ogni scelta e ogni
limite sono definiti una sola volta in `app/core/api_keys.py` e restituiti da
`GET /api/v1/api-keys/policy`; l'interfaccia non contiene durate. Una scadenza richiesta, alla
creazione o alla rotazione, deve essere nel futuro ed entro `MAX_KEY_LIFETIME_DAYS` (3650 giorni);
altrimenti l'API risponde `422` (`400` dal servizio per un altro chiamante). Una scadenza
successiva alla durata massima dell'organizzazione non viene rifiutata: viene limitata alla durata
massima, l'unica regola di creazione e rotazione. La risposta di una creazione o di una
rotazione indica la scadenza assegnata (`expires_at`), quella richiesta (`requested_expires_at`;
per una rotazione che mantiene la durata, quella rinnovata) e se la durata massima l'ha limitata
(`expires_at_capped`), così un client sa che la sua richiesta è stata accorciata; le voci di audit
`api_key.created` e `api_key.rotated` registrano gli stessi tre valori (`expires_at`,
`requested_expires_at`, `capped`). L'interfaccia non propone una data successiva. Una data
personalizzata significa valida fino a quel giorno compreso: la chiave scade alla fine del giorno
locale scelto, e il campo lo dice ("valida fino al"). La sovrapposizione e la durata massima sono
numeri interi: una stringa, un decimale o un booleano vengono rifiutati (`422`).

Il database applica le stesse regole a una scrittura che non passa dall'API, fatta con il login
applicativo (un owner o un amministratore in SQL), con la migrazione `k0026`:

- il vincolo di `organizations.api_key_max_age_days` accetta da `MIN_MAX_AGE_DAYS` a
  `MAX_KEY_LIFETIME_DAYS`, ricavati dalle costanti, e nessuna chiave scade all'infinito;
- la scadenza e l'ora di creazione di una chiave sono bloccate una volta emessa (`FROZEN_COLUMNS`
  in `app/db/tenancy.py`), e il login applicativo non cancella chiavi (nessun privilegio né
  regola `DELETE` su `api_keys`), quindi una chiave non si può prolungare, privare della
  scadenza, né cancellare e reinserire senza;
- una chiave inserita da una persona è creata adesso (`created_at` fissato dal database) e deve
  scadere nel futuro, entro `MAX_KEY_LIFETIME_DAYS` ed entro la durata massima della sua
  organizzazione, con un minuto di tolleranza sull'orologio (`ISSUE_CLOCK_TOLERANCE`;
  `KEY_ISSUE_TRIGGER`);
- una volta impostato, `revoked_at` resta o si anticipa soltanto, per ogni login
  (`KEY_REVOCATION_TRIGGER`): nessuno annulla la revoca di una chiave.

Una chiave termina con la revoca, un aggiornamento; le chiavi si cancellano solo con la loro
organizzazione o con l'eliminazione definitiva di chi le ha create, in sessioni di sistema. Il
login di sistema, proprietario delle tabelle e che esegue le migrazioni, non è vincolato dalle
colonne bloccate né dal controllo all'emissione (crea e ripristina chiavi); una rotazione emette
una chiave nuova. La voce di audit
`api_key.rotated` registra la scadenza della sostitutiva (`expires_at`) e quella della chiave che
sostituisce (`previous_expires_at`).

Un owner o un amministratore può fissare una durata massima per le chiavi dell'organizzazione,
una delle scelte di `MAX_AGE_CHOICES_DAYS` o un numero intero di giorni da `MIN_MAX_AGE_DAYS` (1)
a `MAX_KEY_LIFETIME_DAYS` (`PUT /api/v1/api-keys/policy`, registrato nell'audit come `api_key.policy_changed`, confermato
nell'interfaccia prima del salvataggio). Come per la gestione dei membri, un amministratore può
solo restringerla (fissarne una dove non c'è, o abbassarla); solo un owner la alza o la toglie, e
altrimenti un amministratore riceve `403`. Il database applica la stessa regola
(`KEY_MAX_AGE_TRIGGER` in `app/db/tenancy.py`), e la regola di aggiornamento di `organizations`
ammette solo owner e amministratori che agiscono in quella organizzazione. Una chiave creata o
ruotata da quel momento scade non oltre la sua creazione più la durata massima: una chiave
chiesta senza scadenza, o con una scadenza successiva, riceve la durata massima. Una chiave
emessa prima mantiene la sua scadenza, quindi fissare una durata massima non ferma mai
un'integrazione che funziona; la chiave viene limitata alla rotazione successiva.
`GET /api/v1/api-keys/policy` restituisce la durata massima, le scelte e i limiti di ogni periodo
(`grace_minutes_choices`, `max_grace_minutes`, `expiry_days_choices`, `default_expiry_days`,
`max_age_days_choices`, `min_max_age_days`, `max_key_lifetime_days`) ed `expiry_warning_days`: l'interfaccia legge lì le sue scelte ed evidenzia le chiavi
che scadono entro quel numero di giorni.

Con l'e-mail, il task giornaliero di retention (`retention_task`, alle 04:15 sullo scheduler del
backend dei task) scrive nell'outbox transazionale i promemoria delle chiavi che raggiungono una
soglia di `EXPIRY_REMINDER_DAYS` (7 giorni e 1 giorno): un'e-mail per ogni owner o amministratore
attivo con membership in vigore, che elenca le chiavi di tutte le organizzazioni che gestisce, con
l'organizzazione e la scadenza di ciascuna. Una chiave riceve un promemoria per soglia: la chiave
registra l'ultima soglia di cui sono stati avvisati i suoi gestori
(`api_keys.expiry_reminder_days`), quindi i promemoria non dipendono da quanto a lungo l'outbox
conserva i suoi eventi (`OUTBOX_RETENTION_DAYS`). Una chiave che rientra in entrambe le soglie
riceve solo la più vicina. Una chiave revocata o ruotata non ne riceve, e nemmeno una chiave il cui
creatore ha la cancellazione dell'account programmata, perché non autentica. Al momento dell'invio
una chiave viene esclusa se nel frattempo è stata revocata, ruotata o è scaduta, se è stata
programmata la cancellazione del suo creatore o se il destinatario non gestisce più la sua
organizzazione; un'e-mail senza più chiavi viene scartata. L'elenco delle chiavi mostra l'età di ogni chiave e quando scade.

### Scope

`Scope` in `app/core/api_keys.py` è l'unico elenco. Lo leggono le route, la row level security,
gli strumenti dell'agente, l'API di creazione delle chiavi (`GET /api/v1/api-keys/scopes`) e i
test.

| Scope | Route | Database |
| --- | --- | --- |
| `conversations:read` | `GET /conversations`, `GET /conversations/{id}`, `GET /conversations/{id}/messages` | Legge le conversazioni della discendenza della chiave: quelle che ha creato e quelle delle chiavi che ha sostituito o che l'hanno sostituita |
| `conversations:write` | `POST /conversations`, `POST /conversations/{id}/messages`; implica `conversations:read` | Le crea e le scrive |
| `knowledge:read` | `GET /kb`, `GET /kb/{id}`, `GET /kb/{id}/documents`, `POST /rag/search` | Legge le knowledge base dell'organizzazione e dell'applicazione, i loro documenti e gli oggetti archiviati dei documenti dell'organizzazione |
| `knowledge:write` | `POST /kb/{id}/documents`; implica `knowledge:read` | Carica documenti nelle knowledge base dell'organizzazione e ne scrive gli oggetti archiviati; non modifica né elimina mai un documento caricato, non ne sostituisce mai uno (`replace` è ignorato per una chiave), non modifica mai una knowledge base, non raggiunge mai un allegato di chat |
| `agent:run` | Riservato all'endpoint dell'agente per le API key | Nessuno |

Negato per impostazione predefinita: una route senza dipendenza di scope rifiuta ogni chiave
(401), una chiave senza lo scope riceve 403 con gli scope mancanti in `details`, e una chiave che
indica un'altra organizzazione in `X-Organization-Id` riceve 404. Una richiesta invia una chiave
o una sessione, non entrambe. Nessuna chiave legge le sorgenti di sincronizzazione della sua
organizzazione, che contengono le credenziali delle integrazioni, né la riga della sua
organizzazione o i suoi membri. Un client, persona o chiave, aggiunge solo messaggi utente: i
messaggi dell'assistente e di sistema, il modello, il conteggio dei token e il ragionamento li
scrive il server.

Un turno dell'agente eseguito con una chiave riceve solo gli strumenti che i suoi scope
consentono (`TOOL_SCOPES`): `search_documents` richiede `knowledge:read`, e uno strumento che
nessuno scope nomina (ricerca web, lettura di pagine, esecuzione di codice, i file di Pydantic
Deep) non è offerto. Il turno di una persona non è filtrato. Ogni factory dell'agente riceve il
principal dei suoi turni (`PERSON` o `KeyScopes`) come argomento obbligatorio; LangChain,
LangGraph e Deep Agents rifiutano il turno di una chiave (403) finché non filtrano i loro
strumenti.

Per aprire una route alle chiavi se ne dichiara lo scope una volta, con una delle dipendenze del
chiamante; la route serve allora persone e chiavi allo stesso modo, e legge l'organizzazione dal
chiamante:

```python
from app.api.deps import ReadsKnowledge


@router.get("/things")
async def list_things(caller: ReadsKnowledge) -> Any:
    return await service.list(user_id=caller.user_id, organization_id=caller.organization_id)
```

Una route solo per chiavi usa `require_api_scopes`. Un nuovo scope si aggiunge a `Scope` e a
`SCOPES` insieme, con una descrizione mostrata nell'interfaccia, e alle regole di
`app/db/tenancy.py` che apre (`key_holds`), in una migrazione.
