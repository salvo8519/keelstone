---
source: concepts/data-lifecycle.md
source_hash: 8c6bb67b3886
---
# Ciclo di vita dei dati: eliminare un account o un'organizzazione

Un account viene eliminato in due fasi: una richiesta, che ha effetto subito, e una
cancellazione definitiva, che rimuove i dati dopo un periodo di tolleranza. L'utente e un
amministratore della piattaforma seguono lo stesso percorso (`app/services/account_deletion.py`),
quindi il risultato non dipende da chi ha chiesto.

Un'organizzazione viene eliminata subito dal suo proprietario, con tutto ciò che le appartiene
([sotto](#eliminare-unorganizzazione)). La cancellazione definitiva di un account elimina le
organizzazioni di cui l'utente è l'ultimo membro con lo stesso percorso, così i dati di
un'organizzazione se ne vanno con lei in qualunque modo venga eliminata.

## La richiesta

`DELETE /api/v1/users/me` (l'utente) e `DELETE /api/v1/admin/users/{id}` o
`DELETE /api/v1/users/{id}` (un amministratore della piattaforma) rispondono `202 Accepted` con
l'ora della richiesta e l'ora da cui parte la cancellazione definitiva. Chi chiede dimostra di
nuovo la propria identità, con le regole di una modifica al proprio account: la password attuale
se l'account ne ha una, altrimenti un accesso negli ultimi 5 minuti; i tentativi contano sullo
stesso limite per utente. In una sola transazione:

- l'account viene disattivato e la sua versione di sessione aumenta, quindi ogni sessione
  termina, su ogni dispositivo; il browser che ha chiesto viene disconnesso;
- `deletion_requested_at` registra la richiesta;
- gli inviti in attesa inviati dall'utente vengono eliminati;
- un avviso viene scritto nell'[outbox transazionale](outbox.md) e inviato all'indirizzo
  dell'account: indica la data dell'eliminazione e che un amministratore può annullarla;
- una voce di audit registra chi ha chiesto.

Viene salvato tutto o niente: la route non risponde mai con un successo se l'eliminazione non
è programmata. Una seconda richiesta restituisce la programmazione in vigore.

La richiesta viene rifiutata con `409 Conflict`, con il motivo in `details.reason`:

| Motivo | Quando | Che cosa fare |
| --- | --- | --- |
| `administrator` | L'account è di un amministratore della piattaforma | Prima rimuovere il ruolo |
| `account_inactive` | L'account è disattivato | Prima riattivarlo: un annullamento riattiva l'account, e non deve annullare la disattivazione decisa da un amministratore |
| `ownership_transfer_required` | L'utente è l'unico proprietario di organizzazioni con altri membri (`details.organizations`) | Prima trasferirne la proprietà |

Durante il periodo di tolleranza ogni modo di accedere viene rifiutato con il motivo
`deletion_scheduled`: password, link di accesso, single sign-on (la pagina di accesso mostra il
motivo) e il rinnovo di una sessione. Vengono rifiutate anche le chiavi API create dall'utente.
Un account disattivato senza eliminazione programmata mantiene il motivo `account_disabled`.

Un amministratore della piattaforma annulla la richiesta con
`DELETE /api/v1/admin/users/{id}/deletion` (l'elenco degli utenti mostra lo stato programmato e
offre l'azione): l'account torna attivo, le sue chiavi API tornano a funzionare e l'utente accede
come prima. L'annullamento viene registrato nell'audit ed è l'unico modo per tornare indietro:
modificare l'account per renderlo attivo viene rifiutato (409, con l'indirizzo
dell'annullamento in `details.cancel`), e un account reso attivo in altro modo non accede né
viene cancellato finché la richiesta resta in vigore. L'annullamento è possibile finché non
inizia la cancellazione definitiva dell'account (`users.purge_started_at`, registrato e salvato
prima che la cancellazione definitiva riscriva qualcosa): da quel momento viene rifiutato (409,
`purge_started`), così l'account non torna mai con una parte della sua storia di audit
pseudonimizzata. L'annullamento non richiede una nuova
autenticazione: va nella direzione sicura, e viene registrato nell'audit. Nessuno può
impersonare un account con l'eliminazione programmata (409).

## La cancellazione definitiva

Un job pianificato del worker (ogni ora, allo stesso modo con Taskiq, Celery e ARQ) cancella gli
account il cui periodo di tolleranza è trascorso, a lotti, ciascun account in una propria
transazione. Le voci di audit dell'account vengono pseudonimizzate per prime, una pagina per
transazione, così una storia lunga non rende mai una transazione più lunga del job:
un'esecuzione che esaurisce il tempo si ferma lì, e la successiva riprende da dove si era
fermata. La ricerca delle voci che riguardano l'account legge solo indici (l'autore, il
destinatario e un indice GIN sulle stringhe dei dettagli fino a 256 byte; un valore più lungo
viene confrontato direttamente sui dettagli), così il suo tempo dipende dalle voci che riguardano
l'account, non dalla dimensione del registro di audit. La migrazione `k0015_audit_subject_search`
costruisce gli indici senza bloccare la scrittura delle voci di audit. La ricerca e la
pseudonimizzazione confrontano senza distinzione di maiuscole tramite il `lower()` del database,
così concordano su ogni indirizzo; come ogni indice su `lower()`, l'indice GIN richiede un
`REINDEX` dopo un aggiornamento della libreria di collation del sistema operativo. Un errore lascia l'account intatto (le voci di audit già pseudonimizzate restano tali)
e l'esecuzione successiva riprova; un'esecuzione interrotta (un crash, un deploy) perde solo la
transazione in corso. Le organizzazioni dell'account vengono bloccate all'inizio della sua
transazione, così le cancellazioni di due membri della stessa organizzazione decidono una dopo
l'altra chi altro ne è proprietario e se vi resta qualcuno. I vettori
delle basi di conoscenza e dei documenti eliminati vengono cancellati dal worker dopo il commit,
tramite eventi dell'outbox scritti nella transazione della cancellazione definitiva, e ritentati
finché l'archivio vettoriale non risponde: un rollback non cancella alcun vettore, e una
collezione o un documento che nel frattempo una base di conoscenza o un documento usa di nuovo
non viene toccato. I file degli
avatar vengono rimossi prima del commit; rimuoverli di nuovo non ha effetti.

Un'organizzazione di cui l'utente è ancora l'unico proprietario mentre ha altri membri (li ha
acquisiti durante il periodo di tolleranza) passa a un altro membro: prima uno non sospeso, attivo e
senza eliminazione programmata, poi l'admin, il member e il viewer più anziani, in quest'ordine. Il passaggio viene registrato nell'audit, con lo pseudonimo
dell'utente come autore.

Poi le appartenenze dell'account finiscono per la strada di ogni fine di appartenenza (una
rimozione, un'uscita): ogni progetto della risposta `pydantic_deep` che l'utente possiede in
un'organizzazione che resta passa, se dentro c'è qualcun altro, all'owner non sospeso più
anziano di quell'organizzazione con un account attivo (dopo il passaggio dell'organizzazione
descritto sopra), o in sua mancanza al suo successore (prima un membro attivo e disponibile, poi
l'owner, l'admin, il member, il viewer più anziano) se è almeno member, registrato nell'audit con
lo pseudonimo dell'utente; le conversazioni degli
altri membri restano. Un progetto in cui non c'è nessun altro, o che nessuno rimasto può gestire,
viene eliminato con le sue conversazioni, comprese quelle di chi è stato tolto dal progetto ma è ancora nell'organizzazione,
e il suo workspace viene rimosso dal worker. Lo svuotamento degli account (`seed --clear`) chiude
le loro appartenenze per la stessa strada. L'eliminazione di un account non
elimina mai da sola un progetto (`projects.owner_id` è `RESTRICT`).

