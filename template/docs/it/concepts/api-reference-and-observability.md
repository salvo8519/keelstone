<!-- i18n source: concepts/api-reference-and-observability.md source_hash: 18f7bf97c4d0 -->
# Riferimento API e osservabilità

## Riferimento API

`/docs` serve il riferimento delle API con [Scalar](https://scalar.com), personalizzato con le
risposte di Copier `brand_name` e `brand_primary_color`: titolo della pagina, favicon (lo
stesso marchio del frontend), colore di accento, nessun link al fornitore. Swagger UI e ReDoc
sono disattivati. Il riferimento e `openapi.json` esistono in `local`, `development` e
`staging`, non in `production`.

La pagina non fa chiamate a terzi. Telemetria, agente AI, font ospitati, proxy delle richieste
e pulsante che apre il client di Scalar sono disattivati, e la pagina ha una propria Content
Security Policy, costruita dall'HTML generato: script solo dal bundle di Scalar fissato e dallo
script inline della pagina (tramite hash), connessioni solo verso l'API stessa.

Il bundle arriva da jsDelivr, fissato a una versione esatta in `API_DOCS_SCALAR_JS_URL`. Per le
installazioni senza accesso a internet si serve una copia di
`@scalar/api-reference/dist/browser/standalone.js` dalla propria infrastruttura e si punta lì
l'impostazione: la policy la segue.

## Log

I log sono righe JSON sullo standard output, pronte per Loki, Elasticsearch o CloudWatch
(`LOG_FORMAT=text` per il terminale). Ogni record riporta `timestamp`, `level`, `logger`,
`message`, gli eventuali campi passati con `extra=`, il `request_id` della richiesta HTTP e,
con il tracing attivo, `trace_id` e `span_id`. Indirizzi email, token e password vengono
oscurati per ogni logger. Una richiesta respinta dalla validazione (422) è un esito previsto e
non viene registrata come errore. Un errore di validazione che arriva in una riga di log, nel
messaggio, in un campo o in un traceback, è scritto come posizione e tipo di ogni violazione,
mai con i valori inviati dal client (una password che non rispetta le regole, un token). Un
errore del database è scritto come tipo e SQLSTATE, senza il messaggio del driver, che può
citare il valore di un parametro. I percorsi sono scritti come template della rotta
(`/api/v1/conversations/shared/{token}`) e in ogni riga, comprese le righe di accesso del server,
il token di una conversazione condivisa e i parametri `code` e `state` del ritorno da un accesso
esterno sono sostituiti da `[REDACTED]`.
Ingestione e sincronizzazione non scrivono mai nei log il nome di un
file, che spesso è un dato personale (un CV, un contratto): le loro righe indicano il documento
con il suo id, o un file senza documento con un riferimento al suo percorso (`file-` e 16 cifre
esadecimali di un HMAC-SHA256 con chiave derivata da `LOG_REFERENCE_KEY`, così chi legge i log
non può confermare un nome ipotizzato). I loro errori sono registrati come tipo e frame
dell'eccezione, senza il messaggio, e i task del worker terminano con un errore che indica solo
il documento o la sincronizzazione. Lo stesso percorso mantiene lo stesso riferimento finché
`LOG_REFERENCE_KEY` non cambia: una chiave nuova interrompe la correlazione con i log
precedenti. Ogni processo che scrive log la riceve, compreso il worker dei turni, che non riceve
`SECRET_KEY`. La riga di comando continua a mostrare i nomi sul terminale di chi la usa.

Ogni record indica anche il lavoro a cui appartiene, con i campi noti in quel momento:
`organization_id`, `user_id`, `principal_type` (`user`, `api_key` o `workload`),
`api_key_id`, `sid` (la sessione di accesso, il claim `sid` dei suoi token), `workload` (il
trust di un job di CI autenticato con workload identity), `conversation_id`
e `turn_id` (un turno dell'agente). L'autenticazione li imposta dove risolve il chiamante,
l'agente dove avvia un turno e risolve la sua conversazione, quindi le righe di un tenant o di
una conversazione si selezionano con un filtro sul campo. Un campo passato con `extra=`
mantiene il proprio valore. Sono solo identificatori: nomi, indirizzi, prompt e documenti non
arrivano mai nei log né negli span, e gli agenti registrano la lunghezza di un prompt, non il
suo testo. I campi servono solo all'osservazione; nessuna decisione di accesso li legge.

Il `request_id` è l'header di risposta `X-Request-ID` e il campo `request_id` degli errori
Problem Details: un errore segnalato da un client porta alle sue righe di log. Un request id
inviato dal client viene mantenuto solo se è un identificatore semplice (lettere, cifre,
`._:-`, al massimo 128 caratteri).

## Tracce

Con `OTEL_EXPORTER_OTLP_ENDPOINT` impostato (per esempio `http://otel-collector:4318`) le
tracce vengono esportate via OTLP/HTTP verso qualsiasi backend OpenTelemetry: richieste in
arrivo (esclusi health check e metriche), query SQL, chiamate httpx in uscita, comandi Redis,
turni dell'agente e chiamate al modello. Ogni span porta come attributi gli identificatori dei
log: `app.organization.id`, `user.id`, `app.principal.type`, `app.api_key.id`, `session.id`,
`app.workload.trust`, `gen_ai.conversation.id` e `app.turn.id`. L'indirizzo di un client viene
conservato come la sua rete (`/24` per IPv4, `/48` per IPv6), e gli attributi con l'URL di una
richiesta senza le credenziali che i log nascondono. Un'eccezione registrata su uno span conserva
tipo e frame: il suo `exception.message` è vuoto, chiunque la registri. Con Pydantic AI ogni chiamata al modello è uno span
con le convenzioni semantiche OpenTelemetry per l'AI generativa (`gen_ai.*`: operazione,
modello, uso dei token), senza il prompt né la risposta; gli altri framework non hanno ancora
span del modello.
`OTEL_TRACES_SAMPLE_RATIO` campiona una quota delle tracce, decisa dal trace id; i job di una
richiesta campionata sono campionati con essa. Senza endpoint non viene strumentato nulla.

In un progetto generato con Pydantic Logfire è Logfire a configurare OpenTelemetry. Valgono le
stesse due impostazioni: con `OTEL_EXPORTER_OTLP_ENDPOINT` impostato, Logfire invia anche a quel
collector le sue tracce, metriche e log (con o senza un token Logfire), e
`OTEL_TRACES_SAMPLE_RATIO` campiona le sue tracce con la stessa regola. Il servizio prende il
nome da `LOGFIRE_SERVICE_NAME`, perciò `OTEL_SERVICE_NAME` non viene generato.
L'endpoint viene scritto nell'ambiente del processo, dove Logfire lo legge: i processi avviati
dall'applicazione lo ereditano, come accade quando è impostato nell'ambiente.

Il contesto di traccia in arrivo non viene letto per impostazione predefinita: ogni richiesta
avvia una traccia propria, quindi un client non può scegliere il suo trace id (e con esso la
decisione di campionamento) né agganciare le sue richieste a un'altra traccia. Dietro un
gateway che avvia le tracce e rimuove l'header `traceparent` dei chiamanti esterni, impostare
`TRUST_INBOUND_TRACE_CONTEXT=true` per proseguire le tracce del gateway. Il baggage non viene
mai letto: un client non può impostare attributi degli span come l'organizzazione o l'utente.
Le chiamate in uscita portano solo il contesto di traccia W3C, e le richieste verso indirizzi
scelti dai tenant o dai contenuti (webhook, pagine scaricate, server MCP) non ne portano.

I job in background proseguono la traccia della richiesta che li ha accodati, allo stesso
modo con Taskiq, Celery e ARQ: il messaggio porta il contesto di traccia W3C e gli
identificatori, e il worker esegue il job sotto uno span `job <nome del task>` della stessa
traccia, con gli stessi campi nelle sue righe di log. Un job di ingestione si trova nella
traccia del suo upload. I job pianificati avviano una traccia propria. I worker scrivono le
stesse righe JSON dell'API, una sola volta: la configurazione dei log delle righe di comando di
Taskiq, Celery e ARQ è sostituita da quella dell'applicazione. Il contesto che un job porta
viene scritto come `[CONTEXT]` dove una coda di task stampa gli argomenti del job.

Gli eventi WebSocket dell'agente portano il `turn_id` del loro turno, lo stesso valore dei log
e degli span del turno; diventa il `runId` degli eventi AG-UI quando lo stream dell'agente
adotterà quel protocollo.

I progetti generati con `logfire` usano invece Logfire per il tracing, anch'esso basato su
OpenTelemetry. Valgono le stesse regole: identificatori su ogni span (mantenuti dallo scrubbing
di Logfire solo se hanno la forma di un identificatore), indirizzi dei client come reti,
contesto di traccia in arrivo solo con `TRUST_INBOUND_TRACE_CONTEXT`, nessun baggage, e span
delle chiamate al modello senza il prompt né la risposta. La strumentazione di FastAPI non
registra nessun argomento di una richiesta (i corpi contengono password, token e messaggi, e lo
scrubbing di Logfire ne riconosce alcuni solo dal nome); per una richiesta respinta dalla
validazione registra posizione e tipo di ogni violazione.

Limiti noti: con ARQ, le due righe che il worker scrive prima del suo hook di avvio (l'elenco
delle funzioni e la versione di Redis) sono testo semplice, e le righe che ARQ scrive attorno a
ogni job (inizio, fine, errore) non portano identificatori, perché ARQ le scrive fuori dal job.

## Metriche

`/metrics` espone metriche Prometheus: numero e latenza delle richieste per route, più le
metriche standard del processo. Con `PROMETHEUS_AUTH_TOKEN` l'endpoint lo richiede come bearer
token. L'endpoint è servito sulla porta dell'API, quindi staging e produzione non si avviano
senza un token; lo stesso token va dato allo scraper (`authorization` nel job di Prometheus).

Limite noto: il registro delle metriche appartiene a un solo processo; la raccolta multiprocesso
non è configurata. Lo stack Compose di produzione esegue quattro processi Uvicorn
(`WEB_CONCURRENCY`), quindi ogni scrape risponde con i contatori di uno di essi, scelto dalla
connessione, e le serie saltano tra uno scrape e l'altro. Per questo il Deployment Kubernetes
esegue un processo per pod e scala per pod.

## Sonde di salute

`/api/v1/health/live` e `/api/v1/health/ready` rispondono senza autenticazione, quindi
riportano uno stato per dipendenza (`healthy`, `unhealthy`, `unknown`) e nient'altro: nessun
testo di errore, nessun ambiente. Il motivo di un controllo fallito è registrato nel log da
`app.api.routes.v1.health`, con l'eccezione.

## Header di sicurezza

Ogni risposta riporta una Content Security Policy, `X-Content-Type-Options`,
`X-Frame-Options`, `Referrer-Policy` e `Permissions-Policy`.
