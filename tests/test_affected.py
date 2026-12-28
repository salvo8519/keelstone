"""The selection of the targeted job of the pull request gate (scripts/affected.py)."""

from __future__ import annotations

import ast
from fnmatch import fnmatch
from pathlib import Path

import _git
import pytest
from affected import (
    CHECKS,
    DEFAULT_PROJECT,
    RELEASE_ONLY,
    RULES,
    SHARED,
    TEMPLATE_RULES,
    TYPE_CHECKED_ANSWERS,
    answer_axes,
    main,
    module_of,
    plan,
)
from conftest import ROOT


def test_documentation_of_the_repository_runs_nothing() -> None:
    result = plan(["docs/en/index.md", "README.md", "changes/90.feature.md", ".agents/x.md"])
    assert result.checks == set()
    assert result.backend_tests == set()


def test_a_frontend_change_runs_the_frontend_without_backend_tests() -> None:
    result = plan(["template/frontend/src/routes/_layout/admin.tsx"])
    assert result.checks == {"backend", "frontend"}
    assert result.backend_tests == set()


def test_the_root_lint_rules_run_the_backend_lint() -> None:
    """The backend check lints the whole project, scripts/ included (#108)."""
    result = plan(["template/ruff.toml.jinja"])
    assert result.checks == {"backend"}
    assert result.backend_tests == set()


def test_the_generated_client_runs_the_contract() -> None:
    assert "contract" in plan(["template/frontend/src/client/sdk.gen.ts"]).checks


@pytest.mark.parametrize(
    "path",
    [
        "template/backend/app/db/tenancy.py.jinja",
        "template/backend/app/core/config.py.jinja",
        "template/backend/app/api/deps.py.jinja",
        "template/backend/alembic/env.py.jinja",
        "template/backend/tests/conftest.py.jinja",
        "copier.yml",
        "justfile",
        "tests/test_generated.py",
        ".github/workflows/ci.yml",
    ],
)
def test_shared_infrastructure_runs_everything(path: str) -> None:
    result = plan([path])
    assert set(DEFAULT_PROJECT) <= result.checks
    assert result.backend_tests is None


@pytest.mark.parametrize(
    "path",
    [
        "template/backend/alembic/versions/k0025_api_key_max_age.py.jinja",
        "template/backend/alembic/versions/0016_user_onboarding_at.py",  # no Jinja block
        "template/backend/app/db/tenancy.py.jinja",
        "template/backend/app/db/models/mcp_connection.py",  # no Jinja block
        "template/backend/tests/postgres.py.jinja",
        "template/backend/tests/test_schema_equivalence_postgres.py.jinja",
    ],
)
def test_a_change_to_the_rules_runs_the_schema_equivalence_on_both_projects(path: str) -> None:
    """The equivalence of the migrated and the test schemas (#108): in the backend tests of the
    default project and in the Pydantic Deep tests of the answers check."""
    result = plan([path])
    assert {"backend", "answers"} <= result.checks
    tests = result.backend_tests
    assert tests is None or "tests/test_schema_equivalence_postgres.py" in tests
    tree = ast.parse((ROOT / "tests" / "test_generated.py").read_text(encoding="utf-8"))
    deep_tests = next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "PYDANTIC_DEEP_TESTS"
    )
    assert "tests/test_schema_equivalence_postgres.py" in deep_tests
    # The refusal of a project conversation (#132).
    assert "tests/test_turn_admission_postgres.py" in deep_tests


def test_a_backend_test_runs_itself() -> None:
    result = plan(["template/backend/tests/test_ssrf.py"])
    assert result.checks == {"backend"}
    assert result.backend_tests == {"tests/test_ssrf.py"}


def test_a_module_runs_the_tests_that_reach_it() -> None:
    result = plan(["template/backend/app/core/public_http.py"])  # shared: core
    assert result.backend_tests is None
    result = plan(["template/backend/app/agents/mcp.py"])
    assert result.backend_tests is not None
    assert "tests/test_mcp_connections.py" in result.backend_tests
    assert "tests/test_ssrf.py" not in result.backend_tests


def test_a_route_runs_the_contract_and_the_documentation() -> None:
    result = plan(["template/backend/app/api/routes/v1/health.py.jinja"])
    assert {"backend", "contract", "docs"} <= result.checks
    assert result.backend_tests is not None
    assert "tests/api/test_health.py" in result.backend_tests


@pytest.mark.parametrize(
    "path",
    ["template/backend/app/missing.py", "template/backend/emails/x.html", "template/unknown.txt"],
)
def test_an_unknown_or_removed_path_runs_everything(path: str) -> None:
    assert plan([path]).backend_tests is None


def test_conditional_backend_code_runs_the_other_answers() -> None:
    assert "answers" in plan(["template/backend/app/api/routes/v1/health.py.jinja"]).checks
    assert "answers" not in plan(["template/backend/tests/test_ssrf.py"]).checks


def test_module_names_follow_the_rendered_paths() -> None:
    assert module_of("template/backend/app/core/config.py.jinja") == "app.core.config"
    assert module_of("template/backend/app/services/__init__.py") == "app.services"
    assert module_of("template/backend/Dockerfile.jinja") is None


def test_every_generated_test_belongs_to_a_check() -> None:
    tree = ast.parse((ROOT / "tests" / "test_generated.py").read_text(encoding="utf-8"))
    tests = {
        node.name
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
    }
    mapped = [test for names in CHECKS.values() for test in names]
    assert sorted(mapped) == sorted(tests)


