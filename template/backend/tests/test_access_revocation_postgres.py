"""Access tokens stop when their session ends, against a real database (Keelstone, block B).

Every authenticated request reads its user together with the session of its access token
(``sid``) in one statement, so a sign-out, a device sign-out and a detected reuse take effect at
once instead of when the access token expires, without a round trip of its own and without
Redis. A password change, a deactivation and a sign-out from every device raise the session
version, read with the same user (tests/test_session_revocation_postgres.py).
"""

import re
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import jwt
import pytest
from fastapi import WebSocketException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api import deps
from app.api.deps import get_redis
from app.core.config import settings
from app.core.security import ACCESS, create_access_token, get_password_hash, read_session_token
from app.core.session_cookies import REFRESH_COOKIE
from app.db.models.user import User
from app.main import app
from app.repositories import user_repo
from app.services.organization import OrganizationService
from tests.fakes import DownRedis, MemoryRedis
from tests.postgres import SegregatedDatabase, require_postgres, segregated_database, serving

pytestmark = pytest.mark.anyio

API = settings.API_V1_STR
TRUSTED = settings.CORS_ORIGINS[0]
PASSWORD = "access-password-1"
READS_USERS = re.compile(r"\bFROM users\b")


@pytest.fixture
async def database() -> AsyncIterator[SegregatedDatabase]:
    await require_postgres("access revocation")
    async with segregated_database() as database:
        yield database


@pytest.fixture
def redis() -> MemoryRedis:
    return MemoryRedis()


@pytest.fixture
async def client(database: SegregatedDatabase, redis: MemoryRedis) -> AsyncIterator[AsyncClient]:
    app.dependency_overrides[get_redis] = lambda: redis
    with serving(app, database):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            yield ac
    app.dependency_overrides.clear()


async def _user(database: SegregatedDatabase, email: str, **fields: Any) -> User:
    async with database.system() as db:
        user = await user_repo.create(
            db, email=email, hashed_password=get_password_hash(PASSWORD), **fields
        )
        await OrganizationService(db).create_personal_org(user.id, email)
        await db.commit()
        return user


