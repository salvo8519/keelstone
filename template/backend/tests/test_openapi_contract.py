"""The published OpenAPI document carries no internal notes (Keelstone).

Route docstrings become operation descriptions. Notes for maintainers (why a route runs as
the system, which upstream behaviour changed, file paths) go after a form feed (``\\f``),
where FastAPI stops reading, so clients see only what the endpoint does.
"""

import re
from typing import Any

from app.core.turns import MessageStatus
from app.main import app

INTERNAL = re.compile(r"Keelstone|Upstream|upstream|app/[a-z_/]+\.py|\.py\b")


def _texts(document: dict[str, Any]) -> list[tuple[str, str]]:
    found = []
    for path, operations in document["paths"].items():
        for method, operation in operations.items():
            for key in ("summary", "description"):
                text = operation.get(key) or ""
                found.append((f"{method.upper()} {path} {key}", text))
    return found


def test_operation_descriptions_carry_no_internal_notes() -> None:
    leaks = [where for where, text in _texts(app.openapi()) if INTERNAL.search(text)]
    assert leaks == [], f"internal notes in the API reference: {leaks}"


def test_every_message_schema_has_an_optional_status() -> None:
    """Decision record 0006: the answers that return a message say whether it is incomplete.
    The field is optional in the contract, with a default, so the change is additive: a client
    generated before it reads the same answers and ignores the field."""
    schemas = app.openapi()["components"]["schemas"]
    assert schemas["MessageStatus"]["enum"] == [status.value for status in MessageStatus]
    for name in ("MessageRead", "MessageReadSimple", "SharedMessageRead"):
        field = schemas[name]["properties"]["status"]
        assert field["$ref"].endswith("/MessageStatus") and field["default"] == MessageStatus.COMPLETE.value, name
        assert "status" not in schemas[name]["required"], name
