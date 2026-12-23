<!-- i18n source: getting-started.md source_hash: ba2fb453d14b -->
# Per iniziare

## Requisiti

- Docker, per avviare lo stack
- Python 3.13 e [uv](https://docs.astral.sh/uv/), per lavorare sul backend
- [Bun](https://bun.sh/), quando il progetto ha il frontend React

## Avviare lo stack

```bash
cp backend/.env.example backend/.env
make dev
```

`make dev` costruisce l'immagine del backend e avvia i servizi con Docker Compose. `make help`
elenca tutti i comandi.

Lo stack non recapita email: Mailpit le riceve tutte (reimpostazione della password, link di
accesso, inviti, conferme di indirizzo) e le mostra su <http://localhost:8025>. Le impostazioni
che le inviano a Mailpit sono in `mailpit/development.env`, letto dopo `backend/.env` dall'API e
dai worker: in questi stack sostituiscono le impostazioni email di `backend/.env`
(`EMAIL_PROVIDER` e le impostazioni `SMTP_`). Mailpit non ha autenticazione: chiunque su questa
macchina, e ogni container dello stack, può leggere le email, link compresi. Usare lo stack solo
con account di prova.

Fuori da questi stack l'API invia tramite `SMTP_HOST` sulla porta 587 con STARTTLS, i valori
predefiniti (`SMTP_PORT=587`, `SMTP_TLS=false`); con `SMTP_USER` impostato, un server che non
offre STARTTLS non riceve alcuna credenziale e il messaggio non viene inviato. `SMTP_TLS=true`
sceglie il TLS dall'inizio della connessione, di solito sulla porta 465.

## Raggiungere lo stack da un'altra macchina

Gli stack della macchina dello sviluppatore (`docker-compose.yml`, `docker-compose.dev.yml`,
`docker-compose.frontend.yml`, `docker-compose.prod-local.yml`) pubblicano ogni porta solo su
`127.0.0.1`, e `make run` serve l'API sullo stesso indirizzo. Nulla è raggiungibile dalla rete:
Docker pubblica le porte scavalcando i firewall dell'host come ufw e firewalld, e i database di
sviluppo contengono spesso documenti reali caricati per le prove.

Quando lo stack gira su una macchina di sviluppo remota, si inoltrano via SSH le porte che
servono e le si apre sulla propria macchina come `localhost`:

```bash
ssh -N -L 8000:localhost:8000 -L 3000:localhost:3000 tu@macchina-di-sviluppo
```

Il comando inoltra l'API (8000) e il frontend (3000); per un client del database si aggiunge
`-L 5432:localhost:5432`. Il browser carica il frontend e chiama l'API su `localhost`, quindi
l'indirizzo predefinito dell'API nel frontend e le origini ammesse dall'API funzionano senza
modifiche.

## Lavorare sul backend

```bash
make install   # dipendenze del backend e hook di pre-commit
make test      # suite di test del backend
make lint      # lint e controllo dei tipi
```

I test che richiedono PostgreSQL (row level security, API key, migrazioni) usano il database
di `backend/.env` e si saltano da soli quando non è raggiungibile.

## Lavorare sul frontend

```bash
cd frontend
bun install
bun run dev         # server di sviluppo
bun run test:unit   # test unitari, eseguiti anche in CI
bun run lint        # Biome
```

I test end-to-end (Playwright, `frontend/tests`) girano sullo stack di sviluppo, sul server
Vite (avviato dai test sulla porta 3000, l'indirizzo del frontend che l'API consente) e su
Mailpit, dove i test leggono i link inviati per email:

```bash
RATE_LIMITS_DISABLED=true make dev seed   # lo stack, senza limiti di frequenza, e il suo amministratore
cd frontend && bunx playwright install chromium && cd ..
make e2e
```

La suite accede e registra utenti più spesso di quanto consenta il limite di accesso (5
richieste ogni 15 minuti per indirizzo): `RATE_LIMITS_DISABLED=true` disattiva i limiti per
l'esecuzione, e un avvio in staging o produzione lo rifiuta. Al termine eseguire di nuovo
`make dev` senza la variabile. Il job `e2e` del workflow GitHub esegue gli stessi comandi a ogni
push sul ramo principale, ogni notte e su richiesta (circa 15 minuti), non sulle pull request, e
conserva il report di Playwright quando un test fallisce. Le esecuzioni pianificate consumano
minuti di Actions, e GitHub le disattiva dopo 60 giorni senza attività in un repository
pubblico: il workflow si riattiva dalla scheda Actions.

Gli interruttori di sviluppo, `RATE_LIMITS_DISABLED` e la password pubblicata
dell'amministratore di sviluppo (rifiutata da `user create` in un ambiente di rilascio), sono
accettati con `ENVIRONMENT` impostato a `local` o `development`. Un server di sviluppo
raggiungibile da una rete gira con `ENVIRONMENT=staging` e i suoi controlli, oppure non li usa.

## Traduzioni

API, email e interfaccia seguono le [lingue](concepts/languages.md) del progetto.
`make i18n-check` fallisce su qualsiasi messaggio del backend senza traduzione; nel frontend fa
lo stesso `bun run i18n:check`.

## Documentazione

Questo sito è costruito con [Zensical](https://zensical.org) a partire da `docs/`: pagine
inglesi in `docs/en`, traduzioni in `docs/<lingua>`.

```bash
make docs          # tutte le edizioni, in modalità strict, con il riferimento di API e impostazioni
make docs-serve    # anteprima dal vivo; DOCS_LANG=it make docs-serve per l'edizione italiana
make docs-check    # traduzioni mancanti o non aggiornate
```

Le pagine di riferimento delle [API](reference/api.md) e delle
[impostazioni](reference/settings.md) vengono generate dal codice a ogni build, quindi non
possono restare indietro. Una pagina tradotta registra la versione della pagina inglese da cui è
stata tradotta: dopo aver tradotto si esegue
`python scripts/i18n.py stamp docs/<lingua>/<pagina>.md`. La CI costruisce il sito, fallisce su
link rotti e traduzioni non aggiornate e lo pubblica dal ramo principale.

Per i caratteri il sito non carica nulla da terze parti: il caricamento di Google Fonts del tema
è disattivato (`font = false` in `zensical.toml`) e il sito serve Inter da sé, da
`docs/_shared/assets/fonts/inter` (SIL Open Font License 1.1, con il testo della licenza
accanto) e da `docs/_shared/stylesheets/fonts.css`. I blocchi di codice usano il carattere
monospaziato di sistema del lettore.