async def _sign_in(client: AsyncClient, email: str) -> dict[str, str]:
    response = await client.post(
        f"{API}/auth/login", data={"username": email, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    client.cookies.clear()
    return response.json()


def _sid(tokens: dict[str, str]) -> str:
    return jwt.decode(tokens["access_token"], options={"verify_signature": False})["sid"]


async def _me(client: AsyncClient, tokens: dict[str, str]) -> Any:
    return await client.get(
        f"{API}/auth/me", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )


@contextmanager
def _statements(sessions: async_sessionmaker[AsyncSession]) -> Iterator[list[str]]:
    """The SQL statements sent through the engine of ``sessions`` within the block."""
    engine = sessions.kw["bind"].sync_engine
    sent: list[str] = []

    def record(connection: Any, cursor: Any, statement: str, *args: Any) -> None:
        sent.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield sent
    finally:
        event.remove(engine, "before_cursor_execute", record)


async def test_an_access_token_stops_at_once_when_its_session_signs_out(client, database) -> None:
    await _user(database, "ada@example.com")
    browser, program, other = [await _sign_in(client, "ada@example.com") for _ in range(3)]

    signed_out = await client.post(
        f"{API}/auth/session/logout",
        headers={"Cookie": f"{REFRESH_COOKIE}={browser['refresh_token']}", "Origin": TRUSTED},
    )
    logged_out = await client.post(
        f"{API}/auth/logout", json={"refresh_token": program["refresh_token"]}
    )

    assert (signed_out.status_code, logged_out.status_code) == (204, 204)
    assert (await _me(client, browser)).status_code == 401
    assert (await _me(client, program)).status_code == 401
    assert (await _me(client, other)).status_code == 200


async def test_an_access_token_stops_at_once_when_its_device_is_signed_out(
    client, database
) -> None:
    await _user(database, "ada@example.com")
    laptop, phone = (
        await _sign_in(client, "ada@example.com"),
        await _sign_in(client, "ada@example.com"),
    )
    assert (await _me(client, phone)).status_code == 200

    ended = await client.delete(
        f"{API}/sessions/{_sid(phone)}",
        headers={"Authorization": f"Bearer {laptop['access_token']}"},
    )

    assert ended.status_code == 204, ended.text
    assert (await _me(client, phone)).status_code == 401
    assert (await _me(client, laptop)).status_code == 200


async def test_the_access_tokens_of_a_reused_session_stop_at_once(client, database, redis) -> None:
    await _user(database, "ada@example.com")
    first = await _sign_in(client, "ada@example.com")
    renewed = await client.post(
        f"{API}/auth/refresh", json={"refresh_token": first["refresh_token"]}
    )
    assert renewed.status_code == 200
    # The grace window of concurrent tabs has passed: presenting the old token is a reuse.
    redis.now += 60

    reused = await client.post(
        f"{API}/auth/refresh", json={"refresh_token": first["refresh_token"]}
    )

    assert reused.status_code == 401
    assert (await _me(client, first)).status_code == 401
    assert (await _me(client, renewed.json())).status_code == 401


async def _handshake(token: str) -> Any:
    """Open a WebSocket with ``token`` as the agent route does (``get_current_user_ws``)."""
    socket = SimpleNamespace(
        headers={"sec-websocket-protocol": f"access_token.{token}"}, state=SimpleNamespace()
    )
    system = deps.system_session

    @asynccontextmanager
    async def db_context() -> AsyncIterator[Any]:
        async with system("test: websocket") as session:
            yield session

    with patch.object(deps, "get_db_context", db_context):
        return await deps.get_current_user_ws(socket, None)  # type: ignore[arg-type]


async def test_a_websocket_of_an_ended_session_neither_opens_nor_takes_a_turn(
    client, database
) -> None:
    user = await _user(database, "ada@example.com")
    laptop, phone = (
        await _sign_in(client, "ada@example.com"),
        await _sign_in(client, "ada@example.com"),
    )
    opened = await _handshake(phone["access_token"])
    claims = read_session_token(phone["access_token"], ACCESS)
    assert opened.id == user.id
    assert await deps.session_still_current(opened, user.token_epoch, claims)

    ended = await client.delete(
        f"{API}/sessions/{_sid(phone)}",
        headers={"Authorization": f"Bearer {laptop['access_token']}"},
    )

    assert ended.status_code == 204, ended.text
    with pytest.raises(WebSocketException) as refused:
        await _handshake(phone["access_token"])
    assert refused.value.code == 4001
    assert not await deps.session_still_current(opened, user.token_epoch, claims)
    # A token naming no session takes no turn either (an impersonation names its administrator).
    unnamed = create_access_token(user.id, version=user.token_epoch)
    assert not await deps.session_still_current(
        opened, user.token_epoch, read_session_token(unnamed, ACCESS)
    )


async def test_requests_work_and_sign_outs_hold_when_redis_does_not_answer(
    client, database
) -> None:
    await _user(database, "ada@example.com")
    laptop, phone, program = [await _sign_in(client, "ada@example.com") for _ in range(3)]
    app.dependency_overrides[get_redis] = DownRedis

    assert (await _me(client, laptop)).status_code == 200
    device = await client.delete(
        f"{API}/sessions/{_sid(phone)}",
        headers={"Authorization": f"Bearer {laptop['access_token']}"},
    )
    logged_out = await client.post(
        f"{API}/auth/logout", json={"refresh_token": program["refresh_token"]}
    )

    assert (device.status_code, logged_out.status_code) == (204, 204)
    assert (await _me(client, phone)).status_code == 401
    assert (await _me(client, program)).status_code == 401
    assert (await _me(client, laptop)).status_code == 200


async def test_an_ended_session_stays_refused_when_redis_loses_its_keys(
    client, database, redis
) -> None:
    await _user(database, "ada@example.com")
    ended, kept = (
        await _sign_in(client, "ada@example.com"),
        await _sign_in(client, "ada@example.com"),
    )
    await client.post(f"{API}/auth/logout", json={"refresh_token": ended["refresh_token"]})
    redis.values.clear()  # a restart without persistence, or a flush

    assert (await _me(client, ended)).status_code == 401
    assert (await _me(client, kept)).status_code == 200


async def test_the_session_is_checked_in_the_statement_that_reads_the_user(
    client, database
) -> None:
    await _user(database, "ada@example.com")
    tokens = await _sign_in(client, "ada@example.com")

    with _statements(database.app) as request, _statements(database.system) as system:
        answer = await _me(client, tokens)

    assert answer.status_code == 200, answer.text
    # One read of the user, which also checks the session: no statement of its own, no system
    # session, so an authenticated request costs the database what it cost before the check.
    reads_user = [statement for statement in request if READS_USERS.search(statement)]
    assert len(reads_user) == 1, request
    assert [statement for statement in request if "user_sessions" in statement] == reads_user
    assert system == []


async def test_an_access_token_of_an_unknown_session_is_refused(client, database) -> None:
    user = await _user(database, "ada@example.com")
    unknown = create_access_token(
        user.id, version=user.token_epoch, session_id="00000000-0000-4000-8000-000000000000"
    )
    malformed = create_access_token(user.id, version=user.token_epoch, session_id="not-a-session")

    for token in (unknown, malformed):
        response = await client.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401


async def test_an_access_token_without_a_session_is_refused(client, database) -> None:
    user = await _user(database, "ada@example.com")
    token = create_access_token(user.id, version=user.token_epoch)

    response = await client.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401


async def test_an_impersonation_has_no_session_and_is_still_accepted(client, database) -> None:
    target = await _user(database, "ada@example.com")
    await _user(database, "root@example.com", role="admin", is_app_admin=True)
    admin = await _sign_in(client, "root@example.com")
    issued = await client.post(
        f"{API}/admin/users/{target.id}/impersonate",
        headers={"Authorization": f"Bearer {admin['access_token']}"},
    )

    acting = await client.get(
        f"{API}/auth/me", headers={"Authorization": f"Bearer {issued.json()['access_token']}"}
    )

    assert acting.status_code == 200, acting.text
    assert acting.json()["id"] == str(target.id)


async def _impersonate(client: AsyncClient, admin: dict[str, str], target: User) -> dict[str, str]:
    issued = await client.post(
        f"{API}/admin/users/{target.id}/impersonate",
        headers={"Authorization": f"Bearer {admin['access_token']}"},
    )
    assert issued.status_code == 200, issued.text
    return issued.json()


async def test_an_impersonation_ends_with_the_administrators_session(client, database) -> None:
    """Keelstone (block B): the token names the administrator's session (``act.sid``); signing that
    session out ends the impersonation at once, the administrator's other sessions do not."""
    target = await _user(database, "ada@example.com")
    await _user(database, "root@example.com", role="admin", is_app_admin=True)
    laptop, phone = (
        await _sign_in(client, "root@example.com"),
        await _sign_in(client, "root@example.com"),
    )
    acting = await _impersonate(client, laptop, target)
    kept = await _impersonate(client, phone, target)
    assert jwt.decode(acting["access_token"], options={"verify_signature": False})["act"]["sid"] == _sid(laptop)
    assert (await _me(client, acting)).status_code == 200

    await client.post(f"{API}/auth/logout", json={"refresh_token": laptop["refresh_token"]})

    assert (await _me(client, acting)).status_code == 401
    assert (await _me(client, kept)).status_code == 200


async def test_an_impersonation_ends_when_the_administrators_refresh_token_is_reused(
    client, database, redis
) -> None:
    target = await _user(database, "ada@example.com")
    await _user(database, "root@example.com", role="admin", is_app_admin=True)
    admin = await _sign_in(client, "root@example.com")
    acting = await _impersonate(client, admin, target)
    renewed = await client.post(f"{API}/auth/refresh", json={"refresh_token": admin["refresh_token"]})
    assert renewed.status_code == 200
    assert (await _me(client, acting)).status_code == 200
    redis.now += 60  # past the grace window of concurrent tabs

    reused = await client.post(f"{API}/auth/refresh", json={"refresh_token": admin["refresh_token"]})

    assert reused.status_code == 401
    assert (await _me(client, acting)).status_code == 401


async def test_an_impersonation_token_naming_no_administrator_session_is_refused(client, database) -> None:
    target = await _user(database, "ada@example.com")
    admin = await _user(database, "root@example.com", role="admin", is_app_admin=True)
    with pytest.raises(ValueError, match="session"):
        create_access_token(target.id, version=target.token_epoch, actor=admin)
    claims = {
        "sub": str(target.id),
        "type": ACCESS,
        "ver": target.token_epoch,
        "act": {"sub": str(admin.id), "ver": admin.token_epoch},
        "exp": 2**31,
    }
    forged = {"access_token": jwt.encode(claims, settings.SECRET_KEY, algorithm=settings.ALGORITHM)}

    assert (await _me(client, forged)).status_code == 401
