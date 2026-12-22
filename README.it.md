<!-- i18n source: README.md source_hash: 8cfd82cc8924 -->
<div align="center">

<a href="https://salvo8519.github.io/keelstone/it/">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/_shared/assets/brand/banner-dark.svg">
    <img alt="Keelstone. Multi-tenant AI services on FastAPI." src="docs/_shared/assets/brand/banner-light.svg" width="100%">
  </picture>
</a>

[English](README.md) · **Italiano**

<h3>Una base collaudata per servizi AI multi-tenant su FastAPI.</h3>

Un template Copier che genera un servizio FastAPI con isolamento dei tenant nel database, single sign-on,
API key governate e un livello agentico con retrieval: il vostro team parte da ciò che è specifico del prodotto.

<!-- BADGES:START -->
<p align="center">
  <a href="https://github.com/salvo8519/keelstone/actions/workflows/ci.yml"><img src="https://github.com/salvo8519/keelstone/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="https://salvo8519.github.io/keelstone/it/"><img src="https://img.shields.io/github/deployments/salvo8519/keelstone/github-pages?label=docs&style=flat-square&labelColor=0B1F3A" alt="Documentazione" /></a>
  <a href="https://salvo8519.github.io/keelstone/project/release-notes/"><img src="https://img.shields.io/badge/versione-v0.1.0-C8A24A?style=flat-square&labelColor=0B1F3A" alt="Versione v0.1.0" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/licenza-Apache--2.0-C8A24A?style=flat-square&labelColor=0B1F3A" alt="Licenza Apache-2.0" /></a>
  <br />
  <a href="https://copier.readthedocs.io"><img src="https://img.shields.io/badge/generatore-Copier-12325C?style=flat-square&labelColor=0B1F3A" alt="Generatore Copier" /></a>
  <a href="https://salvo8519.github.io/keelstone/it/getting-started/"><img src="https://img.shields.io/badge/Python-3.13-12325C?style=flat-square&labelColor=0B1F3A" alt="Python 3.13" /></a>
  <a href="https://salvo8519.github.io/keelstone/it/concepts/api-reference-and-observability/"><img src="https://img.shields.io/badge/API-FastAPI-12325C?style=flat-square&labelColor=0B1F3A" alt="FastAPI" /></a>
  <a href="https://salvo8519.github.io/keelstone/it/concepts/tenancy-and-api-keys/"><img src="https://img.shields.io/badge/PostgreSQL-16%20%C2%B7%20row%20level%20security-12325C?style=flat-square&labelColor=0B1F3A" alt="PostgreSQL 16 con row level security" /></a>
  <a href="https://salvo8519.github.io/keelstone/it/getting-started/"><img src="https://img.shields.io/badge/deploy-Docker%20Compose%20%C2%B7%20Kubernetes-12325C?style=flat-square&labelColor=0B1F3A" alt="Deploy con Docker Compose e Kubernetes" /></a>
  <br />
  <a href="https://salvo8519.github.io/keelstone/it/reference/questions/"><img src="https://img.shields.io/badge/LLM-OpenAI%20%C2%B7%20Anthropic%20%C2%B7%20Gemini%20%C2%B7%20OpenRouter%20%C2%B7%20on--premise-12325C?style=flat-square&labelColor=0B1F3A" alt="Provider LLM" /></a>
  <a href="https://salvo8519.github.io/keelstone/it/reference/questions/"><img src="https://img.shields.io/badge/agenti-Pydantic%20AI%20%C2%B7%20LangGraph%20%C2%B7%20%2B3%20sperimentali-12325C?style=flat-square&labelColor=0B1F3A" alt="Framework agentici" /></a>
  <a href="https://salvo8519.github.io/keelstone/it/reference/questions/"><img src="https://img.shields.io/badge/database%20vettoriali-Qdrant%20%C2%B7%20pgvector-12325C?style=flat-square&labelColor=0B1F3A" alt="Database vettoriali" /></a>
  <a href="https://salvo8519.github.io/keelstone/it/"><img src="https://img.shields.io/badge/docs-English%20%C2%B7%20Italiano-12325C?style=flat-square&labelColor=0B1F3A" alt="Documentazione in inglese e in italiano" /></a>
</p>
<!-- BADGES:END -->

