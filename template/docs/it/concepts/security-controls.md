<!-- i18n source: concepts/security-controls.md source_hash: ef25946e7378 -->
# Controlli di sicurezza e conformità

Questa pagina collega i controlli della ISO/IEC 27001:2022 (Annex A) e i Trust Services
Criteria di SOC 2 a ciò che un progetto generato implementa, e al file o al test che lo
dimostra. È materiale per un audit, non una certificazione: la ISO 27001 certifica il sistema
di gestione di un'organizzazione e SOC 2 riferisce sui controlli di un'organizzazione. Il
software supporta i controlli elencati; l'organizzazione che lo esegue resta responsabile del
resto (ultima sezione).

Ogni riga indica la sua evidenza. I test girano nella pipeline del progetto, quindi l'evidenza
è verificata a ogni modifica, non scritta una volta sola.

## Controllo degli accessi e identità

| Controllo | ISO 27001 | SOC 2 | Cosa fa il progetto | Evidenza |
| --- | --- | --- | --- | --- |
| Segregazione dei tenant | A.8.3 | CC6.1, C1.1 | Row level security di PostgreSQL su ogni tabella, per un login applicativo che non possiede nulla e non può aggirarla; senza un principal nessuna riga è visibile | `app/db/tenancy.py`, `tests/test_segregation_postgres.py` |
| Privilegio minimo | A.5.15, A.8.2 | CC6.3 | Ruoli dell'organizzazione verificati nel database oltre che nel codice; API key limitate agli scope; conversazioni dei membri private anche per gli amministratori | `app/db/tenancy.py`, `tests/test_rbac_teams.py`, `tests/test_api_keys_postgres.py` |
| Accessi privilegiati | A.8.2 | CC6.1 | Il lavoro fuori dalla row level security passa da `system_session(reason)` sul login proprietario, e ogni uso è registrato con la sua motivazione | `app/db/session.py` (logger `app.db.system`) |
| Tenancy del retrieval | A.8.3 | C1.1 | Ogni vettore porta il proprio tenant; una ricerca senza lettore non restituisce nulla | `app/services/rag/tenancy.py`, `tests/test_rag_tenancy.py`, `tests/test_rag_search_scope.py` |
| Accesso al vector store | A.8.3, A.8.22 | CC6.1, C1.1 | Con Qdrant come vector store, lo stack di produzione avvia Qdrant con una API key obbligatoria, che l'API e i worker inviano; solo loro condividono una rete con Qdrant; un avvio in staging o in produzione senza la chiave, o con una chiave debole, viene rifiutato, così come l'HTTP in chiaro verso un Qdrant fuori dalla rete privata (lì serve `QDRANT_HTTPS=true`); gli stack di sviluppo pubblicano Qdrant solo sull'interfaccia di loopback; in produzione Qdrant riceve la chiave come secret di Compose (non nel proprio ambiente) e gira con un utente non privilegiato | `docker-compose.prod.yml`, `app/core/config.py`, `tests/test_qdrant_api_key.py` |
| Segregazione di rete su Kubernetes | A.8.22 | CC6.1, CC6.6 | Il namespace nega ogni traffico in ingresso ai suoi pod; l'ingress controller (e, con le metriche, i pod di Prometheus) raggiunge la porta dell'API, e solo l'API e i suoi worker raggiungono il database, Redis e il vector store, sulle loro porte. Applicata solo da un plugin di rete che implementa NetworkPolicy; i data store devono girare nel namespace con l'etichetta dei data store delle policy (`keelstone.dev/store`), e il loro traffico interno (replica, exporter, backup) richiede policy proprie | `kubernetes/networkpolicy.yaml` |
| Autenticazione | A.8.5 | CC6.1, CC6.2 | Single sign-on con OpenID Connect (flusso authorization code con PKCE, ID token verificato, account abbinati solo tramite indirizzi verificati); nessun token negli URL | `app/core/oidc.py`, `tests/test_sso.py` |
| Informazioni di autenticazione | A.5.17 | CC6.1 | Password salvate come hash Argon2id, hash precedenti aggiornati all'accesso; il tempo di accesso non rivela gli indirizzi registrati; segreti delle API key salvati come hash con chiave | `app/core/security.py`, `app/core/api_keys.py`, `tests/test_security.py`, `tests/test_services.py` |
| Protezione della sessione | A.8.5, A.8.26 | CC6.1, CC6.7 | Token del browser in cookie HttpOnly e SameSite, fuori dalla portata degli script della pagina; scritture e WebSocket autenticate da cookie accettate solo da origini affidabili (CSRF) | `app/core/session_cookies.py`, `tests/test_session_cookies.py` |
| Durata e revoca delle sessioni | A.8.5, A.5.15 | CC6.1, CC6.3 | Ogni sessione una riga in PostgreSQL sotto sicurezza a livello di riga; durata assoluta e per inattività; uscita per singolo dispositivo; una chiusura sopravvive a un riavvio di Redis e ferma subito i token di accesso della sessione; l'accesso di un membro a una sola organizzazione può essere sospeso | `app/services/session.py`, `app/services/member.py`, `tests/test_session_registry_postgres.py`, `tests/test_access_revocation_postgres.py`, `tests/test_member_suspension_postgres.py` |
| Identità delle macchine | A.5.16, A.8.5 | CC6.2 | I job di CI si autenticano con il token OpenID Connect della loro piattaforma rispetto a un trust configurato (issuer, audience, repository, branch); le credenziali scadono entro un'ora e si fermano quando il loro trust viene rimosso, spostato o modificato | `app/core/workload_identity.py`, `tests/test_workload_identity.py` |
| Ciclo di vita delle API key | A.5.18 | CC6.2 | Per organizzazione, con scope, scadenza, durata massima facoltativa, rotazione con sovrapposizione scelta, promemoria di scadenza ai gestori, revoca e limiti di frequenza | `app/services/api_key.py`, `tests/test_api_keys.py`, `tests/test_api_key_routes_postgres.py` |

