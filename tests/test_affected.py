"""The selection of the targeted job of the pull request gate (scripts/affected.py)."""

from __future__ import annotations

import ast
from fnmatch import fnmatch

import _git
import pytest
from affected import (
    CHECKS,
    DEFAULT_PROJECT,
    SHARED,
    TEMPLATE_RULES,
    TYPE_CHECKED_ANSWERS,
    answer_axes,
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
        "tests/test_generated.py",
        ".github/workflows/ci.yml",
    ],
)
def test_shared_infrastructure_runs_everything(path: str) -> None:
    result = plan([path])
    assert set(DEFAULT_PROJECT) <= result.checks
    assert result.backend_tests is None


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


def test_a_route_runs_the_contract() -> None:
    result = plan(["template/backend/app/api/routes/v1/health.py.jinja"])
    assert {"backend", "contract"} <= result.checks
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
    patterns = [*SHARED, *(pattern for pattern, _ in TEMPLATE_RULES)]
    stale = [p for p in patterns if not any(fnmatch(path, p) for path in tracked)]
    assert stale == []


def test_the_type_checked_answers_are_choices_of_copier() -> None:
    axes = answer_axes()
    for answers in TYPE_CHECKED_ANSWERS:
        for name, value in answers.items():
            assert value in axes[name], (name, value)
