<!-- i18n source: reference/api.md source_hash: af49ca4861f6 -->
# API

Tutti gli endpoint delle API, raggruppati per tag, generati dal codice a ogni build di questo
sito. Il riferimento interattivo, con gli schemi e le richieste da inviare, è su `/docs` di
un'istanza avviata (ambienti local, development e staging). Gli errori seguono il
[formato Problem Details](../concepts/languages.md#errori).

Una richiesta che non supera la validazione risponde 422 con `detail`, l'elenco delle sue
violazioni, ciascuna con `loc` (dove), `msg` (perché, in inglese) e `type` (un codice stabile su
cui decidere). I valori inviati non vengono ripetuti: i campi `input` e `ctx`, che lo schema del
documento OpenAPI ammette, non sono mai valorizzati, così un proxy o un log di accesso che
registra i corpi delle risposte non contiene mai una password o un token. Una WebSocket respinta
dalla validazione si chiude con il codice 1008 e un motivo che riporta le stesse violazioni in
JSON compatto; quando non stanno nei 123 byte del motivo di chiusura sono riportate senza `msg`,
e quando neppure così ci stanno il motivo è `Request validation failed`.

## Il contratto

Il documento OpenAPI è conservato nel repository, in `openapi/openapi.json`, e pubblicato con
questo sito in `/openapi.json`. È il contratto delle API:

| Passo | Cosa succede |
| --- | --- |
| Esportazione | `cd backend && uv run python ../scripts/openapi.py export` lo scrive dal codice, con le impostazioni predefinite, così è uguale su ogni macchina |
| Revisione | Una modifica alle API compare nella pull request come modifica di questo file |
| Disallineamento | La pipeline fallisce quando il file non corrisponde al codice (`openapi.py check`) |
| Modifiche incompatibili | La pipeline lo confronta con il branch di destinazione tramite oasdiff e fallisce su una modifica incompatibile |
| Client | Il client del frontend è generato da questo file (`scripts/generate-client.sh`), e la pipeline fallisce quando il client nel repository non è aggiornato |
| Versione | `info.version` è la versione del pacchetto backend in `backend/pyproject.toml` |

Una modifica incompatibile (un endpoint o un campo rimosso, un nuovo parametro obbligatorio, un
tipo più ristretto) va in una nuova versione delle API con un nuovo prefisso, come `/api/v2`,
mentre `/api/v1` continua a funzionare finché i suoi client non sono passati alla nuova.

--8<-- ".generated/docs/it/reference/api.md"
