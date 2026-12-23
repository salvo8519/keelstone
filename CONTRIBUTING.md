# Contributing to Keelstone

Thank you for helping. Keelstone is a template: every change is judged by the projects it
generates, so a change to `template/` is tested on a rendered project.

## Set up

```bash
uv sync --all-groups
uv run pre-commit install
uv run just skills        # optional: official skills for coding agents
```

## Work on an issue

1. Pick or open an issue on GitHub, in a milestone. Release work is one issue per roadmap
   block (`docs/en/project/roadmap.md`); each pull request is one vertical slice of about 800
   changed lines at most, merged as soon as it is green.
2. Create a branch `<type>/<issue>-<slug>` from `main` (types: feat, fix, docs, refactor, test,
   build, ci, chore).
3. Before writing code for the template, look for it in the two upstream sources recorded in
   `PROVENANCE.md`. Import first; write new code only where neither source covers the need.
4. Record every change to an imported file in the table of `PROVENANCE.md`.
5. Write the test first where it pays: a render test in `tests/`, or a test of the generated
   backend in `template/backend/tests/`.
6. Run `uv run just check`, and `uv run just test-affected` for changes to the template: it
   renders the default project and runs the checks the branch reaches, as the pull request
   gate does (`docs/en/project/ci.md`). `uv run just test-generated` runs all of them, as the
   release gate does.
7. Open a pull request with the template in `.github/pull_request_template.md`. Commits follow
   Conventional Commits, in English; the pull request is squash-merged.

## Documentation

English under `docs/en/` is the source. Change the Italian page under `docs/it/` in the same
pull request and stamp it: `uv run python scripts/i18n.py stamp docs/it/<page>.md`. A
user-facing change adds a fragment in `changes/`.

## House style

No emoji, icons or decorative symbols in any file, commit or pull request. Corporate, precise
English. `uv run just style` checks the repository and the render tests check generated
projects.

## Pinned versions

Every tool and action is pinned, in the repository and in generated projects. Dependabot
(`.github/dependabot.yml`) proposes updates for the repository's actions, its Python tooling
and the template's frontend packages, each release after a seven-day cooldown. It cannot see
the pins inside the template: the commit SHAs of the actions in
`template/.github/workflows/ci.yml.jinja` and the tool versions in `copier.yml`
(`uv_version`, `bun_version`, `oasdiff_version`, `gitleaks_version` with `gitleaks_sha256`,
`garage_image`). Update those by hand: take
the commit of a release tag with `git ls-remote https://github.com/<owner>/<repo>
refs/tags/<tag>` (the `^{}` line for an annotated tag) and keep the version in the comment.
`tests/test_render.py` keeps the uv, Bun and gitleaks versions of this repository's workflows
equal to the template's.

The backend packages of generated projects are resolved at `dependency_cutoff` in `copier.yml`
(decision record 0004). Move it with `uv run just backend-cutoff`, then run `uv run just test`
and `uv run just test-generated` in the same pull request; `uv run just backend-resolve` locks
every combination of the answers at the cutoff. The release gate refuses a cutoff older than
45 days.

Container images in the template are pinned by tag, not by digest: a digest is read from the
registry and some tags depend on the answers (the Python version). Generated projects pin them
once: Renovate does it on its first run (`docker:pinDigests` in `renovate.json`); with
Dependabot, which only keeps an existing digest current, the step from a machine with registry
access is in the generated `CONTRIBUTING.md`, Container images.

## Re-sync with the upstream templates

Follow `PROVENANCE.md`, Re-sync procedure, or the `/upstream-sync` skill.
