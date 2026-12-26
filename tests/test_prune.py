"""Pruning of the upstream branches that Keelstone's fixed options never render (scripts/upstream).

The pruned template must render the same bytes as the original for every value of the variables
that are not pruned, and a re-sync must not bring a pruned branch or file back.
"""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest
from conftest import ROOT
from jinja2 import Environment
from upstream.import_upstream import VSTORM_PRUNED_PATHS, import_vstorm
from upstream.prune import (
    JINJA_MARKERS,
    UNKNOWN,
    PruneError,
    condition,
    fixed_values,
    prune_text,
    prune_tree,
    pruned_names,
    references,
)

TEMPLATE = ROOT / "template"
CONTEXT = ROOT / "copier" / "vstorm.yml"
# Copier renders with keep_trailing_newline and no block trimming.
ENV = Environment(keep_trailing_newline=True)
FIXED = {"off": False, "on": True, "model": "subscription"}
FREE = ("a", "b")

CASES = [
    # Removed branch, every combination of whitespace control around it.
    "x\n{% if off %}\ny\n{% endif %}\nz\n",
    "x\n{%- if off %}\ny\n{%- endif %}\nz\n",
    "x\n{% if off -%}\ny\n{% endif -%}\nz\n",
    "{%- if a %}\na\n{%- endif %}\n{%- if off %}\nb\n{%- endif %}\n{%- if b %}\nc\n{%- endif %}\n",
    # Unwrapped branch, with and without an else.
    "x\n{%- if on %}\ny\n{%- else %}\nz\n{%- endif %}\nw\n",
    "x\n{%- if not on %}\ny\n{%- else %}\nz\n{%- endif %}\nw\n",
    "  {%- if model == 'subscription' -%}  y  {%- endif -%}  \n",
    # A chain whose undecided branches stay, with the decided ones gone.
    "{%- if off %}\n1\n{%- elif a %}\n2\n{% elif on -%}\n3\n{%- elif b %}\n4\n{%- endif %}\n",
    "{% if a %}1{%- elif off -%} 2 {% elif b %}3{% else %}4{%- endif %}\n",
    "{%- if a and on %}\n1\n{%- elif b or off %}\n2\n{%- endif %}\n",
    # Nested branches, a variable and a comment next to the removed tags.
    "{{ a }}\n{%- if on %}\n{%- if off %}x{% else %}{{ b }}{% endif %}\n{%- endif %}\n{#- c #}\n",
    # Raw blocks are text.
    "{% raw %}{% if off %}{% endraw %}\n{%- if off %}x{% endif %}\n",
]


@pytest.mark.parametrize("source", CASES)
def test_pruned_source_renders_the_same_for_every_free_value(source: str) -> None:
    pruned = prune_text(source, FIXED)
    assert references(pruned, set(FIXED)) == set()
    for values in itertools.product([True, False], repeat=len(FREE)):
        context = {**FIXED, **dict(zip(FREE, values, strict=True))}
        original = ENV.from_string(source).render(context)
        assert ENV.from_string(pruned).render(context) == original, (source, pruned, context)


def test_decided_conditions_leave_no_tag() -> None:
    assert prune_text("{% if off %}x{% endif %}{% if on %}y{% endif %}", FIXED) == "y"
    assert prune_text("{%- if a and on %}x{% endif %}", FIXED) == "{%- if a %}x{% endif %}"
    assert prune_text("{% if a and b %}x{% endif %}", FIXED) == "{% if a and b %}x{% endif %}"


def test_and_or_and_not_inside_a_comparison_stay_undecided() -> None:
    # Jinja's ``and`` and ``or`` return an operand, not a truth value: ``(on and model)`` is
    # "subscription", so comparing their truth would decide these wrongly.
    for expression in (
        "(on and model) == 'subscription'",
        "(off or model) != True",
        "(not off) in [1]",
    ):
        assert condition(expression, FIXED) is UNKNOWN, expression
        source = "{% if " + expression + " %}x{% endif %}"
        assert prune_text(source, FIXED) == source


def test_a_condition_that_is_not_jinja_names_its_file(tmp_path: Path) -> None:
    broken = tmp_path / "broken.py.jinja"
    broken.write_text("{% if off and %}x{% endif %}\n", encoding="utf-8")
    with pytest.raises(PruneError, match=r"broken\.py\.jinja.*not a Jinja condition"):
        prune_tree(tmp_path, FIXED)


