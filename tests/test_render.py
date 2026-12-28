"""Render tests of the template over a matrix of answers.

Each case renders the template with Copier and checks properties that every generated project
must have, plus the files each answer adds or removes.
"""

from __future__ import annotations

import importlib.util
import ipaddress
import json
import py_compile
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml
from backend_versions import CUTOFF_FORMAT, cooldown_days, cutoff
from check_style import FORBIDDEN
from conftest import RUFF_COMMAND, Render

from copier import run_copy

pytestmark = pytest.mark.render

CASES: dict[str, dict[str, Any]] = {
    "defaults": {},
    "api-only-celery-langgraph": {
        "web_frontend": "none",
        "task_backend": "celery",
        "ai_framework": "langgraph",
        "llm_provider": "anthropic",
        "vector_database": "pgvector",
        "ci_provider": "gitlab",
        "kubernetes": False,
    },
    "arq-on-premise-llm": {
        "task_backend": "arq",
        "llm_provider": "openai_compatible",
        "vector_database": "none",
        "logfire": True,
        "languages": ["en"],
    },
}

TEXT_SUFFIXES = {".py", ".md", ".toml", ".yml", ".yaml", ".json", ".ts", ".tsx", ".html", ".txt"}


def answers(case: str) -> dict[str, Any]:
    return {"project_name": "acme_service", **CASES[case]}


def text_files(project: Path) -> list[Path]:
    skipped = {"node_modules", ".venv", ".ruff_cache"}
    return [
        p
        for p in project.rglob("*")
        if p.is_file() and p.suffix in TEXT_SUFFIXES and not skipped & set(p.parts)
    ]


@pytest.mark.parametrize("case", list(CASES))
def test_every_project_is_complete_and_clean(render: Render, case: str) -> None:
    project = render(answers(case))
    assert not (project / "_post_gen.py").exists(), "the post-generation task must clean up"
    assert not list(project.rglob("*.jinja")), "no template suffix may reach the project"
    for name in ("NOTICE", "THIRD_PARTY_NOTICES.md", "skills.lock.toml", "AGENTS.md"):
        assert (project / name).is_file(), name
    recorded = yaml.safe_load((project / ".copier-answers.yml").read_text(encoding="utf-8"))
    assert recorded["_src_path"], "the answers file records the template source"
    assert "Keelstone" in (project / "NOTICE").read_text(encoding="utf-8")


@pytest.mark.parametrize("case", list(CASES))
def test_python_compiles(render: Render, case: str) -> None:
    project = render(answers(case))
    for path in (project / "backend").rglob("*.py"):
        if ".venv" not in path.parts:
            py_compile.compile(str(path), doraise=True)


@pytest.mark.parametrize("case", list(CASES))
def test_house_style(render: Render, case: str) -> None:
    project = render(answers(case))
    offending = [
        f"{p.relative_to(project)}: {m.group()!r}"
        for p in text_files(project)
        for m in [FORBIDDEN.search(p.read_text(encoding="utf-8", errors="replace"))]
        if m
    ]
    assert not offending


@pytest.mark.parametrize("case", list(CASES))
def test_frontend_follows_the_answer(render: Render, case: str) -> None:
    project = render(answers(case))
    wanted = CASES[case].get("web_frontend", "react") == "react"
    assert (project / "frontend" / "package.json").is_file() is wanted
    assert (project / "scripts" / "generate-client.sh").is_file() is wanted


@pytest.mark.parametrize("case", list(CASES))
def test_no_variable_of_the_upstream_nextjs_frontend(render: Render, case: str) -> None:
    """The upstream hook wrote frontend/.env.local with NEXT_PUBLIC_* and BACKEND_URL for its
    Next.js frontend; the React frontend (Vite) reads VITE_* from frontend/.env, and nothing
    read them."""
    project = render(answers(case))
    assert not (project / "frontend" / ".env.local").exists()
    skipped = {"node_modules", ".venv", ".git", ".ruff_cache"}
    for path in project.rglob("*"):
        if path.is_file() and not skipped & set(path.parts):
            text = path.read_bytes().decode("utf-8", errors="ignore")
            assert "NEXT_PUBLIC_" not in text, path.relative_to(project)
            assert "BACKEND_URL" not in text, path.relative_to(project)


@pytest.mark.parametrize("case", list(CASES))
def test_translations_follow_the_languages(render: Render, case: str) -> None:
    """Catalogs, emails and the frontend language list exist only for the chosen languages."""
    project = render(answers(case))
    italian = "it" in CASES[case].get("languages", ["en", "it"])
    backend = project / "backend"
    assert (backend / "app" / "locales" / "it").is_dir() is italian
    assert (backend / "emails" / "compiled" / "it").is_dir() is italian
    assert (backend / "emails" / "compiled" / "welcome.html").is_file()
    if CASES[case].get("web_frontend", "react") == "react":
        frontend = project / "frontend" / "src" / "locales"
        assert (frontend / "it.json").is_file() is italian
        assert ('code: "it"' in (frontend / "languages.ts").read_text(encoding="utf-8")) is italian


def _nav_pages(nav: list[Any]) -> list[str]:
    pages: list[str] = []
    for entry in nav:
        if isinstance(entry, str):
            pages.append(entry)
        else:
            for value in entry.values():
                pages += _nav_pages(value) if isinstance(value, list) else [value]
    return pages


@pytest.mark.parametrize("case", list(CASES))
def test_documentation_site_is_complete(render: Render, case: str) -> None:
    """Every page of the navigation exists, translations are current, CI builds the site."""
    project = render(answers(case))
    config = tomllib.loads((project / "zensical.toml").read_text(encoding="utf-8"))["project"]
    missing = [p for p in _nav_pages(config["nav"]) if not (project / "docs" / "en" / p).is_file()]
    assert not missing, missing
    italian = "it" in CASES[case].get("languages", ["en", "it"])
    assert (project / "docs" / "it").is_dir() is italian
    assert (project / "i18n" / "it.yaml").is_file() is italian
    check = subprocess.run(
        [sys.executable, "scripts/i18n.py", "check"],
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
    )
    assert check.returncode == 0, check.stdout + check.stderr
    pipelines = [project / ".gitlab-ci.yml", *(project / ".github" / "workflows").glob("*.yml")]
    assert any("make docs" in p.read_text(encoding="utf-8") for p in pipelines if p.is_file())


@pytest.mark.parametrize("case", list(CASES))
def test_ci_runs_only_existing_frontend_scripts(render: Render, case: str) -> None:
    """Upstream CI called scripts of the vstorm Next.js frontend that the official one lacks."""
    project = render(answers(case))
    package = project / "frontend" / "package.json"
    if not package.is_file():
        return
    scripts = set(json.loads(package.read_text(encoding="utf-8"))["scripts"])
    assert (project / "frontend" / "bun.lock").is_file(), "frozen installs need the lockfile"
    pipelines = [project / ".gitlab-ci.yml", *(project / ".github" / "workflows").glob("*.yml")]
    called = {
        match
        for path in pipelines
        if path.is_file()
        for match in re.findall(r"bun run ([\w:-]+)", path.read_text(encoding="utf-8"))
    }
    assert called, "the pipeline checks the frontend"
    assert called <= scripts, called - scripts


@pytest.mark.parametrize("case", list(CASES))
def test_keelstone_tooling_survives_the_upstream_hook(render: Render, case: str) -> None:
    """The upstream hook removed scripts/ wholesale; Keelstone tooling lives there."""
    project = render(answers(case))
    assert (project / "scripts" / "agent_skills.py").is_file()
    assert not (project / "scripts" / "export_demo_html.py").exists()


def _locked_versions(lock: Path) -> dict[str, str]:
    packages = tomllib.loads(lock.read_text(encoding="utf-8")).get("package", [])
    return {p["name"]: p["version"] for p in packages if "registry" in p.get("source", {})}


@pytest.mark.parametrize("case", list(CASES))
def test_backend_lock_is_complete_and_free_of_the_cutoff(render: Render, case: str) -> None:
    """Every project starts with a lock that installs as is and does not hold updates back."""
    backend = render(answers(case)) / "backend"
    lock = backend / "uv.lock"
    assert lock.is_file(), "the post-generation task must write backend/uv.lock"
    assert "exclude-newer" not in lock.read_text(encoding="utf-8")
    result = subprocess.run(
        ["uv", "lock", "--check", "--offline"], cwd=backend, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr[-2000:]


def test_backend_lock_holds_the_versions_of_the_cutoff(render: Render, tmp_path: Path) -> None:
    """The lock of a new project is the resolution at the cutoff, whatever the day."""
    backend = render(answers("defaults")) / "backend"
    for name in ("pyproject.toml", "uv.lock"):
        (tmp_path / name).write_bytes((backend / name).read_bytes())
    subprocess.run(
        ["uv", "lock", "--quiet", "--exclude-newer", f"{cutoff():{CUTOFF_FORMAT}}", "--upgrade"],
        cwd=tmp_path,
        check=True,
    )
    assert _locked_versions(tmp_path / "uv.lock") == _locked_versions(backend / "uv.lock")


def test_pydantic_deep_keeps_its_history_tests(render: Render) -> None:
    """The tests of a framework live in a branch of a template file: one written after the
    branch is rendered for no answer (#152). The Pydantic Deep project has the test that no
    history file is written by a failed run; the default project has no such file."""
    test_file = Path("backend") / "tests" / "test_pydantic_deep_history.py"
    deep = render({**answers("defaults"), "ai_framework": "pydantic_deep"}) / test_file
    assert "def test_a_failed_run_leaves_no_history_file(" in deep.read_text(encoding="utf-8")
    assert not (render(answers("defaults")) / test_file).exists()


# What the assistant of a project renders with the memory, the MCP client or deep research.
TURN_AGENT_ABSENT = ("memory_capability", "extra_toolsets", "deep_research")
TURN_AGENT_TESTS = (
    "test_recorded_responses_become_the_expected_events_the_stored_answer_and_its_usage",
    "test_a_failed_segment_stores_an_incomplete_message_that_the_next_turn_does_not_send",
    "test_a_tool_of_a_turn_that_timed_out_writes_nothing",
    "test_a_tool_cannot_end_the_run_or_publish_a_provider_signature",
    "test_a_tool_cannot_put_words_in_the_answer_or_overwrite_a_result",
    "test_text_interleaved_with_thinking_is_stored_as_the_stream_carried_it",
    "test_a_whole_pydantic_ai_turn_leaves_no_content_in_its_logs_or_its_spans",
)


@pytest.mark.parametrize("option", ["enable_memory", "enable_mcp_client", "enable_deep_research"])
def test_pydantic_ai_turns_refuse_a_capability_outside_the_segment(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], option: str
) -> None:
    """The memory pool, the MCP toolsets and deep research write or connect outside the sessions
    of a segment (app/agents/turn_agent.py): the render stops with the reason (#130)."""
    with pytest.raises(Exception):  # noqa: B017 - the failed post-generation task, whatever Copier names it
        run_copy(
            str(ROOT),
            tmp_path,
            data={**answers("defaults"), option: True},
            defaults=True,
            unsafe=True,
            vcs_ref="HEAD",
            quiet=True,
        )
    written = capfd.readouterr()
    assert "cannot run on the turn worker" in written.out + written.err


