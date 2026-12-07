---
hide:
- navigation
- toc
source: index.md
source_hash: f0ffad96c3df
---
<div class="kl-hero" markdown>

![Keelstone](assets/brand/mark.svg){ width="96" }

# Keelstone

<p class="kl-tagline">Una base collaudata per servizi AI multi-tenant su FastAPI.</p>

<p class="kl-promise">Tenancy, identità e governance già costruite, così il vostro team parte dal prodotto.</p>

Keelstone è un template Copier. Genera un servizio FastAPI con i dati di ogni cliente separati
dal database, accesso tramite il provider di identità del cliente, accesso governato per gli
altri sistemi e un livello agentico con retrieval. Provider dei modelli, framework agentico e
database vettoriale restano una vostra scelta.

[Genera un progetto](getting-started/index.md){ .md-button .md-button--primary }
[Come è assemblato Keelstone](concepts/assembly.md){ .md-button }

</div>

## Cosa ottenete

- **Un servizio AI multi-tenant senza dover prima costruire tenancy, identità e governance.**
  Row level security di PostgreSQL per un login applicativo che non può aggirarla; single
  sign-on OpenID Connect; API key con scope, scadenza, rotazione e audit; job di CI che si
  autenticano senza segreti salvati. [Tenancy e API key](concepts/tenancy-and-api-keys.md)
- **Uno stack AI che potete cambiare.** Il provider LLM (OpenAI, Anthropic, Google Gemini,
  OpenRouter, oppure un server compatibile OpenAI come Ollama, vLLM o un gateway on-premise),
  il framework agentico (Pydantic AI o LangGraph; LangChain, Deep Agents e Pydantic Deep come
  sperimentali; uno per progetto) e il database vettoriale (Qdrant o pgvector, dietro
  un'unica interfaccia) si scelgono alla generazione. Con la risposta `all`, ogni turno
  sceglie un modello tra quelli che il deployment consente, con ogni framework.
  [Domande](reference/questions.md)
- **Evidenze per una revisione di sicurezza.** Controlli ISO/IEC 27001 e SOC 2 ricondotti a
  codice e test, segreti tenuti fuori dai log e cifrati a riposo, una traccia di audit in sola
  aggiunta. [Controlli di sicurezza](concepts/security-controls.md)
- **API che non rompono i client.** Un contratto OpenAPI versionato, controllato nella
  pipeline contro disallineamenti e modifiche incompatibili.
- **Inglese e italiano in ogni livello.** Errori delle API, e-mail, interfaccia e
  documentazione. [Lingue](concepts/languages.md)
- **Una qualità che si può verificare.** Progetti generati e testati su un PostgreSQL reale a
  ogni modifica del template, mutation testing dei moduli di sicurezza e una suite end-to-end
  nel browser che apre le e-mail che invia.
  [Mutation testing](https://salvo8519.github.io/keelstone/project/mutation-testing/) (in
  inglese)

[![Sei schermate di un progetto generato: accesso, organizzazioni, chiavi API, una nuova chiave, amministrazione, riferimento delle API](images/screenshots.png)](images/screenshots.png)

Un progetto generato con le risposte predefinite, con dati di fantasia.

!!! note "Stato"
    Pre-release. Il template viene generato correttamente e il backend generato supera la sua
    suite di test. Le pagine descrivono ciò che esiste oggi; le note di rilascio elencano cosa
    cambia.

<div class="grid cards kl-features" markdown>

-   __Assemblato, non riscritto__

    ---

    Backend, worker e livello agentico vengono dal Full-Stack AI Agent Template di Vstorm; il
    frontend React dal Full Stack FastAPI Template ufficiale. Ogni import e ogni modifica sono
    registrati.

    [Assemblaggio](concepts/assembly.md)

-   __Un template, più stack__

    ---

    Oltre allo stack AI, scegli la coda dei task (Taskiq, Celery, ARQ), il frontend e il
    sistema di CI. Le risposte restano nel progetto, quindi `copier update` porta le versioni
    successive del template.

    [Domande](reference/questions.md)

-   __Pronto per l'esercizio__

    ---

    PostgreSQL con migrazioni, Redis, rate limiting, metriche Prometheus, Traefik con HTTPS,
    manifest Kubernetes e una pipeline GitHub o GitLab.

    [Architettura](concepts/architecture.md)

-   __Pensato per gli agenti__

    ---

    Istruzioni per gli agenti, ruoli, skill di processo e le skill ufficiali di FastAPI,
    Pydantic, LangChain, Qdrant e dello stack React, fissate a una versione e installate con un
    solo comando.

    [Skill per gli agenti](concepts/agent-skills.md)

</div>
