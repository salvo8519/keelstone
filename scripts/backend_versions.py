"""Keep the backend versions of generated projects fixed to a date, and prove they resolve.

A new project resolves its backend at ``dependency_cutoff`` (copier.yml): ``uv lock
--exclude-newer`` sees only the releases published before it, so two projects generated on
different days get the same versions, and a release published after it cannot break a fresh
project. The cutoff moves on purpose, in a pull request that runs the tests (decision record 0004).

    python scripts/backend_versions.py check     # the cutoff is a valid UTC time in the past
    python scripts/backend_versions.py cutoff    # move it to today minus the cooldown
    python scripts/backend_versions.py resolve   # every answer resolves at the cutoff (release)

``resolve`` renders the backend's ``pyproject.toml`` for every valid combination of the answers
it depends on, keeps the largest dependency sets (a subset of a set that resolves resolves too),
and locks each of them at the cutoff. It needs the package index; it runs before a release.
"""

from __future__ import annotations

import argparse
import itertools
import re
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from jinja2 import Environment, StrictUndefined, Template, meta

ROOT = Path(__file__).resolve().parents[1]
COPIER = ROOT / "copier.yml"
SOURCE = ROOT / "template" / "backend" / "pyproject.toml.jinja"
CUTOFF = "dependency_cutoff"
CUTOFF_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# A release of Keelstone ships a cutoff at most this old: the release gate refuses an older one.
MAX_AGE_DAYS = 45

ENV = Environment(undefined=StrictUndefined, keep_trailing_newline=True)


class _Loader(yaml.SafeLoader):
    """copier.yml includes copier/vstorm.yml with the ``!include`` tag."""


def _include(loader: _Loader, node: yaml.ScalarNode) -> Any:
    path = ROOT / str(loader.construct_scalar(node))
    return yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)


_Loader.add_constructor("!include", _include)


@cache
def questions() -> dict[str, dict[str, Any]]:
    """Every Copier question and computed variable, in the order Copier reads them."""
    merged: dict[str, dict[str, Any]] = {}
    for document in yaml.load_all(COPIER.read_text(encoding="utf-8"), Loader=_Loader):
        merged.update({k: v for k, v in (document or {}).items() if not k.startswith("_")})
    return merged


@cache
def _variables(source: str) -> frozenset[str]:
    return frozenset(meta.find_undeclared_variables(ENV.parse(source)))


@cache
def _compiled(source: str) -> Template:
    return ENV.from_string(source)


def _is_template(value: Any) -> bool:
    return isinstance(value, str) and ("{{" in value or "{%" in value)


def _cast(value: Any, kind: str | None) -> Any:
    if not isinstance(value, str):
        return value
    if kind == "bool":
        return value.strip().lower() in {"true", "1", "yes", "y", "on"}
    if kind == "int":
        return int(value)
    return value


def _value(name: str, answers: dict[str, Any], context: dict[str, Any]) -> Any:
    """The value Copier gives ``name`` for ``answers``: the answer, else its rendered default."""
    if name not in context:
        question = questions()[name]
        default = answers.get(name, question.get("default"))
        if name not in answers and _is_template(default):
            names = _variables(default) - {"_copier_conf"}
            values = {n: _value(n, answers, context) for n in names}
            # Copier's own settings only name the generator's commit: no dependency follows them.
            default = _compiled(default).render(**values, _copier_conf={"vcs_ref_hash": ""})
        context[name] = _cast(default, question.get("type"))
    return context[name]


def _depends_on(name: str) -> set[str]:
    """The variables a variable depends on through the computed defaults, itself included."""
    seen: set[str] = set()
    stack = [name]
    while stack:
        current = stack.pop()
        if current not in seen and current in questions():
            seen.add(current)
            default = questions()[current].get("default")
            if _is_template(default):
                stack.extend(_variables(default))
    return seen


def axes(source: str) -> dict[str, list[Any]]:
    """The questions with a fixed set of answers that the source depends on."""
    found: dict[str, list[Any]] = {}
    for name in sorted(set().union(*(_depends_on(v) for v in _variables(source)))):
        question = questions()[name]
        if question.get("when") is False or question.get("multiselect"):
            continue
        if "choices" in question:
            found[name] = list(question["choices"].values())
        elif question.get("type") == "bool":
            found[name] = [False, True]
    return found


def _valid(answers: dict[str, Any], context: dict[str, Any]) -> bool:
    for name in answers:
        validator = questions()[name].get("validator")
        if validator:
            values = {n: _value(n, answers, context) for n in _variables(validator)}
            if _compiled(validator).render(**values).strip():
                return False
    return True


