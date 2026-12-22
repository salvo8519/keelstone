# Getting started

## Requirements

- Docker, to run the stack
- Python 3.13 and [uv](https://docs.astral.sh/uv/), to work on the backend
- [Bun](https://bun.sh/), when the project has the React frontend

## Run the stack

```bash
cp backend/.env.example backend/.env
make dev
```

`make dev` builds the backend image and starts the services with Docker Compose. `make help`
lists every command.

The stack delivers no e-mail: Mailpit receives every one (password reset, sign-in links,
invitations, address confirmations) and shows it on <http://localhost:8025>. The settings that
send to it are in `mailpit/development.env`, read after `backend/.env` by the API and the
workers: they override the e-mail settings of `backend/.env` (`EMAIL_PROVIDER` and the `SMTP_`
settings) in these stacks. Mailpit has no authentication: anyone on this machine, and every
container of the stack, can read the e-mails, links included. Use the stack with test accounts
only.

Outside these stacks the API sends through `SMTP_HOST` on port 587 with STARTTLS, the defaults
(`SMTP_PORT=587`, `SMTP_TLS=false`); with `SMTP_USER` set, a server that does not offer STARTTLS
receives no credential and the message is not sent. `SMTP_TLS=true` selects TLS from the start
of the connection, usually on port 465.

## Reach the stack from another machine

The stacks of a developer's machine (`docker-compose.yml`, `docker-compose.dev.yml`,
`docker-compose.frontend.yml`, `docker-compose.prod-local.yml`) publish every port on
`127.0.0.1` only, and `make run` serves the API on the same address. Nothing is reachable from
the network: Docker publishes ports past host firewalls such as ufw and firewalld, and
development databases often hold real documents loaded for testing.

When the stack runs on a remote development machine, forward the ports you need through SSH
and open them on your own machine as `localhost`:

```bash
ssh -N -L 8000:localhost:8000 -L 3000:localhost:3000 you@dev-machine
```

This forwards the API (8000) and the frontend (3000); add `-L 5432:localhost:5432` for a
database client. The browser loads the frontend and calls the API on `localhost`, so the
default API address of the frontend and the allowed origins of the API work unchanged.

## Work on the backend

```bash
make install   # backend dependencies and pre-commit hooks
make test      # backend test suite
make lint      # lint and type checks
```

The tests that need PostgreSQL (row level security, API keys, migrations) run against the
database of `backend/.env` and skip themselves when it is not reachable.

## Work on the frontend

```bash
cd frontend
bun install
bun run dev         # development server
bun run test:unit   # unit tests, also run in CI
bun run lint        # Biome
```

The end-to-end tests (Playwright, `frontend/tests`) run against the development stack, the
Vite server (started by the tests on port 3000, the frontend address the API allows) and
Mailpit, where the tests read the links sent by e-mail:

```bash
RATE_LIMITS_DISABLED=true make dev seed   # the stack, without rate limits, and its administrator
cd frontend && bunx playwright install chromium && cd ..
make e2e
```

The suite signs in and registers more often than the sign-in limit allows (5 requests every
15 minutes per address): `RATE_LIMITS_DISABLED=true` switches the limits off for the run, and a
staging or production start refuses it. Run `make dev` again without it afterwards. The job
`e2e` of the GitHub workflow runs the same commands on pushes to the main branch, every night
and on demand (about 15 minutes), not on pull requests, and keeps the Playwright report when a
test fails. Scheduled runs consume Actions minutes, and GitHub disables them after 60 days
without activity in a public repository: re-enable the workflow from the Actions tab.

The development switches, `RATE_LIMITS_DISABLED` and the published password of the
development administrator (refused by `user create` when deployed), are accepted with
`ENVIRONMENT` set to `local` or `development`. A development server that is reachable from a
network runs with `ENVIRONMENT=staging` and its checks, or does not use them.

## Translations

The API, the emails and the interface follow the [languages](concepts/languages.md) of the
project. `make i18n-check` fails on any backend message without a translation; in the
frontend, `bun run i18n:check` does the same.

## Documentation

This site is built with [Zensical](https://zensical.org) from `docs/`: English pages in
`docs/en`, translations in `docs/<language>`.

```bash
make docs          # every edition, strict, with the API and settings reference
make docs-serve    # live preview; DOCS_LANG=it make docs-serve for the Italian edition
make docs-check    # translations missing or out of date
```

The [API](reference/api.md) and [settings](reference/settings.md) reference pages are generated
from the code at every build, so they cannot fall behind it. A translated page records the
version of the English page it was translated from: after translating, run
`python scripts/i18n.py stamp docs/<language>/<page>.md`. CI builds the site, fails on broken
links and stale translations, and publishes it from the main branch.

The site loads nothing from third parties for its type: the theme's Google Fonts loading is off
(`font = false` in `zensical.toml`) and the site serves Inter itself, from
`docs/_shared/assets/fonts/inter` (SIL Open Font License 1.1, licence text alongside) and
`docs/_shared/stylesheets/fonts.css`. Code blocks use the reader's system monospace font.