| Dati | Che cosa fa la cancellazione definitiva |
| --- | --- |
| L'account, le sue appartenenze, preferenze, comandi slash, valutazioni | Eliminati |
| Organizzazione personale, e ogni organizzazione di cui l'utente è l'unico membro | Eliminata con tutti i suoi dati, come dal suo proprietario ([sotto](#eliminare-unorganizzazione)) |
| Conversazioni private | Eliminate |
| Conversazioni condivise con altri membri di un'organizzazione che resta | Mantenute senza autore, mostrate come di un utente eliminato (`author_deleted`); i link creati dall'utente vengono rimossi |
| File allegati nella chat | Eliminati; i messaggi restano senza l'allegato |
| Basi di conoscenza personali | Eliminate con documenti e vettori |
| Basi di conoscenza e documenti delle organizzazioni che restano | Mantenuti |
| Chiavi API create dall'utente | Eliminate; le conversazioni dell'integrazione di una chiave (la sua discendenza) restano alle chiavi di quella discendenza che rimangono, e vengono eliminate con l'ultima |
| Inviti inviati dall'utente | Quelli in attesa eliminati (alla richiesta); gli altri mantenuti senza chi ha invitato |
| Inviti ricevuti dall'utente | Quelli in attesa eliminati; gli altri mantenuti, con l'indirizzo sostituito dallo pseudonimo dell'utente (anche quelli accettati con un indirizzo precedente) |
| Organizzazioni create dall'utente che restano | Mantenute senza chi le ha create |
| Progetti che l'utente possiede in organizzazioni che restano | Passati al successore dell'organizzazione se dentro c'è qualcun altro; altrimenti eliminati con le loro conversazioni |
| Registro di audit | Mantenuto e pseudonimizzato (sotto) |
| Eventi dell'outbox dell'utente | Eliminati, compresi quelli conclusi e abbandonati, tranne l'avviso dell'eliminazione ancora in attesa, che viene comunque inviato |
| Avatar | Eliminato |
| Byte di file e documenti eliminati | Rimossi dalla pulizia giornaliera dello storage |
| Token di rinnovo e contatori in Redis | Scadono da soli; la versione di sessione aumentata li rifiuta già |

Una conversazione mantenuta senza autore non ha utente, come una conversazione di una chiave
API. Non lo diventa mai: la regola del database che dà a una chiave API le conversazioni della
sua discendenza (`conversation_access` in `app/db/tenancy.py`) esclude quelle il cui autore è
stato eliminato, e nessuna chiave API può crearne una. Solo i membri con cui era
condivisa continuano a leggerla. Quando l'ultimo di loro non c'è più (cancellato a sua volta,
uscito dall'organizzazione, rimosso, o ha rinunciato alla condivisione), la conversazione viene
eliminata nella stessa transazione.

Le conversazioni di una chiave API appartengono alla sua discendenza: la chiave che le ha create e
ogni chiave che l'ha sostituita con una rotazione. Quando viene eliminata l'ultima chiave di una
discendenza, con la cancellazione definitiva del suo creatore o con la sua organizzazione, nessuno
potrebbe più raggiungere le sue conversazioni: vengono eliminate nella stessa transazione, con i
loro messaggi (`KEY_LINEAGE_END_TRIGGER`). Conservare dati che nessuno può leggere ne
allungherebbe solo la conservazione. Una chiave revocata o scaduta non viene eliminata: quando
nessuna chiave di una discendenza è più utilizzabile (tutte revocate o scadute), le sue
conversazioni vengono conservate per `INTEGRATION_CONVERSATION_RETENTION_DAYS` dalla fine della sua ultima
chiave, poi il task giornaliero di conservazione le elimina ([sotto](#conservazione)).

## Eliminare un'organizzazione {#eliminare-unorganizzazione}

`DELETE /api/v1/orgs/{id}` elimina un'organizzazione di team subito e per sempre, e risponde
`204 No Content` solo quando la sua riga non c'è più. Solo un proprietario può eliminarla, e
dimostra di nuovo la propria identità, con le regole dell'eliminazione di un account: la
password attuale nel corpo (`{"current_password": ...}`) se l'account ne ha una, altrimenti un
accesso negli ultimi 5 minuti. Una sessione da sola (un cookie rubato, un computer lasciato
sbloccato) non basta, e nemmeno l'impersonificazione del proprietario da parte di un
amministratore: non porta l'ora di accesso del proprietario. I tentativi contano sullo stesso
limite per utente di ogni nuova autenticazione (`reauth`). La richiesta viene rifiutata, e nulla
viene eliminato:

| Risposta | Quando |
| --- | --- |
| `400 Bad Request` | La password attuale manca o è errata; oppure l'organizzazione è personale, e se ne va con il suo account |
| `401 Unauthorized` | L'account del proprietario è stato disattivato o messo in cancellazione nel frattempo (`details.reason`) |
| `403 Forbidden` | L'utente è un membro, ma non un proprietario; oppure un account senza password ha effettuato l'accesso più di 5 minuti fa (`recent_sign_in_required`: accedere di nuovo) |
| `404 Not Found` | L'organizzazione non esiste, o l'utente non ne è membro |
| `429 Too Many Requests` | Troppi tentativi di nuova autenticazione |

L'eliminazione avviene in una sessione di sistema dichiarata
(`app/services/organization_deletion.py`), in un ordine fisso, e viene confermata per intero o
per niente. La sicurezza a livello di riga non permette di farlo nella sessione della richiesta:
una volta eliminate le appartenenze, nasconde l'organizzazione alla richiesta. Un utente che non
ne è membro viene rifiutato prima di qualsiasi blocco, così non può far attendere
l'organizzazione. I blocchi seguono l'ordine della cancellazione definitiva di un account: prima l'account del proprietario (una
cancellazione definitiva o una disattivazione in corso viene attesa, e rifiuta l'eliminazione),
poi l'organizzazione (la cancellazione definitiva di uno dei suoi membri attende; una
conversazione creata in quel momento viene eliminata con lei o rifiutata), poi l'appartenenza
del proprietario (un cambio di ruolo in corso viene atteso e visto). Anche ogni modifica delle
appartenenze (uscita, rimozione di un membro, cambio di ruolo, trasferimento della proprietà)
blocca l'organizzazione prima delle righe delle appartenenze, così la modifica e l'eliminazione
non si attendono mai a vicenda in un ciclo.

| Dati | Cosa fa l'eliminazione |
| --- | --- |
| Conversazioni dell'organizzazione | Eliminate, con messaggi, condivisioni e allegati: quelle di ogni membro, private o condivise, quelle degli ex membri, quelle delle sue chiavi API e quelle mantenute dopo l'eliminazione di un membro |
| Basi di conoscenza dell'organizzazione, e i suoi documenti fuori da una base di conoscenza | Eliminati; i vettori vengono eliminati dal worker dopo il commit, tramite l'[outbox](outbox.md): quelli di ogni documento, e la collezione di ogni base di conoscenza salvo che un documento fuori da qualsiasi base di conoscenza la usi ancora |
| Basi di conoscenza personali dei membri | Mantenute: appartengono al membro, qualunque organizzazione fosse attiva quando sono state create |
| Appartenenze, inviti, chiavi API, integrazioni | Eliminati |
| File dell'organizzazione (oggetti archiviati) | Eliminati; i byte vengono rimossi dalla pulizia giornaliera dell'archivio |
| Avatar | Eliminato dal worker dopo il commit, tramite l'outbox, e ritentato finché l'archivio non risponde; un'eliminazione fallita lo conserva |
| Progetti dell'organizzazione (risposta `pydantic_deep`) | Eliminati con le loro conversazioni; i loro workspace (container e volume) vengono rimossi dal worker dopo il commit, tramite l'outbox |
| Registro di audit | Mantenuto; una voce in più (`organization.deleted`) registra chi ha eliminato l'organizzazione e il suo nome |

La regola è quella della cancellazione definitiva di un account: ciò che appartiene a
un'organizzazione se ne va con lei. La conversazione di un membro vive in un'organizzazione
(l'elenco delle conversazioni è quello dell'organizzazione attiva), quindi se ne va con
l'organizzazione anche quando il suo autore resta: le conversazioni private dei membri
all'interno dell'organizzazione vengono eliminate con lei. Conversazioni, basi di conoscenza e documenti
fanno riferimento alla loro organizzazione con `ON DELETE SET NULL`; eliminare la sola riga li
lascerebbe senza organizzazione, leggibili da nessuno e conservati senza limite. L'eliminazione
viene verificata: se la riga non viene eliminata, la transazione fallisce e nulla viene
confermato.

## Pseudonimi

Il registro di audit viene mantenuto, così la traccia di ciò che è accaduto resta verificabile.
L'utente viene sostituito da un solo pseudonimo per persona: un UUID derivato con HMAC-SHA256
dall'id dell'account con la chiave `AUDIT_PSEUDONYM_KEY`. La stessa persona riceve sempre lo
stesso pseudonimo, quindi le sue voci restano collegate tra loro; senza la chiave lo pseudonimo
non può essere ricondotto all'account.

- In ogni voce, l'utente come autore o come destinatario, e ogni valore dei dettagli che sia
  l'id o l'indirizzo dell'utente, diventano lo pseudonimo. I valori sono confrontati per intero,
  l'indirizzo senza distinguere maiuscole e minuscole: l'indirizzo di un'altra persona che
  contiene quello dell'utente resta com'è.
- Nelle voci che riguardano l'utente (come autore o destinatario), i valori delle chiavi
  personali dei dettagli (`full_name`, `email`, `target_email`, `new_email`, `previous_email`)
  diventano lo pseudonimo qualunque sia il valore: non viene conservata la storia degli
  indirizzi di un account, quindi un indirizzo precedente si riconosce dalla sua chiave.
- L'indirizzo IP delle azioni dell'utente viene rimosso. Si mantiene l'indirizzo di un
  amministratore che agisce sull'utente, o che agisce come l'utente tramite un'impersonificazione.

Un testo libero che cita un indirizzo non viene riscritto; l'applicazione non ne scrive.

`AUDIT_PSEUDONYM_KEY` è un segreto di deploy come `SECRET_KEY`: obbligatorio in staging e in
produzione, di almeno 32 caratteri. Non va ruotato: una chiave nuova dà alla stessa persona un
nuovo pseudonimo, e le voci prima e dopo il cambio non sono più collegate.

## Impostazioni e operatività

| Impostazione | Predefinito | Significato |
| --- | --- | --- |
| `ACCOUNT_DELETION_GRACE_DAYS` | `30` | Giorni tra la richiesta e la cancellazione definitiva (da 0 a 365) |
| `AUDIT_PSEUDONYM_KEY` | valore segnaposto, rifiutato nei deploy | Chiave degli pseudonimi |

Con `ACCOUNT_DELETION_GRACE_DAYS=0` la richiesta chiede al worker la cancellazione definitiva
appena è salvata (al meglio delle possibilità); quando il broker non accetta il job, la
pianificazione oraria cancella l'account. L'avviso viene comunque inviato: la cancellazione
definitiva mantiene l'avviso dell'eliminazione ancora in attesa.

La cancellazione definitiva richiede un worker attivo con il suo scheduler (`make dev` li
avvia). Il log indica un account cancellato solo con il suo pseudonimo (`account_purged`).

## Conservazione dell'uso dei token e delle sessioni {#conservazione}

Ogni tabella che cresce con l'uso ha un'impostazione di conservazione e un task giornaliero che la
applica (`retention_task`, alle 04:15 sullo scheduler del backend dei task).

L'uso dei token registra una riga per ogni chiamata al modello di un turno dell'agente in
`usage_events`: l'organizzazione, l'utente (o la chiave API), la conversazione, il turno, il
provider, il modello e i token di input, di output e in cache dichiarati dal provider. Nessun
prompt, risposta o documento viene memorizzato. La tabella è partizionata per mese (UTC); il task
crea in anticipo la partizione del mese successivo ed elimina una partizione quando tutto il suo
mese è più vecchio di `USAGE_RETENTION_MONTHS`, quindi un evento è conservato almeno per quel
periodo e meno di un mese in più. `usage_daily` contiene i totali per organizzazione, giorno,
provider e modello; il task elimina i giorni più vecchi del periodo di conservazione.
L'uso è conteggiato per l'azienda: l'organizzazione in cui opera la connessione della chat
(indicata con `?organization_id=` sul WebSocket dell'agente, altrimenti l'organizzazione
personale dell'utente), con l'utente su ogni riga e l'amministratore in `actor_user_id` quando un
amministratore impersona l'utente. Le organizzazioni sono separate come le aziende di un ERP: una
conversazione appartiene a una sola organizzazione e si prosegue solo da quella. Una nuova
conversazione viene creata nell'organizzazione attiva, e una conversazione di prima delle
organizzazioni viene assegnata a quella del suo primo turno. Una conversazione di un'altra
organizzazione viene rifiutata prima che il modello giri: se l'utente può proseguirla in
quell'organizzazione, l'errore (`conversation_in_other_organization`) la indica perché il client
possa passarvi; altrimenti è l'errore di una conversazione che non esiste
(`conversation_not_available`). Una conversazione condivisa in modifica con un membro di un'altra
organizzazione non si può proseguire da quell'altra organizzazione.
Una chiamata viene scritta appena termina. Una chiamata per cui il provider non ha dichiarato i
conteggi, o che l'utente ha interrotto durante lo streaming, viene registrata con token stimati da
ciò che è stato inviato e ricevuto (quattro caratteri per token, una costante per allegato secondo
il tipo, le istruzioni e le definizioni degli strumenti) e marcata `estimated`; `usage_daily`
conta queste chiamate in `estimated_calls`. Un turno la cui conversazione non è stata salvata non
esegue il modello, quindi nessun uso resta non registrato. Sono misurate le chiamate al modello
dei turni di chat dell'agente, con i loro subagenti e i riassunti della loro cronologia, e ogni
chiamata di embedding. Un embedding dentro un turno (una ricerca dell'agente) è uso del turno.
Fuori da un turno è uso dell'organizzazione per cui si lavora, senza turno: l'ingestion e la
sincronizzazione di una knowledge base le paga l'organizzazione della knowledge base (una
personale l'organizzazione personale), chiunque le avvii, riga di comando e sincronizzazione
locale comprese, una richiesta di ricerca l'organizzazione in cui la richiesta agisce. I token
degli embedding contano nel budget mensile e nei suoi avvisi; non avviano turni, quindi i turni
giornalieri non cambiano. Esaurito il budget in vigore, una richiesta di ricerca e un nuovo
caricamento, retry o sincronizzazione di una knowledge base di quell'organizzazione sono
rifiutati con `429` e il codice `BUDGET_EXHAUSTED`, con il momento in cui il budget si rinnova
(`resets_at`), e lo scheduler non avvia sue sincronizzazioni; un'ingestion già in coda termina,
una sincronizzazione già in corso si ferma prima del file successivo (`sync_budget_exhausted` nel
suo log) e la sincronizzazione successiva elabora i file rimanenti (un file già indicizzato con lo
stesso contenuto non viene ricalcolato, come in ogni sincronizzazione in modalità `new_only`), e
una ricerca dell'agente segue le regole del suo turno. Le ricerche di una persona sono limitate
per organizzazione (`rag_search`). OpenAI, OpenRouter e Voyage AI riportano i token di ogni
chiamata; la Gemini API, un server compatibile che non invia l'uso e un conteggio pari a zero per
un testo sono stimati dai caratteri inviati e marcati `estimated`. Un embedding senza
un'organizzazione a cui addebitarlo è rifiutato prima di chiamare il provider e registrato nei log
(`usage_unattributed_call`, `usage_unattributed_work`). Sono lavoro della piattaforma solo le
knowledge base dell'applicazione (scope `app`) e i comandi che non hanno come destinazione la
knowledge base di un'organizzazione (una ricerca o una valutazione su tutti i tenant): i loro
embedding vengono eseguiti e non sono uso di alcuna organizzazione. Una scrittura dell'uso che
fallisce è registrata come `usage_record_failed` e l'uso va perso: va monitorata con un allarme.
Una partizione predefinita conserva le righe di un mese la
cui partizione manca (lo scheduler era fermo); il task le sposta nel loro mese e registra
`usage_default_partition_rows`, e la readiness probe riporta i mesi di partizioni pronte in
anticipo (`usage_partitions`). Ogni istruzione del task attende un lock al massimo due secondi e
viene ritentata all'esecuzione successiva, così non blocca mai la registrazione dell'uso. Una sola
esecuzione alla volta detiene un lease su una riga (`retention_runs`), che funziona anche dietro un
connection pooler in modalità transaction; il lease di un'esecuzione interrotta termina dopo
un'ora. La readiness probe riporta la conservazione (`retention`, non critica): i mesi di uso oltre
il periodo di conservazione ancora presenti e i passi dell'ultima esecuzione falliti, ciascuno
registrato anche come `retention_step_failed`.
L'uso è
scritto solo dalla piattaforma e letto dagli owner e dagli admin della sua organizzazione. Quando
un utente, una chiave API o una conversazione vengono eliminati, il loro uso resta senza
quell'identificativo; quando viene eliminata un'organizzazione, il suo uso viene eliminato con
essa.

Owner e admin leggono l'uso dell'organizzazione attiva nella schermata Consumi e su
`GET /api/v1/usage/summary`, `/usage/days`, `/usage/users` e `/usage/conversations`: i totali di
un periodo di giorni (UTC, estremi inclusi; per impostazione predefinita gli ultimi 30 giorni, al
massimo un anno, con fine non oltre domani e inizio non prima del giorno più vecchio conservato)
e, una pagina di al massimo 50 righe alla volta, la loro ripartizione per giorno
e modello, per persona o chiave API e per conversazione, dalla più grande. Ogni riga mostra a
parte le chiamate con token stimati (`estimated_calls`). Una persona è indicata per nome e
indirizzo email solo finché è membro dell'organizzazione: un ex membro compare con il suo
identificativo. Una conversazione è indicata per titolo solo se chi legge può aprirla; altrimenti
il suo uso compare senza titolo (l'amministrazione della piattaforma vede tutti i titoli). Membri, viewer, membri sospesi, altre organizzazioni e chiavi API
non leggono nulla. L'amministrazione della piattaforma legge qualsiasi organizzazione su
`/api/v1/admin/usage/{organization_id}/...`.

Il registro delle sessioni conserva una sessione terminata (uscita, revocata, scaduta o inattiva
oltre la sua durata) per `SESSION_RETENTION_DAYS` dalla fine, poi il task la elimina. Lo stesso
task elimina le conversazioni di una discendenza di chiavi API nessuna delle cui chiavi è stata
utilizzabile per `INTEGRATION_CONVERSATION_RETENTION_DAYS`.

Un turno dell'agente non tiene contenuto una volta terminato: le sue opzioni, le domande e lo
stato salvato sono eliminati quando si completa, fallisce o viene annullato, e la sua risposta è
un messaggio della conversazione. La riga che resta (stato, codice di errore, orari) è conservata
per `AGENT_TURN_RETENTION_DAYS` dalla fine del turno, poi il task la elimina; i messaggi restano.
Un turno è eliminato prima insieme alla sua conversazione. L'eliminazione di un'organizzazione o
la purga di un account annulla i suoi turni non terminati, nella stessa transazione: i turni di
un account purgato su una conversazione che resta restano senza la persona, come i suoi
messaggi. Gli eventi di un turno che i client leggono dal vivo sono in Redis e scadono 15 minuti
dopo che il turno termina o attende l'utente; dopo un'eliminazione il worker li rimuove subito,
tramite l'outbox (`turns.remove_keys`). Le chiavi di un'organizzazione sono trovate con `SCAN`
dal suo prefisso: su un Redis Cluster una scansione legge un solo nodo, quindi il client del
worker deve essere un client cluster; fino ad allora le chiavi di un'organizzazione eliminata
sugli altri nodi spariscono alla scadenza.

| Impostazione | Predefinito | Significato |
| --- | --- | --- |
| `USAGE_RETENTION_MONTHS` | `13` | Mesi di conservazione dell'uso dei token (da 1 a 120) |
| `SESSION_RETENTION_DAYS` | `30` | Giorni di conservazione di una sessione terminata (da 1 a 3650) |
| `INTEGRATION_CONVERSATION_RETENTION_DAYS` | `30` | Giorni di conservazione delle conversazioni di una discendenza di chiavi API quando nessuna sua chiave è più utilizzabile (da 1 a 3650) |
| `AGENT_TURN_RETENTION_DAYS` | `30` | Giorni di conservazione di un turno dell'agente terminato; i suoi messaggi restano (da 1 a 3650) |

## Budget e quote {#budgets}

Ogni organizzazione ha un budget mensile di token per i suoi turni con l'agente (token di input e di
output, con i token in cache compresi nell'input) e un numero di turni che ogni persona può
avviare al giorno, perché una sola persona non consumi il budget di tutti. Owner e admin li
impostano nella schermata Consumi e su `GET` e `PUT /api/v1/usage/limits` (registrato nell'audit
come `usage.limits_changed`); un valore vuoto è il predefinito della piattaforma
(`USAGE_MONTHLY_BUDGET`, `USAGE_DAILY_TURNS_PER_USER`). Possono alzare entrambi sopra il
predefinito fino al tetto fissato dall'operatore della piattaforma (`USAGE_MONTHLY_BUDGET_CAP`,
`USAGE_DAILY_TURNS_PER_USER_CAP`; senza tetto, il massimo tecnico): un valore più alto è rifiutato
con 422, la risposta di `GET /usage/limits` indica il tetto come valore massimo accettato, e un
valore salvato prima che il tetto fosse abbassato è ricondotto al tetto. I limiti tecnici sono
verificati dall'API e dal database. Mesi e giorni sono mesi e giorni di calendario in UTC.

La risposta di `GET /usage/limits` indica i token usati nel mese, la quota del budget, la soglia di
avviso più alta raggiunta e il momento in cui il budget si rinnova (`budget_resets_at`): la
schermata Consumi avvisa dall'80% e al 100%, e mostra quel momento nel fuso orario di chi legge.
Al 100% un nuovo turno è rifiutato prima che il modello sia eseguito, con il codice
`budget_exhausted`, e non lascia conversazione, prompt o avvio del turno; riparte appena un owner o un admin aumenta il budget. Una persona
che ha avviato i turni consentiti per oggi riceve `turn_quota_exhausted`, e così una API key la
cui lineage (la chiave e quelle che la sostituiscono per rotazione) ha avviato oggi
`USAGE_DAILY_TURNS_PER_LINEAGE` turni. Entrambi i rifiuti
riportano `resets_at`, il momento in cui il limite si rinnova in ISO 8601 (UTC), che il client
mostra nell'ora locale, e il loro messaggio indica quel momento in UTC. Un turno già in corso
quando il budget si esaurisce arriva alla fine, e le sue risposte alle domande dell'agente e le
sue riprese dopo un'approvazione non vengono rifiutate.

La quota conta i turni quando partono. L'ammissione è l'ultimo passo prima che la conversazione e
il prompt del turno siano confermati, ed è una sola regola in un solo posto: la funzione di
database `app_security.admit_turn` (decision record 0006), chiamata nella transazione della
richiesta, che registra ogni turno ammesso in `turn_starts`. Il prompt e l'avvio del turno sono
quindi confermati insieme oppure nessuno dei due. La funzione non riceve alcun principal: legge
dalla transazione la persona o la lineage della API key e l'organizzazione, e tiene un lock per
organizzazione, quindi turni avviati insieme sono contati uno dopo l'altro e la quota non viene
mai superata. Un turno che attende quel lock per più di tre secondi, o il cui controllo non può
essere eseguito, è rifiutato con `turn_failed`. Un turno ripreso dopo un'approvazione è lo stesso
turno e non viene contato di nuovo. Il budget può ancora essere superato dalle chiamate al modello
in corso: conta i token delle chiamate già registrate, ognuna scritta quando la chiamata termina,
quindi un turno avviato mentre le chiamate di turni precedenti sono ancora in corso è ammesso sui
token registrati fino a quel momento.

Un turno durevole (messo in coda per il worker dei turni, decision record 0006) è ammesso dalla
stessa funzione con tre regole in più: una chiave di idempotenza restituisce per 24 ore il turno
che ha creato ed è rifiutata con un'altra richiesta (`idempotency_key_reused`); una conversazione
esegue un turno alla volta (`turn_in_progress`), salvo che un nuovo prompt sostituisce la domanda
senza risposta dello stesso principal; e più turni in coda di `AGENT_TURN_QUEUE_PER_ORGANIZATION`
rifiutano il turno con 429, più di `AGENT_TURN_QUEUE_PLATFORM` con 503, entrambi con `Retry-After`
di 10 secondi (`QUEUE_RETRY_AFTER_SECONDS` in `app/services/usage_limits.py`). La soglia di piattaforma è
approssimata: organizzazioni che ammettono nello stesso istante possono superarla di un numero
pari al loro. I turni del
WebSocket dell'agente restano legati alla loro connessione finché non passano al worker dei turni:
superano il budget e la quota e non hanno coda. Un turno è ammesso per una persona o per una API
key che possiede `agent:run`; una lineage conta solo finché una delle sue chiavi è utilizzabile (non
revocata, non scaduta, con `agent:run`), e una credenziale di workload non ha una lineage da
contare ed è rifiutata; oggi nessuna esegue un turno. Il mese e il giorno dei limiti sono quelli
dell'orologio del database, in UTC. Gli avvii dei
turni sono scritti solo dalla piattaforma, letti dagli owner e dagli admin dell'organizzazione ed
eliminati con l'uso dei token dopo `USAGE_RETENTION_MONTHS`.

### Avvisi sul budget

`organization_creations` registra che una persona ha creato un'organizzazione, e quando, per il
limite giornaliero di nuove organizzazioni; resta quando l'organizzazione viene eliminata, è
scritta nella transazione che la crea, non è mai letta dal login dell'applicazione ed è eliminata
dal task giornaliero di retention due giorni dopo la creazione.

Quando i token del mese raggiungono l'80% e il 100% del budget in vigore, gli owner e gli admin
attivi e non sospesi dell'organizzazione con un indirizzo verificato ricevono un'email. Dopo la scrittura di ogni chiamata al
modello, la piattaforma confronta i token del mese con il budget in vigore e registra la soglia più
alta raggiunta, con quel budget, in `budget_warnings` (una riga per organizzazione e mese) nella
transazione che accoda le email nella outbox. A parità di budget la registrazione sale solo verso
una soglia più alta, quindi ogni soglia è comunicata una volta per organizzazione e mese: chiamate
che terminano insieme in più worker accodano ogni avviso una volta sola, e un avviso non viene
accodato di nuovo quando la outbox lo ha già eliminato. Una chiamata che porta il mese da sotto
l'80% al 100% invia solo l'avviso del 100%.

Quando il budget in vigore cambia (lo ha modificato un owner o un admin, oppure l'operatore della
piattaforma ha cambiato il predefinito o il tetto), la piattaforma calcola la soglia raggiunta con
il nuovo budget. Se è più alta della soglia già comunicata nel mese viene comunicata; altrimenti il
nuovo budget e quella soglia vengono registrati senza avvisi, e in seguito viene comunicata solo una
soglia superata verso l'alto con il nuovo budget. Un budget aumentato ed esaurito di nuovo nello
stesso mese invia quindi un nuovo avviso dell'80% e poi uno nuovo del 100%, un budget abbassato
sotto il consumo del mese comunica la soglia appena raggiunta, e cambiare il budget senza superare
una soglia non invia nulla. Una modifica fatta nella schermata Consumi o su `PUT /usage/limits`
viene verificata appena la richiesta è conclusa; una modifica delle impostazioni della piattaforma
viene verificata alla chiamata al modello successiva, o al primo turno che il budget rifiuta. Un
controllo che non cambia nulla costa una sola istruzione SQL. Un controllo che fallisce è
registrato nei log come `budget_warning_failed` e non fa fallire la chiamata, il turno o la
richiesta; il controllo successivo riprova.

Ogni email viene verificata di nuovo al momento dell'invio: parte solo verso un owner o un admin
ancora in carica con un account attivo e un indirizzo verificato (non sospeso, rimosso o
declassato; chiunque può registrare un indirizzo, quindi un avviso su un'organizzazione va solo a
un indirizzo che il titolare ha confermato), solo entro il mese a
cui si riferisce e solo se il budget in vigore è ancora quello che indica e la soglia è ancora
raggiunta; altrimenti viene scartata, e un budget cambiato viene valutato da capo come sopra.
Indica l'organizzazione, la soglia, il budget e il momento del rinnovo in UTC, con un link alla
schermata Consumi, e nessun altro dato di consumo. È scritta nella lingua del destinatario o, se
il destinatario non ne ha scelta una, nella lingua predefinita dell'organizzazione. Gli avvisi sono
scritti solo dalla piattaforma, letti dagli owner e dagli admin dell'organizzazione ed eliminati
con l'uso dei token dopo `USAGE_RETENTION_MONTHS`.

Membri, viewer e chiavi API non ricevono avvisi prima che il budget si esaurisca: non leggono i
consumi, e il frontend generato non ha ancora una schermata di chat in cui mostrarli. Vengono a
sapere del limite dal rifiuto `budget_exhausted`, che indica quando il budget si rinnova.

| Impostazione | Predefinito | Significato |
| --- | --- | --- |
| `USAGE_MONTHLY_BUDGET` | `10000000` | Budget mensile di token di un'organizzazione che non ha impostato il proprio (da 1 a 1000000000000) |
| `USAGE_DAILY_TURNS_PER_USER` | `200` | Turni con l'agente per persona al giorno in un'organizzazione che non ha impostato la propria quota (da 1 a 100000) |
| `USAGE_MONTHLY_BUDGET_CAP` | `1000000000000` | Budget mensile massimo che un'organizzazione può impostare (dal predefinito a 1000000000000) |
| `USAGE_DAILY_TURNS_PER_USER_CAP` | `100000` | Turni al giorno per persona massimi che un'organizzazione può impostare (dal predefinito a 100000) |
| `USAGE_DAILY_TURNS_PER_LINEAGE` | `200` | Turni con l'agente che la lineage di una API key può avviare al giorno nella sua organizzazione (da 1 a 100000) |
| `AGENT_TURN_QUEUE_PER_ORGANIZATION` | `20` | Turni in coda di un'organizzazione raggiunti i quali un nuovo turno durevole è rifiutato con 429 |
| `AGENT_TURN_QUEUE_PLATFORM` | `200` | Turni in coda della piattaforma raggiunti i quali un nuovo turno durevole è rifiutato con 503 |