@pytest.mark.parametrize(
    "framework", ["pydantic_ai", "langgraph", "langchain", "deepagents", "pydantic_deep"]
)
def test_the_agent_of_the_turn_worker_follows_the_framework(render: Render, framework: str) -> None:
    """Every answer renders the module the turn worker takes its agent from, and it compiles:
    the Pydantic AI adapter with its tests and their stored expectation (#130), the agent that
    fails a turn for the frameworks that have not moved to the worker, without those tests."""
    backend = render({**answers("defaults"), "ai_framework": framework}) / "backend"
    module = backend / "app" / "agents" / "turn_agent.py"
    py_compile.compile(str(module), doraise=True)
    source = module.read_text(encoding="utf-8")
    tests = backend / "tests" / "test_turn_agent_postgres.py"
    expectation = backend / "tests" / "data" / "pydantic_ai_turn_events.json"
    if framework == "pydantic_ai":
        assert "class TurnEventStream(AGUIEventStream" in source and "no_agent" not in source
        # A capability that writes outside the sessions of a segment (the memory pool) or opens
        # connections of its own (MCP, deep research) is not rendered with turns on the worker:
        # enabling one needs a decision first (the docstring of turn_agent.py).
        assistant = (backend / "app" / "agents" / "assistant.py").read_text(encoding="utf-8")
        rendered = [name for name in TURN_AGENT_ABSENT if name in assistant]
        assert rendered == [], f"rendered with Pydantic AI on the turn worker: {rendered}"
        assert not (backend / "app" / "db" / "memory_pool.py").exists()
        written = tests.read_text(encoding="utf-8")
        assert [name for name in TURN_AGENT_TESTS if f"def {name}(" not in written] == []
        assert json.loads(expectation.read_text(encoding="utf-8"))[0]["type"] == "RUN_STARTED"
    else:
        assert "import no_agent as turn_agent" in source and "AGUIEventStream" not in source
        assert not tests.exists() and not expectation.parent.exists()


@pytest.mark.parametrize(
    ("case", "present", "absent"),
    [
        ("defaults", ["taskiq_app.py", "taskiq_worker.py"], ["celery_app.py", "arq_app.py"]),
        ("api-only-celery-langgraph", ["celery_app.py"], ["taskiq_app.py", "taskiq_worker.py"]),
        ("arq-on-premise-llm", ["arq_app.py"], ["taskiq_app.py", "celery_app.py"]),
    ],
)
def test_task_backend_files(
    render: Render, case: str, present: list[str], absent: list[str]
) -> None:
    worker = render(answers(case)) / "backend" / "app" / "worker"
    for name in present:
        assert (worker / name).is_file(), name
    for name in absent:
        assert not (worker / name).exists(), name


@pytest.mark.parametrize("case", list(CASES))
def test_delivery_files_follow_the_answers(render: Render, case: str) -> None:
    project = render(answers(case))
    gitlab = CASES[case].get("ci_provider", "github") == "gitlab"
    assert (project / ".gitlab-ci.yml").is_file() is gitlab
    assert (project / ".github" / "workflows").is_dir() is not gitlab
    kubernetes = CASES[case].get("kubernetes", True)
    assert (project / "kubernetes").is_dir() is kubernetes


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        (
            "defaults",
            {"fastapi", "pydantic", "building-pydantic-ai-agents", "qdrant-clients-sdk", "shadcn"},
        ),
        ("api-only-celery-langgraph", {"fastapi", "pydantic", "langchain-build-agent"}),
        (
            "arq-on-premise-llm",
            {"fastapi", "logfire-instrumentation", "vercel-react-best-practices"},
        ),
    ],
)
def test_skills_follow_the_components(render: Render, case: str, expected: set[str]) -> None:
    lock = tomllib.loads((render(answers(case)) / "skills.lock.toml").read_text(encoding="utf-8"))
    names = {entry["name"] for entry in lock["skill"]}
    assert expected <= names
    if CASES[case].get("vector_database", "qdrant") != "qdrant":
        assert not {n for n in names if n.startswith("qdrant")}
    if CASES[case].get("web_frontend", "react") == "none":
        assert "shadcn" not in names


# Combinations Copier refuses: the provider needs a Pydantic AI framework; Pydantic Deep and ARQ
# need incompatible redis releases, so the backend of the pair could not be installed.
REFUSED_ANSWERS = [
    ({"ai_framework": "langgraph", "llm_provider": "openrouter"}, "requires Pydantic AI"),
    ({"ai_framework": "pydantic_deep", "task_backend": "arq"}, "Pydantic Deep cannot run with ARQ"),
]


