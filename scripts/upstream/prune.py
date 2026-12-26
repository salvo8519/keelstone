"""Prune the Jinja branches that the fixed options of the upstream template never render.

The upstream Full-Stack AI Agent Template (vstorm-co, MIT) gates its optional features with
Jinja conditions on its context variables. Keelstone fixes many of them (``FIXED_OPTIONS`` in
``build_vstorm_context.py``), so ``copier/vstorm.yml`` gives them one constant value for every
answer of ``copier.yml``. A branch decided by those constants is either rendered by every
project or by none: this module keeps the first kind without its tags and removes the second, so
a reader of ``template/`` sees only code that some project renders.

The pruning is exact: for every value of the variables that are not pruned, the pruned file
renders the same bytes as the original one. Whitespace control (``{%-`` and ``-%}``) is
preserved by applying the strip of a removed tag to the text it touched, and by refusing a
removal whose result the neighbouring tags would strip differently.

The import (``import_upstream.py``) applies it to every file, so a re-sync never brings a pruned
branch back. It runs on ``template/`` too:

    python scripts/upstream/prune.py --template template --context copier/vstorm.yml
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from jinja2 import Environment, TemplateSyntaxError, nodes

# Upstream variables whose branches are pruned, by area. Their values come from
# copier/vstorm.yml, where each must be a constant (the same for every answer).
PRUNED_VARIABLES: dict[str, tuple[str, ...]] = {
    # Credit billing (Stripe plans, subscriptions, credits): Keelstone keeps usage separate
    # from billing (decision on issue #108).
    "billing": (
        "enable_billing",
        "enable_credits_system",
        "enable_usage_anomaly_detection",
        "enable_admin_features_stripe_events",
        "payment_provider_stripe",
        "billing_model",
        "billing_model_hybrid",
        "billing_model_one_time",
        "billing_model_subscription",
        "billing_model_usage",
        "billing_default_currency",
        "billing_credits_free_tier_grant",
        "billing_credits_low_threshold",
        "billing_credits_per_usd",
        "billing_trial_days_default",
        "billing_trial_requires_card",
    ),
    # SQLModel, the alternative ORM: Keelstone uses SQLAlchemy (decision on issue #108).
    "sqlmodel": ("orm_type", "use_sqlalchemy", "use_sqlmodel"),
}

JINJA_MARKERS = ("{{", "{%", "{#")


class PruneError(ValueError):
    """A branch cannot be pruned exactly, or a pruned variable is not a constant."""

    def __init__(self, where: object, problem: str) -> None:
        super().__init__(f"{where}: {problem}")


class _Unknown:
    """The value of an expression that depends on a variable which is not pruned."""

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "UNKNOWN"


UNKNOWN: Any = _Unknown()


def pruned_names() -> tuple[str, ...]:
    return tuple(name for names in PRUNED_VARIABLES.values() for name in names)


def fixed_values(context_file: Path) -> dict[str, Any]:
    """Read the value of every pruned variable from ``copier/vstorm.yml``.

    A value that is a Jinja expression depends on an answer, so its branches are reachable for
    some answers and cannot be pruned.
    """
    context = yaml.safe_load(context_file.read_text(encoding="utf-8"))
    values: dict[str, Any] = {}
    for name in pruned_names():
        if name not in context:
            raise PruneError(name, f"not a variable of {context_file}")
        default = context[name]["default"]
        if isinstance(default, str) and any(marker in default for marker in JINJA_MARKERS):
            raise PruneError(name, f"depends on the answers ({default!r}), not a constant")
        values[name] = default
    return values


# --- Tokens ------------------------------------------------------------------------------


@dataclass
class Token:
    """A piece of a template: text, or a tag (block, variable, comment, raw block)."""

    raw: str
    is_data: bool = False
    lstrip: bool = False  # ``{%-``: strips the whitespace of the text before the tag
    rstrip: bool = False  # ``-%}``: strips the whitespace of the text after the tag
    keyword: str = ""  # first word of a block tag
    rest: str = ""  # what follows the keyword in a block tag


_OPENERS = {"{%": "%}", "{{": "}}", "{#": "#}"}
_BLOCK = re.compile(r"\{%([-+]?)\s*(\w*)(.*?)\s*([-+]?)%\}\Z", re.DOTALL)
_ENDRAW = re.compile(r"\{%[-+]?\s*endraw\s*([-+]?)%\}")


def _close(source: str, start: int, closer: str) -> int:
    """Index just after the closer of the tag opened at ``start`` (strings skipped)."""
    i = start + 2
    quote = ""
    while i < len(source):
        char = source[i]
        if quote:
            if char == "\\":
                i += 2
                continue
            if char == quote:
                quote = ""
        elif closer != "#}" and char in "'\"":
            quote = char
        elif source.startswith(closer, i):
            return i + 2
        i += 1
    raise PruneError(start, "unclosed tag")


def tokenize(source: str) -> list[Token]:
    tokens: list[Token] = []
    pos = 0
    opener = re.compile(r"\{[%{#]")
    while pos < len(source):
        match = opener.search(source, pos)
        if match is None:
            tokens.append(Token(source[pos:], is_data=True))
            break
        if match.start() > pos:
            tokens.append(Token(source[pos : match.start()], is_data=True))
        start = match.start()
        end = _close(source, start, _OPENERS[match.group()])
        raw = source[start:end]
        token = Token(raw, lstrip=raw[2:3] == "-", rstrip=raw[-3:-2] == "-")
        if match.group() == "{%":
            block = _BLOCK.match(raw)
            if block is None:
                raise PruneError(repr(raw), "cannot read the block tag")
            token.keyword, token.rest = block.group(2), block.group(3).strip()
            if token.keyword == "raw":
                endraw = _ENDRAW.search(source, end)
                if endraw is None:
                    raise PruneError(start, "raw block without endraw")
                end = endraw.end()
                token = Token(
                    source[start:end],
                    lstrip=token.lstrip,
                    rstrip=endraw.group(1) == "-",
                    keyword="raw",  # text for Jinja: never pruned, never a reference
                )
        tokens.append(token)
        pos = end
    return tokens


def _render(tokens: list[Token]) -> str:
    return "".join(token.raw for token in tokens)


# --- Conditions -------------------------------------------------------------------------

_ENV = Environment()


_COMPARISONS: dict[str, Callable[[Any, Any], bool]] = {
    "eq": lambda a, b: bool(a == b),
    "ne": lambda a, b: bool(a != b),
    "in": lambda a, b: a in b,
    "notin": lambda a, b: a not in b,
}


def _value(node: nodes.Node, values: Mapping[str, Any]) -> Any:
    """Value of an operand. ``not``, ``and`` and ``or`` are not evaluated here: Jinja's ``and``
    and ``or`` return one of their operands, not a truth value, so inside a comparison or a list
    they stay UNKNOWN (``_truth`` evaluates them where only their truth matters)."""
    if isinstance(node, nodes.Const):
        return node.value
    if isinstance(node, nodes.Name):
        return values.get(node.name, UNKNOWN)
    if isinstance(node, nodes.Compare):
        left = _value(node.expr, values)
        for operand in node.ops:
            right = _value(operand.expr, values)
            if left is UNKNOWN or right is UNKNOWN:
                return UNKNOWN
            result = _COMPARISONS.get(operand.op)
            if result is None or not result(left, right):
                return UNKNOWN if result is None else False
            left = right
        return True
    if isinstance(node, (nodes.Tuple, nodes.List)):
        items = [_value(item, values) for item in node.items]
        return UNKNOWN if any(item is UNKNOWN for item in items) else tuple(items)
    return UNKNOWN


def _truth(node: nodes.Node, values: Mapping[str, Any]) -> Any:
    """Truth value of a condition: True, False, or UNKNOWN (three-valued logic)."""
    if isinstance(node, nodes.And):
        left, right = _truth(node.left, values), _truth(node.right, values)
        if left is False or right is False:
            return False
        return UNKNOWN if UNKNOWN in (left, right) else True
    if isinstance(node, nodes.Or):
        left, right = _truth(node.left, values), _truth(node.right, values)
        if left is True or right is True:
            return True
        return UNKNOWN if UNKNOWN in (left, right) else False
    if isinstance(node, nodes.Not):
        operand = _truth(node.node, values)
        return UNKNOWN if operand is UNKNOWN else not operand
    value = _value(node, values)
    return value if value is UNKNOWN else bool(value)


def condition(expression: str, values: Mapping[str, Any]) -> Any:
    try:
        template = _ENV.parse("{% if " + expression + " %}{% endif %}")
    except TemplateSyntaxError as error:
        raise PruneError(repr(expression), f"not a Jinja condition ({error.message})") from None
    test = template.body[0]
    assert isinstance(test, nodes.If)
    return _truth(test.test, values)


def _top_level_split(expression: str, operator: str) -> list[str]:
    """Operands of ``operator`` outside parentheses, brackets and strings."""
    parts: list[str] = []
    depth, quote, start, i = 0, "", 0, 0
    word = re.compile(rf"\s+{operator}\s+")
    while i < len(expression):
        char = expression[i]
        if quote:
            if char == "\\":
                i += 1
            elif char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif depth == 0:
            match = word.match(expression, i)
            if match:
                parts.append(expression[start:i].strip())
                start = i = match.end()
                continue
        i += 1
    parts.append(expression[start:].strip())
    return parts


def simplify(expression: str, values: Mapping[str, Any]) -> str:
    """An undecided condition without the operands the values decide.

    Only a chain of one operator at the top level is simplified (``a and b and c``): the
    operands that cannot change its value (true in ``and``, false in ``or``) are dropped.
    """
    for operator, neutral in (("and", True), ("or", False)):
        operands = _top_level_split(expression, operator)
        if len(operands) < 2:
            continue
        other = "or" if operator == "and" else "and"
        if any(len(_top_level_split(operand, other)) > 1 for operand in operands):
            return expression  # mixed precedence at the top level: left as it is
        remaining = [op for op in operands if condition(op, values) is not neutral]
        if remaining and len(remaining) < len(operands):
            return f" {operator} ".join(remaining)
    return expression


# --- Pruning ----------------------------------------------------------------------------


@dataclass
class _If:
    branches: list[int] = field(default_factory=list)  # indexes of if, elif and else tags
    end: int = -1  # index of endif


def _constructs(tokens: list[Token]) -> Iterator[_If]:
    """Every if construct, outermost first (document order of the ``if`` tag)."""
    stack: list[_If] = []
    found: list[_If] = []
    for index, token in enumerate(tokens):
        if token.keyword == "if":
            construct = _If(branches=[index])
            stack.append(construct)
            found.append(construct)
        elif token.keyword in ("elif", "else") and stack:
            stack[-1].branches.append(index)
        elif token.keyword == "endif":
            if not stack:
                raise PruneError(repr(token.raw), "endif without if")
            stack.pop().end = index
    if stack:
        raise PruneError(repr(tokens[stack[-1].branches[0]].raw), "if without endif")
    return iter(found)


def _effective(text: str, lstrip: bool, rstrip: bool) -> str:
    if lstrip:
        text = text.lstrip()
    if rstrip:
        text = text.rstrip()
    return text


def _remove(tokens: list[Token], first: int, last: int) -> None:
    """Remove ``tokens[first..last]`` (tags at both ends), keeping the output of their sides."""
    before = tokens[first - 1] if first > 0 and tokens[first - 1].is_data else None
    after = tokens[last + 1] if last + 1 < len(tokens) and tokens[last + 1].is_data else None
    start = first - 1 if before else first
    stop = last + 2 if after else last + 1
    left_tag = tokens[start - 1] if start > 0 else None
    right_tag = tokens[stop] if stop < len(tokens) else None
    left_strip = bool(left_tag and left_tag.rstrip)
    right_strip = bool(right_tag and right_tag.lstrip)
    a = before.raw if before else ""
    b = after.raw if after else ""
    wanted = _effective(a, left_strip, tokens[first].lstrip) + _effective(
        b, tokens[last].rstrip, right_strip
    )
    candidates = (
        (a.rstrip() if tokens[first].lstrip else a) + (b.lstrip() if tokens[last].rstrip else b),
        wanted,
    )
    for text in candidates:
        if _effective(text, left_strip, right_strip) == wanted:
            tokens[start:stop] = [Token(text, is_data=True)] if text else []
            return
    raise PruneError(
        repr(tokens[first].raw), "cannot be removed exactly: the tags around it strip it"
    )


def _with_marks(token: Token, keyword: str, rest: str, lstrip: bool) -> Token:
    raw = "{%" + ("-" if lstrip else "") + " " + keyword + (" " + rest if rest else "") + " "
    raw += ("-" if token.rstrip else "") + "%}"
    return Token(raw, lstrip=lstrip, rstrip=token.rstrip, keyword=keyword, rest=rest)


def _prune_one(tokens: list[Token], construct: _If, values: Mapping[str, Any]) -> bool:
    """Prune one construct in place; False when none of its conditions is decided."""
    decisions: list[Any] = []
    for index in construct.branches:
        token = tokens[index]
        decisions.append(True if token.keyword == "else" else condition(token.rest, values))
    decided = [
        d is not UNKNOWN
        for d, i in zip(decisions, construct.branches, strict=True)
        if tokens[i].keyword != "else"
    ]
    if not any(decided):
        # Nothing decided: drop the operands of each condition that the values decide.
        changed = False
        for index in construct.branches:
            token = tokens[index]
            if token.keyword == "else":
                continue
            rest = simplify(token.rest, values)
            if rest != token.rest:
                tokens[index] = _with_marks(token, token.keyword, rest, token.lstrip)
                changed = True
        return changed
    # Branches that some value of the other variables renders, up to the first that is always
    # taken (that one, if any, is the last kept and has no condition left).
    kept: list[tuple[int, Any]] = []
    for position, decision in enumerate(decisions):
        if decision is False:
            continue
        kept.append((position, decision))
        if decision is True:
            break
    branches = construct.branches
    bounds = [*branches, construct.end]  # tag that opens each branch, then endif

    if not kept:
        _remove(tokens, branches[0], construct.end)
        return True
    if len(kept) == 1 and kept[0][1] is True:
        position = kept[0][0]
        # Remove the tags after the body first, so the indexes before it stay valid.
        _remove(tokens, bounds[position + 1], construct.end)
        _remove(tokens, branches[0], branches[position])
        return True

    # Some branches stay conditional: rebuild the chain with the kept tags.
    kept_positions = [position for position, _ in kept]
    always = kept[-1][1] is True
    edits: list[tuple[int, int, Token]] = []  # (first, last, replacement of first..last)
    # Branches after the last kept one go, up to endif, which takes the left mark of the first.
    after_last = kept_positions[-1] + 1
    if after_last < len(branches):
        end_tag = tokens[construct.end]
        edits.append(
            (
                bounds[after_last],
                construct.end,
                _with_marks(end_tag, "endif", "", tokens[bounds[after_last]].lstrip),
            )
        )
    for order, position in reversed(list(enumerate(kept_positions))):
        tag = tokens[branches[position]]
        # The kept tag takes the left mark of the tag that opened the dropped branches before it.
        previous = kept_positions[order - 1] + 1 if order else 0
        lstrip = tokens[bounds[previous]].lstrip
        keyword = "if" if order == 0 else ("else" if always and order == len(kept) - 1 else "elif")
        rest = "" if keyword == "else" else tag.rest
        replacement = tag
        if keyword != tag.keyword or lstrip != tag.lstrip:
            replacement = _with_marks(tag, keyword, rest, lstrip)
        edits.append((bounds[previous], branches[position], replacement))
    for first, last, replacement in edits:  # from the end of the file backwards
        tokens[first : last + 1] = [replacement]
    return True


def _shadowing(tokens: list[Token], names: set[str]) -> str | None:
    for token in tokens:
        if token.keyword in ("set", "for", "macro", "with", "import", "from", "call"):
            for name in names:
                if re.search(rf"\b{name}\b", token.rest):
                    return token.raw
    return None


def prune_text(source: str, values: Mapping[str, Any]) -> str:
    """The source without the branches the values decide."""
    tokens = tokenize(source)
    shadowed = _shadowing(tokens, set(values))
    if shadowed:
        raise PruneError(shadowed, "a set, for or macro tag reads a pruned variable")
    while True:
        for construct in _constructs(tokens):
            if _prune_one(tokens, construct, values):
                break
        else:
            return _render(tokens)


def references(source: str, names: set[str]) -> set[str]:
    """Pruned names still read by the Jinja of a file."""
    found: set[str] = set()
    for token in tokenize(source):
        if token.is_data or token.keyword == "raw":
            continue
        for name in names:
            if re.search(rf"(?<![\w.]){name}\b", token.raw):
                found.add(name)
    return found


def prune_tree(root: Path, values: Mapping[str, Any]) -> list[Path]:
    """Prune every Jinja file under ``root`` in place; the files that changed."""
    changed: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if not any(marker in text for marker in JINJA_MARKERS):
            continue
        if path.suffix != ".jinja" and "_includes" not in path.parts:
            continue
        try:
            pruned = prune_text(text, values)
        except PruneError as error:
            raise PruneError(path, str(error)) from None
        if pruned != text:
            path.write_text(pruned, encoding="utf-8")
            changed.append(path)
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--template", type=Path, required=True)
    parser.add_argument("--context", type=Path, required=True, help="copier/vstorm.yml")
    args = parser.parse_args(argv)
    try:
        changed = prune_tree(args.template, fixed_values(args.context))
    except PruneError as error:
        print(error, file=sys.stderr)
        return 1
    for path in changed:
        print(f"pruned {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
