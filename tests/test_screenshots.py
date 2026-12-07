"""Guards of scripts/screenshots.py: a developer's own stack only, credentials from copier.yml."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import screenshots
import yaml
from conftest import ROOT


@pytest.mark.parametrize(
    "url", ["http://localhost:8000", "http://127.0.0.1:3000/", "http://[::1]:8000"]
)
def test_a_stack_on_this_machine_is_accepted(url: str) -> None:
    assert screenshots.require_loopback(url) == url.rstrip("/")


@pytest.mark.parametrize(
    "url", ["https://api.example.com", "http://10.0.0.5:8000", "http://localhost.example.com"]
)
def test_a_stack_elsewhere_is_refused(url: str) -> None:
    with pytest.raises(SystemExit, match="not on this machine"):
        screenshots.require_loopback(url)


def test_the_administrator_comes_from_copier_yml() -> None:
    questions = next(yaml.safe_load_all((ROOT / "copier.yml").read_text(encoding="utf-8")))
    assert screenshots.development_admin() == (
        questions["development_admin_email"]["default"],
        questions["development_admin_password"]["default"],
    )


def _fake_backend(root: Path, environment: str) -> None:
    """An ``app`` package with the settings of ``environment``; opening a session fails loudly."""
    (root / "app" / "core").mkdir(parents=True)
    (root / "app" / "db").mkdir(parents=True)
    for package in ("app", "app/core", "app/db"):
        (root / package / "__init__.py").write_text("", encoding="utf-8")
    (root / "app" / "core" / "config.py").write_text(
        f"class _Settings:\n    ENVIRONMENT = {environment!r}\n\nsettings = _Settings()\n",
        encoding="utf-8",
    )
    (root / "app" / "db" / "session.py").write_text(
        'raise RuntimeError("system session reached")\n', encoding="utf-8"
    )


def _join(root: Path) -> subprocess.CompletedProcess[str]:
    org = "00000000-0000-0000-0000-000000000000"
    return subprocess.run(
        [sys.executable, "-c", screenshots.JOIN_MEMBERS, org, "a@northwind.example=member"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_the_backend_snippet_refuses_a_deployed_environment(
    tmp_path: Path, environment: str
) -> None:
    _fake_backend(tmp_path, environment)
    result = _join(tmp_path)
    assert result.returncode != 0
    assert "Refused" in result.stderr
    assert "system session reached" not in result.stderr


@pytest.mark.parametrize("environment", ["local", "development"])
def test_the_backend_snippet_runs_on_a_development_stack(tmp_path: Path, environment: str) -> None:
    _fake_backend(tmp_path, environment)
    assert "system session reached" in _join(tmp_path).stderr


def test_the_showcase_has_the_fixed_path_of_agents_md() -> None:
    assert screenshots.SHOWCASE_PNG == ROOT / "docs" / "assets" / "showcase.png"
    assert screenshots.SHOWCASE_GIF == ROOT / "docs" / "assets" / "showcase.gif"
    assert "`docs/assets/showcase.png`" in (ROOT / "AGENTS.md").read_text(encoding="utf-8")


def test_the_showcase_png_is_written_in_the_format_of_the_rule(tmp_path: Path) -> None:
    from PIL import Image

    shot = tmp_path / "shot.png"
    Image.new("RGB", (2880, 1800), (250, 250, 250)).save(shot)
    target = tmp_path / "docs" / "assets" / "showcase.png"
    assert screenshots.showcase_png(shot, target) == target
    with Image.open(target) as image:
        assert image.format == "PNG"
        assert image.size == screenshots.SHOWCASE_SIZE == (1920, 1200)
    assert target.stat().st_size < screenshots.SHOWCASE_PNG_BUDGET
    # Overwritten in place on the next run: no versioned name appears.
    screenshots.showcase_png(shot, target)
    assert [p.name for p in target.parent.iterdir()] == ["showcase.png"]


def test_a_screen_that_is_not_16_10_is_refused(tmp_path: Path) -> None:
    from PIL import Image

    shot = tmp_path / "shot.png"
    Image.new("RGB", (1600, 1200), (250, 250, 250)).save(shot)
    with pytest.raises(SystemExit, match="16:10"):
        screenshots.showcase_png(shot, tmp_path / "showcase.png")


@pytest.mark.parametrize(
    ("seconds", "size", "problem"),
    [
        (10.0, 2_000_000, None),
        (7.9, 2_000_000, "seconds"),
        (15.1, 2_000_000, "seconds"),
        (10.0, 5_000_001, "bytes"),
    ],
)
def test_the_showcase_gif_limits(seconds: float, size: int, problem: str | None) -> None:
    problems = screenshots.showcase_gif_problems(seconds, size)
    if problem is None:
        assert problems == []
    else:
        assert len(problems) == 1 and problem in problems[0]