## Crittografia e protezione dei dati

| Controllo | ISO 27001 | SOC 2 | Cosa fa il progetto | Evidenza |
| --- | --- | --- | --- | --- |
| Segreti a riposo | A.8.24 | CC6.1, C1.1 | Credenziali dei connettori e token cifrati con chiavi dedicate e ruotabili (`DATA_ENCRYPTION_KEYS`), separate dalla chiave che firma i token | `app/core/crypto.py`, `tests/test_data_encryption.py` |
| Segreti per container | A.5.15, A.8.2 | CC6.1, CC6.3 | Nello stack Compose di produzione ogni container ausiliario riceve solo i valori che usa: il bootstrap di Garage i suoi segreti di Garage e la chiave S3 dell'applicazione, senza le impostazioni dell'API; Flower l'indirizzo del broker e il suo login; Valkey e Qdrant i loro segreti come secret di Compose, fuori da `docker inspect`. L'API e i worker leggono `backend/.env` | `docker-compose.prod.yml`, `app/services/garage.py` |
| Fuga di dati nei log | A.8.12 | CC6.7 | Messaggi, campi extra e testo delle eccezioni oscurati; campi con nomi da segreto scartati, in qualunque grafia e forma plurale, unita o con versione (`newPassword`, `X-API-Key`, `S3_SECRET_KEY`, `refresh_tokens`, `apiKeyHash`, `api_key_v2`), anche dentro modelli, dataclass, mapping, coppie di intestazioni e voci nome/valore; password negli URL (anche con utente vuoto) e credenziali HTTP Basic oscurate nel testo e nei valori di qualunque tipo (eccezioni, bytes, oggetti URL); i pattern hanno tempo lineare anche su testo ostile; le rappresentazioni dei modelli non mostrano mai colonne segrete; parametri SQL nascosti fuori dalla modalità debug | `app/core/logging.py`, `tests/test_log_trap.py`, `tests/test_model_repr.py` |
| Fuga di dati nelle API | A.8.12 | CC6.7 | Note dei manutentori escluse dal riferimento API pubblicato | `tests/test_openapi_contract.py` |
| Trasporto | A.8.24 | CC6.7 | TLS terminato da Traefik con Let's Encrypt nello stack di produzione, con HSTS; Content Security Policy e gli altri header di sicurezza su API e frontend | `docker-compose.prod.yml`, `app/core/middleware.py`, `frontend/security-headers.conf` (con un frontend) |
| Richieste in uscita | A.8.20, A.8.22 | CC6.6 | Le consegne dei webhook, lo strumento di lettura degli URL e le richieste MCP vanno a indirizzi scelti da utenti, tenant o server remoti: ogni richiesta risolve il nome una sola volta, è rifiutata se una delle risposte è un indirizzo privato, di loopback, link-local, riservato o condiviso (comprese le forme IPv6 di un indirizzo IPv4) e si connette all'indirizzo verificato con il TLS verificato sul nome host, così né il DNS rebinding né i redirect raggiungono i servizi interni; le sorgenti di sincronizzazione S3 possono indicare solo gli endpoint elencati dal deployment. Queste richieste non usano `HTTPS_PROXY`, che risolverebbe di nuovo il nome; i server di `MCP_SERVERS` sono impostazioni del deployment e possono essere interni | `app/core/public_http.py`, `app/core/sanitize.py`, `tests/test_public_http.py`, `tests/test_ssrf.py` |

