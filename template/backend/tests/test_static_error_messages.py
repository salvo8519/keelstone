"""Error messages are static text, so the message catalog can translate them (Keelstone).

The catalog (app/core/i18n_catalog.py, Babel) extracts the literal ``message`` of every
AppException; a message built at run time (an f-string, ``.format``, ``%`` or ``+``) has no
entry, so the reader gets it untranslated. Values go in ``details``. This test reads the source
of app/ and refuses such a message where an AppException, or a subclass, is built.
"""

import ast
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1] / "app"


def _trees() -> list[tuple[Path, ast.Module]]:
    return [(path, ast.parse(path.read_text(encoding="utf-8"))) for path in sorted(APP.rglob("*.py"))]


def _exception_classes(trees: list[ast.Module]) -> set[str]:
    """AppException and every class of app/ that derives from it, by name."""
    known = {"AppException"}
    classes = [node for tree in trees for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
    grown = True
    while grown:
        grown = False
        for node in classes:
            bases = {
                base.id if isinstance(base, ast.Name) else base.attr if isinstance(base, ast.Attribute) else ""
                for base in node.bases
            }
            if node.name not in known and bases & known:
                known.add(node.name)
                grown = True
    return known


def _is_built_at_run_time(node: ast.AST) -> bool:
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod | ast.Add):
        return True
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
    )


def _formatted_messages(trees: list[tuple[str, ast.Module]]) -> list[str]:
    classes = _exception_classes([tree for _, tree in trees])
    found: list[str] = []
    for where, tree in trees:
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            if name not in classes:
                continue
            messages = [keyword.value for keyword in node.keywords if keyword.arg == "message"]
            messages += node.args[:1]
            if any(_is_built_at_run_time(message) for message in messages):
                found.append(f"{where}:{node.lineno}")
    return found


def test_every_error_message_is_static_text() -> None:
    trees = [(str(path.relative_to(APP.parent)), tree) for path, tree in _trees()]
    found = _formatted_messages(trees)
    assert found == [], (
        "error messages built at run time cannot be translated: write a static message and put "
        f"the values in details: {found}"
    )


@pytest.mark.parametrize(
    ("source", "refused"),
    [
        ('raise NotFoundError(message=f"User {user_id} not found")', True),
        ('raise NotFoundError("User {} not found".format(user_id))', True),
        ('raise BadRequestError(message="Too large: " + size)', True),
        ('raise NotFoundError(message="User not found", details={"user_id": user_id})', False),
        ('raise ValueError(f"not an application error {value}")', False),
    ],
)
def test_the_check_sees_each_form(source: str, refused: bool) -> None:
    classes = """
class AppException(Exception): ...
class NotFoundError(AppException): ...
class BadRequestError(AppException): ...
"""
    tree = ast.parse(classes + source)
    assert bool(_formatted_messages([("example.py", tree)])) is refused