def renders(source: str) -> Iterator[tuple[dict[str, Any], str]]:
    """The answers and the rendered source, for every valid combination it depends on."""
    found = axes(source)
    # Names the source sets itself ({% set %}) are not questions.
    needed = _variables(source) & questions().keys()
    for values in itertools.product(*found.values()):
        answers = dict(zip(found, values, strict=True))
        context: dict[str, Any] = {}
        if _valid(answers, context):
            rendered = {n: _value(n, answers, context) for n in needed}
            yield answers, _compiled(source).render(**rendered)


def _requirements(pyproject: str) -> frozenset[str]:
    project = tomllib.loads(pyproject)
    groups = project.get("dependency-groups", {})
    constraints = project.get("tool", {}).get("uv", {}).get("constraint-dependencies", [])
    return frozenset(
        [*project["project"]["dependencies"]]
        + [f"{group}:{r}" for group, rs in groups.items() for r in rs]
        + [f"constraint:{r}" for r in constraints]
    )


def largest_sets(source: str) -> list[tuple[dict[str, Any], str]]:
    """One rendering per dependency set that no other rendering contains."""
    by_set = {_requirements(text): (answers, text) for answers, text in renders(source)}
    largest: list[frozenset[str]] = []
    for candidate in sorted(by_set, key=len, reverse=True):
        if not any(candidate <= kept for kept in largest):
            largest.append(candidate)
    return [by_set[s] for s in largest]


def cooldown_days() -> int:
    """How long a release waits before projects get it (dependency_cooldown_days)."""
    return int(questions()["dependency_cooldown_days"]["default"])


def cutoff() -> datetime:
    return datetime.strptime(str(questions()[CUTOFF]["default"]), CUTOFF_FORMAT).replace(tzinfo=UTC)


def check(max_age: int | None = None) -> list[str]:
    """Why the cutoff cannot ship, if it cannot."""
    try:
        value = cutoff()
    except ValueError:
        return [f"{CUTOFF} in copier.yml is not a UTC time such as 2026-01-31T00:00:00Z."]
    now = datetime.now(UTC)
    if value > now:
        return [f"{CUTOFF} {value:{CUTOFF_FORMAT}} is in the future."]
    if max_age is not None and now - value > timedelta(days=max_age):
        return [
            f"{CUTOFF} {value:{CUTOFF_FORMAT}} is older than {max_age} days: run "
            "`uv run just backend-cutoff` and the generated tests before the release."
        ]
    return []


def _lock(item: tuple[dict[str, Any], str]) -> str | None:
    answers, text = item
    with tempfile.TemporaryDirectory(prefix="backend-versions-") as directory:
        (Path(directory) / "pyproject.toml").write_text(text, encoding="utf-8")
        result = subprocess.run(
            ["uv", "lock", "--quiet", "--exclude-newer", f"{cutoff():{CUTOFF_FORMAT}}"],
            cwd=directory,
            capture_output=True,
            text=True,
            check=False,
        )
    if result.returncode == 0:
        return None
    return f"{answers}:\n{result.stderr.strip()[-3000:]}"


def resolve(jobs: int) -> list[str]:
    """Lock every largest dependency set at the cutoff; the failures, with their answers."""
    items = largest_sets(SOURCE.read_text(encoding="utf-8"))
    print(f"Locking {len(items)} dependency sets at {cutoff():{CUTOFF_FORMAT}}.")
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        return [failure for failure in pool.map(_lock, items) if failure]


def move_cutoff(days: int) -> str:
    """Set the cutoff to midnight UTC ``days`` ago, in copier.yml; the new value."""
    value = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT00:00:00Z")
    text = COPIER.read_text(encoding="utf-8")
    pattern = re.compile(rf'(^{CUTOFF}:\n(?:  .*\n)*?  default: ")[^"]*(")', re.MULTILINE)
    updated, count = pattern.subn(rf"\g<1>{value}\g<2>", text)
    if count != 1:
        sys.exit(f"copier.yml: no default found for {CUTOFF}.")
    COPIER.write_text(updated, encoding="utf-8")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    checker = sub.add_parser("check", help="the cutoff is a valid UTC time in the past")
    checker.add_argument("--max-age", type=int, help="fail when older than this many days")
    mover = sub.add_parser("cutoff", help="move the cutoff to today minus the cooldown")
    mover.add_argument("--days", type=int, help="default: dependency_cooldown_days")
    resolver = sub.add_parser("resolve", help="every answer resolves at the cutoff")
    resolver.add_argument("--jobs", type=int, default=8)
    args = parser.parse_args()

    if args.command == "cutoff":
        days = cooldown_days() if args.days is None else args.days
        print(f"{CUTOFF}: {move_cutoff(days)}")
        return 0
    errors = check(args.max_age if args.command == "check" else MAX_AGE_DAYS)
    if args.command == "resolve" and not errors:
        errors = resolve(args.jobs)
    print("\n\n".join(errors) if errors else "The backend versions are ready.", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
