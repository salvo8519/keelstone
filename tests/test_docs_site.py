"""The documentation site of the repository: built strict, and served without third parties."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from conftest import ROOT

# Hosts of Google Fonts: a page that references them makes every reader's browser contact Google.
GOOGLE_FONT_HOSTS = ("fonts.googleapis.com", "fonts.gstatic.com")
TEXT_SUFFIXES = {".html", ".css", ".js", ".json", ".txt", ".xml"}


def google_font_references(site: Path) -> list[str]:
    """Files of a built site that name a Google Fonts host (shared with the generated test)."""
    return sorted(
        f"{path.relative_to(site)}: {host}"
        for path in site.rglob("*")
        if path.suffix in TEXT_SUFFIXES and path.is_file()
        for host in GOOGLE_FONT_HOSTS
        if host in path.read_text(encoding="utf-8", errors="replace")
    )


def assert_inter_is_served(site: Path) -> None:
    """The site carries its own Inter and the licence it is distributed under."""
    fonts = site / "assets" / "fonts" / "inter"
    assert sorted(p.name for p in fonts.glob("*.woff2")) == [
        "inter-latin-ext-wght-italic.woff2",
        "inter-latin-ext-wght-normal.woff2",
        "inter-latin-wght-italic.woff2",
        "inter-latin-wght-normal.woff2",
    ]
    assert "SIL OPEN FONT LICENSE" in (fonts / "OFL.txt").read_text(encoding="utf-8")
    assert "@font-face" in (site / "stylesheets" / "fonts.css").read_text(encoding="utf-8")


def test_repository_site_loads_no_google_fonts() -> None:
    """Both editions of the Keelstone site serve Inter themselves (maintainer decision)."""
    result = subprocess.run(
        [sys.executable, "scripts/docs.py", "build"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    site = ROOT / "site"
    assert google_font_references(site) == []
    for edition in (site, site / "it"):
        assert_inter_is_served(edition)