## Log, monitoraggio e registrazioni

| Controllo | ISO 27001 | SOC 2 | Cosa fa il progetto | Evidenza |
| --- | --- | --- | --- | --- |
| Registrazione degli eventi | A.8.15 | CC7.2 | Log JSON con request id, trace id e span id, e l'organizzazione, l'utente, il principal, la API key, la sessione, la conversazione e il turno del lavoro, nell'API e nei worker; i job proseguono la traccia della richiesta che li ha accodati; solo identificatori, nessun testo di prompt o risposta nei log o negli span del modello | `app/core/logging.py`, `app/core/telemetry_context.py`, `tests/test_observability.py`, `tests/test_telemetry_context.py` |
| Traccia di audit | A.8.15, A.5.33 | CC7.2 | Creazione, rotazione, revoca e usi rifiutati delle API key registrati; l'applicazione può aggiungere voci ma non leggerle, modificarle o cancellarle; un'azione che non si può registrare viene annullata | `app/core/audit.py`, `tests/test_segregation_postgres.py` |
| Monitoraggio | A.8.16 | CC7.2 | Metriche Prometheus, dietro un bearer token negli ambienti di rilascio; trace OpenTelemetry; sonde di liveness e readiness che riportano uno stato per dipendenza, mentre il motivo di un errore va nel log | `app/core/telemetry.py`, `app/api/routes/v1/health.py`, `tests/api/test_health.py` |

## Sviluppo, modifiche e catena di fornitura

