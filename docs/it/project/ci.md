---
source: project/ci.md
source_hash: 39bbe937e925
---
# Integrazione continua

Keelstone esegue due cancelli. Il cancello delle pull request è veloce e, salvo lo stack di
produzione di una modifica che tocca il deployment, durante l'esecuzione non dipende da nulla
al di fuori di GitHub: un risultato rosso indica un difetto della modifica. Il cancello di rilascio esegue ogni controllo, compresi quelli lenti e quelli che
scaricano immagini di container, prima di un tag e ogni notte.

## Cancello delle pull request

Workflow `.github/workflows/ci.yml`, su ogni pull request e su ogni push su `main`. Ogni job ha
un limite di tempo, un nuovo push su una pull request annulla l'esecuzione che sostituisce e le
cache di uv e Bun vengono ripristinate tra un'esecuzione e l'altra.

| Job | Cosa controlla | Tempo |
| --- | --- | --- |
| `check` | Stile della casa, YAML, lint e tipi stretti degli strumenti, lock delle skill, mirror degli agenti, traduzioni, data limite delle dipendenze, workflow (zizmor, offline; online quando cambia un workflow), test unitari degli strumenti | circa 2 minuti |
| `render` | Il template generato sulla matrice delle risposte (`tests/test_render.py`) | circa 4 minuti |
| `generated` | Il progetto predefinito, generato: lint, tipi, cataloghi dei messaggi e i controlli toccati dalla modifica | da 3 a 15 minuti |
| `security` | Segreti in tutta la storia (gitleaks, da un archivio in cache verificato con il suo digest); le skill degli agenti, quando cambiano il loro lock o l'installatore | circa 1 minuto |
| `docs` | Entrambi i siti di documentazione, in modalità stretta | circa 1 minuto |
| `compose` | Lo stack di produzione del progetto predefinito si costruisce e si avvia (`make prod-local`, poi `make prod-local-check`), quando la modifica raggiunge il controllo deploy qui sotto; altrimenti il job stampa che nessun file legato al deployment è cambiato e termina con successo | da 10 a 20 minuti, o pochi secondi |

I job girano in parallelo: una pull request è verde in circa 5 minuti quando tocca la
documentazione o il frontend, in circa 15 minuti quando tocca l'infrastruttura condivisa.
Un test del progetto generato che dura più di 5 minuti viene considerato bloccato: pytest
scrive lo stack di ogni thread e chiude l'esecuzione (`HANG_SECONDS` in
`tests/test_generated.py`), così il job fallisce e dice dove si è bloccato invece di arrivare al
suo timeout senza log.

### Quali controlli del progetto generato girano

`scripts/affected.py` legge i percorsi cambiati dalla pull request e sceglie i controlli di
`tests/test_generated.py` che raggiungono. Il piano e le sue ragioni sono nel riepilogo del job.

| La modifica tocca | Cosa gira |
| --- | --- |
| Documentazione, frammenti delle note, ruoli degli agenti, script di processo, test di render | Nulla del progetto generato |
| Un modulo del backend | I test del backend che lo importano, direttamente o attraverso altri moduli, e i test che richiedono una fixture del conftest costruita su un modulo che lo importa (la fixture `client` raggiunge ogni route) |
| Un test del backend, o un helper dei test | Quel test, e i test che importano l'helper |
| Un modulo caricato dal router o da uno schema, il client generato, i pacchetti del frontend | Il controllo del contratto dell'API, e la build della documentazione che pubblica il contratto |
| Il frontend | Biome, traduzioni, test unitari e build del frontend |
| File Compose, manifest Kubernetes, il Makefile, i Dockerfile, i file di lock del frontend | I controlli di deployment (configurazioni Compose, segreti di deployment) e lo stack di produzione (job `compose`) |
| Documentazione del template | La build della documentazione del progetto generato |
| Codice del backend che si genera diversamente con altre risposte, o un modulo importato da quel codice | Il controllo dei tipi delle altre risposte (`TYPE_CHECKED_ANSWERS`) |
| Infrastruttura condivisa | Ogni controllo del progetto predefinito, l'intera suite del backend con la copertura |
| Un percorso che nessuna regola conosce, un modulo rimosso, un modulo che nessun test importa | Ogni controllo del progetto predefinito |