def test_a_removal_the_neighbouring_tags_would_change_is_refused() -> None:
    # The two kept tags strip the text that joins them once the branch is gone.
    with pytest.raises(PruneError):
        prune_text("{{ a -}} \n{%- if on %} y{% endif %}", FIXED)


def test_a_pruned_name_set_in_the_file_is_refused() -> None:
    with pytest.raises(PruneError):
        prune_text("{% set off = a %}{% if off %}x{% endif %}", FIXED)


def test_pruned_variables_are_constants_of_the_upstream_context(tmp_path: Path) -> None:
    values = fixed_values(CONTEXT)
    assert set(values) == set(pruned_names())
    assert values["enable_billing"] is False
    assert values["use_sqlmodel"] is False
    assert values["use_sqlalchemy"] is True

    answered = tmp_path / "vstorm.yml"
    lines = CONTEXT.read_text(encoding="utf-8").replace(
        "enable_billing:\n  type: bool\n  when: false\n  default: false",
        "enable_billing:\n  type: bool\n  when: false\n  default: '{{ web_frontend == \"none\" }}'",
    )
    answered.write_text(lines, encoding="utf-8")
    with pytest.raises(PruneError, match="depends on the answers"):
        fixed_values(answered)


def _jinja_files() -> list[Path]:
    return [
        path
        for path in sorted(TEMPLATE.rglob("*"))
        if path.is_file() and (path.suffix == ".jinja" or "_includes" in path.parts)
    ]


def test_the_template_reads_no_pruned_variable() -> None:
    names = set(pruned_names())
    found = {
        str(path.relative_to(TEMPLATE)): sorted(references(path.read_text(encoding="utf-8"), names))
        for path in _jinja_files()
    }
    assert {path: names for path, names in found.items() if names} == {}


def test_the_template_is_already_pruned() -> None:
    values = fixed_values(CONTEXT)
    stale = [
        str(path.relative_to(TEMPLATE))
        for path in _jinja_files()
        if prune_text(text := path.read_text(encoding="utf-8"), values) != text
    ]
    assert stale == []


def test_every_jinja_file_holds_jinja() -> None:
    """The import gives the suffix only to files with Jinja; a pruned file without any loses it."""
    plain = [
        str(path.relative_to(TEMPLATE))
        for path in TEMPLATE.rglob("*.jinja")
        if path.is_file()
        and "{" not in path.name
        and not any(marker in path.read_text(encoding="utf-8") for marker in JINJA_MARKERS)
    ]
    assert plain == []


def test_pruned_paths_are_not_in_the_template() -> None:
    present = [
        path
        for paths in VSTORM_PRUNED_PATHS.values()
        for path in paths
        if (TEMPLATE / path).exists() or (TEMPLATE / f"{path}.jinja").exists()
    ]
    assert present == []


def test_the_import_prunes_branches_and_paths(tmp_path: Path) -> None:
    project = tmp_path / "vstorm" / "template" / "{{cookiecutter.project_slug}}"
    (project / "backend" / "app" / "services" / "billing").mkdir(parents=True)
    (project / "backend" / "app" / "services" / "billing" / "facade.py").write_text(
        "{%- if cookiecutter.enable_billing %}\nx = 1\n{%- endif %}\n", encoding="utf-8"
    )
    (project / "backend" / "app" / "main.py").write_text(
        "a = 1\n{%- if cookiecutter.enable_billing %}\nb = 2\n{%- endif %}\n"
        "{%- if cookiecutter.use_sqlalchemy %}\nc = 3\n{%- endif %}\n",
        encoding="utf-8",
    )
    hooks = tmp_path / "vstorm" / "template" / "hooks"
    hooks.mkdir()
    (hooks / "post_gen_project.py").write_text("print('{{ cookiecutter.project_slug }}')\n")
    dest = tmp_path / "dest"

    import_vstorm(tmp_path / "vstorm", dest, fixed_values(CONTEXT))

    assert not (dest / "backend" / "app" / "services" / "billing").exists()
    # No Jinja left: the file is imported without the suffix, as any plain upstream file.
    assert (dest / "backend" / "app" / "main.py").read_text(encoding="utf-8") == "a = 1\nc = 3\n"