@pytest.mark.parametrize(("data", "message"), REFUSED_ANSWERS)
def test_incompatible_answers_are_refused(
    tmp_path: Path, data: dict[str, str], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        run_copy(
            str(ROOT),
            tmp_path,
            data=data,
            defaults=True,
            unsafe=True,
            vcs_ref="HEAD",
            quiet=True,
        )


# --- Supply chain and deployment hardening -----------------------------------------------------

ROOT = Path(__file__).resolve().parents[1]
FULL_SHA_USE = re.compile(r"uses: [\w./-]+@[0-9a-f]{40} # v\d[\w.]*$")


def _template_default(name: str) -> str:
    """Default of a computed variable in copier.yml (its first YAML document)."""
    questions = next(yaml.safe_load_all((ROOT / "copier.yml").read_text(encoding="utf-8")))
    return str(questions[name]["default"])


def _workflow_problems(text: str) -> list[str]:
    """Pinning rules every GitHub workflow follows, the repository's and the generated ones."""
    problems = []
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip().removeprefix("- ")
        local = stripped.startswith("uses: ./")
        if stripped.startswith("uses:") and not local and not FULL_SHA_USE.fullmatch(stripped):
            problems.append(f"{number}: action not pinned to a commit SHA: {stripped}")
        if re.search(r"\buv sync\b", line) and "--locked" not in line:
            problems.append(f"{number}: uv sync without --locked")
        if 'version: "latest"' in line:
            problems.append(f"{number}: unpinned tool version")
    workflow = yaml.safe_load(text)
    for name, job in workflow["jobs"].items():
        for step in job.get("steps", []):
            checkout = step.get("uses", "").startswith("actions/checkout@")
            keeps_token = (step.get("with") or {}).get("persist-credentials") is not False
            if checkout and keeps_token:
                problems.append(f"{name}: checkout keeps the token (persist-credentials)")
            if "${{" in step.get("run", ""):
                problems.append(f"{name}: expression inside run, use env instead")
    return problems


def test_repository_workflows_are_pinned() -> None:
    for path in (ROOT / ".github" / "workflows").glob("*.yml"):
        assert _workflow_problems(path.read_text(encoding="utf-8")) == [], path.name


@pytest.mark.parametrize("case", list(CASES))
def test_generated_workflows_pass_zizmor(render: Render, case: str) -> None:
    """Static analysis of the generated GitHub workflows, as their own CI runs it (offline)."""
    github = render(answers(case)) / ".github"
    if not (github / "workflows").is_dir():
        return
    result = subprocess.run(
        ["zizmor", "--offline", "--no-progress", "--color", "never", str(github)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]


@pytest.mark.parametrize("case", list(CASES))
def test_pipelines_call_existing_make_targets(render: Render, case: str) -> None:
    """Every `make <target>` of the generated pipelines exists in the generated Makefile."""
    project = render(answers(case))
    makefile = (project / "Makefile").read_text(encoding="utf-8")
    targets = set(re.findall(r"^([A-Za-z0-9_.-]+):", makefile, flags=re.MULTILINE))
    pipelines = [project / ".gitlab-ci.yml", *(project / ".github" / "workflows").glob("*.yml")]
    # A command, not prose: `run: make ...`, a script item `- make ...`, or `then make ...`.
    command = re.compile(r"(?:\brun: |^\s*- |\bthen )make ([\w.-]+(?: [\w.-]+)*)")
    called = {
        target
        for path in pipelines
        if path.is_file()
        for line in path.read_text(encoding="utf-8").splitlines()
        for match in command.findall(line)
        for target in match.split()
    }
    assert called, "the pipelines call the Makefile"
    assert called <= targets, called - targets
    if CASES[case].get("enable_docker", True):
        assert {"prod-local", "prod-local-check", "prod-local-clean"} <= called, called


# The ruff commands a gate may run, as (subcommand, flags): no paths, no option that narrows the
# scope. `make format` writes; every gate checks.
ALLOWED_RUFF = {("check", ()), ("check", ("--fix",)), ("format", ()), ("format", ("--check",))}
GATE_RUFF = {("check", ()), ("format", ("--check",))}
# A command, not a step name: `uv run --project backend ruff <check|format> [flags]`.
RUFF_LINE = re.compile(r"^(?!\s*-?\s*name:).*\bruff (check|format)\b(.*)$")
# Directories ruff skips by default that a project or its CI may hold (.cache: UV_CACHE_DIR of
# the GitLab pipeline, excluded by the root ruff.toml).
NOT_PROJECT_CODE = {".git", ".venv", "node_modules", ".cache"}


def _ruff_commands(path: Path) -> list[tuple[str, str, tuple[str, ...]]]:
    """(line, subcommand, arguments) of every ruff command in a Makefile or pipeline."""
    return [
        (line.strip(), match.group(1), tuple(match.group(2).split()))
        for line in path.read_text(encoding="utf-8").splitlines()
        if (match := RUFF_LINE.search(line))
    ]


@pytest.mark.parametrize("case", list(CASES))
def test_lint_covers_the_whole_project(render: Render, case: str) -> None:
    """Every ruff command of the Makefile and the pipelines lints every Python file of the project.

    No command names directories or narrows the scope: each runs from the project root, so the
    migrations, scripts/ and any directory added later are linted by every gate (k0030 once
    shipped two S608 findings past a list of paths). One rule set: ruff.toml at the root extends
    the backend's.
    """
    project = render(answers(case))
    makefile = project / "Makefile"
    workflows = sorted((project / ".github" / "workflows").glob("*.yml"))
    gitlab = project / ".gitlab-ci.yml"
    # Each gate checks and format-checks on its own: a step removed from one file fails here.
    gates = [makefile, gitlab if gitlab.is_file() else project / ".github/workflows/ci.yml"]
    for path in [makefile, *workflows, *([gitlab] if gitlab.is_file() else [])]:
        commands = _ruff_commands(path)
        if path in gates:
            assert {(kind, args) for _, kind, args in commands} >= GATE_RUFF, (path.name, commands)
        for line, kind, args in commands:
            assert f"{RUFF_COMMAND} {kind}" in line, (path.name, line)
            assert (kind, args) in ALLOWED_RUFF, (path.name, line)
            # GitLab jobs start in backend/ (.python_base): the lint goes back to the root first.
            if path == gitlab:
                assert line.startswith('- cd "$CI_PROJECT_DIR" && '), line
    root = tomllib.loads((project / "ruff.toml").read_text(encoding="utf-8"))
    assert root["extend"] == "backend/pyproject.toml"
    # What ruff lints from the root, with the configuration of the project: every Python file.
    listed = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--show-files"],
        cwd=project,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    linted = {
        Path(line.strip()).resolve().relative_to(project.resolve())
        for line in listed.splitlines()
        if line.strip().endswith(".py")
    }
    expected = {
        path.relative_to(project)
        for path in project.rglob("*.py")
        if not NOT_PROJECT_CODE & set(path.relative_to(project).parts)
    }
    assert {Path("scripts/version.py"), Path("backend/alembic/env.py")} <= expected
    assert linted == expected, (expected - linted, linted - expected)


def test_pre_commit_runs_the_locked_tools_of_make_lint(render: Render) -> None:
    """The ruff and ty hooks run the tools of backend/uv.lock, as `make lint` does: a pinned hook
    repository is a second source of versions (it held ruff 0.15 under a 0.17 lock)."""
    config = yaml.safe_load(
        (render(answers("defaults")) / "backend" / ".pre-commit-config.yaml").read_text(
            encoding="utf-8"
        )
    )
    repos = {repo["repo"] for repo in config["repos"]}
    assert not {r for r in repos if "astral-sh" in r}, repos
    hooks = {
        hook["id"]: hook
        for repo in config["repos"]
        if repo["repo"] == "local"
        for hook in repo["hooks"]
    }
    assert hooks["ruff"]["entry"].startswith(f"{RUFF_COMMAND} check --fix"), hooks["ruff"]
    assert hooks["ruff-format"]["entry"].startswith(f"{RUFF_COMMAND} format"), hooks["ruff-format"]
    assert hooks["ty"]["entry"] == "uv run --directory backend ty check", hooks["ty"]
    assert all(hook["language"] == "system" for hook in hooks.values()), hooks


def test_repository_ci_uses_the_tool_versions_of_the_template() -> None:
    expected = {
        "UV_VERSION": _template_default("uv_version"),
        "BUN_VERSION": _template_default("bun_version"),
        "GITLEAKS_VERSION": _template_default("gitleaks_version"),
        "GITLEAKS_SHA256": _template_default("gitleaks_sha256"),
    }
    seen = set()
    for path in (ROOT / ".github" / "workflows").glob("*.yml"):
        env = yaml.safe_load(path.read_text(encoding="utf-8")).get("env", {})
        for name, version in expected.items():
            if name in env:
                assert env[name] == version, (path.name, name)
                seen.add((path.name, name))
    assert {("ci.yml", name) for name in expected} <= seen


def test_repository_ci_database_has_the_pgvector_of_the_template() -> None:
    """The generated tests of the pgvector answers run in the repository's CI (#121)."""
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    images = {
        service["image"]
        for job in ci["jobs"].values()
        for service in (job.get("services") or {}).values()
    }
    assert _template_default("pgvector_image") in images


PGVECTOR_ANSWERS = {
    "openai": {"llm_provider": "openai", "vector_database": "pgvector"},
    "google": {"llm_provider": "google", "vector_database": "pgvector"},
    "anthropic": CASES["api-only-celery-langgraph"],
    "openai_compatible": {
        "llm_provider": "openai_compatible",
        "ai_framework": "pydantic_ai",
        "vector_database": "pgvector",
    },
}
DATABASE_FILES = (
    "docker-compose.yml",
    "docker-compose.dev.yml",
    "docker-compose.prod.yml",
    ".github/workflows/ci.yml",
    ".gitlab-ci.yml",
)


def _rag_config(project: Path) -> Any:
    """The rendered app/services/rag/config.py, loaded on its own (it imports Pydantic only)."""
    path = project / "backend" / "app" / "services" / "rag" / "config.py"
    spec = importlib.util.spec_from_file_location(f"rag_config_{abs(hash(path))}", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("provider", list(PGVECTOR_ANSWERS))
def test_pgvector_projects_run_pgvector_and_index_their_embeddings(
    render: Render, provider: str
) -> None:
    """The official PostgreSQL image has no pgvector, and the hnsw index of pgvector holds at
    most pgvector_index_max_dimensions: the 3072 of the OpenAI and Gemini models are asked down
    (#121)."""
    project = render({"project_name": "acme_service", **PGVECTOR_ANSWERS[provider]})
    image = _template_default("pgvector_image")
    for name in DATABASE_FILES:
        if (project / name).is_file():
            text = (project / name).read_text(encoding="utf-8")
            assert _template_default("postgres_image") not in text, name
            assert f"image: {image}" in text or f"name: {image}" in text, name
    rag = _rag_config(project)
    config = rag.EmbeddingsConfig()
    assert config.dim <= rag.PGVECTOR_INDEX_MAX_DIMENSIONS
    native = rag.KNOWN_EMBEDDING_DIMENSIONS[config.model]
    assert config.output_dim == (config.dim if native > rag.PGVECTOR_INDEX_MAX_DIMENSIONS else None)
    # One source for the limits of pgvector: copier.yml.
    limit = int(_template_default("pgvector_index_max_dimensions"))
    assert limit == rag.PGVECTOR_INDEX_MAX_DIMENSIONS
    guide = (project / "docs" / "en" / "guides" / "configuration.md").read_text(encoding="utf-8")
    manual = (project / "MANUAL_STEPS.md").read_text(encoding="utf-8")
    minimum = _template_default("pgvector_min_version")
    assert f"pgvector {minimum} or later" in guide and f"pgvector {minimum} or later" in manual
    # Projects of v0.1.0 ran the Alpine image: the indexes of their text columns follow musl's
    # ordering and must be rebuilt on the Debian-based pgvector image (#121).
    # One procedure per stack, in the Makefile: the stack's own compose invocation starts db
    # alone, before `make dev` or `make prod` migrates; the documents name the targets only.
    makefile = (project / "Makefile").read_text(encoding="utf-8")
    for target, stack in (("dev-db-reindex", "$(DEV)"), ("prod-db-reindex", "$(PROD)")):
        block = makefile.split(f"\n{target}:", 1)[1].split("\n\n", 1)[0]
        assert f"\t$(call _reindex_db,{stack})" in block, target
        assert target in guide and target in manual
    macro = makefile.split("define _reindex_db", 1)[1].split("endef", 1)[0]
    # The stack stops first (volumes kept), so nothing serves on the old indexes; the collation
    # version is written, since REFRESH refuses the NULL that the Alpine image left.
    steps = [line.strip() for line in macro.strip().splitlines()]
    assert steps[0] == "$(1) stop" and steps[1] == "$(1) up -d db"
    assert "_wait_for_db,$(1)" in macro and "REINDEX DATABASE" in macro
    assert "SET datcollversion = pg_database_collation_actual_version(oid)" in macro
    assert "docker compose exec" not in guide + manual


def test_openai_compatible_pgvector_projects_reduce_no_dimension(render: Render) -> None:
    """A compatible server is not asked for fewer dimensions: its default model fits the index,
    and a model over the limit is refused, not reduced (#121)."""
    project = render({"project_name": "acme_service", **PGVECTOR_ANSWERS["openai_compatible"]})
    rag = _rag_config(project)
    config = rag.EmbeddingsConfig()
    assert (config.model, config.dim, config.output_dim) == ("text-embedding-3-small", 1536, None)
    assert not hasattr(rag, "REDUCED_EMBEDDING_DIMENSIONS")
    large = rag.EmbeddingsConfig(model="text-embedding-3-large")
    assert (large.dim, large.output_dim) == (3072, None)


def test_pgvector_limits_of_the_site_documentation_come_from_copier() -> None:
    """The documentation site names the limits of pgvector that copier.yml defines (#121)."""
    limit = _template_default("pgvector_index_max_dimensions")
    reduced = _template_default("pgvector_reduced_dimensions")
    minimum = _template_default("pgvector_min_version")
    english = (ROOT / "docs" / "en" / "reference" / "questions.md").read_text(encoding="utf-8")
    italian = (ROOT / "docs" / "it" / "reference" / "questions.md").read_text(encoding="utf-8")
    assert f"pgvector {minimum} or later" in english
    assert f"pgvector {minimum} o successivo" in italian
    assert f"at most {limit} dimensions" in english and f"al massimo {limit} dimensioni" in italian
    assert f"asked for {reduced}" in english and f"ne vengono chieste {reduced}" in italian
    image = _template_default("postgres_image")
    assert f"`{image}`" in english and f"`{image}`" in italian


def test_the_upgrade_from_the_alpine_image_is_a_breaking_change() -> None:
    fragment = " ".join((ROOT / "changes" / "121.breaking.md").read_text(encoding="utf-8").split())
    assert _template_default("postgres_image") in fragment
    assert "make dev-db-reindex" in fragment and "make prod-db-reindex" in fragment
    assert "not reproduced" in fragment and "409" not in fragment


RETIRED_GEMINI_EMBEDDING_MODEL = "gemini-embedding-exp-03-07"


@pytest.mark.parametrize("vector_database", ["pgvector", "qdrant"])
def test_gemini_projects_embed_with_a_model_google_serves(
    render: Render, vector_database: str
) -> None:
    """Upstream's default Gemini embedding model was shut down on 2025-10-30; its replacement
    is gemini-embedding-2, which pgvector projects ask for fewer dimensions (#121)."""
    answers = {"llm_provider": "google", "vector_database": vector_database}
    project = render({"project_name": "acme_service", **answers})
    rag = _rag_config(project)
    config = rag.EmbeddingsConfig()
    assert config.model == "gemini-embedding-2"
    reduced = int(_template_default("pgvector_reduced_dimensions"))
    expected = (reduced, reduced) if vector_database == "pgvector" else (3072, None)
    assert (config.dim, config.output_dim) == expected
    refusal = rag.dimensions_refusal(rag.EmbeddingsConfig(model=RETIRED_GEMINI_EMBEDDING_MODEL))
    assert refusal and "gemini-embedding-2" in refusal
    # The retired model is named only where it is refused, and by the tests of the refusal.
    allowed = {
        project / "backend" / "app" / "services" / "rag" / "config.py",
        project / "backend" / "tests" / "test_embedding_dimensions.py",
        project / "backend" / "tests" / "test_pgvector_ingestion_postgres.py",
    }
    named = [
        path.relative_to(project)
        for path in project.rglob("*")
        if path.is_file()
        and path not in allowed
        and "__pycache__" not in path.parts
        and RETIRED_GEMINI_EMBEDDING_MODEL in path.read_text(encoding="utf-8", errors="ignore")
    ]
    assert named == []


def test_other_projects_keep_the_official_postgres_image(render: Render) -> None:
    project = render(answers("defaults"))
    compose = yaml.safe_load((project / "docker-compose.yml").read_text(encoding="utf-8"))
    assert compose["services"]["db"]["image"] == _template_default("postgres_image")
    rag = _rag_config(project)
    assert not hasattr(rag, "PGVECTOR_INDEX_MAX_DIMENSIONS")
    config = rag.EmbeddingsConfig()
    assert (config.dim, config.output_dim) == (3072, None), "Qdrant keeps the model's own dimension"
    makefile = (project / "Makefile").read_text(encoding="utf-8")
    assert "dev-db-reindex" not in makefile and "prod-db-reindex" not in makefile


@pytest.mark.parametrize("case", list(CASES))
def test_generated_pipelines_are_pinned(render: Render, case: str) -> None:
    project = render(answers(case))
    uv_version = _template_default("uv_version")
    for path in (project / ".github" / "workflows").glob("*.yml"):
        assert _workflow_problems(path.read_text(encoding="utf-8")) == [], path.name
    gitlab = project / ".gitlab-ci.yml"
    if gitlab.is_file():
        text = gitlab.read_text(encoding="utf-8")
        assert f'UV_VERSION: "{uv_version}"' in text
        assert re.findall(r"pip install (\S+)", text) == ['"uv==$UV_VERSION"'] * text.count(
            "pip install"
        )
        assert all("--locked" in line for line in text.splitlines() if "uv sync" in line)
    dockerfile = (project / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert f"ghcr.io/astral-sh/uv:{uv_version} " in dockerfile
    assert ".raise_for_status()" in dockerfile, "the health check fails on an error answer"
    assert not (project / "frontend" / "Dockerfile.playwright").exists()
    cooldown = cooldown_days()
    if gitlab.is_file():
        assert (project / "renovate.json").is_file()
        renovate = json.loads((project / "renovate.json").read_text(encoding="utf-8"))
        assert renovate["minimumReleaseAge"] == f"{cooldown} days"
    else:
        dependabot = yaml.safe_load(
            (project / ".github" / "dependabot.yml").read_text(encoding="utf-8")
        )
        ecosystems = {update["package-ecosystem"] for update in dependabot["updates"]}
        assert {"github-actions", "uv", "docker"} <= ecosystems
        assert {u["cooldown"]["default-days"] for u in dependabot["updates"]} == {cooldown}


@pytest.mark.parametrize("case", list(CASES))
def test_production_compose_keeps_secrets_off_the_command_line(render: Render, case: str) -> None:
    project = render(answers(case))
    compose = (project / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "--requirepass $" not in compose and '"-a"' not in compose
    assert '--forwarded-allow-ips="*"' not in compose
    # A production value is required, not replaced by a stand-in.
    for name in ("ACME_EMAIL", "TRAEFIK_DASHBOARD_AUTH", "DOMAIN", "POSTGRES_PASSWORD"):
        assert f"${{{name}:-" not in compose, name


def _environment(service: dict[str, Any]) -> dict[str, str]:
    """The environment of a Compose service, written as a list or as a mapping."""
    environment = service.get("environment") or {}
    if isinstance(environment, dict):
        return {name: str(value) for name, value in environment.items()}
    return dict(entry.split("=", 1) for entry in environment)


# Qdrant with each worker answer: the API and every worker service must send the key.
QDRANT_WORKERS = {
    "taskiq": {"taskiq_worker", "taskiq_scheduler", "turn_worker"},
    "celery": {"celery_worker", "celery_beat", "turn_worker"},
    "arq": {"arq_worker", "turn_worker"},
}


@pytest.mark.parametrize("task_backend", list(QDRANT_WORKERS))
def test_production_qdrant_requires_its_key(render: Render, task_backend: str) -> None:
    """Qdrant runs with a required key, which the API and the workers send (issue 9)."""
    project = render({"project_name": "acme_service", "task_backend": task_backend})
    compose = yaml.safe_load((project / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    required = _environment(services["app"])["QDRANT_API_KEY"]
    # Compose stops on a missing or empty value (":?"), with a message naming the variable.
    assert re.fullmatch(r"\$\{QDRANT_API_KEY:\?QDRANT_API_KEY is required[^}]*\}", required)
    # Qdrant itself reads the same variable, as a Compose secret (issue 18).
    assert compose["secrets"]["qdrant_api_key"] == {"environment": "QDRANT_API_KEY"}
    assert services["qdrant"]["secrets"] == ["qdrant_api_key"]
    clients = {name for name, service in services.items() if "QDRANT_HOST" in _environment(service)}
    assert clients == {"app", *QDRANT_WORKERS[task_backend]}
    for name in clients:
        assert _environment(services[name])["QDRANT_API_KEY"] == required, name
    # Only the API and the workers reach Qdrant: it is alone on its own internal network.
    assert services["qdrant"]["networks"] == ["vector-store"]
    members = {
        name for name, service in services.items() if "vector-store" in service.get("networks", [])
    }
    assert members == {"qdrant", *clients}
    assert compose["networks"]["vector-store"]["internal"] is True


@pytest.mark.parametrize("case", ["api-only-celery-langgraph", "arq-on-premise-llm"])
def test_production_compose_without_qdrant_has_no_qdrant_key(render: Render, case: str) -> None:
    compose = (render(answers(case)) / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "QDRANT" not in compose and "vector-store" not in compose


QDRANT_STACKS = ["docker-compose.yml", "docker-compose.dev.yml", "docker-compose.prod.yml"]


@pytest.mark.parametrize("stack", QDRANT_STACKS)
def test_qdrant_health_check_uses_a_tool_of_its_image(render: Render, stack: str) -> None:
    """The Qdrant image has no curl: the check is the probe of Qdrant's own Compose file."""
    project = render(answers("defaults"))
    services = yaml.safe_load((project / stack).read_text(encoding="utf-8"))["services"]
    questions = next(yaml.safe_load_all((ROOT / "copier.yml").read_text(encoding="utf-8")))
    probe = services["qdrant"]["healthcheck"]["test"]
    assert probe == ["CMD-SHELL", questions["qdrant_health_check"]["default"]]
    assert "curl" not in json.dumps(probe)


@pytest.mark.parametrize("stack", ["docker-compose.yml", "docker-compose.dev.yml"])
def test_development_qdrant_listens_on_loopback_only(render: Render, stack: str) -> None:
    """Qdrant runs without a key in development: only this machine reaches it, over REST."""
    project = render(answers("defaults"))
    services = yaml.safe_load((project / stack).read_text(encoding="utf-8"))["services"]
    assert services["qdrant"]["ports"] == ["127.0.0.1:6333:6333"]


# The stacks that run on a developer's machine: the development stacks and the local rehearsal
# of production. docker-compose.prod.yml is a deployment and publishes its proxy on purpose.
LOCAL_STACKS = [
    "docker-compose.yml",
    "docker-compose.dev.yml",
    "docker-compose.frontend.yml",
    "docker-compose.prod-local.yml",
]


@pytest.mark.parametrize("case", list(CASES))
def test_local_stacks_publish_on_loopback_only(render: Render, case: str) -> None:
    """No port of a local stack is reachable from the network (issue 16)."""
    project = render(answers(case))
    loopback = _template_default("local_bind_address")
    assert loopback == "127.0.0.1"
    published = []
    for stack in LOCAL_STACKS:
        compose = yaml.safe_load((project / stack).read_text(encoding="utf-8")) or {}
        for name, service in (compose.get("services") or {}).items():
            for port in service.get("ports", []):
                # Short syntax only, "address:host port:container port": a mapping or a value
                # without an address would publish on every interface.
                assert isinstance(port, str) and port.count(":") == 2, (stack, name, port)
                assert port.split(":", 1)[0] == loopback, (stack, name, port)
                published.append((stack, name))
    assert ("docker-compose.dev.yml", "db") in published, "the check must see the stacks"
    if CASES[case].get("web_frontend", "react") != "none":
        assert ("docker-compose.frontend.yml", "frontend") in published
        frontend = (project / "docker-compose.frontend.yml").read_text(encoding="utf-8")
        assert "PUBLIC_HOST" not in frontend, "the browser reaches the API through localhost"
    # The API run on the host (make run) listens on the same address, and so does the command
    # it calls when run without one; the backend image passes 0.0.0.0 explicitly.
    makefile = (project / "Makefile").read_text(encoding="utf-8")
    assert f"server run --host {loopback} " in makefile
    assert "--host 0.0.0.0" not in makefile
    cli = (project / "backend" / "cli" / "commands.py").read_text(encoding="utf-8")
    assert f'@click.option("--host", default="{loopback}"' in cli
    dockerfile = (project / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert '"--host", "0.0.0.0"' in dockerfile


def _nginx_maps(conf: str) -> dict[str, tuple[str, dict[str, str]]]:
    """The ``map`` blocks of an nginx configuration: target variable -> (source, entries)."""
    maps: dict[str, tuple[str, dict[str, str]]] = {}
    for source, target, body in re.findall(r"map\s+(\$\w+)\s+(\$\w+)\s*\{([^}]*)\}", conf):
        entries = dict(line.split(None, 1) for line in body.splitlines() if line.split())
        maps[target] = (source, {key: value.rstrip(";").strip() for key, value in entries.items()})
    return maps


def _map_value(entries: dict[str, str], value: str) -> str:
    """What an nginx ``map`` gives for ``value``: an exact key, then a regular expression."""
    if value in entries:
        return entries[value]
    for key, result in entries.items():
        if key.startswith("~") and re.search(key[1:], value):
            return result
    return entries["default"]


def test_legacy_invitation_links_stay_out_of_the_frontend_logs(render: Render) -> None:
    """Links of the earlier form carry their token in the path (issue #11): nginx does not log
    them and their page sends no Referer, while the application still serves them."""
    project = render(answers("defaults"))
    conf = (project / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    headers = (project / "frontend" / "security-headers.conf").read_text(encoding="utf-8")
    maps = _nginx_maps(conf)

    # The address as requested: $uri is /index.html once the application route has answered.
    source, legacy = maps["$legacy_link"]
    assert source == "$request_uri"
    _, logged = maps["$log_request"]
    _, policy = maps["$referrer_policy"]

    def outcome(path: str) -> tuple[str, str]:
        flag = _map_value(legacy, path)
        return _map_value(logged, flag), _map_value(policy, flag)

    for path in ["/invitations/abc", "/invitations/abc?x=1"]:
        assert outcome(path) == ("0", "no-referrer"), path
    for path in ["/invitations", "/invitations/", "/invitations?x=1", "/", "/assets/a.js"]:
        assert outcome(path) == ("1", "strict-origin-when-cross-origin"), path
    assert re.search(r"^\s*access_log\s+\S+\s+main\s+if=\$log_request;", conf, re.MULTILINE)
    assert re.search(r"add_header Referrer-Policy \$referrer_policy always;", headers)
    assert 'Referrer-Policy "' not in headers
    # The legacy page is served by the application route, like every other page.
    assert "try_files $uri /index.html;" in conf
    assert "location ~" not in conf


# --- Kubernetes network policies (issue 17) ----------------------------------------------------

KUBERNETES_CASES = [case for case in CASES if CASES[case].get("kubernetes", True)]


def _documents(path: Path) -> list[dict[str, Any]]:
    return [doc for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc]


def _policy_paths(policy: dict[str, Any], slug: str) -> set[tuple[str, str, int]]:
    """The paths a policy opens: (target, source, port).

    The target is the API (``backend``) or a data store (``store:<value>`` of the store label);
    a source is a component of the application, the ingress controller's namespace, or the
    Prometheus pods of the monitoring namespace. Fails on any rule broader than that.
    """
    store_label = _template_default("kubernetes_store_label")
    spec = policy["spec"]
    assert spec["policyTypes"] == ["Ingress"], policy["metadata"]["name"]
    target = spec["podSelector"]["matchLabels"]
    if set(target) == {store_label}:
        # Data stores are selected by their own label only: charts own the standard ones.
        name = f"store:{target[store_label]}"
    else:
        assert set(target) == {"app.kubernetes.io/name", "app.kubernetes.io/component"}, target
        assert target["app.kubernetes.io/name"] == slug
        name = target["app.kubernetes.io/component"]
    paths = set()
    for rule in spec["ingress"]:
        # An empty or missing "from" or "ports" would open the target to every source or port.
        assert rule.get("from") and rule.get("ports"), policy["metadata"]["name"]
        ports = []
        for port in rule["ports"]:
            assert set(port) == {"protocol", "port"} and port["protocol"] == "TCP", port
            ports.append(int(port["port"]))
        for source in rule["from"]:
            assert "ipBlock" not in source, source
            pods = source.get("podSelector", {}).get("matchLabels")
            if "namespaceSelector" in source:
                labels = source["namespaceSelector"]["matchLabels"]
                assert set(labels) == {"kubernetes.io/metadata.name"}, labels
                origin = f"namespace:{labels['kubernetes.io/metadata.name']}"
                if pods is not None:  # pods of that namespace only, in the same peer
                    assert set(pods) == {"app.kubernetes.io/name"}, pods
                    origin += f"/{pods['app.kubernetes.io/name']}"
            else:
                assert set(source) == {"podSelector"}, source
                assert set(pods) == {"app.kubernetes.io/name", "app.kubernetes.io/component"}
                assert pods["app.kubernetes.io/name"] == slug
                origin = f"component:{pods['app.kubernetes.io/component']}"
            paths |= {(name, origin, port) for port in ports}
    return paths


@pytest.mark.parametrize("case", KUBERNETES_CASES)
def test_kubernetes_network_policies_open_only_the_expected_paths(
    render: Render, case: str
) -> None:
    """Default deny of ingress in the namespace, then only the paths the application uses."""
    project = render(answers(case))
    kubernetes = project / "kubernetes"
    slug = "acme-service"  # the project name in the form Kubernetes accepts for names
    kustomization = yaml.safe_load((kubernetes / "kustomization.yaml").read_text(encoding="utf-8"))
    assert "networkpolicy.yaml" in kustomization["resources"]
    # Kustomize must not rewrite the selectors of the policies: they hold the labels written here.
    assert "commonLabels" not in kustomization
    assert all(entry["includeSelectors"] is False for entry in kustomization["labels"])

    policies = _documents(kubernetes / "networkpolicy.yaml")
    assert {policy["kind"] for policy in policies} == {"NetworkPolicy"}
    assert {policy["metadata"]["namespace"] for policy in policies} == {slug}
    deny = [policy for policy in policies if policy["spec"]["podSelector"] == {}]
    assert len(deny) == 1 and deny[0]["spec"] == {"podSelector": {}, "policyTypes": ["Ingress"]}

    config = _documents(kubernetes / "configmap.yaml")[0]["data"]
    clients = {
        doc["spec"]["template"]["metadata"]["labels"]["app.kubernetes.io/component"]
        for doc in _documents(kubernetes / "deployment.yaml")
        if doc["kind"] == "Deployment"
    }
    assert "backend" in clients and len(clients) > 1, "the API and its workers"
    stores = {"database": int(config["POSTGRES_PORT"])}
    if "REDIS_PORT" in config:
        stores["redis"] = int(config["REDIS_PORT"])
    if "QDRANT_PORT" in config:
        stores["vector-store"] = int(config["QDRANT_PORT"])
    backend_port = int(_documents(kubernetes / "service.yaml")[0]["spec"]["ports"][0]["port"])
    expected = {
        ("backend", f"namespace:{_template_default('kubernetes_ingress_namespace')}", backend_port)
    }
    expected |= {
        (f"store:{store}", f"component:{client}", port)
        for store, port in stores.items()
        for client in clients
    }
    if CASES[case].get("vector_database", "qdrant") == "qdrant":
        assert "vector-store" in stores
    # Metrics are on in every case: Prometheus pods of the monitoring namespace scrape the API.
    monitoring = (
        f"namespace:{_template_default('kubernetes_monitoring_namespace')}"
        f"/{_template_default('kubernetes_monitoring_app')}"
    )
    expected.add(("backend", monitoring, backend_port))
    opened = set().union(*(_policy_paths(p, slug) for p in policies if p not in deny))
    assert opened == expected


DNS_LABEL = re.compile(r"[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?")


@pytest.mark.parametrize("case", KUBERNETES_CASES)
def test_kubernetes_names_are_accepted_by_the_api_server(render: Render, case: str) -> None:
    """Names and namespaces are DNS labels: an underscore makes the API server refuse them."""
    kubernetes = render(answers(case)) / "kubernetes"
    kustomization = yaml.safe_load((kubernetes / "kustomization.yaml").read_text(encoding="utf-8"))
    names = [kustomization["namespace"]]
    for resource in kustomization["resources"]:
        for doc in _documents(kubernetes / resource):
            names += [doc["metadata"]["name"], doc["metadata"].get("namespace", "acme-service")]
            names += [str(value) for value in doc["metadata"].get("labels", {}).values()]
    # Objects named by other objects: config maps, secrets, claims and services.
    references = json.dumps(
        [_documents(kubernetes / "deployment.yaml"), _documents(kubernetes / "ingress.yaml")]
    )
    kinds = "configMapRef|secretRef|secretKeyRef|service"
    names += re.findall(rf'"(?:{kinds})": \{{"name": "([^"]+)"', references)
    names += re.findall(r'"claimName": "([^"]+)"', references)
    assert len(names) > 10, names
    assert [name for name in names if not DNS_LABEL.fullmatch(name.replace(".", "-"))] == []
    assert (
        {kustomization["namespace"]}
        == {
            doc["metadata"].get("namespace", kustomization["namespace"])
            for resource in kustomization["resources"]
            for doc in _documents(kubernetes / resource)
            if doc["kind"] != "Namespace"
        }
        == {"acme-service"}
    )


@pytest.mark.parametrize(
    ("name", "accepted"),
    [
        ("acme_service", True),
        ("abc", True),
        ("a" * 55, True),
        ("a" * 56, False),  # acme...-backend would exceed the 63 characters of a DNS label
        ("acme_", False),  # acme- is not a DNS label
        ("ab", False),  # a bucket name has at least 3 characters
        ("1acme", False),
        ("acme\n", False),  # "$" would accept a final line break
        ("xn__acme", False),  # the bucket name xn--acme is reserved by S3
        ("sthree_acme", False),
        ("amzn_s3_demo_acme", False),
        ("acme_s3alias", False),
        ("acme__ol_s3", False),
        ("acme__x_s3", False),
        ("acme__table_s3", False),
        ("acme_s3", True),
    ],
)
def test_project_name_fits_dns_names(tmp_path: Path, name: str, accepted: bool) -> None:
    def generate() -> None:
        run_copy(
            str(ROOT),
            tmp_path,
            data={"project_name": name},
            defaults=True,
            unsafe=True,
            vcs_ref="HEAD",
            quiet=True,
            skip_tasks=True,
            pretend=True,
        )

    if accepted:
        generate()
    else:
        with pytest.raises(ValueError):
            generate()


@pytest.mark.parametrize("case", KUBERNETES_CASES)
def test_kubernetes_settings_are_complete_for_production(render: Render, case: str) -> None:
    """Forwarded headers trusted from the pod network only; every worker has its secret."""
    kubernetes = render(answers(case)) / "kubernetes"
    config = _documents(kubernetes / "configmap.yaml")[0]["data"]
    networks = [ipaddress.ip_network(value) for value in config["FORWARDED_ALLOW_IPS"].split(",")]
    assert networks and all(network.is_private for network in networks), networks
    # The default bucket follows the DNS name: S3 bucket names allow no underscore.
    assert config["S3_BUCKET"] == "acme-service"
    # One Redis password to rotate: ARQ reads the same key of the Secret (see the broker test).
    assert "ARQ_REDIS_PASSWORD" not in _documents(kubernetes / "secret.yaml")[0]["stringData"]


def _deployments(kubernetes: Path) -> list[dict[str, Any]]:
    return [
        doc for doc in _documents(kubernetes / "deployment.yaml") if doc["kind"] == "Deployment"
    ]


@pytest.mark.parametrize("case", KUBERNETES_CASES)
def test_kubernetes_volumes_exist_and_fit_their_access_mode(render: Render, case: str) -> None:
    """Every claim a pod mounts is a resource of the kustomization; a ReadWriteOnce volume
    is mounted by one pod at a time, so its Deployment runs one replica and replaces it."""
    kubernetes = render(answers(case)) / "kubernetes"
    kustomization = yaml.safe_load((kubernetes / "kustomization.yaml").read_text(encoding="utf-8"))
    claims = {
        doc["metadata"]["name"]: doc
        for resource in kustomization["resources"]
        for doc in _documents(kubernetes / resource)
        if doc["kind"] == "PersistentVolumeClaim"
    }
    mounted = 0
    for deployment in _deployments(kubernetes):
        pod = deployment["spec"]["template"]["spec"]
        for volume in pod.get("volumes", []):
            if "persistentVolumeClaim" not in volume:
                continue
            mounted += 1
            claim = claims[volume["persistentVolumeClaim"]["claimName"]]
            assert claim["metadata"]["labels"]["app.kubernetes.io/name"] == "acme-service"
            beside = "affinity" in pod  # placed on the node of the API (podAffinity)
            if claim["spec"]["accessModes"] == ["ReadWriteOnce"] and not beside:
                assert deployment["spec"]["replicas"] == 1, deployment["metadata"]["name"]
                assert deployment["spec"]["strategy"] == {"type": "Recreate"}
            # The volume is writable by the image's user (the group of the volume's files).
            # Containers without runAsUser run as the image's user, created with container_uid.
            user = pod["containers"][0].get("securityContext", {}).get("runAsUser")
            assert pod["securityContext"]["fsGroup"] == int(_template_default("container_uid"))
            assert user in (None, pod["securityContext"]["fsGroup"])
    assert mounted, "the backend keeps its avatars on a volume"


@pytest.mark.parametrize("task_backend", ["taskiq", "celery", "arq"])
def test_kubernetes_task_queues_reach_redis_through_the_settings(
    render: Render, task_backend: str
) -> None:
    """No Redis URL is written in the manifests: the settings build the broker and result URLs
    from REDIS_HOST and REDIS_PORT (config map) and REDIS_PASSWORD (Secret), with the password
    percent-encoded (redis_url). A URL built here would carry a managed service's token as it is.
    ARQ reads its password apart, from the same key of the Secret."""
    project = render({"project_name": "acme_service", "task_backend": task_backend})
    kubernetes = project / "kubernetes"
    for name in ("configmap.yaml", "deployment.yaml"):
        assert "redis://" not in (kubernetes / name).read_text(encoding="utf-8"), name
    config = _documents(kubernetes / "configmap.yaml")[0]
    secret = _documents(kubernetes / "secret.yaml")[0]
    assert {"REDIS_HOST", "REDIS_PORT"} <= set(config["data"])
    assert "REDIS_PASSWORD" in secret["stringData"]
    secret_ref = {"name": secret["metadata"]["name"], "key": "REDIS_PASSWORD"}
    for deployment in _deployments(kubernetes):
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        env = {entry["name"]: entry for entry in container.get("env", [])}
        assert not {name for name in env if name.endswith(("_BROKER_URL", "_RESULT_BACKEND"))}
        if deployment["metadata"]["name"].endswith("-turn-worker"):
            continue  # its own list of keys (test_turn_worker_runs_in_every_stack)
        assert {"configMapRef": {"name": config["metadata"]["name"]}} in container["envFrom"]
        assert {"secretRef": {"name": secret["metadata"]["name"]}} in container["envFrom"]
        if task_backend == "arq":
            source = env["ARQ_REDIS_PASSWORD"]["valueFrom"]["secretKeyRef"]
            assert source == secret_ref, deployment["metadata"]["name"]
    settings = (project / "backend" / "app" / "core" / "config.py").read_text(encoding="utf-8")
    assert "quote(password, safe='')" in settings
    if task_backend != "arq":
        assert "def derive_task_queue_urls" in settings


def test_backend_image_user_is_the_kubernetes_user(render: Render) -> None:
    """The image creates its user with the uid the Deployment runs as and gives the volume."""
    project = render(answers("defaults"))
    dockerfile = (project / "backend" / "Dockerfile").read_text(encoding="utf-8")
    found = re.search(r"adduser --uid (\d+) ", dockerfile)
    assert found, "the image creates its user with an explicit uid"
    uid = int(found.group(1))
    backend = next(
        d
        for d in _deployments(project / "kubernetes")
        if d["metadata"]["name"].endswith("-backend")
    )
    pod = backend["spec"]["template"]["spec"]
    assert pod["containers"][0]["securityContext"]["runAsUser"] == uid
    assert pod["securityContext"]["fsGroup"] == uid
    assert uid == int(_template_default("container_uid"))


@pytest.mark.parametrize("task_backend", ["taskiq", "celery", "arq"])
def test_kubernetes_api_runs_the_production_server_command(
    render: Render, task_backend: str
) -> None:
    """The API pod runs the command of the production Compose stack (websockets-sansio, proxy
    headers), not the development server of the image."""
    project = render({"project_name": "acme_service", "task_backend": task_backend})
    compose = yaml.safe_load((project / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    command = compose["services"]["app"]["command"]
    assert "--ws websockets-sansio" in command and "--proxy-headers" in command
    backend = next(
        d
        for d in _deployments(project / "kubernetes")
        if d["metadata"]["name"].endswith("-backend")
    )
    assert backend["spec"]["template"]["spec"]["containers"][0]["command"] == command.split()


@pytest.mark.parametrize("task_backend", ["taskiq", "celery", "arq"])
def test_api_worker_processes_follow_each_runtime(render: Render, task_backend: str) -> None:
    """The shared command fixes no worker count: Uvicorn reads WEB_CONCURRENCY, 4 under the
    production Compose stack, 1 in the Kubernetes pod, whose memory limit is sized for it (the
    metrics registry is per process: one process, one complete scrape)."""
    project = render({"project_name": "acme_service", "task_backend": task_backend})
    compose = yaml.safe_load((project / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    app = compose["services"]["app"]
    assert "--workers" not in app["command"]
    compose_workers = _template_default("compose_web_concurrency")
    assert _environment(app)["WEB_CONCURRENCY"] == compose_workers == "4"
    for deployment in _deployments(project / "kubernetes"):
        container = deployment["spec"]["template"]["spec"]["containers"][0]
        env = {entry["name"]: entry.get("value") for entry in container.get("env", [])}
        if deployment["metadata"]["name"].endswith("-backend"):
            assert env["WEB_CONCURRENCY"] == _template_default("kubernetes_web_concurrency") == "1"
            assert "--workers" not in container["command"]
            assert container["resources"]["limits"]["memory"] == "512Mi"
        else:
            assert "WEB_CONCURRENCY" not in env, deployment["metadata"]["name"]


# Pods that run the code removing avatars (app/services/file_storage.remove_avatar): the API
# (avatar replacement) and the task workers (account purge, run in a worker). Schedulers only
# enqueue.
AVATAR_WRITERS = {
    "taskiq": {"backend", "taskiq-worker"},
    "celery": {"backend", "celery-worker"},
    "arq": {"backend", "arq-worker"},
}


@pytest.mark.parametrize("task_backend", list(AVATAR_WRITERS))
def test_kubernetes_avatar_writers_share_the_volume(render: Render, task_backend: str) -> None:
    project = render({"project_name": "acme_service", "task_backend": task_backend})
    deployments = {
        d["spec"]["template"]["metadata"]["labels"]["app.kubernetes.io/component"]: d
        for d in _deployments(project / "kubernetes")
    }
    assert AVATAR_WRITERS[task_backend] <= set(deployments)
    backend_labels = deployments["backend"]["spec"]["template"]["metadata"]["labels"]
    uid = int(_template_default("container_uid"))

    def media(component: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        pod = deployments[component]["spec"]["template"]["spec"]
        return pod.get("volumes", []), pod["containers"][0].get("volumeMounts", [])

    volumes, mounts = media("backend")
    for component, deployment in deployments.items():
        pod = deployment["spec"]["template"]["spec"]
        if component not in AVATAR_WRITERS[task_backend]:
            assert "volumes" not in pod, component
            continue
        assert media(component) == (volumes, mounts), component
        assert pod["securityContext"]["fsGroup"] == uid, component
        if component == "backend":
            continue
        # A ReadWriteOnce volume is attached to one node: the worker runs beside the API.
        terms = pod["affinity"]["podAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
        assert terms == [
            {
                "labelSelector": {"matchLabels": backend_labels},
                "topologyKey": "kubernetes.io/hostname",
            }
        ], component


# --- Least privilege in the production stack (issue 18) ----------------------------------------


def _production(project: Path) -> dict[str, Any]:
    compose: dict[str, Any] = yaml.safe_load(
        (project / "docker-compose.prod.yml").read_text(encoding="utf-8")
    )
    return compose


def test_garage_init_receives_only_its_values(render: Render) -> None:
    """The bootstrap reads no settings: it gets the Garage secrets and the S3 key, nothing else."""
    project = render(answers("defaults"))
    services = _production(project)["services"]
    init = services["garage-init"]
    assert init["env_file"] == ["./garage/storage.env"], "backend/.env holds every secret"
    assert set(_environment(init)) == {
        "GARAGE_RPC_SECRET",
        "GARAGE_ADMIN_TOKEN",
        "ENVIRONMENT",
        "S3_BUCKET",
        "S3_ACCESS_KEY",
        "S3_SECRET_KEY",
    }
    assert init["command"] == "python -m app.services.garage"
    # The same Garage secrets as the garage service; the bucket default of the settings.
    garage = _environment(services["garage"])
    assert {k: _environment(init)[k] for k in garage} == garage
    config = (project / "backend" / "app" / "core" / "config.py").read_text(encoding="utf-8")
    bucket = re.search(r'S3_BUCKET: str = "([^"]+)"', config)
    assert bucket, "the settings define the default bucket"
    assert _environment(init)["S3_BUCKET"] == f"${{S3_BUCKET:-{bucket.group(1)}}}"
    clients = [
        n for n, svc in services.items() if "./garage/storage.env" in svc.get("env_file", [])
    ]
    assert {"app", "garage-init"} < set(clients)
    for name in clients:
        assert _environment(services[name])["S3_BUCKET"] == _environment(init)["S3_BUCKET"], name
    # The env file it keeps holds addresses, not secrets.
    storage_env = (project / "garage" / "storage.env").read_text(encoding="utf-8")
    values = [line for line in storage_env.splitlines() if line and not line.startswith("#")]
    assert {line.split("=", 1)[0] for line in values} == {
        "STORAGE_BACKEND",
        "S3_ENDPOINT",
        "S3_REGION",
        "S3_ADDRESSING_STYLE",
        "GARAGE_ADMIN_URL",
    }


def test_flower_receives_only_the_broker_and_its_login(render: Render) -> None:
    project = render(answers("api-only-celery-langgraph"))
    flower = _production(project)["services"]["flower"]
    assert "env_file" not in flower
    assert set(_environment(flower)) == {"CELERY_BROKER_URL", "FLOWER_BASIC_AUTH"}
    # Without -A the application (and its settings) is not imported: Flower needs the broker only.
    assert flower["command"] == "celery flower --port=5555"


def test_production_qdrant_reads_its_key_from_a_secret_and_runs_unprivileged(
    render: Render,
) -> None:
    project = render(answers("defaults"))
    compose = _production(project)
    services = compose["services"]
    qdrant = services["qdrant"]
    version = _template_default("qdrant_version")
    assert qdrant["image"] == f"qdrant/qdrant:{version}-unprivileged"
    # The key is not in the container's configuration (docker inspect): a Compose secret, read
    # by the start command into the environment of the Qdrant process only. An empty or
    # unreadable secret stops the start: Qdrant would otherwise run without authentication.
    assert "environment" not in qdrant
    assert qdrant["secrets"] == ["qdrant_api_key"]
    assert compose["secrets"]["qdrant_api_key"] == {"environment": "QDRANT_API_KEY"}
    assert qdrant["command"][:2] == ["bash", "-c"]
    assert qdrant["command"][-1] == (
        "set -eu; "
        'key="$$(cat /run/secrets/qdrant_api_key)"; '
        '[ -n "$$key" ] || { echo "Qdrant API key is empty" >&2; exit 1; }; '
        'export QDRANT__SERVICE__API_KEY="$$key"; '
        "exec ./entrypoint.sh"
    )
    assert "config" not in qdrant["command"][-1] and "/tmp" not in qdrant["command"][-1]
    # Qdrant needs no capability (unprivileged user, ports above 1024, its own volume).
    assert qdrant["cap_drop"] == ["ALL"] and "cap_add" not in qdrant
    assert qdrant["security_opt"] == ["no-new-privileges:true"]
    # Storage written by the root image before is handed to the qdrant user first.
    owner = services["qdrant-storage-owner"]
    uid = _template_default("qdrant_uid")
    assert owner["image"] == qdrant["image"] and owner["user"] == "0:0"
    assert owner["network_mode"] == "none" and owner["restart"] == "no"
    assert owner["command"] == [
        "find",
        "/qdrant/storage",
        "-xdev",
        "!",
        "-user",
        str(uid),
        "-exec",
        "chown",
        "-h",
        f"{uid}:{uid}",
        "{}",
        "+",
    ]
    assert owner["cap_drop"] == ["ALL"]
    assert sorted(owner["cap_add"]) == ["CHOWN", "DAC_READ_SEARCH"]
    assert owner["security_opt"] == ["no-new-privileges:true"]
    assert owner["volumes"] == qdrant["volumes"]
    waits = qdrant["depends_on"]["qdrant-storage-owner"]["condition"]
    assert waits == "service_completed_successfully"
    # The development stacks run the same Qdrant release.
    for stack in ("docker-compose.yml", "docker-compose.dev.yml"):
        dev = yaml.safe_load((project / stack).read_text(encoding="utf-8"))["services"]["qdrant"]
        assert dev["image"] == f"qdrant/qdrant:{version}", stack


@pytest.mark.parametrize("case", list(CASES))
@pytest.mark.parametrize("stack", ["docker-compose.yml", "docker-compose.dev.yml"])
def test_development_mail_goes_to_mailpit(render: Render, case: str, stack: str) -> None:
    """Issue 24: the development stacks keep every e-mail in Mailpit, where the developer and
    the end-to-end tests read it; the API and every worker send to it."""
    project = render(answers(case))
    services = yaml.safe_load((project / stack).read_text(encoding="utf-8"))["services"]
    http, smtp = _template_default("mailpit_http_port"), _template_default("mailpit_smtp_port")
    mailpit = services["mailpit"]
    assert mailpit["image"] == _template_default("mailpit_image")
    assert re.fullmatch(r"axllent/mailpit:v\d+\.\d+\.\d+", mailpit["image"]), "pinned to a release"
    assert f"127.0.0.1:{http}:{http}" in mailpit["ports"]
    assert _environment(mailpit)["MP_SMTP_BIND_ADDR"] == f"0.0.0.0:{smtp}"
    settings = dict(
        line.split("=", 1)
        for line in (project / "mailpit" / "development.env")
        .read_text(encoding="utf-8")
        .splitlines()
        if line and not line.startswith("#")
    )
    assert settings == {
        "EMAIL_PROVIDER": "smtp",
        "SMTP_HOST": "mailpit",
        "SMTP_PORT": smtp,
        "SMTP_TLS": "false",
        "SMTP_USER": "",
        "SMTP_PASSWORD": "",
    }
    # The turn worker sends no e-mail and does not receive the provider (record 0006).
    senders = {
        name
        for name in services
        if name == "app" or (name.endswith("_worker") and name != "turn_worker")
    }
    assert "app" in senders and len(senders) >= 2, senders
    for name in senders:
        env_files = services[name]["env_file"]
        # After backend/.env, which it overrides.
        assert env_files.index("./mailpit/development.env") > env_files.index("./backend/.env"), (
            name
        )
    assert _environment(services["app"])["RATE_LIMITS_DISABLED"] == "${RATE_LIMITS_DISABLED:-false}"
    if (project / "frontend").is_dir():
        frontend_env = (project / "frontend" / ".env").read_text(encoding="utf-8")
        assert f"MAILPIT_HOST=http://localhost:{http}" in frontend_env.splitlines()


@pytest.mark.parametrize("case", list(CASES))
def test_the_end_to_end_suite_runs_in_ci_against_the_development_stack(
    render: Render, case: str
) -> None:
    """Issue 24: a job of the generated GitHub workflow starts the stack of `make dev` with its
    administrator and runs the Playwright suite against the Vite server the backend allows."""
    project = render(answers(case))
    workflow_path = project / ".github" / "workflows" / "ci.yml"
    has_frontend = (project / "frontend").is_dir()
    if not workflow_path.is_file() or not has_frontend:
        if workflow_path.is_file():
            assert "e2e" not in yaml.safe_load(workflow_path.read_text(encoding="utf-8"))["jobs"]
        return
    job = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))["jobs"]["e2e"]
    assert job["timeout-minutes"] <= 30
    steps = {step.get("name", ""): step for step in job["steps"]}
    start = steps["Start the development stack with its administrator"]
    assert start["run"] == "make dev seed"
    assert start["env"]["RATE_LIMITS_DISABLED"] == "true"
    assert (
        "bunx playwright install --with-deps chromium"
        in steps["Install dependencies and the browser"]["run"]
    )
    assert steps["Run the end-to-end tests"]["run"] == "make e2e"
    report = steps["Upload the report"]
    assert report["if"] == "failure()"
    assert "frontend/playwright-report" in report["with"]["path"]
    assert steps["Logs of the stack"]["if"] == "failure()"
    # The logs of the same stack as make dev, its profiles included.
    assert steps["Logs of the stack"]["run"] == "make dev-logs"
    assert "\t$(DEV) logs $(if $(CI),--no-color,-f)" in (project / "Makefile").read_text(
        encoding="utf-8"
    )
    makefile = (project / "Makefile").read_text(encoding="utf-8")
    e2e = re.search(r"^e2e:.*\n\t(.+)$", makefile, re.MULTILINE)
    assert e2e is not None
    assert "FIRST_SUPERUSER=$(SEED_EMAIL) FIRST_SUPERUSER_PASSWORD=$(SEED_PASSWORD)" in e2e.group(1)
    assert "bunx playwright test" in e2e.group(1)
    assert "--email $(SEED_EMAIL) --password $(SEED_PASSWORD) --superuser" in makefile
    # One port for Vite and Playwright, the frontend origin the backend allows by default.
    frontend = project / "frontend"
    port = re.search(
        r"DEV_SERVER_PORT = (\d+)", (frontend / "dev-server.ts").read_text(encoding="utf-8")
    )
    assert port is not None
    config = (project / "backend" / "app" / "core" / "config.py").read_text(encoding="utf-8")
    assert f'FRONTEND_URL: str = "http://localhost:{port.group(1)}"' in config
    for name in ("vite.config.ts", "playwright.config.ts"):
        text = (frontend / name).read_text(encoding="utf-8")
        assert re.search(r"""import \{ DEV_SERVER_PORT \} from ["']\./dev-server["']""", text), name


@pytest.mark.parametrize(
    ("author_email", "published"),
    [("security@acme.test", True), ("you@example.com", False)],
)
def test_author_address_is_published_only_when_real(
    tmp_path: Path, author_email: str, published: bool
) -> None:
    """The placeholder of the default answers is neither the API contact nor the security
    contact (computed answer author_email_is_placeholder)."""
    run_copy(
        str(ROOT),
        tmp_path,
        data={"project_name": "acme_service", "author_email": author_email},
        defaults=True,
        unsafe=True,
        vcs_ref="HEAD",
        quiet=True,
        skip_tasks=True,
    )
    main = (tmp_path / "backend" / "app" / "main.py").read_text(encoding="utf-8")
    security = (tmp_path / "SECURITY.md").read_text(encoding="utf-8")
    assert (f'"email": "{author_email}"' in main) is published
    assert (f"Email: **{author_email}**" in security) is published


# --- The turn worker (issue 131, record 0006) ---------------------------------------------------

TURN_WORKER_COMMAND = "python -m app.worker.turn_worker"
COMPOSE_STACKS = ["docker-compose.yml", "docker-compose.dev.yml", "docker-compose.prod.yml"]


def _turn_worker_grace() -> int:
    """The grace period of copier.yml, and the sum it stands for."""
    budget, cancel, margin = (
        int(_template_default(name))
        for name in (
            "turn_time_budget_seconds",
            "turn_cancel_grace_seconds",
            "turn_shutdown_margin_seconds",
        )
    )
    questions = next(yaml.safe_load_all((ROOT / "copier.yml").read_text(encoding="utf-8")))
    assert "turn_time_budget_seconds" in questions["turn_worker_grace_seconds"]["default"]
    return budget + cancel + margin


@pytest.mark.parametrize("task_backend", ["taskiq", "celery", "arq"])
def test_turn_worker_runs_in_every_stack(render: Render, task_backend: str) -> None:
    """Every task backend answer renders the turn worker, with the grace period of copier.yml."""
    project = render({"project_name": "acme_service", "task_backend": task_backend})
    grace = _turn_worker_grace()
    budget = _template_default("turn_time_budget_seconds")
    # The cancel grace of copier.yml is the worker's (the generated project checks the sum).
    turns = (project / "backend" / "app" / "core" / "turns.py").read_text(encoding="utf-8")
    cancel = float(_template_default("turn_cancel_grace_seconds"))
    assert f"TURN_CANCEL_GRACE_SECONDS = {cancel}" in turns
    config = (project / "backend" / "app" / "core" / "config.py").read_text(encoding="utf-8")
    assert f"AGENT_TURN_TIME_BUDGET_SECONDS: PositiveFloat = {float(budget)}" in config
    for stack in COMPOSE_STACKS:
        services = yaml.safe_load((project / stack).read_text(encoding="utf-8"))["services"]
        worker = services["turn_worker"]
        assert worker["command"] == TURN_WORKER_COMMAND, stack
        assert worker["stop_grace_period"] == f"{grace}s", stack
        environment = _environment(worker)
        assert environment["APP_PROCESS"] == "turn_worker", stack
        assert environment["AGENT_TURN_TIME_BUDGET_SECONDS"] == budget, stack
        assert {"db", "redis"} <= set(worker["depends_on"]), stack
    overlay = yaml.safe_load(
        (project / "docker-compose.prod-local.yml").read_text(encoding="utf-8")
    )
    assert "./.env.prod-local" in overlay["services"]["turn_worker"]["env_file"]
    # One replica, replaced rather than rolled: a deploy waits for the turns of the old pod.
    workers = [
        doc
        for doc in _deployments(project / "kubernetes")
        if doc["metadata"]["name"] == "acme-service-turn-worker"
    ]
    assert len(workers) == 1
    spec = workers[0]["spec"]
    assert spec["replicas"] == 1 and spec["strategy"] == {"type": "Recreate"}
    pod = spec["template"]["spec"]
    assert pod["terminationGracePeriodSeconds"] == grace
    (container,) = pod["containers"]
    assert container["command"] == TURN_WORKER_COMMAND.split()
    env = {entry["name"]: entry for entry in container["env"]}
    assert env["APP_PROCESS"]["value"] == "turn_worker"
    assert env["AGENT_TURN_TIME_BUDGET_SECONDS"]["value"] == budget
    # The ConfigMap whole, the Secret key by key: the list of copier.yml and nothing else.
    assert container["envFrom"] == [{"configMapRef": {"name": "acme-service-config"}}]
    secrets = {
        name: entry["valueFrom"]["secretKeyRef"]
        for name, entry in env.items()
        if "secretKeyRef" in entry.get("valueFrom", {})
    }
    questions = next(yaml.safe_load_all((ROOT / "copier.yml").read_text(encoding="utf-8")))
    # The owner login, which the Secret keeps with its password, is not optional.
    assert secrets.pop("POSTGRES_USER") == {"name": "acme-service-secrets", "key": "POSTGRES_USER"}
    assert sorted(secrets) == sorted(questions["turn_worker_secrets"]["default"])
    for name, ref in secrets.items():
        # ARQ reads the Redis password apart, from the same key (one value to rotate).
        key = "REDIS_PASSWORD" if name == "ARQ_REDIS_PASSWORD" else name
        assert ref == {"name": "acme-service-secrets", "key": key, "optional": True}, name


@pytest.mark.parametrize("task_backend", ["taskiq", "celery", "arq"])
def test_every_process_with_the_settings_reaches_the_database_service(
    render: Render, task_backend: str
) -> None:
    """A service that loads the application settings sets POSTGRES_HOST: backend/.env names
    localhost, for a backend run on the host, and the workers and schedulers check the
    migrations at start (issue 131: the Celery worker, Celery beat and the Taskiq scheduler of
    the production stack connected to localhost)."""
    project = render({"project_name": "acme_service", "task_backend": task_backend})
    for stack in COMPOSE_STACKS:
        services = yaml.safe_load((project / stack).read_text(encoding="utf-8"))["services"]
        # The Garage bootstrap reads its environment, not the settings (garage-init above).
        with_settings = [
            name
            for name, service in services.items()
            if "./backend/.env" in service.get("env_file", []) and name != "garage-init"
        ]
        assert "turn_worker" in with_settings and len(with_settings) > 2, stack
        for name in with_settings:
            assert _environment(services[name]).get("POSTGRES_HOST") == "db", (stack, name)


def _valkey_defaults() -> tuple[str, str]:
    """The limit as Compose reads it and the policy, from the computed variables of copier.yml."""
    megabytes = _template_default("valkey_maxmemory_mb")
    assert "valkey_maxmemory_mb" in _template_default("valkey_maxmemory")
    return f"${{VALKEY_MAXMEMORY:-{megabytes}mb}}", _template_default("valkey_eviction_policy")


@pytest.mark.parametrize("stack", COMPOSE_STACKS)
def test_valkey_runs_with_a_memory_limit_and_no_eviction(render: Render, stack: str) -> None:
    """Record 0006, Memory: a full instance refuses new writes and evicts nothing; the limit is
    VALKEY_MAXMEMORY and the policy noeviction, from copier.yml."""
    project = render(answers("defaults"))
    redis = yaml.safe_load((project / stack).read_text(encoding="utf-8"))["services"]["redis"]
    limit, policy = _valkey_defaults()
    assert policy == "noeviction"
    if stack == "docker-compose.prod.yml":
        command = " ".join(redis["command"])
        # Written to the configuration file with the password, not on the command line.
        assert "maxmemory %s" in command and '"$$VALKEY_MAXMEMORY"' in command, command
        assert _environment(redis)["VALKEY_MAXMEMORY"] == limit
        assert f"maxmemory-policy {policy}" in command, command
        # Below the memory of the container, which also holds the process, its buffers and the
        # copy-on-write pages of the fork of an RDB snapshot.
        container = redis["deploy"]["resources"]["limits"]["memory"]
        assert int(_template_default("valkey_maxmemory_mb")) < int(container.removesuffix("M"))
    else:
        assert redis["command"] == [
            "valkey-server",
            "--maxmemory",
            limit,
            "--maxmemory-policy",
            policy,
        ]
    worker_policy = (project / "backend" / "app" / "services" / "stream_memory.py").read_text(
        encoding="utf-8"
    )
    assert f'REQUIRED_POLICY = "{policy}"' in worker_policy


def _default_limit() -> str:
    limit, _ = _valkey_defaults()
    return limit.removeprefix("${VALKEY_MAXMEMORY:-").removesuffix("}")


def _start_valkey(
    project: Path, tmp_path: Path, password: str, limit: str
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """The start command of the production Valkey, run up to its configuration file, with the
    password in place of the Compose secret and the limit in the environment of the service."""
    redis = _production(project)["services"]["redis"]
    assert _environment(redis)["VALKEY_MAXMEMORY"] == _valkey_defaults()[0]
    script = redis["command"][2].replace("$$", "$").split(" && chown ")[0]
    secret, conf = tmp_path / "redis_password", tmp_path / "valkey.conf"
    secret.write_text(password, encoding="utf-8")
    script = script.replace("/run/secrets/redis_password", str(secret))
    script = script.replace("/tmp/valkey.conf", str(conf))
    result = subprocess.run(
        ["sh", "-c", script],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "VALKEY_MAXMEMORY": limit},
    )
    return result, conf


@pytest.mark.parametrize(
    ("password", "starts"),
    [
        ("0123abcdef" * 4, True),
        ("Aa0._~-" * 5, True),
        ("pass word" * 4, False),
        ("a@b:c/d" * 5, False),
        ('ab"cd' * 8, False),
        ("abcd\nefgh" * 4, False),
        ("abcd\\nefgh" * 4, False),
        ("", False),
    ],
    ids=["hex", "unreserved", "space", "url", "quote", "newline", "backslash-n", "empty"],
)
def test_production_valkey_refuses_a_password_outside_the_safe_characters(
    render: Render, tmp_path: Path, password: str, starts: bool
) -> None:
    """A password outside redis_password_characters (copier.yml) stops the start before the
    configuration file is written."""
    result, conf = _start_valkey(render(answers("defaults")), tmp_path, password, _default_limit())
    assert (result.returncode == 0) is starts, result.stderr
    if starts:
        lines = conf.read_text(encoding="utf-8").splitlines()
        assert lines == [
            f'requirepass "{password}"',
            f"maxmemory {_default_limit()}",
            f"maxmemory-policy {_valkey_defaults()[1]}",
        ]
    else:
        assert not conf.exists()
        characters = _template_default("redis_password_characters")
        assert f"REDIS_PASSWORD may hold only the characters {characters}" in result.stderr


@pytest.mark.parametrize(
    ("limit", "starts"),
    [
        ("256mb", True),
        ("1GB", True),
        ("1073741824", True),
        ("512k", True),
        ("$(touch injected)", False),
        ('256mb"', False),
        ("256mb\nmaxmemory-policy allkeys-lru", False),
        ("mb", False),
        ("", False),
    ],
    ids=["mb", "GB", "bytes", "k", "command", "quote", "newline", "unit only", "empty"],
)
def test_production_valkey_refuses_a_limit_that_is_not_a_size(
    render: Render, tmp_path: Path, limit: str, starts: bool
) -> None:
    """VALKEY_MAXMEMORY reaches the command as a variable of the service, never as text of the
    script, and must be a size (digits with an optional k, kb, m, mb, g or gb unit)."""
    result, conf = _start_valkey(render(answers("defaults")), tmp_path, "0123abcdef" * 4, limit)
    assert (result.returncode == 0) is starts, result.stderr
    assert not (tmp_path / "injected").exists(), "the value ran as a command"
    if starts:
        assert f"maxmemory {limit}" in conf.read_text(encoding="utf-8").splitlines()
    else:
        assert not conf.exists()
        assert "VALKEY_MAXMEMORY must be a size" in result.stderr
