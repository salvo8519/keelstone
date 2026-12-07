<!-- i18n source: README.md source_hash: c7097fe42455 -->
<p align="center">
  <img src="docs/_shared/assets/brand/mark.svg" alt="Keelstone" width="96">
</p>

<h1 align="center">Keelstone</h1>

<p align="center"><strong>Un servizio FastAPI per le aziende, pronto dal primo giorno.</strong><br>
Tenant separati dal database, single sign-on, un contratto API e un livello agentico,
ognuno presidiato da test.</p>

<p align="center">
  <img alt="Stato: pre-release" src="https://img.shields.io/badge/status-pre--release-0B1F3A">
  <img alt="Licenza: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-0B1F3A">
  <img alt="Copier" src="https://img.shields.io/badge/generator-Copier-C8A24A">
  <img alt="Python 3.13" src="https://img.shields.io/badge/python-3.13-0B1F3A">
  <img alt="Documentazione: inglese e italiano" src="https://img.shields.io/badge/docs-EN%20%7C%20IT-0B1F3A">
</p>

[English](README.md) | Italiano

Avviare un servizio per le aziende significa risolvere gli stessi problemi prima della prima
funzionalità: tenere separati i dati di ogni cliente, far accedere gli utenti con il loro
provider di identità, dare agli altri sistemi un accesso controllato, pubblicare API che non
rompono i client e superare una revisione di sicurezza. Keelstone genera un progetto FastAPI in
cui tutto questo è già fatto, verificato da test che girano nella sua pipeline, e lascia al
vostro team la parte che è solo vostra.

## Schermate

Un progetto generato con le risposte predefinite, con dati di fantasia: l'organizzazione Northwind
Labs, i suoi membri e le sue chiavi API. Il livello agentico è mostrato dai permessi delle chiavi e
dal riferimento delle API; in queste immagini nessun modello risponde.

<p align="center"><a href="assets/screenshots/tour-it.gif"><img src="assets/screenshots/tour-it.gif" alt="Giro di un progetto generato: accesso, organizzazioni, chiavi API, amministrazione, riferimento delle API" width="900"></a></p>

<table>
  <tr>
    <td align="center" width="33%"><a href="assets/screenshots/sign-in-it.png"><img src="assets/screenshots/sign-in-it.png" alt="Accesso"></a><br>Accesso</td>
    <td align="center" width="33%"><a href="assets/screenshots/organizations-it.png"><img src="assets/screenshots/organizations-it.png" alt="Organizzazioni e membri"></a><br>Organizzazioni e membri</td>
    <td align="center" width="33%"><a href="assets/screenshots/api-keys-it.png"><img src="assets/screenshots/api-keys-it.png" alt="Chiavi API con permessi, scadenza e rotazione"></a><br>Chiavi API con permessi, scadenza e rotazione</td>
  </tr>
  <tr>
    <td align="center" width="33%"><a href="assets/screenshots/new-api-key-it.png"><img src="assets/screenshots/new-api-key-it.png" alt="Una nuova chiave, limitata ai suoi permessi"></a><br>Una nuova chiave, limitata ai suoi permessi</td>
    <td align="center" width="33%"><a href="assets/screenshots/admin-users-it.png"><img src="assets/screenshots/admin-users-it.png" alt="Amministrazione della piattaforma"></a><br>Amministrazione della piattaforma</td>
    <td align="center" width="33%"><a href="assets/screenshots/api-reference.png"><img src="assets/screenshots/api-reference.png" alt="Riferimento delle API del livello agentico"></a><br>Riferimento delle API del livello agentico</td>
  </tr>
</table>

L'interfaccia segue il tema del sistema: le
[chiavi API nel tema scuro](assets/screenshots/api-keys-dark-en.png) (schermata in
inglese).

## Cosa è già fatto

- **I dati di ogni azienda restano suoi, e lo impone il database.** Row level security su ogni
  tabella, per un login applicativo che non può aggirarla; anche il database vettoriale filtra
  per tenant.
- **Persone e sistemi accedono come le aziende si aspettano.** Single sign-on con qualsiasi
  provider OpenID Connect, API key per organizzazione, e job di CI che si autenticano senza
  segreti salvati.
