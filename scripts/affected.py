"""The checks of the default generated project that a change affects: the targeted job of the
pull request gate (docs/en/project/ci.md). The release gate runs every check.

    python scripts/affected.py plan --base origin/main      # what a branch would run
    python scripts/affected.py plan --files a.py b.py       # what a list of paths would run
    python scripts/affected.py run --base origin/main       # render and run it (pytest)
    python scripts/affected.py run --all                    # every check, as the release gate
    python scripts/affected.py affects deploy --base HEAD^1 # whether one check is affected

A check is a test of tests/test_generated.py (CHECKS). The backend tests are chosen from the
imports of the rendered backend: a test runs when it imports, directly or through other
modules, a module the change touches. Shared infrastructure (tenancy, configuration, database,
migrations, dependencies, the test configuration, the answers of Copier) runs everything, and
so does a path no rule knows: an unknown change is never a change that runs nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path

import _git
import yaml

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = "template/"
BACKEND = "template/backend/"
GENERATED_TESTS = "tests/test_generated.py"
# The environment variable that hands the backend selection to tests/test_generated.py: a JSON
# list of test paths of the generated backend. Unset: the whole suite, with coverage.
BACKEND_TESTS_ENV = "KEELSTONE_BACKEND_TESTS"

# Every test of tests/test_generated.py belongs to one check (a test enforces it).
CHECKS: dict[str, tuple[str, ...]] = {
    "backend": ("test_default_project_backend_passes_its_checks",),
    "answers": (
        "test_other_answers_pass_lint_and_type_checks",
        "test_pydantic_deep_agent_keeps_its_history",
    ),
    "frontend": ("test_default_project_frontend_passes_its_checks",),
    "contract": ("test_default_project_api_contract",),
    "docs": ("test_default_project_documentation_builds",),
    "deploy": (
        "test_default_project_compose_stacks_are_valid",
        "test_prod_local_secrets_start_in_production",
        "test_kubernetes_secret_stand_ins_do_not_start_in_production",
    ),
    # Reads today's package index: a new release upstream can fail it whatever the change, so it
    # runs in the release gate only (RELEASE_ONLY), never in the pull request gate.
    "upgrade": ("test_pydantic_deep_agent_survives_a_lock_upgrade",),
}
RELEASE_ONLY = ("upgrade",)
# A full run of the default project; "answers" joins it only when the change can render
# differently with other answers (answers_reason).
DEFAULT_PROJECT = ("backend", "frontend", "contract", "docs", "deploy")

# With the default render, these cover every value of the task queue, agent framework, LLM
# provider and vector database answers, and Logfire: code rendered only with one of them is
# type checked, and its settings checked for an effect, before a release, not first in a
# generated project's CI.
TYPE_CHECKED_ANSWERS: list[dict[str, object]] = [
    {
        "task_backend": "celery",
        "ai_framework": "langgraph",
        "llm_provider": "anthropic",
        "vector_database": "pgvector",
        "logfire": True,
    },
    {
        "task_backend": "arq",
        "ai_framework": "langchain",
        "llm_provider": "google",
        "vector_database": "pgvector",
    },
    {"ai_framework": "deepagents", "llm_provider": "all", "vector_database": "none"},
    {"ai_framework": "pydantic_deep", "llm_provider": "openrouter"},
    {"llm_provider": "openai_compatible", "vector_database": "pgvector"},
]

# Paths that every check depends on. Outside template/: what renders the template or runs the
# checks. Inside: tenancy, configuration, database, migrations, request dependencies, the
# application and its messages, the test configuration, the post-generation hook.
SHARED = (
    "copier.yml",
    "copier/*",
    "pyproject.toml",
    "uv.lock",
    "tests/conftest.py",
    GENERATED_TESTS,
    "scripts/affected.py",
    "scripts/_git.py",
    "scripts/backend_versions.py",
    "tests/test_backend_versions.py",
    "justfile",
    ".github/workflows/*",
    "template/_post_gen.py.jinja",
    "template/_includes/*",
    "template/{{_copier_conf.answers_file}}.jinja",
    "template/VERSION",
    "template/backend/pyproject.toml.jinja",
    "template/backend/alembic.ini",
    "template/backend/alembic/*",
    "template/backend/app/__init__.py*",
    "template/backend/app/main.py*",
    "template/backend/app/core/*",
    "template/backend/app/db/*",
    "template/backend/app/locales/*",
    "template/backend/app/api/deps.py*",
    "template/backend/app/api/rate_limit_deps.py*",
    "template/backend/app/api/router.py*",
    "template/backend/app/api/exception_handlers.py*",
    "template/backend/tests/__init__.py",
    "template/backend/tests/conftest.py*",
    "template/*tenan*",
)

# What the database rules are built from: the migrations, the rules of row level security, the
# models (columns, defaults, constraints) and the schema of the security tests. Their
# equivalence test (tests/test_schema_equivalence_postgres.py) runs on the default project with
# the backend tests and on the Pydantic Deep project, whose projects add rules, with the answers
# check. The migrations and the rules are in SHARED too, which runs every check of the default
# project but not the answers check: these entries add it, so a change to them is compared on
# both projects.
RULES = (
    "template/backend/alembic/versions/*",
    "template/backend/app/db/tenancy*",
    "template/backend/app/db/models/*",
    "template/backend/tests/postgres.py*",
    "template/backend/tests/test_schema_equivalence_postgres.py*",
)

# Paths of the template mapped to checks, first match wins. The backend modules are not listed:
# their tests come from the imports (BackendGraph).
TEMPLATE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("template/frontend/src/client/*", ("frontend", "contract")),
    ("template/frontend/openapi-ts.config.ts", ("frontend", "contract")),
    ("template/frontend/package.json", ("frontend", "contract", "deploy")),
    ("template/frontend/bun.lock", ("frontend", "contract", "deploy")),
    ("template/frontend/Dockerfile*", ("frontend", "deploy")),
    ("template/frontend/nginx.conf", ("frontend", "deploy")),
    ("template/frontend/*", ("frontend",)),
    ("template/scripts/openapi*", ("contract",)),
    ("template/scripts/generate-client.sh", ("contract",)),
    ("template/scripts/docs*", ("docs",)),
    ("template/scripts/i18n.py", ("docs",)),
    ("template/docs/*", ("docs",)),
    ("template/i18n/*", ("docs",)),
    ("template/zensical.toml.jinja", ("docs",)),
    ("template/*.md", ("docs",)),
    ("template/*.md.jinja", ("docs",)),
    ("template/Makefile.jinja", ("deploy", "docs", "contract")),
    ("template/docker-compose*", ("deploy",)),
    ("template/kubernetes/*", ("deploy",)),
    ("template/garage/*", ("deploy",)),
    ("template/nginx/*", ("deploy",)),
    ("template/mailpit/*", ("deploy",)),
    ("template/backend/Dockerfile*", ("deploy",)),
    # Checked by the render tests and the repository's own tests, not by a generated project.
    ("template/.github/*", ()),
    ("template/.gitlab-ci.yml.jinja", ()),
    ("template/{% if use_gitlab_ci %}renovate.json{% endif %}.jinja", ()),
    ("template/.claude/*", ()),
    ("template/.editorconfig", ()),
    ("template/.gitignore.jinja", ()),
    ("template/skills.lock.toml.jinja", ()),
    ("template/scripts/agent_skills.py", ()),
    ("template/scripts/version.py", ()),
    ("template/scripts/export_demo_html.py.jinja", ()),
    # The ruff rules of scripts/: the lint of the backend check covers the whole project.
    ("template/ruff.toml.jinja", ()),
)
# Outside template/ and SHARED: the documentation of the repository, its process tooling and
# the render tests. They do not reach a generated project.
DOCS_HELPERS = "tests/test_docs_site.py"  # shared with the generated documentation test

PACKAGES = ("app", "cli", "tests")
FROM_IMPORT = re.compile(
    r"^[ \t]*from[ \t]+(\.*)([\w.]*)[ \t]+import[ \t]+(\([^)]*\)|[^\n#]*)", re.M
)
IMPORT = re.compile(r"^[ \t]*import[ \t]+([\w.]+(?:[ \t]*,[ \t]*[\w.]+)*)", re.M)
DOTTED_STRING = re.compile(r"""["']((?:app|cli|tests)\.[\w.]+)["']""")
JINJA_BLOCK = re.compile(r"\{%-?\s*(?:if|elif|for)\b")
JINJA_IN_PATH = re.compile(r"\{%.*?%\}")
# A fixture of a conftest: its name, its parameters and its body (up to the next top-level
# statement; Jinja tags at the start of a line are inside the body).
FIXTURE = re.compile(
    r"^@pytest\.fixture[^\n]*\n(?:async[ \t]+)?def[ \t]+(\w+)\(([^)]*)\)[^\n]*\n"
    r"(.*?)(?=^(?!\{)\S|\Z)",
    re.M | re.S,
)
PARAMETERS = re.compile(r"\bdef[ \t]+\w+\(([^)]*)\)")
USEFIXTURES = re.compile(r"usefixtures\(([^)]*)\)")
CONFTEST = "tests.conftest"
API_ROOTS = ("app.api.router",)  # with every app.schemas module: what the API contract shows


class SelectionError(ValueError):
    """A backend selection that is not a JSON list of paths."""

    def __init__(self) -> None:
        super().__init__(f"{BACKEND_TESTS_ENV} must be a JSON list of paths")


@dataclass
class Plan:
    """What a change runs: checks, the backend tests (None: all of them) and why."""

    checks: set[str] = field(default_factory=set)
    backend_tests: set[str] | None = field(default_factory=set)
    reasons: list[str] = field(default_factory=list)

    def run_everything(self, reason: str) -> None:
        self.checks.update(DEFAULT_PROJECT)
        self.backend_tests = None
        self.reasons.append(reason)

    def add(self, checks: Iterable[str], reason: str) -> None:
        new = set(checks) - self.checks
        if new:
            self.checks.update(new)
            self.reasons.append(f"{reason}: {', '.join(sorted(new))}")

    def node_ids(self) -> list[str]:
        """The pytest node ids of tests/test_generated.py for the checks."""
        return [
            f"{GENERATED_TESTS}::{test}"
            for check in CHECKS
            if check in self.checks
            for test in CHECKS[check]
        ]

    def as_dict(self) -> dict[str, object]:
        tests = None if self.backend_tests is None else sorted(self.backend_tests)
        return {
            "checks": [check for check in CHECKS if check in self.checks],
            "backend_tests": "all" if tests is None else tests,
            "reasons": self.reasons,
        }


def module_of(path: str) -> str | None:
    """The module a file of template/backend renders to (`app.core.config`), or None."""
    if not path.startswith(BACKEND):
        return None
    parts = [JINJA_IN_PATH.sub("", part) for part in path[len(BACKEND) :].split("/")]
    name = parts[-1].removesuffix(".jinja")
    if not name.endswith(".py") or parts[0] not in PACKAGES or "" in parts:
        return None
    parts[-1] = name.removesuffix(".py")
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def rendered_test(path: str) -> str | None:
    """`tests/test_x.py` for a test file of template/backend, None for anything else."""
    module = module_of(path)
    if (
        module is None
        or not module.startswith("tests.")
        or not module.split(".")[-1].startswith("test_")
    ):
        return None
    return module.replace(".", "/") + ".py"


class BackendGraph:
    """Imports between the modules of the template's backend (Jinja branches included, so a
    module imported under any answer counts: an over-approximation, never an omission)."""

    def __init__(self, root: Path) -> None:
        self.files: dict[str, str] = {}
        for path in sorted((root / BACKEND).rglob("*")):
            relative = path.relative_to(root).as_posix()
            module = module_of(relative)
            if module is not None and path.is_file():
                self.files[module] = relative
        texts = {
            module: (root / relative).read_text(encoding="utf-8")
            for module, relative in self.files.items()
        }
        self.imports = {module: self._imports(module, text) for module, text in texts.items()}
        self._closures: dict[str, set[str]] = {}
        if CONFTEST in texts:
            self._add_fixture_edges(texts)

    def _bindings(self, text: str) -> dict[str, set[str]]:
        """The names a module imports, with the modules each one loads."""
        bindings: dict[str, set[str]] = {}
        for dots, name, members in FROM_IMPORT.findall(text):
            if dots:
                continue  # the conftest of the template imports absolutely
            for item in re.sub(r"\{[{%].*?[%}]\}|[()]", " ", members).split(","):
                words = item.split()
                if words:
                    bindings.setdefault(words[-1], set()).update(self._resolve(name, words[:1]))
        return bindings

    def _add_fixture_edges(self, texts: dict[str, str]) -> None:
        """A test that requests a fixture of the conftest reaches the modules the fixture uses
        (the `client` fixture: app.main, so every route). Autouse fixtures reach every test."""
        conftest = texts[CONFTEST]
        bindings = self._bindings(conftest)
        uses: dict[str, set[str]] = {}
        requests: dict[str, set[str]] = {}
        autouse: set[str] = set()
        for match in FIXTURE.finditer(conftest):
            name, parameters, body = match.groups()
            words = set(re.findall(r"[A-Za-z_]\w*", body))
            uses[name] = {module for word in words & bindings.keys() for module in bindings[word]}
            requests[name] = set(re.findall(r"[A-Za-z_]\w*", parameters))
            if "autouse=True" in conftest[match.start() : conftest.index("\n", match.start())]:
                autouse.add(name)
        changed = True
        while changed:  # a fixture reaches what the fixtures it requests reach
            changed = False
            for name, wanted in requests.items():
                extra = set().union(*(uses.get(other, set()) for other in wanted)) - uses[name]
                if extra:
                    uses[name] |= extra
                    changed = True
        for module, text in texts.items():
            if rendered_test(self.files[module]) is None:
                continue
            words = {
                word
                for group in PARAMETERS.findall(text) + USEFIXTURES.findall(text)
                for word in re.findall(r"[A-Za-z_]\w*", group)
            }
            for name in (words & uses.keys()) | autouse:
                self.imports[module] |= uses[name]

    def _resolve(self, name: str, members: Iterable[str] = ()) -> set[str]:
        """The known modules that `from name import members` (or `import name`) loads: the
        submodules named, the module and its parent packages."""
        found = {f"{name}.{member}" for member in members if f"{name}.{member}" in self.files}
        parts = name.split(".")
        while parts and ".".join(parts) not in self.files:
            parts.pop()  # a dotted string may end with an attribute
        found.update(".".join(parts[:end]) for end in range(1, len(parts) + 1))
        return found & self.files.keys()

    def _imports(self, module: str, text: str) -> set[str]:
        package = (
            module
            if self.files[module].endswith(("__init__.py", "__init__.py.jinja"))
            else (module.rpartition(".")[0])
        )
        found: set[str] = set()
        for dots, name, members in FROM_IMPORT.findall(text):
            if dots:
                base = package.split(".")[: len(package.split(".")) - (len(dots) - 1)]
                name = ".".join([*base, name] if name else base)
            words = re.findall(r"[A-Za-z_]\w*", re.sub(r"\{[{%].*?[%}]\}", " ", members))
            found |= self._resolve(name, [word for word in words if word != "as"])
        for names in IMPORT.findall(text):
            for name in re.split(r"[ \t]*,[ \t]*", names):
                found |= self._resolve(name)
        for name in DOTTED_STRING.findall(text):
            found |= self._resolve(name)
        found.discard(module)
        return found

    def closure(self, module: str) -> set[str]:
        """Every module that importing `module` loads."""
        if module not in self._closures:
            seen, stack = {module}, [module]
            while stack:
                for target in self.imports.get(stack.pop(), set()) - seen:
                    seen.add(target)
                    stack.append(target)
            self._closures[module] = seen
        return self._closures[module]

    def importers(self, module: str) -> set[str]:
        """Every module whose imports reach `module`, itself included."""
        return {other for other in self.files if module in self.closure(other)}

    def reaches_the_api(self, module: str) -> bool:
        """Whether `module` is loaded by the router or by a schema: it can change the API."""
        roots = [*API_ROOTS, *(name for name in self.files if name.startswith("app.schemas."))]
        return any(module in self.closure(root) for root in roots)

    def tests_reaching(self, module: str) -> set[str]:
        """The test files of the backend whose imports reach `module`."""
        return {
            path
            for test, relative in self.files.items()
            if (path := rendered_test(relative)) is not None and module in self.closure(test)
        }


def answers_reason(path: str, root: Path) -> str | None:
    """Why a change needs the type check of the other answers (TYPE_CHECKED_ANSWERS), or None:
    a backend file that renders differently with them, or one named after one of their values
    (the post-generation hook keeps or removes such files)."""
    if not path.startswith(BACKEND) or not path.endswith((".py", ".py.jinja", ".toml.jinja")):
        return None
    file = root / path
    if not file.is_file():
        return f"{path} was removed"
    if path.endswith(".jinja") and JINJA_BLOCK.search(file.read_text(encoding="utf-8")):
        return f"{path} renders differently with other answers"
    stem = Path(path).name.split(".")[0]
    values = {
        str(value)
        for answers in TYPE_CHECKED_ANSWERS
        for value in answers.values()
        if isinstance(value, str) and value not in {"all", "none"}
    }
    named = sorted(value for value in values if value in stem)
    return f"{path} is named after {named[0]}" if named else None


def plan(changed: Iterable[str], root: Path = ROOT) -> Plan:
    """The checks and backend tests that a list of changed paths needs."""
    result = Plan()
    graph: BackendGraph | None = None
    for path in sorted(set(changed)):
        if (reason := answers_reason(path, root)) is not None:
            result.add(["answers"], reason)
        if any(fnmatch(path, pattern) for pattern in RULES):
            result.add(["answers"], f"{path} can change the rules of the Pydantic Deep project")
        if any(fnmatch(path, pattern) for pattern in SHARED):
            result.run_everything(f"{path} is shared infrastructure: every check")
            if path.startswith(("copier", "template/_")):
                result.add(["answers"], f"{path} changes the answers")
            continue
        if not path.startswith(TEMPLATE):
            if path == DOCS_HELPERS:
                result.add(["docs"], path)
            continue
        if path.startswith(BACKEND):
            result.add(["backend"], f"{path} is in the backend")
            _backend(path, root, result, graph := graph or BackendGraph(root))
            continue
        rule = next((checks for pattern, checks in TEMPLATE_RULES if fnmatch(path, pattern)), None)
        if rule is None:
            result.run_everything(f"{path} matches no rule: every check")
        else:
            result.add(["backend", *rule], path)
    return result


def _backend(path: str, root: Path, result: Plan, graph: BackendGraph) -> None:
    """The backend tests of one changed path of template/backend."""
    if any(fnmatch(path, pattern) for pattern, checks in TEMPLATE_RULES if checks):
        rule = next(checks for pattern, checks in TEMPLATE_RULES if fnmatch(path, pattern))
        result.add(rule, path)
        return
    module = module_of(path)
    if module is None or not (root / path).is_file():
        result.run_everything(f"{path} is not a module of the backend, or was removed")
        return
    if module in graph.imports.get(CONFTEST, set()):
        result.run_everything(f"the conftest of the backend imports {module}: every check")
        return
    if graph.reaches_the_api(module):
        result.add(["contract", "docs"], f"{module} is loaded by the router or a schema")
    conditional = sorted(
        reason
        for importer in graph.importers(module) - {module}
        if (reason := answers_reason(graph.files[importer], root)) is not None
    )
    if conditional:
        result.add(["answers"], f"{module} is imported by conditional code ({conditional[0]})")
    tests = graph.tests_reaching(module)
    if not tests:
        result.run_everything(f"no test imports {module}: every check")
    elif result.backend_tests is not None:
        result.backend_tests |= tests
        result.reasons.append(f"{module}: {len(tests)} backend test file(s)")


def backend_tests_from_env() -> list[str] | None:
    """The backend selection handed to tests/test_generated.py, None for the whole suite."""
    value = os.environ.get(BACKEND_TESTS_ENV)
    if value is None:
        return None
    tests = json.loads(value)
    if not isinstance(tests, list) or not all(isinstance(test, str) for test in tests):
        raise SelectionError
    return tests


def answer_axes() -> dict[str, list[object]]:
    """The choices of the answers in TYPE_CHECKED_ANSWERS, read from copier.yml."""
    questions = next(yaml.safe_load_all((ROOT / "copier.yml").read_text(encoding="utf-8")))
    axes = {name for answers in TYPE_CHECKED_ANSWERS for name in answers}
    return {
        name: list(questions[name].get("choices", {}).values()) or [True, False]
        for name in sorted(axes)
    }


def _summary(result: Plan) -> str:
    data = result.as_dict()
    tests = data["backend_tests"]
    lines = [
        "Checks of the default generated project: " + (", ".join(result.node_ids()) or "none"),
        "Backend tests: "
        + (str(tests) if tests == "all" else f"{len(result.backend_tests or ())} file(s)"),
    ]
    if isinstance(tests, list):
        lines += [f"  {test}" for test in tests]
    lines += ["Why:", *[f"  {reason}" for reason in result.reasons or ["nothing to run"]]]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["plan", "run", "affects"])
    parser.add_argument("check", nargs="?", choices=list(CHECKS), help="for affects")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--base", help="the branch against its merge base with this revision")
    source.add_argument("--files", nargs="+", help="these paths, as if they had changed")
    source.add_argument("--all", action="store_true", help="every check (the release gate)")
    parser.add_argument("--json", action="store_true", help="print the plan as JSON")
    args = parser.parse_args(argv)
    if (args.command == "affects") != (args.check is not None):
        parser.error("a check name goes with the affects command, and only with it")

    if args.all:
        result = Plan()
        result.run_everything("--all: every check")
        result.add(["answers", *RELEASE_ONLY], "--all")
    else:
        changed = args.files or _git.changed(args.base) + _git.changed(untracked=True)
        result = plan(changed)
    if args.command == "affects":
        return _affects(result, args.check)
    text = json.dumps(result.as_dict(), indent=2) if args.json else _summary(result)
    print(text)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as out:
            out.write(f"```\n{_summary(result)}\n```\n")
    if args.command == "plan" or not result.checks:
        return 0
    env = dict(os.environ)
    env.pop(BACKEND_TESTS_ENV, None)
    if result.backend_tests is not None:
        env[BACKEND_TESTS_ENV] = json.dumps(sorted(result.backend_tests))
    command = [sys.executable, "-m", "pytest", "-m", "generated", *result.node_ids()]
    return subprocess.run(command, cwd=ROOT, env=env, check=False).returncode


def _affects(result: Plan, check: str) -> int:
    """Print whether the change affects `check`, and write `affected=true|false` to the step
    outputs of GitHub Actions (the compose job of the pull request gate)."""
    affected = check in result.checks
    if affected:
        print(f"The change affects the {check} check:")
        print("\n".join(f"  {reason}" for reason in result.reasons))
    else:
        print(f"No {check}-related file changed: the {check} check has nothing to verify.")
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a", encoding="utf-8") as out:
            out.write(f"affected={str(affected).lower()}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