L'infrastruttura condivisa è la tenancy, la configurazione e i moduli core, lo strato del
database, le migrazioni, le dipendenze delle richieste, il punto d'ingresso dell'applicazione,
i suoi messaggi, la configurazione dei test e ogni modulo che importa, l'hook di
post-generazione, le domande di Copier, e i workflow e gli strumenti che eseguono i controlli
stessi (compreso il `justfile`). L'elenco è `SHARED` in
`scripts/affected.py`; un test fallisce quando uno dei suoi pattern non corrisponde più a un
file.

La stessa selezione su un branch:

```bash
uv run just affected          # stampa il piano rispetto a origin/main
uv run just test-affected     # genera il progetto predefinito ed esegue il piano
```

I test del backend hanno bisogno di un PostgreSQL e di un Redis o Valkey: `POSTGRES_HOST`,
`POSTGRES_PASSWORD` e `POSTGRES_DB` indicano il primo, `REDIS_HOST` e `REDIS_PORT` il secondo. Un
test saltato fa fallire il controllo, come in CI.

## Cancello di rilascio

Workflow `.github/workflows/release.yml`, su un tag `v*`, su esecuzione manuale e ogni notte
(l'orario è nel workflow). Gira senza cache.

| Job | Cosa controlla |
| --- | --- |
| `checks` | Il cancello delle pull request con `full: true`: ogni controllo del progetto predefinito (l'intera suite del backend su PostgreSQL con la copertura, frontend, contratto dell'API, documentazione, deployment), lo stack di produzione (`compose`, sempre), il controllo dei tipi delle altre risposte con i test dell'agente Pydantic Deep, gli stessi test dopo `uv lock --upgrade` sull'indice di oggi (mai su una pull request: una nuova release a monte può farlo fallire qualunque sia la modifica), gli audit online dei workflow e le skill degli agenti scaricate dalle loro fonti |
| `release-versions` | Ogni combinazione delle risposte risolve il suo backend alla data limite delle dipendenze, e la data limite ha al massimo 45 giorni (`just backend-resolve`): di notte, una data limite vecchia è un avviso con largo anticipo sul tag |
| `e2e` | La suite Playwright del progetto predefinito contro il suo stack di sviluppo |
| `report` | Un fallimento su `main` apre una issue con l'etichetta `ci-nightly`, o commenta quella aperta; la prima esecuzione verde di `main` la chiude. Un tag o un'esecuzione manuale di un altro branch commenta solo una issue già aperta |

Il job di report è l'unico con accesso in scrittura, e solo alle issue.

## Prima di un rilascio

Un rilascio si tagga solo quando:

1. il cancello di rilascio è verde sul commit da taggare (un'esecuzione manuale, o l'ultima
   esecuzione notturna di quel commit);
2. il progetto predefinito è stato usato come lo userebbe un utente: lo stack avviato con
   `make dev`, un amministratore che accede, un'organizzazione creata, un membro invitato, una
   chiave API emessa e usata, una conversazione con l'agente;
3. la pipeline di un progetto generato è verde sul suo repository (il template la distribuisce);
4. le note di rilascio sono costruite da `changes/` (`uv run just release-notes`).

## Controlli obbligatori

La protezione del branch `main` richiede i job del cancello delle pull request: `check`,
`render`, `generated`, `security`, `docs` e `compose`. Il job `compose` mantiene il suo nome
perché il ruleset di `main` lo richiede; è un controllo reale, che avvia lo stack di produzione
ogni volta che la modifica raggiunge il deployment. I job del cancello di rilascio non sono
obbligatori sulle pull request; un loro fallimento è una issue da risolvere prima del tag
successivo.

## Progetti generati

Il workflow GitHub di un progetto generato segue lo stesso principio. Una pull request esegue
lint, tipi, le suite di test del backend e del frontend, il contratto dell'API, la
documentazione e le scansioni di sicurezza; le skill degli agenti si scaricano solo quando
cambiano il loro lock o l'installatore. La build dell'immagine con la sua scansione (`docker`) e
lo stack di produzione (`compose`) girano su una pull request solo quando cambia ciò da cui le
immagini sono costruite: Dockerfile, `pyproject.toml`, `uv.lock`, `package.json`, `bun.lock`, i
file Compose o il Makefile. I push sul branch predefinito, un'esecuzione notturna e
un'esecuzione manuale eseguono ogni job, compresa la suite end-to-end (`e2e`).

La pipeline GitLab applica la stessa regola a `compose` sulle merge request. Non ha un job
end-to-end, costruisce l'immagine solo sul branch predefinito e gira di notte solo con una
pianificazione della pipeline creata nelle impostazioni del progetto.
