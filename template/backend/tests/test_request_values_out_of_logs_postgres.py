"""The values of a request leave no trace in the logs (Keelstone, #108).

A body that fails validation (422) is an expected outcome, like an application error: the
session of the request rolls back without an error line. The values the client sent (a
password that breaks the password rules, a reset token, an e-mail address) never reach the
logs, nor do the credentials of its URL (the token of a shared conversation). A real database
error is still logged as an error. The requests run through the application against a real
database, with the real session lifecycle (``tests/postgres.py``).
"""

import logging
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from app.api.deps import get_redis
from app.core.config import settings
from app.core.logging import ContextFilter, _AppHandler, setup_logging
from app.core.security import get_password_hash
from app.db.session import _managed_session
from app.main import app
from app.repositories import user_repo
from app.services.organization import OrganizationService
from tests.fakes import MemoryRedis
from tests.postgres import (
    SegregatedDatabase,
    require_postgres,
    segregated_database,
    serving,
    started_session,
)

pytestmark = pytest.mark.anyio

API = settings.API_V1_STR
PASSWORD = "old-password-1"
# Each one shorter than the minimum of eight characters, so each request is refused with 422.
WEAK_PASSWORD = "Wk7" + "qZx"
SHORT_PASSWORD = "Sh0" + "rtx"
NEW_PASSWORD = "Nw5" + "pQy"
RESET_TOKEN = "reset-" + "canary-token-0123456789"
REJECTED = (WEAK_PASSWORD, SHORT_PASSWORD, NEW_PASSWORD, RESET_TOKEN)


@pytest.fixture
async def database() -> AsyncIterator[SegregatedDatabase]:
    await require_postgres("validation logging")
    async with segregated_database() as database:
        yield database


@pytest.fixture
async def client(database: SegregatedDatabase) -> AsyncIterator[AsyncClient]:
    redis = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: redis
    with serving(app, database):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    app.dependency_overrides.clear()


def _production_formatters() -> list[logging.Formatter]:
    """The formatters of the application's handler, in both formats (app/core/logging.py)."""
    formatters = []
    try:
        for fmt in ("json", "text"):
            setup_logging(fmt=fmt)
            handler = next(h for h in logging.getLogger().handlers if isinstance(h, _AppHandler))
            assert handler.formatter is not None
            formatters.append(handler.formatter)
    finally:
        setup_logging()
    return formatters


def _written(caplog: pytest.LogCaptureFixture) -> str:
    """Every captured record as the production formatters write it, and its raw fields."""
    context = ContextFilter()
    lines = []
    for record in caplog.records:
        context.filter(record)
        for formatter in _production_formatters():
            record.exc_text = None
            lines.append(formatter.format(record))
        # The fields of the record as handlers see them; ``exc_info`` is the exception object
        # in memory, written only through the formatters above.
        lines.append(repr({k: v for k, v in vars(record).items() if k != "exc_info"}))
    return "\n".join(lines)


def _assert_nothing_rejected_was_logged(caplog: pytest.LogCaptureFixture) -> None:
    errors = [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]
    assert errors == [], f"a rejected body was logged as an error: {errors}"
    written = _written(caplog)
    leaked = [value for value in REJECTED if value in written]
    assert leaked == [], f"rejected values reached the logs: {leaked}\n{written}"
    assert "'input'" not in written and '"input"' not in written, written


async def test_a_registration_with_a_weak_password_logs_neither_an_error_nor_the_password(
    client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        response = await client.post(
            f"{API}/auth/register",
            json={"email": "ada@example.com", "password": WEAK_PASSWORD},
        )

    assert response.status_code == 422, response.text
    _assert_nothing_rejected_was_logged(caplog)


async def test_a_reset_with_a_short_password_logs_neither_an_error_nor_the_password(
    client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        response = await client.post(
            f"{API}/auth/password-reset/confirm",
            json={"token": RESET_TOKEN, "new_password": SHORT_PASSWORD},
        )

    assert response.status_code == 422, response.text
    _assert_nothing_rejected_was_logged(caplog)


async def test_a_password_change_refused_by_validation_logs_neither_an_error_nor_the_password(
    client: AsyncClient, database: SegregatedDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    async with database.system() as db:
        user = await user_repo.create(
            db, email="ada@example.com", hashed_password=get_password_hash(PASSWORD)
        )
        await OrganizationService(db).create_personal_org(user.id, "ada@example.com")
        await db.commit()
    access, _ = await started_session(database, user)

    with caplog.at_level(logging.DEBUG):
        response = await client.patch(
            f"{API}/users/me/password",
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
            headers={"Authorization": f"Bearer {access}"},
        )

    assert response.status_code == 422, response.text
    _assert_nothing_rejected_was_logged(caplog)


async def test_a_real_database_error_is_still_logged(
    database: SegregatedDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG), pytest.raises(ProgrammingError):
        async with _managed_session(database.app) as session:
            await session.execute(text("SELECT * FROM no_such_table"))

    errors = [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert [record.getMessage() for record in errors] == ["DB session error, rolling back"]
    assert errors[0].exc_info is not None


async def test_a_server_error_from_a_validation_error_is_logged_without_its_input(
    database: SegregatedDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    """A pydantic error raised by the application is a server error, logged as one, through
    the whole middleware stack (whose task groups wrap it in an exception group), without the
    values it rejected."""
    from pydantic import BaseModel, Field, ValidationError

    from app.api import deps

    class Stored(BaseModel):
        password: str = Field(min_length=64)

    def broken_service(db: deps.SystemDBSession) -> None:
        try:
            Stored(password=WEAK_PASSWORD)
        except ValidationError as error:
            raise error from None

    redis = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: redis
    with serving(app, database):
        app.dependency_overrides[deps.get_auth_user_service] = broken_service
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            with caplog.at_level(logging.DEBUG):
                response = await client.post(
                    f"{API}/auth/register",
                    json={"email": "ada@example.com", "password": "long-enough-password-1"},
                )
    app.dependency_overrides.clear()

    assert response.status_code == 500, response.text
    errors = [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]
    assert "Unhandled exception" in errors, errors
    written = _written(caplog)
    assert "string_too_short" in written, written
    assert WEAK_PASSWORD not in written and "input_value" not in written, written


async def test_a_refused_share_token_is_logged_as_its_route(
    client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    token = "share-" + "canary-token-5b2e"
    with caplog.at_level(logging.DEBUG):
        response = await client.get(f"{API}/conversations/shared/{token}")

    assert response.status_code == 404, response.text
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert [getattr(record, "path", None) for record in warnings] == [
        f"{API}/conversations/shared/{{token}}"
    ]
    assert token not in _written(caplog)