**[Documentazione](https://salvo8519.github.io/keelstone/it/)** ·
**[Architettura](https://salvo8519.github.io/keelstone/it/concepts/architecture/)** ·
**[Note di rilascio](https://salvo8519.github.io/keelstone/project/release-notes/)** ·
**[Avvio rapido](#avvio-rapido)** ·
**[Schermate](#panoramica-della-piattaforma)**

</div>

> **Stato e ambito:** Keelstone 0.1.0 è il primo rilascio, precedente alla 1.0. È un template per i
> team che costruiscono servizi AI multi-tenant su FastAPI: genera il progetto e la sua pipeline,
> non è un servizio ospitato. Ciò che non è ancora verificato o non ancora costruito è elencato in
> [Stato e limiti](#stato-e-limiti); la cronologia è in [RELEASE_NOTES.md](RELEASE_NOTES.md) (in
> inglese).

---

## Panoramica della piattaforma

<p align="center">
  <a href="assets/screenshots/api-keys-it.png"><img src="assets/screenshots/api-keys-it.png" alt="Chiavi API dell'organizzazione Northwind Labs, ciascuna con permessi, ultimo uso, scadenza e stato, e le azioni per ruotarla e revocarla" width="100%" /></a>
</p>

<p align="center">
  <a href="assets/screenshots/tour-it.gif"><img src="assets/screenshots/tour-it.gif" alt="Giro di un progetto generato: organizzazioni e membri, chiavi API, una nuova chiave limitata ai suoi permessi, riferimento delle API del livello agentico" width="100%" /></a>
</p>

<p align="center">
  <em>Un progetto generato con le risposte predefinite, con dati di fantasia: l'organizzazione Northwind Labs, i suoi membri e le sue chiavi API. Il livello agentico è mostrato dai permessi delle chiavi e dal riferimento delle API; in queste immagini nessun modello risponde.</em>
</p>

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="assets/screenshots/sign-in-it.png"><img src="assets/screenshots/sign-in-it.png" alt="Accesso" width="100%" /></a>
      <br />
      <strong>1. Accesso</strong><br />
      <sub>La pagina di accesso porta il nome e il colore del progetto generato, scelti con le risposte alla generazione. Il single sign-on aggiunge un pulsante per ogni provider OpenID Connect elencato in <code>OIDC_PROVIDERS</code>; in questa immagine non ne è configurato nessuno.</sub>
    </td>
    <td width="50%" valign="top">
      <a href="assets/screenshots/organizations-it.png"><img src="assets/screenshots/organizations-it.png" alt="Organizzazioni e membri" width="100%" /></a>
      <br />
      <strong>2. Organizzazioni e membri</strong><br />
      <sub>Ogni richiesta agisce sull'organizzazione attiva, e i suoi membri hanno i ruoli di proprietario, amministratore, membro o lettore. La row level security di PostgreSQL tiene separati i dati di ogni organizzazione.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="assets/screenshots/api-keys-it.png"><img src="assets/screenshots/api-keys-it.png" alt="Chiavi API con permessi, scadenza e rotazione" width="100%" /></a>
      <br />
      <strong>3. Chiavi API con permessi, scadenza e rotazione</strong><br />
      <sub>Ogni chiave mostra permessi, ultimo uso, scadenza e stato. La rotazione emette una sostituta con gli stessi permessi e chiude la vecchia chiave dopo un periodo di tolleranza, così i sistemi che la usano possono passare alla nuova; ogni chiave può essere revocata.</sub>
    </td>
    <td width="50%" valign="top">
      <a href="assets/screenshots/new-api-key-it.png"><img src="assets/screenshots/new-api-key-it.png" alt="Una nuova chiave, limitata ai suoi permessi" width="100%" /></a>
      <br />
      <strong>4. Una nuova chiave, limitata ai suoi permessi</strong><br />
      <sub>Una nuova chiave agisce solo sull'organizzazione attiva, entro i permessi scelti: conversazioni, knowledge base o agente. Una data di scadenza facoltativa la chiude senza interventi manuali.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="assets/screenshots/admin-users-it.png"><img src="assets/screenshots/admin-users-it.png" alt="Amministrazione della piattaforma" width="100%" /></a>
      <br />
      <strong>5. Amministrazione della piattaforma</strong><br />
      <sub>Gli amministratori della piattaforma gestiscono ogni account, in tutte le organizzazioni. Accesso, ricerche per token e amministrazione passano da sessioni di sistema registrate, ognuna con la sua motivazione.</sub>
    </td>
    <td width="50%" valign="top">
      <a href="assets/screenshots/api-reference.png"><img src="assets/screenshots/api-reference.png" alt="Riferimento delle API del livello agentico" width="100%" /></a>
      <br />
      <strong>6. Riferimento delle API del livello agentico</strong><br />
      <sub>Un riferimento Scalar con il marchio del progetto e nessuna chiamata a terze parti, generato dal contratto OpenAPI versionato. Documenta agente, conversazioni, knowledge base e il resto delle API (schermata in inglese).</sub>
    </td>
  </tr>
</table>

L'interfaccia segue il tema del sistema: le
[chiavi API nel tema scuro](assets/screenshots/api-keys-dark-en.png) (schermata in
inglese).

---

## Sintesi

Keelstone è un template Copier. Genera un servizio FastAPI in cui il lavoro che un servizio
per le aziende richiede prima della sua prima funzionalità è già fatto e coperto da test: dati
di ogni cliente separati dal database, accesso tramite il provider di identità del cliente,
accesso governato per gli altri sistemi e un livello agentico con retrieval. Il vostro team
parte da ciò che è specifico del prodotto, e resta libero di scegliere provider dei modelli,
framework agentico e database vettoriale.

### Impatto per l'azienda

| Problema | Come lo risolve Keelstone | Risultato |
| --- | --- | --- |
| **Dati dei clienti in un servizio condiviso.** Un filtro dimenticato in una query espone i dati di un altro cliente. | Row level security di PostgreSQL su ogni tabella, per un login applicativo che non può aggirarla; ogni ricerca che una richiesta fa nel database vettoriale è filtrata per tenant. | L'isolamento è imposto dal database e verificato con test di attacco su un PostgreSQL reale, non affidato a ogni singola query. |
| **Identità e accesso per persone e sistemi.** I clienti si aspettano il proprio provider di identità; le integrazioni tendono a condividere credenziali di lunga durata. | Single sign-on OpenID Connect (Entra ID, Google, Keycloak o qualsiasi issuer); API key con scope, scadenza, rotazione e audit; job di CI che si autenticano senza segreti salvati. | Ogni persona accede tramite la propria organizzazione, e ogni integrazione ha una chiave limitata a ciò che le serve, tracciabile e revocabile. |
| **Uno stack AI che cambia più in fretta del servizio.** Provider, modelli e framework vengono sostituiti durante la vita di un prodotto. | Tre risposte alla generazione: il provider LLM (OpenAI, Anthropic, Google Gemini, OpenRouter, oppure un server compatibile OpenAI come Ollama, vLLM o un gateway on-premise), il framework agentico (Pydantic AI o LangGraph; LangChain, Deep Agents e Pydantic Deep come sperimentali; uno per progetto) e il database vettoriale (Qdrant o pgvector, dietro un'unica interfaccia). Con la risposta `all`, OpenAI, Anthropic, Google e OpenRouter sono installati insieme, e con ogni framework ogni turno sceglie un modello, tramite il prefisso del provider, tra quelli che il deployment consente. | La scelta di provider, framework e database vettoriale resta al vostro team. |
| **Revisioni di sicurezza e audit.** Clienti e auditor chiedono evidenze, non dichiarazioni. | Controlli ISO/IEC 27001 e SOC 2 ricondotti a codice e test; segreti tenuti fuori dai log e cifrati a riposo; una traccia di audit in sola aggiunta; cancellazione dell'account con record di audit pseudonimizzati. | Una [mappa dei controlli](docs/it/concepts/security-controls.md) con un file o un test per ogni controllo, a supporto dell'audit dell'organizzazione. |
| **Dal prototipo a un servizio in esercizio.** Deploy, osservabilità e compatibilità delle API arrivano di solito tardi. | Docker Compose con Traefik e manifest Kubernetes; log, trace e metriche; e-mail dell'account consegnate tramite una outbox transazionale; un contratto OpenAPI versionato, controllato nella pipeline contro disallineamenti e modifiche incompatibili, e un client del frontend generato; inglese e italiano in errori delle API, e-mail, interfaccia e documentazione; istruzioni e skill vincolate per gli agenti di programmazione. | Il servizio è pronto per il deploy e la manutenzione, e le sue API non rompono i client. |
| **Difetti ereditati da un template.** Un difetto nel template arriva in ogni progetto generato. | Ogni modifica al template genera progetti ed esegue la loro suite del backend su un PostgreSQL reale; mutation testing dei moduli di sicurezza; una suite end-to-end nel browser che apre le e-mail che invia; difetti emersi dalle revisioni di sicurezza, corretti con test di regressione. | Una qualità che si può verificare: [Come è verificato](#come-è-verificato) e [PROVENANCE.md](PROVENANCE.md) registrano i controlli e ogni correzione. |

### A chi è rivolto

- **Team di sviluppo** che costruiscono un servizio per le aziende con un livello agentico e
  vogliono tenancy, identità e operatività pronte dal primo commit.
- **Responsabili tecnici e CTO** che hanno bisogno di un'architettura che si possa esaminare e
  di evidenze per le revisioni di sicurezza.
- **Consulenti e system integrator** che consegnano servizi a più clienti partendo da una base
  mantenuta, con licenza Apache-2.0, che `copier update` tiene aggiornata.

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
| Provider LLM | OpenAI, Anthropic, Google, OpenRouter, compatibile OpenAI (on-premise), tutti; OpenRouter e compatibile OpenAI richiedono Pydantic AI o Pydantic Deep |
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

Cosa non è ancora verificato, o non ancora costruito, in Keelstone 0.1.0:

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
uv run just test-affected    # genera i default ed esegue i controlli toccati dal branch
uv run just test-generated   # tutti i controlli del progetto generato (il cancello di rilascio)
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
