"""Lock and statement timeouts of the application login (Keelstone, block B).

A request waits for a lock, and runs, for a bounded time (``DB_LOCK_TIMEOUT_MS``,
``DB_STATEMENT_TIMEOUT_MS``); a statement stopped by them answers 503 ``DATABASE_BUSY``, which a
client retries instead of taking it for the end of its session. System work is not bounded.
"""

import json
from collections.abc import AsyncIterator
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from starlette.requests import Request

from app.api.exception_handlers import database_busy, database_exception_handler
from app.core.config import settings
from app.core.exceptions import DatabaseBusyError
from app.core.i18n import gettext
from app.core.security import get_password_hash
from app.db.session import ENGINE_SETTINGS
from app.main import app
from app.repositories import user_repo
from tests.postgres import SegregatedDatabase, require_postgres, segregated_database, serving, started_session

pytestmark = pytest.mark.anyio

API = settings.API_V1_STR


def test_only_the_application_login_is_bounded() -> None:
    assert ENGINE_SETTINGS["application"] == {
        "lock_timeout": str(settings.DB_LOCK_TIMEOUT_MS),
        "statement_timeout": str(settings.DB_STATEMENT_TIMEOUT_MS),
    }
    assert "lock_timeout" not in ENGINE_SETTINGS["system"]
    assert "statement_timeout" not in ENGINE_SETTINGS["system"]


def test_only_the_timeouts_are_a_busy_database() -> None:
    def error(code: str) -> SimpleNamespace:
        return SimpleNamespace(orig=SimpleNamespace(sqlstate=code))

    assert database_busy(error("55P03")) and database_busy(error("57014"))
    assert not database_busy(error("23505")) and not database_busy(ValueError())


async def test_a_deadlock_answers_a_conflict_to_retry() -> None:
    """Keelstone (block B): a deadlock is a safety net (locks are taken in one order): 409 with a
    stable code and a static, translated message, never the database's text."""
    deadlock = DBAPIError("DELETE ...", {}, SimpleNamespace(sqlstate="40P01", args=("deadlock detected",)))
    request = Request({"type": "http", "method": "DELETE", "path": "/", "headers": [], "query_string": b""})

    answer = await database_exception_handler(request, deadlock)

    assert answer is not None and answer.status_code == 409
    body = json.loads(bytes(answer.body))
    assert body["code"] == "DATABASE_CONFLICT"
    assert "deadlock" not in body["detail"]


@pytest.fixture
async def database(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SegregatedDatabase]:
    await require_postgres("database timeouts")
    # A short wait, so that the test does not last the default ten seconds.
    monkeypatch.setitem(ENGINE_SETTINGS["application"], "lock_timeout", "200")
    async with segregated_database() as database:
        yield database


async def test_a_request_that_waits_too_long_for_a_lock_answers_busy(database) -> None:
    async with database.system() as db:
        user = await user_repo.create(
            db, email="ada@example.com", hashed_password=get_password_hash("pw-123456")
        )
        await db.commit()
    for session_maker, expected in ((database.app, "200ms"), (database.system, "0")):
        async with session_maker() as session:
            assert await session.scalar(text("SHOW lock_timeout")) == expected

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    access, _ = await started_session(database, user)
    headers = {"Authorization": f"Bearer {access}", "Accept-Language": "it"}
    with serving(app, database):
        async with (
            AsyncClient(transport=transport, base_url="http://test") as ac,
            database.system() as holder,
        ):
            await holder.execute(
                text("SELECT 1 FROM users WHERE id = :u FOR UPDATE"), {"u": user.id}
            )
            busy = await ac.patch(f"{API}/users/me", json={"full_name": "Ada"}, headers=headers)
            await holder.rollback()

    assert busy.status_code == 503, busy.text
    assert busy.json()["code"] == "DATABASE_BUSY"
    assert busy.headers["Retry-After"] == str(DatabaseBusyError.RETRY_AFTER_SECONDS)
    assert busy.json()["detail"] == gettext(
        "The service is busy right now. Try again in a few seconds.", "it"
    )


async def test_a_refusal_of_the_database_answers_forbidden_not_a_server_error() -> None:
    """Keelstone (#88): row level security or a privilege refusing a statement is a 403 the service
    should have answered, never a 500."""
    refusal = DBAPIError(
        "INSERT ...", {}, SimpleNamespace(sqlstate="42501", args=("new row violates row-level security policy",))
    )
    request = Request({"type": "http", "method": "POST", "path": "/", "headers": [], "query_string": b""})

    answer = await database_exception_handler(request, refusal)

    assert answer is not None and answer.status_code == 403
    assert "row-level" not in json.loads(bytes(answer.body))["detail"]


async def test_text_the_database_cannot_store_answers_unprocessable_not_a_server_error() -> None:
    """Keelstone (#88): the net behind StoredText: a character PostgreSQL text cannot hold (SQLSTATE
    22021) in a field without the validator is the client's error (422), never a 500."""
    unstorable = DBAPIError(
        "INSERT ...", {}, SimpleNamespace(sqlstate="22021", args=("invalid byte sequence for encoding UTF8: 0x00",))
    )
    request = Request({"type": "http", "method": "POST", "path": "/", "headers": [], "query_string": b""})

    answer = await database_exception_handler(request, unstorable)

    assert answer is not None and answer.status_code == 422
    assert "0x00" not in json.loads(bytes(answer.body))["detail"]


@pytest.mark.parametrize(
    ("schema", "fields", "text_field"),
    [
        ("app.schemas.conversation:MessageCreate", {"role": "user"}, "content"),
        ("app.schemas.conversation:MessageCreate", {"role": "assistant", "content": "ab"}, "thinking"),
        ("app.schemas.conversation:ConversationUpdate", {}, "title"),
        ("app.schemas.user_slash_command:UserSlashCommandCustomCreate", {"name": "mine"}, "prompt"),
        ("app.schemas.organization:OrganizationCreate", {}, "name"),
        ("app.schemas.user:UserUpdate", {}, "full_name"),
    ],
)
def test_stored_text_refuses_a_nul_character(schema: str, fields: dict[str, str], text_field: str) -> None:
    """Keelstone (#88): PostgreSQL text cannot hold NUL; a client text with one is a 422."""
    import importlib

    from pydantic import ValidationError

    module, name = schema.split(":")
    model = getattr(importlib.import_module(module), name)
    with pytest.raises(ValidationError):
        model(**fields, **{text_field: "a\x00b"})
    assert getattr(model(**fields, **{text_field: "abc"}), text_field) == "abc"
