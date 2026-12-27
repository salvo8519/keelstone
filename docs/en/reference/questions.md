# Questions

The questions Copier asks, with their default. Answers are recorded in `.copier-answers.yml`.

| Question | Default | Values |
| --- | --- | --- |
| `project_name` | `my_project` | snake_case: Python package and CLI name |
| `project_description` | `An enterprise FastAPI service` | One line |
| `author_name`, `author_email` | `Your Name`, `you@example.com` | |
| `security_contact` | `author_email`, empty while it is an `example.com` address | Address for vulnerability reports in `SECURITY.md`; empty: private security advisories only |
| `timezone` | `UTC` | IANA timezone for schedulers and logs |
| `repository_url` | `https://github.com/your-org/<project>` | HTTPS URL of the repository: documentation site and edit links |
| `brand_name` | from `project_name` | Product name in the UI and the API reference |
| `brand_primary_color` | `#0B1F3A` | Six-digit hex color |
| `languages` | `en`, `it` | Languages of the API, emails and interface; `en` is required |
| `web_frontend` | `react` | `react`, `none` |
| `task_backend` | `taskiq` | `taskiq`, `celery`, `arq` |
| `ai_framework` | `pydantic_ai` | `pydantic_ai`, `langgraph`, `langchain`, `deepagents`, `pydantic_deep` |
| `llm_provider` | `openai` | `openai`, `anthropic`, `google`, `openrouter`, `openai_compatible`, `all` |
| `vector_database` | `qdrant` | `none`, `qdrant`, `pgvector` |
| `ci_provider` | `github` | `github`, `gitlab` |
| `kubernetes` | `true` | Kubernetes manifests |
| `logfire` | `false` | Pydantic Logfire |

`openrouter` and `openai_compatible` require `pydantic_ai` or `pydantic_deep`; Copier refuses
other combinations. `pydantic_deep` does not run with `arq`: they need incompatible redis
releases. `openai_compatible` covers on-premise servers such as Ollama and vLLM.

`pgvector` keeps the vectors in the project's PostgreSQL, run from the `pgvector/pgvector` image
(an external PostgreSQL needs pgvector 0.5 or later). Its index holds at most 2000 dimensions:
`text-embedding-3-large` and the Gemini embedding models, which produce 3072, are asked for 1536
with `openai`, `openrouter`, `all` and `google`. With `openai_compatible` the default embedding
model is `text-embedding-3-small`; with `anthropic` the embeddings come from Voyage AI. With
both, a model over the limit is refused. Qdrant keeps the full dimension. Projects generated
with 0.1.0 ran `postgres:16-alpine`: their indexes are rebuilt once, before the first start on
the new image (`make dev-db-reindex` or `make prod-db-reindex`, in the project's
`MANUAL_STEPS.md`). With either database, an embedding model that the template does not know
needs its dimension in the `EMBEDDING_DIMENSIONS` setting of the generated project.

`all` installs every provider, and the model is chosen at run time, conversation by conversation,
with every agent framework. Models are named `<provider>/<model>` (`openai/gpt-5.5`,
`anthropic/claude-opus-4-7`, `google/gemini-2.5-flash`, `openrouter/deepseek/deepseek-r1`) in
`AI_MODEL` and `AI_AVAILABLE_MODELS`.

`langchain`, `deepagents` and `pydantic_deep` render and are covered by the render tests, but
the end-to-end test runs on the defaults only.

## Fixed choices

Some choices are not questions, because Keelstone is built around them: PostgreSQL with
SQLAlchemy, Redis with caching and rate limiting, organizations with roles (multi-tenant),
email over SMTP, WebSocket streaming, Prometheus metrics, Traefik with HTTPS, Python 3.13.
