# Continuous integration

Keelstone runs two gates. The pull request gate is fast and, except for the production stack
of a change that reaches the deployment, depends on nothing outside GitHub at run time, so a
red result means a defect in the change. The release gate runs every check, including the slow
ones and the ones that pull container images, before a tag and every night.

## Pull request gate

Workflow `.github/workflows/ci.yml`, on every pull request and every push to `main`. Every job
has a time limit, a new push to a pull request cancels the run it supersedes, and the uv and
Bun caches are restored between runs.

| Job | What it checks | Time |
| --- | --- | --- |
| `check` | House style, YAML, lint and strict types of the tooling, skills lock, agent mirrors, translations, the dependency cutoff, workflows (zizmor, offline; online when a workflow changes), unit tests of the tooling | about 2 minutes |
| `render` | The template rendered over the answer matrix (`tests/test_render.py`) | about 4 minutes |
| `generated` | The default project, rendered: lint, types, message catalogs, and the checks the change affects | 3 to 15 minutes |
| `security` | Secrets in the whole history (gitleaks, a cached archive checked against its digest); the agent skills, when their lock or installer changes | about 1 minute |
| `docs` | Both documentation sites, strict | about 1 minute |
| `compose` | The production stack of the default project builds and starts (`make prod-local`, then `make prod-local-check`), when the change reaches the deploy check below; otherwise the job prints that no deploy-related file changed and succeeds | 10 to 20 minutes, or seconds |

The jobs run in parallel: a pull request is green in about 5 minutes when it touches
documentation or the frontend, and in about 15 minutes when it touches shared infrastructure.
A test of the generated project that runs longer than 5 minutes is taken for a hang: pytest
dumps the stack of every thread and ends the run (`HANG_SECONDS` in `tests/test_generated.py`),
so the job fails and names where it hung instead of reaching its timeout without a log.

### Which checks of the generated project run

`scripts/affected.py` reads the paths the pull request changes and selects the checks of
`tests/test_generated.py` they reach. The plan and its reasons are in the summary of the job.

| The change touches | What runs |
| --- | --- |
| Documentation, changes, agent roles, process scripts, render tests | Nothing of the generated project |
| A backend module | The backend tests that import it, directly or through other modules, and the tests that request a fixture of the conftest built on a module that does (the `client` fixture reaches every route) |
| A backend test, or a helper of the tests | That test, and the tests that import the helper |
| A module the router or a schema loads, the generated client, the frontend packages | The API contract check, and the documentation build that publishes the contract |
| The frontend | Biome, translations, unit tests and the build of the frontend |
| Compose files, Kubernetes manifests, the Makefile, Dockerfiles, the frontend lock files | The deployment checks (Compose configurations, deployed secrets) and the production stack (job `compose`) |
| Documentation of the template | The documentation build of the generated project |
| Backend code that renders differently with other answers, or a module that such code imports | The type check of the other answers (`TYPE_CHECKED_ANSWERS`) |
| Shared infrastructure | Every check of the default project, the whole backend suite with coverage |
| A path no rule knows, a removed module, a module no test imports | Every check of the default project |

Shared infrastructure is tenancy, the configuration and the core modules, the database layer,
migrations, request dependencies, the application entry point, its messages, the test
configuration and every module it imports, the post-generation hook, the questions of Copier,
and the workflows and tools that run the checks themselves (the `justfile` included). The list is `SHARED` in `scripts/affected.py`; a test fails
when one of its patterns no longer matches a file.

Run the same selection on a branch:

```bash
uv run just affected          # print the plan against origin/main
uv run just test-affected     # render the default project and run the plan
```

The backend tests need a PostgreSQL and a Redis or Valkey: `POSTGRES_HOST`, `POSTGRES_PASSWORD`
and `POSTGRES_DB` name the first, `REDIS_HOST` and `REDIS_PORT` the second. A skipped test fails
the check, as in CI.

## Release gate

Workflow `.github/workflows/release.yml`, on a tag `v*`, on a manual run and every night (the
schedule is in the workflow). It runs without caches.

| Job | What it checks |
| --- | --- |
| `checks` | The pull request gate with `full: true`: every check of the default project (the whole backend suite on PostgreSQL with coverage, frontend, API contract, documentation, deployment), the production stack (`compose`, always), the type check of the other answers with the agent tests of Pydantic Deep, the same tests after `uv lock --upgrade` at today's index (never on a pull request: a new upstream release can fail it whatever the change), the online audits of the workflows and the agent skills fetched from their sources |
| `release-versions` | Every combination of the answers resolves its backend at the dependency cutoff, and the cutoff is at most 45 days old (`just backend-resolve`): nightly, an old cutoff is a warning well before the tag |
| `e2e` | The Playwright suite of the default project against its development stack |
| `report` | A failure on `main` opens one issue labelled `ci-nightly`, or comments on the open one; the next green run of `main` closes it. A tag or a manual run of another branch only comments on an open issue |

The report job is the only one with write access, and only to issues.

## Before a release

A release is tagged only when:

1. the release gate is green on the commit to tag (a manual run, or the last nightly run of
   that commit);
2. the default project has been used as a user would: the stack started with `make dev`, an
   administrator signed in, an organization created, a member invited, an API key issued and
   used, a conversation with the agent;
3. the pipeline of a generated project is green on its own repository (the template ships it);
4. the release notes are built from `changes/` (`uv run just release-notes`).

## Required checks

The branch protection of `main` requires the jobs of the pull request gate: `check`,
`render`, `generated`, `security`, `docs` and `compose`. The job `compose` keeps its name
because the ruleset of `main` requires it; it is a real check, which starts the production
stack whenever the change reaches the deployment. The jobs of the release gate are not
required on pull requests; a failure of them is an issue to fix before the next tag.

## Generated projects

The GitHub workflow of a generated project follows the same principle. A pull request runs
lint, types, the backend and frontend test suites, the API contract, the documentation and the
security scans; the agent skills are fetched only when their lock or installer changes. The
image build with its scan (`docker`) and the production stack (`compose`) run on a pull request
only when it changes what the images are built from: Dockerfiles, `pyproject.toml`, `uv.lock`,
`package.json`, `bun.lock`, the Compose files or the Makefile. Pushes to the default branch, a
nightly run and a manual run run every job, the end-to-end suite (`e2e`) included.

The GitLab pipeline applies the same rule to `compose` on merge requests. It has no
end-to-end job, builds the image on the default branch only, and runs nightly only with a
pipeline schedule created in the project settings.