def test_every_rule_matches_a_tracked_path() -> None:
    """A rule left behind by a rename would protect nothing."""
    tracked = _git.ls_files(others=True, cwd=ROOT)
    patterns = [*SHARED, *RULES, *(pattern for pattern, _ in TEMPLATE_RULES)]
    stale = [p for p in patterns if not any(fnmatch(path, p) for path in tracked)]
    assert stale == []


def test_the_type_checked_answers_cover_gemini_on_pgvector_and_no_vector_database() -> None:
    """Gemini embeddings are reduced on pgvector (#121); a project without RAG renders none."""
    assert any(
        a.get("llm_provider") == "google" and a.get("vector_database") == "pgvector"
        for a in TYPE_CHECKED_ANSWERS
    )
    assert any(a.get("vector_database") == "none" for a in TYPE_CHECKED_ANSWERS)


def test_the_type_checked_answers_are_choices_of_copier() -> None:
    axes = answer_axes()
    for answers in TYPE_CHECKED_ANSWERS:
        for name, value in answers.items():
            assert value in axes[name], (name, value)


@pytest.mark.parametrize(
    ("path", "test"),
    [
        ("template/backend/app/api/routes/v1/rag.py.jinja", "tests/test_rag_status.py"),
        ("template/backend/app/api/routes/v1/health.py.jinja", "tests/api/test_metrics.py"),
    ],
)
def test_a_test_that_requests_the_client_fixture_reaches_every_route(path: str, test: str) -> None:
    """The `client` fixture of the conftest is built on app.main: a test that requests it
    reaches the routes without importing them."""
    result = plan([path])
    assert result.backend_tests is not None
    assert test in result.backend_tests


def test_a_module_imported_by_the_conftest_runs_everything() -> None:
    result = plan(["template/backend/app/services/rate_limit/storage.py.jinja"])
    assert result.backend_tests is None
    assert any("conftest" in reason for reason in result.reasons), result.reasons


@pytest.mark.parametrize(
    "path",
    [
        "template/backend/pyproject.toml.jinja",
        "template/backend/app/core/config.py.jinja",
        "template/backend/app/main.py.jinja",
    ],
)
def test_conditional_shared_infrastructure_runs_the_other_answers(path: str) -> None:
    result = plan([path])
    assert result.backend_tests is None
    assert "answers" in result.checks


def test_a_plain_module_imported_by_conditional_code_runs_the_other_answers() -> None:
    path = "template/backend/app/commands/example.py"
    assert (ROOT / path).is_file(), "the example must be a plain module of the template"
    result = plan([path])
    assert "answers" in result.checks
    assert any(
        reason.startswith("app.commands.example is imported by conditional code")
        for reason in result.reasons
    ), result.reasons


@pytest.mark.parametrize("path", ["template/frontend/package.json", "template/frontend/bun.lock"])
def test_the_frontend_packages_run_the_contract(path: str) -> None:
    assert {"frontend", "contract"} <= plan([path]).checks


@pytest.mark.parametrize(
    "path",
    [
        "template/backend/app/agents/memory.py.jinja",
        "template/backend/app/services/rag/models.py.jinja",
    ],
)
def test_a_module_the_api_loads_runs_the_contract(path: str) -> None:
    """Outside routes/ and schemas/, but loaded by the router or a schema."""
    assert {"contract", "docs"} <= plan([path]).checks


@pytest.mark.parametrize(
    "path",
    [
        "copier.yml",
        "template/_post_gen.py.jinja",
        "scripts/backend_versions.py",
        "template/backend/app/core/config.py.jinja",
    ],
)
def test_the_dependency_cutoff_and_the_hook_run_every_check(path: str) -> None:
    """dependency_cutoff and dependency_cooldown_days live in copier.yml; _post_gen.py locks
    the backend at the cutoff."""
    result = plan([path])
    assert result.backend_tests is None
    assert set(DEFAULT_PROJECT) <= result.checks
    if path != "scripts/backend_versions.py":
        assert "answers" in result.checks


def test_the_release_only_checks_never_run_on_a_pull_request() -> None:
    """The lock upgrade test reads today's index: a pull request must not fail for it."""
    every_path = _git.ls_files(others=True, cwd=ROOT)
    assert not set(RELEASE_ONLY) & plan(every_path).checks


@pytest.mark.parametrize(
    "path",
    [
        "template/docker-compose.prod.yml.jinja",
        "template/backend/Dockerfile.jinja",
        "template/frontend/Dockerfile.jinja",
        "template/frontend/bun.lock",
        "template/kubernetes/secret.yaml.jinja",
        "template/Makefile.jinja",
        "template/backend/pyproject.toml.jinja",
        "template/backend/alembic/env.py.jinja",
        "template/_post_gen.py.jinja",
        "copier.yml",
        "uv.lock",
    ],
)
def test_the_compose_job_runs_when_the_deployment_changes(path: str) -> None:
    """The compose job of the pull request gate starts the production stack for these."""
    assert "deploy" in plan([path]).checks


@pytest.mark.parametrize(
    "path",
    [
        "docs/en/index.md",
        "template/frontend/src/routes/_layout/admin.tsx",
        "template/backend/tests/test_ssrf.py",
        "template/docs/en/getting-started.md",
    ],
)
def test_the_compose_job_skips_when_the_deployment_is_untouched(path: str) -> None:
    assert "deploy" not in plan([path]).checks


@pytest.mark.parametrize(
    ("path", "affected"),
    [("template/docker-compose.yml.jinja", "true"), ("docs/en/index.md", "false")],
)
def test_affects_writes_the_step_output(
    path: str, affected: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert main(["affects", "deploy", "--files", path]) == 0
    assert output.read_text(encoding="utf-8") == f"affected={affected}\n"
