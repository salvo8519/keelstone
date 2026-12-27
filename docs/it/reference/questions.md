---
source: reference/questions.md
source_hash: 5895cd2870b3
---
# Domande

Le domande poste da Copier, con il valore predefinito. Le risposte sono registrate in
`.copier-answers.yml`.

| Domanda | Predefinito | Valori |
| --- | --- | --- |
| `project_name` | `my_project` | snake_case: nome del pacchetto Python e della CLI |
| `project_description` | `An enterprise FastAPI service` | Una riga |
| `author_name`, `author_email` | `Your Name`, `you@example.com` | |
| `security_contact` | `author_email`, vuoto finché è un indirizzo `example.com` | Indirizzo per le segnalazioni di vulnerabilità in `SECURITY.md`; vuoto: solo advisory di sicurezza private |
| `timezone` | `UTC` | Fuso orario IANA per scheduler e log |
| `repository_url` | `https://github.com/your-org/<progetto>` | URL HTTPS del repository: sito della documentazione e link di modifica |
| `brand_name` | da `project_name` | Nome del prodotto nell'interfaccia e nella documentazione delle API |
| `brand_primary_color` | `#0B1F3A` | Colore esadecimale a sei cifre |
| `languages` | `en`, `it` | Lingue di API, email e interfaccia; `en` è obbligatoria |
| `web_frontend` | `react` | `react`, `none` |
| `task_backend` | `taskiq` | `taskiq`, `celery`, `arq` |
| `ai_framework` | `pydantic_ai` | `pydantic_ai`, `langgraph`, `langchain`, `deepagents`, `pydantic_deep` |
| `llm_provider` | `openai` | `openai`, `anthropic`, `google`, `openrouter`, `openai_compatible`, `all` |
| `vector_database` | `qdrant` | `none`, `qdrant`, `pgvector` |
| `ci_provider` | `github` | `github`, `gitlab` |
| `kubernetes` | `true` | Manifest Kubernetes |
| `logfire` | `false` | Pydantic Logfire |

`openrouter` e `openai_compatible` richiedono `pydantic_ai` o `pydantic_deep`; Copier rifiuta
le altre combinazioni. `pydantic_deep` non funziona con `arq`: richiedono release di redis
incompatibili. `openai_compatible` copre server on-premise come Ollama e vLLM.

`pgvector` conserva i vettori nel PostgreSQL del progetto, avviato dall'immagine
`pgvector/pgvector` (un PostgreSQL esterno richiede pgvector 0.5 o successivo). Il suo indice
contiene al massimo 2000 dimensioni: a `text-embedding-3-large` e ai modelli di embedding di
Gemini, che ne producono 3072, ne vengono chieste 1536 con `openai`, `openrouter`, `all` e
`google`. Con `openai_compatible` il modello di embedding predefinito è `text-embedding-3-small`;
con `anthropic` gli embedding vengono da Voyage AI. In entrambi i casi un modello oltre il limite
viene rifiutato. Qdrant conserva la dimensione completa. I progetti generati con la 0.1.0
usavano `postgres:16-alpine`: i loro indici si ricostruiscono una volta, prima del primo avvio
sulla nuova immagine (`make dev-db-reindex` o `make prod-db-reindex`, nel `MANUAL_STEPS.md` del
progetto). Con entrambi i database, un modello di embedding che il template non conosce richiede
la sua dimensione nell'impostazione `EMBEDDING_DIMENSIONS` del progetto generato.

`all` installa tutti i provider, e il modello si sceglie durante l'esecuzione, conversazione per
conversazione, con ogni framework per agenti. I modelli si indicano come `<provider>/<model>`
(`openai/gpt-5.5`, `anthropic/claude-opus-4-7`, `google/gemini-2.5-flash`,
`openrouter/deepseek/deepseek-r1`) in `AI_MODEL` e `AI_AVAILABLE_MODELS`.

`langchain`, `deepagents` e `pydantic_deep` vengono generati e sono coperti dai test di
generazione, ma il test end-to-end gira solo sui valori predefiniti.

## Scelte fisse

Alcune scelte non sono domande, perché Keelstone è costruito intorno a esse: PostgreSQL con
SQLAlchemy, Redis con cache e rate limiting, organizzazioni con ruoli (multi-tenant), email via
SMTP, streaming via WebSocket, metriche Prometheus, Traefik con HTTPS, Python 3.13.