- **Un contratto API che non rompe i client.** Il documento OpenAPI è versionato, e la pipeline
  blocca disallineamenti e modifiche incompatibili.
- **Pronto per una revisione di sicurezza.** Segreti tenuti fuori dai log e cifrati a riposo,
  una traccia di audit, scansioni di dipendenze, immagini e storia, e una mappa dei controlli
  ISO 27001 e SOC 2.
- **Osservabile e pronto al deploy.** Log, trace e metriche dal primo avvio; Docker Compose con
  Traefik, Kubernetes, e una prova generale della produzione sulla propria macchina.
- **Pensato per essere mantenuto con gli agenti di programmazione.** Istruzioni, ruoli e le
  skill ufficiali dei componenti, vincolate e scansionate.

## Avvio rapido

```bash
uvx copier copy --trust https://github.com/salvo8519/keelstone my_service
cd my_service
make quickstart      # primo avvio: configurazione, stack di sviluppo, migrazioni, un admin di sviluppo
make dev             # lo stack di sviluppo, ogni giorno dopo il primo avvio (ricarica alle modifiche)
make prod-local      # lo stack di produzione su questa macchina: impostazioni di produzione, segreti locali
make help            # ogni comando, per area
```

Keelstone usa [Copier](https://copier.readthedocs.io): pone alcune domande, genera il progetto e
registra le risposte. Quando Keelstone migliora, `uvx copier update --trust` porta le modifiche
nel vostro progetto e le unisce alle vostre, così un progetto non resta fermo alla versione da
cui è stato generato. Le domande e i loro valori predefiniti sono nel
[riferimento](docs/it/reference/questions.md).

| Domanda | Opzioni |
| --- | --- |
| Frontend | React (Vite, TanStack, shadcn/ui), nessuno |
| Coda dei task | Taskiq, Celery, ARQ |
| Framework agentico | Pydantic AI, LangGraph; LangChain, Deep Agents e Pydantic Deep come sperimentali |
| Provider LLM | OpenAI, Anthropic, Google, OpenRouter, compatibile OpenAI (on-premise), tutti |
| Database vettoriale | Qdrant, pgvector, nessuno |
| CI | GitHub Actions, GitLab CI |
| Kubernetes | sì, no |

## Come viene isolata una richiesta

```mermaid
flowchart LR
    U[Utente] -->|password o OpenID Connect| API
    S[Sistema o job di CI] -->|API key o identità del workload| API
    API[FastAPI] -->|"principal: utente, organizzazione o servizio"| APP[(PostgreSQL<br/>login applicativo<br/>row level security)]
    API -->|"lettore: utente, organizzazione, applicazione"| V[(Database vettoriale<br/>filtro per tenant)]
    API -->|task| W[Worker e scheduler]
    W --> SYS[(PostgreSQL<br/>login proprietario<br/>sessioni di sistema registrate)]
    API -. accesso, ricerche per token, amministrazione .-> SYS
```

Ogni transazione del login applicativo dichiara il proprio principal; senza, nessuna riga è
visibile. Il lavoro che non ha ancora un utente o attraversa più tenant (accesso, job in
background, riga di comando) usa il login proprietario tramite sessioni di sistema, ognuna
registrata con la sua motivazione.

## In sintesi

| Area | Cosa ha un progetto generato | Verificato da |
| --- | --- | --- |
| Tenancy | Row level security su ogni tabella, per comando; login applicativo separato che non possiede nulla; conversazioni dei membri private anche per i loro amministratori; ruoli verificati nel database | test di copertura delle tabelle e di attacco su un PostgreSQL reale |
| Identità | Single sign-on OpenID Connect (Entra ID, Google, Keycloak o qualsiasi issuer) con PKCE e nessun token negli URL; password Argon2id; API key con scope, scadenza, rotazione e audit; identità dei workload di CI per GitHub Actions e GitLab CI | test di accesso, password, API key e identità dei workload |
| Dati e retrieval | Ingestione dei documenti nei worker in background (PDF, Word, testo), embedding e reranking facoltativo, sorgenti sincronizzate, un tenant su ogni vettore, documenti in uno storage a oggetti compatibile S3 (Garage negli stack Compose), migrazioni Alembic | test di tenancy del retrieval e di ambito della ricerca, migrazioni in avanti e indietro |
| API | Contratto OpenAPI versionato, controllo delle modifiche incompatibili rispetto al branch di destinazione, client del frontend generato, riferimento Scalar white label, errori RFC 9457 nella lingua dell'utente | controlli di disallineamento del contratto e del client nella pipeline |
| Sicurezza | Oscuramento di messaggi, campi ed eccezioni nei log; chiavi ruotabili per i segreti a riposo; traccia di audit in sola aggiunta; la produzione rifiuta i segreti di sviluppo; gitleaks, scansioni di dipendenze e immagini, lint di sicurezza, SBOM | test-trappola sui log e test delle impostazioni di produzione, controlli della pipeline |
| Operatività | Log JSON con request id e trace id, OpenTelemetry, Prometheus, sonde di salute; `make dev` e `make prod-local`; un solo file `VERSION`, aggiornato con `make bump-version` e mostrato nell'interfaccia; Compose con Traefik e Let's Encrypt, ogni container solo con i segreti che usa; manifest Kubernetes con network policy | ogni stack Compose risolto nei test; copie della versione verificate da `make lint` |
| Lingue | Inglese e italiano in errori delle API, e-mail, interfaccia e documentazione | controlli dei cataloghi nella pipeline |

| Livello | Stack |
| --- | --- |
| Backend | Python 3.13, FastAPI, Pydantic 2, SQLAlchemy 2 (async), Alembic, PostgreSQL 16 |
| Lavoro in background | Taskiq, Celery o ARQ, con uno scheduler; Redis (Valkey) |
| Agenti e retrieval | Pydantic AI, LangGraph, LangChain, Deep Agents o Pydantic Deep; Qdrant o pgvector |
| Frontend | React, TypeScript, Vite, TanStack Router e Query, Tailwind CSS, shadcn/ui |
| Rilascio | Docker Compose, Traefik con Let's Encrypt, manifest Kubernetes, GitHub Actions o GitLab CI |
| Documentazione | Un sito in inglese e in italiano, con il riferimento di API e impostazioni generato dal codice |

## Controlli di sicurezza

Un progetto generato implementa controlli richiesti da ISO/IEC 27001:2022 e SOC 2, ognuno
supportato da un file o da un test. Supporta un audit; non sostituisce i controlli
dell'organizzazione. La [mappa completa](docs/it/concepts/security-controls.md) elenca ogni
controllo, la sua evidenza e ciò che resta all'organizzazione. Lo stesso vale per i dati
personali: il template fornisce la segregazione tra tenant, la cancellazione dell'account in
due fasi, i record di audit pseudonimizzati e la conservazione limitata delle e-mail in
uscita, mentre la conformità alla normativa sulla protezione dei dati resta a chi installa e
gestisce il servizio. I percorsi indicati sono quelli di un progetto generato (in questo
repository, sotto `template/backend/`).

| Controllo | ISO 27001 | SOC 2 | Evidenza |
| --- | --- | --- | --- |
| Segregazione dei tenant | A.8.3 | CC6.1, C1.1 | `tests/test_segregation_postgres.py` |
| Privilegio minimo | A.5.15, A.8.2 | CC6.3 | `tests/test_rbac_teams.py` |
| Autenticazione sicura | A.8.5, A.5.17 | CC6.1, CC6.2 | `tests/test_sso.py`, `tests/test_security.py` |
| Crittografia | A.8.24 | CC6.1, CC6.7 | `tests/test_data_encryption.py` |
| Prevenzione della fuga di dati | A.8.12 | CC6.7 | `tests/test_log_trap.py` |
| Log e traccia di audit | A.8.15 | CC7.2 | `app/core/audit.py`, `tests/test_observability.py` |
| Configurazione sicura | A.8.9 | CC7.1 | `tests/test_production_settings.py` |
| Gestione delle modifiche | A.8.32 | CC8.1 | controlli del contratto API e delle migrazioni |
| Gestione delle vulnerabilità | A.8.8 | CC7.1 | scansioni di dipendenze e immagini |
| Catena di fornitura | A.5.21 | CC6.8, CC9.2 | SBOM, skill degli agenti vincolate e scansionate |

## Come è verificato

Ogni modifica al template genera progetti ed esegue i loro controlli: la suite del backend su
un PostgreSQL reale (segregazione del database e migrazioni incluse, dove un test saltato conta
come un fallimento), la build e le traduzioni del frontend, la build della documentazione, il
contratto API e il client generato, e ogni stack Compose. La revisione del codice su cui
Keelstone si basa ha trovato difetti, tutti corretti con un test di regressione. Tra questi:
commit falliti che arrivavano al client come successi, token di accesso negli URL di
reindirizzamento, un filtro dei log che poteva stampare password, account collegati tramite
indirizzi e-mail non verificati, una ricerca che restituiva documenti di un'altra
organizzazione, e worker di produzione che giravano sull'immagine di sviluppo.
[PROVENANCE.md](PROVENANCE.md) elenca ogni modifica.

## Stato e limiti

Keelstone è in pre-release. Cosa non è ancora verificato, o non ancora costruito:

- Le immagini Docker e gli stack Compose non sono ancora stati avviati nella pipeline di
  Keelstone; la loro configurazione è risolta e controllata dai test.
- Il single sign-on è testato con un provider simulato, non ancora con un tenant reale di
  Entra ID o Keycloak.
- I test end-to-end nel browser (Playwright) di un progetto generato girano nel suo workflow
  GitHub Actions (job `e2e`, sullo stack di sviluppo con Mailpit, circa 15 minuti); la pipeline
  GitLab CI non ha ancora un job equivalente, e la pipeline di Keelstone non li esegue.
- Il frontend copre accesso, organizzazioni, membri, API key e amministrazione. La chat
  dell'agente e le knowledge base sono servite dalle API (REST e WebSocket) ma non hanno ancora
  un'interfaccia; è pianificato il porting dei componenti di chat del frontend Next.js di
  partenza.
- La row level security si fida del principal che l'applicazione dichiara sulla propria
  connessione: un'SQL injection nel login applicativo potrebbe cambiarlo. Il codice usa solo
  parametri vincolati; un contesto firmato dall'applicazione e verificato nel database è un
  possibile passo successivo.
- Pianificati: chart Helm.

## Documentazione

Il sito della documentazione è in inglese e in italiano: primi passi,
concetti (tenancy, accesso e identità dei workload, controlli di sicurezza, lingue,
osservabilità), il riferimento di API e impostazioni generato dal codice, e come Keelstone è
assemblato.

## Sviluppo del template

```bash
uv sync --all-groups
uv run just check            # stile, YAML, strumenti, traduzioni, test di rendering
uv run just test-generated   # genera i default ed esegue i controlli del progetto generato
uv run just skills           # installa le skill ufficiali dei componenti per gli agenti
uv run just docs             # costruisce il sito della documentazione con Zensical, due edizioni, strict
```

Vedi [AGENTS.md](AGENTS.md) e [CONTRIBUTING.md](CONTRIBUTING.md).

## Basato su

Keelstone poggia su due template open source e ne mantiene visibile il lavoro. Backend, worker e
livello agentico vengono dal
[Full-Stack AI Agent Template](https://github.com/vstorm-co/full-stack-ai-agent-template) di
Vstorm; il frontend React dal
[Full Stack FastAPI Template](https://github.com/fastapi/full-stack-fastapi-template)
ufficiale. Entrambi hanno licenza MIT. Keelstone li importa a commit registrati, converte il
primo a Copier senza riscriverlo, e aggiunge i livelli di segregazione, identità, contratto,
sicurezza e lingue descritti sopra. [Come è assemblato Keelstone](docs/it/concepts/assembly.md)
spiega il metodo.

## Il nome

Keelstone, pronuncia /ˈkiːl.stoʊn/ (circa "kiil-stoun"), unisce la chiglia (*keel*), la trave
che regge la nave, e la chiave di volta (*keystone*), la pietra che tiene insieme l'arco: la
parte su cui poggia ogni servizio generato.

## Licenza

Apache License 2.0 (vedi [LICENSE](LICENSE) e [NOTICE](NOTICE)). Gli avvisi dei due template
con licenza MIT sono in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) e vengono riportati in
ogni progetto generato. La licenza non concede alcun diritto di usare il nome o il logo di
Keelstone.
