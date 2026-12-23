# 0004. Backend versions of generated projects

Status: Accepted on 2026-12-23. Issue: #92.

## Context

The backend of a generated project declares version ranges (`template/backend/pyproject.toml.jinja`)
and the post-generation task resolves them with `uv lock` on the day of generation. Two projects
generated on different days got different trees, and a release published after Keelstone's tests
ran could break a fresh project. It happened twice with Pydantic Deep: `pydantic-deep` 0.3 declares
no upper bound on `pydantic-ai-harness`. Harness 0.83 (2026-12-19) puts the memory snapshot in a
block that pydantic-deep reads as the user's message, so a resumed conversation loses its history
(issue #92); harness 1.0 (2026-12-23) removed `FileStore`, which pydantic-deep 0.3 imports, so the
application did not start.

The project lock itself was already in place: generated projects commit `backend/uv.lock`, their
CI and backend image install with `uv sync --locked`, and Dependabot or Renovate update the lock.
What was missing is a lock that starts from the versions Keelstone tested.

Neither upstream source covers this. The official FastAPI template is one project and commits
one `uv.lock`. The Vstorm template resolves at generation, as Keelstone did.

## Options

1. **One constraints list** of exact versions for the union of every dependency the template can
   declare, applied when the project is locked. It does not exist: the union cannot be installed
   together. ARQ caps redis below 6 and Pydantic Deep needs redis 7.4 or later, so redis has no
   single version for every answer. uv also
   ignores constraint files in `uv lock`; constraints in `[tool.uv]` would stay in the project
   and hold Dependabot back.
2. **A lock per combination of answers.** Exact, but 792 valid combinations with 732 distinct
   dependency sets to keep.
3. **A cutoff date.** The project is locked with `uv lock --exclude-newer <cutoff>`: uv sees only
   the releases published before it, for every package, direct or indirect, on every answer.

## Decision

Option 3.

- **One value.** `dependency_cutoff` in `copier.yml` (UTC). The post-generation task locks a new
  project at the cutoff, then locks again without it: uv keeps every version and drops the cutoff
  from `uv.lock`, so later updates are not held back.
- **`copier update`.** An existing lock is only brought in line with the new `pyproject.toml`
  (`uv lock` without the cutoff). Packages that stay compatible keep their versions; a new or
  changed requirement resolves at the day of the update, not at the cutoff. To get the tested
  versions, run `uv lock --exclude-newer <cutoff> && uv lock` in `backend/` with the cutoff of
  the new Keelstone release (`dependency_cutoff` in its `copier.yml`).
- **Known breaks are bounded in the template.** A bound that must survive the first update goes
  in the generated `pyproject.toml`, with its reason: `pydantic-ai-harness<0.83` for Pydantic
  Deep (`[tool.uv] constraint-dependencies`, because the harness is not a direct dependency), the
  same bound that pydantic-deep 0.5.1 declares.
- **Refresh on purpose.** `uv run just backend-cutoff` moves the cutoff back from today by
  `dependency_cooldown_days` (seven), the same value as the cooldown of Dependabot and Renovate
  in generated projects. The pull request runs the render matrix and the generated
  tests at the new date.
- **Checks.** `just check` refuses a malformed cutoff or one in the future
  (`scripts/backend_versions.py check`). The render tests assert, on the three cases of their
  matrix, that the project has a lock that `uv lock --check` accepts and that carries no cutoff,
  and that the default project's lock equals a fresh resolution at the cutoff. The generated
  tests install with `uv sync --locked`, import the application, run the Pydantic Deep agent
  tests, and run them again after `uv lock --upgrade` at today's index, so a bound that no
  longer holds is found before a user's update finds it. The release gate (`release.yml`: tags,
  nightly and on demand; `just backend-resolve`) locks every combination of the answers at the
  cutoff (84 largest dependency sets; a subset of a set that resolves resolves too) and refuses
  a cutoff older than 45 days.
- **Combinations that cannot be installed are refused.** The first run of the release check found
  one: Pydantic Deep with ARQ. Copier now refuses it.

## Consequences

- Every project generated from one Keelstone release gets the same versions for the same
  answers, whatever the day, and those are the versions the release was tested with.
- An upstream release reaches new projects only after the maintainer moves the cutoff and the
  tests pass. If nobody moves it, the release gate stops the next release.
- The versions are not listed in the repository: they are the index as of a date. A release
  yanked from the index after the cutoff changes the resolution; uv then picks the next
  version allowed.
- After generation the project owns its lock. Dependabot updates the direct dependencies;
  Renovate also refreshes the indirect ones (weekly lock file maintenance, without cooldown:
  Renovate cannot pass it to uv); `uv lock --upgrade` does it by hand.
