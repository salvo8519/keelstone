---
hide:
  - navigation
  - toc
---

<div class="kl-hero" markdown>

![Keelstone](assets/brand/mark.svg){ width="96" }

# Keelstone

<p class="kl-tagline">A tested foundation for multi-tenant AI services on FastAPI.</p>

<p class="kl-promise">Tenancy, identity and governance already built, so your team starts from the product.</p>

Keelstone is a Copier template. It generates a FastAPI service with customer data kept apart
by the database, sign-in through the customer's identity provider, governed access for other
systems, and an agent layer with retrieval. The model provider, the agent framework and the
vector store remain your choice.

[Generate a project](getting-started/index.md){ .md-button .md-button--primary }
[How Keelstone is assembled](concepts/assembly.md){ .md-button }

</div>

## What you get

- **A multi-tenant AI service without building tenancy, identity and governance first.**
  PostgreSQL row level security for an application login that cannot bypass it; OpenID Connect
  single sign-on; API keys with scopes, expiry, rotation and audit; CI jobs that authenticate
  without stored secrets. [Tenancy and API keys](concepts/tenancy-and-api-keys.md)
- **An AI stack you can change.** The LLM provider (OpenAI, Anthropic, Google Gemini,
  OpenRouter, or an OpenAI-compatible server such as Ollama, vLLM or an on-premise gateway),
  the agent framework (Pydantic AI or LangGraph; LangChain, Deep Agents and Pydantic Deep as
  experimental; one per project) and the vector store (Qdrant or pgvector, behind one
  interface) are answers at generation. With the answer `all`, each turn picks a model from
  the list the deployment allows, with every framework. [Questions](reference/questions.md)
- **Evidence for a security review.** ISO/IEC 27001 and SOC 2 controls mapped to code and
  tests, secrets kept out of logs and encrypted at rest, an append-only audit trail.
  [Security controls](concepts/security-controls.md)
- **An API that does not break its clients.** A versioned OpenAPI contract, checked in the
  pipeline for drift and breaking changes.
- **English and Italian end to end.** API errors, e-mails, the interface and the documentation.
  [Languages](concepts/languages.md)
- **Quality you can inspect.** Projects rendered and tested on a real PostgreSQL for every
  template change, mutation testing of the security modules, and a browser end-to-end suite
  that opens the e-mails it sends. [Mutation testing](project/mutation-testing.md)

[![Six screens of a generated project: sign-in, organizations, API keys, a new key, administration, API reference](images/screenshots.png)](images/screenshots.png)

A project generated with the default answers, with fictional data.

!!! note "Status"
    Pre-release. The template renders and the generated backend passes its test suite. The
    pages state what exists today; the release notes list what changes.

<div class="grid cards kl-features" markdown>

-   __Assembled, not rewritten__

    ---

    The backend, workers and agent layer come from the Full-Stack AI Agent Template by
    Vstorm; the React frontend from the official Full Stack FastAPI Template. Every import and
    every change is recorded.

    [Assembly](concepts/assembly.md)

-   __One template, several stacks__

    ---

    Besides the AI stack, choose the task queue (Taskiq, Celery, ARQ), the frontend and the CI
    system. The answers stay in the project, so `copier update` brings later template versions.

    [Questions](reference/questions.md)

-   __Ready for operations__

    ---

    PostgreSQL with migrations, Redis, rate limiting, Prometheus metrics, Traefik with HTTPS,
    Kubernetes manifests, and a GitHub or GitLab pipeline.

    [Architecture](concepts/architecture.md)

-   __Built for coding agents__

    ---

    Instructions for agents, roles, process skills, and the official skills of FastAPI,
    Pydantic, LangChain, Qdrant and the React stack, pinned and installed with one command.

    [Agent skills](concepts/agent-skills.md)

</div>
