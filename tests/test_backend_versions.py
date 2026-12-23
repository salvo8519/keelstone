"""The dependency cutoff of generated backends and the answers it is checked over (no network)."""

from __future__ import annotations

import tomllib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import backend_versions as bv
import pytest

SOURCE = bv.SOURCE.read_text(encoding="utf-8")


@pytest.fixture
def copier_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A copy of copier.yml that the module reads and writes instead of the real one."""
    copy = tmp_path / "copier.yml"
    copy.write_text(bv.COPIER.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(bv, "COPIER", copy)
    bv.questions.cache_clear()
    yield copy
    bv.questions.cache_clear()


def _set_cutoff(copy: Path, value: str) -> None:
    text = copy.read_text(encoding="utf-8")
    current = f'default: "{bv.cutoff():{bv.CUTOFF_FORMAT}}"'
    copy.write_text(text.replace(current, f'default: "{value}"'), encoding="utf-8")
    bv.questions.cache_clear()


def test_the_cutoff_of_the_template_can_ship() -> None:
    assert bv.check() == []


def test_a_cutoff_in_the_future_or_malformed_is_refused(copier_copy: Path) -> None:
    _set_cutoff(copier_copy, "2999-01-01T00:00:00Z")
    assert "in the future" in bv.check()[0]
    _set_cutoff(copier_copy, "yesterday")
    assert "not a UTC time" in bv.check()[0]


def test_an_old_cutoff_stops_the_release_only(copier_copy: Path) -> None:
    old = datetime.now(UTC) - timedelta(days=bv.MAX_AGE_DAYS + 1)
    _set_cutoff(copier_copy, f"{old:%Y-%m-%dT00:00:00Z}")
    assert bv.check() == []
    assert "older than" in bv.check(bv.MAX_AGE_DAYS)[0]


def test_moving_the_cutoff_leaves_the_cooldown(copier_copy: Path) -> None:
    value = bv.move_cutoff(bv.cooldown_days())
    bv.questions.cache_clear()
    assert bv.cutoff() == datetime.strptime(value, bv.CUTOFF_FORMAT).replace(tzinfo=UTC)
    assert timedelta(days=bv.cooldown_days()) <= datetime.now(UTC) - bv.cutoff()
    assert datetime.now(UTC) - bv.cutoff() < timedelta(days=bv.cooldown_days() + 1)
    assert bv.check() == []


def test_the_answers_cover_every_axis_of_the_backend_dependencies() -> None:
    assert set(bv.axes(SOURCE)) >= {"ai_framework", "llm_provider", "task_backend", "logfire"}


def test_refused_answers_are_not_resolved() -> None:
    """Copier refuses Pydantic Deep with ARQ, so the resolution check skips the pair."""
    pairs = {(a["ai_framework"], a["task_backend"]) for a, _ in bv.renders(SOURCE)}
    assert ("pydantic_deep", "arq") not in pairs
    assert ("pydantic_deep", "taskiq") in pairs


def test_every_rendering_is_inside_a_resolved_set() -> None:
    largest = [bv._requirements(text) for _, text in bv.largest_sets(SOURCE)]
    for answers, text in bv.renders(SOURCE):
        requirements = bv._requirements(text)
        assert any(requirements <= s for s in largest), answers


def test_pydantic_deep_keeps_the_harness_below_0_83() -> None:
    """Harness 0.83 breaks resumed conversations of pydantic-deep 0.3 (#92); 1.0 its imports."""
    for answers, text in bv.renders(SOURCE):
        constraints = tomllib.loads(text).get("tool", {}).get("uv", {})
        deep = answers["ai_framework"] == "pydantic_deep"
        expected = ["pydantic-ai-harness<0.83"] if deep else []
        assert constraints.get("constraint-dependencies", []) == expected