| Controllo | ISO 27001 | SOC 2 | Cosa fa il progetto | Evidenza |
| --- | --- | --- | --- | --- |
| Configurazione sicura | A.8.9 | CC7.1 | Un avvio in staging o in produzione rifiuta i valori di sviluppo e i segnaposto dei segreti (compresi quelli di `.env.example`, del secret Kubernetes e di `garage/development.env`), i segreti con meno di 32 caratteri (16 per l'identificativo di una chiave di accesso) o meno di 8 diversi, o fatti per lo più di parole note (anche con le sostituzioni di lettere con cifre o simboli simili), del nome del progetto, di sequenze di caratteri vicini, di un unico pezzo ripetuto o di caratteri raddoppiati (`is_weak_secret`; i segreti di Garage verificati da `cmd garage-bootstrap`; ogni impostazione con nome da segreto è verificata o esentata con un motivo), la modalità debug, le metriche senza token e algoritmi di firma dei token diversi da HMAC; lo stack Compose di produzione si ferma se manca un valore obbligatorio, tiene la password di Valkey fuori dalla riga di comando e accetta gli indirizzi client inoltrati solo dalla rete del proxy | `app/core/config.py`, `tests/test_production_settings.py`, `docker-compose.prod.yml` |
| Ambienti di sviluppo | A.8.20, A.8.31 | CC6.6 | Gli stack della macchina dello sviluppatore (sviluppo e prova locale della produzione) pubblicano ogni porta solo sull'interfaccia di loopback, e `make run` vi serve l'API: database e servizi di sviluppo non sono raggiungibili dalla rete; una macchina di sviluppo remota si raggiunge con un tunnel SSH | `docker-compose.yml`, `docker-compose.dev.yml`, `docker-compose.frontend.yml`, `docker-compose.prod-local.yml`, `Makefile` |
| Gestione delle modifiche | A.8.32 | CC8.1 | Il contratto API è versionato; disallineamenti e modifiche incompatibili fanno fallire la pipeline; migrazioni testate in avanti e indietro; le regole che una migrazione applica confrontate con quelle su cui girano i test di sicurezza | `scripts/openapi.py`, `tests/test_migrations.py`, `tests/test_schema_equivalence_postgres.py`, workflow di CI |
| Codice sicuro | A.8.28 | CC8.1 | Regole di lint di sicurezza (Ruff `S`, da Bandit) con eccezioni motivate | `backend/pyproject.toml` |
| Test di sicurezza | A.8.29 | CC7.1 | Test di attacco su un PostgreSQL reale, test-trappola sui log, test di autenticazione | i test citati sopra |
| Vulnerabilità tecniche | A.8.8 | CC7.1 | Verifica delle dipendenze (pip-audit, e bun audit con un frontend), scansione dell'immagine del container (Trivy); un fallimento ferma la pipeline | workflow di CI |
| Segreti nel repository | A.8.12 | CC6.1 | L'intera storia è scansionata alla ricerca di segreti (gitleaks) | workflow di CI |
| Catena di fornitura | A.5.21 | CC6.8, CC9.2 | Distinta dei componenti software (CycloneDX); action di CI vincolate allo SHA del commit, uv, Bun e oasdiff vincolati a una release (oasdiff verificato con il checksum pubblicato), dipendenze installate solo dai file di lock (`uv sync --locked`, `bun install --frozen-lockfile`); il lock del backend di un nuovo progetto risolto alla data limite delle dipendenze della release del template; Dependabot (GitHub) o Renovate (GitLab) propongono gli aggiornamenti dopo un periodo di attesa di sette giorni, tranne la manutenzione settimanale dei file di lock di Renovate per le dipendenze indirette, che non ne ha (Renovate non può passarlo a uv o Bun); skill degli agenti vincolate al digest del contenuto e scansionate prima dell'installazione | workflow di CI, `.github/dependabot.yml` o `renovate.json`, `scripts/agent_skills.py`, `skills.lock.toml` |

## Cosa resta all'organizzazione

Il software non copre, e un auditor chiederà di:

- policy, valutazione dei rischi, ruoli e formazione (ISO 27001 clausole da 4 a 10, Annex A.5
  e A.6);
- revisioni degli accessi, ingressi e uscite del personale nel provider di identità,
  autenticazione a più fattori (configurata presso il provider usato per il single sign-on);
- conservazione e rotazione dei segreti in produzione (un secret manager invece di file),
  custodia delle chiavi `DATA_ENCRYPTION_KEYS`. Nello stack Compose di produzione Valkey e Qdrant
  leggono `REDIS_PASSWORD` e `QDRANT_API_KEY` come secret di Compose, che Compose copia quando
  crea il container: dopo averne ruotato uno, si ricreano il container e i servizi che usano la
  chiave (`docker compose ... up -d --force-recreate redis qdrant app` e i worker; la guida al
  deploy riporta il comando);
- backup, prove di ripristino e continuità operativa (A.8.13, A.5.30; disponibilità in SOC 2);
- conservazione dei log, allarmi e risposta agli incidenti (da A.5.24 a A.5.28; SOC 2 da CC7.3
  a CC7.5);
- penetration test e valutazione dei fornitori di modelli e di hosting;
- il rischio residuo del vector store: la chiave di Qdrant è una sola chiave con accesso
  completo, condivisa dall'API e dai worker (nel loro ambiente, che `docker inspect` mostra,
  mentre Qdrant la legge da un secret di Compose) e inviata in HTTP in chiaro sulla rete interna
  dello stack; un container dell'API o di un worker compromesso può ancora leggere e scrivere i
  vettori di ogni tenant. Non sono coperti la rotazione (`alt_api_key` di Qdrant), le chiavi in
  sola lettura e il TLS tra i container; gli stack di sviluppo eseguono Qdrant senza chiave,
  raggiungibile solo dalla macchina dello sviluppatore. Poiché la chiave viaggia in HTTP in
  chiaro dentro lo stack, ogni avvio dell'API e dei worker registra l'avviso di qdrant-client
  "Api key is used with an insecure connection": descrive questo rischio residuo e non è un
  incidente. Su Kubernetes le network policy di `kubernetes/networkpolicy.yaml` ammettono verso
  Qdrant solo l'API e i worker, ma sono applicate solo da un plugin di rete che implementa
  NetworkPolicy, e solo per un Qdrant eseguito nel namespace con la loro etichetta dei data store: scegliere un
  plugin del genere, e isolare un Qdrant eseguito altrove, è responsabilità dell'operatore; il
  traffico in uscita dai pod non è limitato. L'HTTP in chiaro è accettato per un nome
  di servizio di una sola etichetta perché viene risolto dentro lo stack: il nome deve
  corrispondere a un servizio Compose o a un Service Kubernetes, altrimenti i domini di ricerca
  del resolver potrebbero portarlo altrove. Milvus non è offerto: la sua
  autenticazione sarà attivata quando la sua risposta diventerà disponibile;
- immagini di base vincolate al digest (`image:tag@sha256:...`): il generatore non può
  ottenere i digest, quindi le immagini sono vincolate al tag. Renovate aggiunge i digest alla
  prima esecuzione; con Dependabot vincolatele una volta da una macchina che raggiunge i
  registri (`CONTRIBUTING.md`, Container images) e Dependabot terrà aggiornati tag e digest.
