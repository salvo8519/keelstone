"""The session registry against a real database (Keelstone, block B; decision record 0001).

Every sign-in is a row of ``user_sessions``. A refresh is refused when the row is ended, past its
absolute lifetime or idle past its idle lifetime, whatever Redis remembers. Time passes by moving
a session's timestamps back, as the database would see them after that time.
"""

from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import jwt
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.api.deps import get_redis
from app.core.config import settings
from app.core.revoked_tokens import SESSION_PREFIX
from app.core.security import get_password_hash
from app.db.models.session import USER_AGENT_LENGTH
from app.db.models.user import User
from app.main import app
from app.repositories import user_repo
from app.services.organization import OrganizationService
from app.services.session import ip_prefix
from tests.fakes import DownRedis, MemoryRedis
from tests.postgres import SegregatedDatabase, require_postgres, segregated_database, serving

pytestmark = pytest.mark.anyio

API = settings.API_V1_STR
PASSWORD = "registry-password-1"
IDLE = timedelta(minutes=settings.REFRESH_TOKEN_EXPIRE_MINUTES)
ABSOLUTE = timedelta(minutes=settings.SESSION_ABSOLUTE_LIFETIME_MINUTES)


@pytest.fixture
async def database() -> AsyncIterator[SegregatedDatabase]:
    await require_postgres("session registry")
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


async def _user(database: SegregatedDatabase, email: str) -> User:
    async with database.system() as db:
        user = await user_repo.create(db, email=email, hashed_password=get_password_hash(PASSWORD))
        await OrganizationService(db).create_personal_org(user.id, email)
        await db.commit()
        return user


async def _sign_in(client: AsyncClient, email: str, user_agent: str = "test-agent") -> dict[str, str]:
    response = await client.post(
        f"{API}/auth/login",
        data={"username": email, "password": PASSWORD},
        headers={"User-Agent": user_agent},
    )
    assert response.status_code == 200, response.text
    client.cookies.clear()
    return response.json()


async def _refresh(client: AsyncClient, tokens: dict[str, str]) -> Any:
    return await client.post(f"{API}/auth/refresh", json={"refresh_token": tokens["refresh_token"]})


def _sid(tokens: dict[str, str]) -> str:
    return jwt.decode(tokens["refresh_token"], options={"verify_signature": False})["sid"]


async def _age(database: SegregatedDatabase, tokens: dict[str, str], by: timedelta) -> None:
    """Let ``by`` pass for the session of ``tokens``."""
    async with database.system() as db:
        await db.execute(
            text(
                "UPDATE user_sessions SET created_at = created_at - CAST(:by AS interval),"
                " last_seen_at = last_seen_at - CAST(:by AS interval), expires_at = expires_at - CAST(:by AS interval),"
                " idle_expires_at = idle_expires_at - CAST(:by AS interval) WHERE id = :sid"
            ),
            {"by": by, "sid": _sid(tokens)},
        )
        await db.commit()


async def _row(database: SegregatedDatabase, tokens: dict[str, str]) -> Any:
    async with database.system() as db:
        return (
            await db.execute(text("SELECT * FROM user_sessions WHERE id = :sid"), {"sid": _sid(tokens)})
        ).one()


async def test_a_session_past_its_absolute_lifetime_is_refused_even_if_renewed_regularly(
    client, database
) -> None:
    await _user(database, "ada@example.com")
    tokens = await _sign_in(client, "ada@example.com")
    step, elapsed = IDLE / 2, timedelta(0)
    while elapsed + step < ABSOLUTE:
        await _age(database, tokens, step)
        elapsed += step
        renewed = await _refresh(client, tokens)
        assert renewed.status_code == 200, (elapsed, renewed.text)
        tokens = renewed.json()
        # The refresh token never outlives the session.
        expires = jwt.decode(tokens["refresh_token"], options={"verify_signature": False})["exp"]
        assert expires <= (await _row(database, tokens)).expires_at.timestamp() + 1

    await _age(database, tokens, ABSOLUTE - elapsed)

    assert (await _refresh(client, tokens)).status_code == 401


async def test_a_session_idle_past_its_idle_lifetime_is_refused(client, database) -> None:
    await _user(database, "ada@example.com")
    used, idle = await _sign_in(client, "ada@example.com"), await _sign_in(client, "ada@example.com")
    await _age(database, used, IDLE - timedelta(minutes=1))
    await _age(database, idle, IDLE + timedelta(minutes=1))

    assert (await _refresh(client, used)).status_code == 200
    assert (await _refresh(client, idle)).status_code == 401


async def test_an_ended_session_stays_ended_when_redis_loses_its_keys(client, database, redis) -> None:
    await _user(database, "ada@example.com")
    tokens = await _sign_in(client, "ada@example.com")
    assert (await client.post(f"{API}/auth/logout", json={"refresh_token": tokens["refresh_token"]})).status_code == 204
    assert (await _row(database, tokens)).revoked_at is not None

    redis.values.clear()  # a restart of Redis without persistence

    assert (await _refresh(client, tokens)).status_code == 401
    assert await redis.exists(SESSION_PREFIX + _sid(tokens)), "the refusal refills the cache"


async def test_a_sign_out_while_redis_is_down_is_recorded(client, database, redis) -> None:
    await _user(database, "ada@example.com")
    tokens = await _sign_in(client, "ada@example.com")

    app.dependency_overrides[get_redis] = DownRedis
    signed_out = await client.post(f"{API}/auth/logout", json={"refresh_token": tokens["refresh_token"]})
    app.dependency_overrides[get_redis] = lambda: redis

    assert signed_out.status_code == 204, signed_out.text
    assert (await _refresh(client, tokens)).status_code == 401


async def test_a_user_lists_their_devices_and_signs_one_out(client, database) -> None:
    await _user(database, "ada@example.com")
    await _user(database, "bob@example.com")
    laptop = await _sign_in(client, "ada@example.com", "laptop")
    phone = await _sign_in(client, "ada@example.com", "phone")
    bob = await _sign_in(client, "bob@example.com")
    headers = {"Authorization": f"Bearer {laptop['access_token']}"}

    listed = (await client.get(f"{API}/sessions", headers=headers)).json()
    assert listed["total"] == 2
    assert {(s["user_agent"], s["is_current"]) for s in listed["sessions"]} == {("laptop", True), ("phone", False)}

    assert (await client.delete(f"{API}/sessions/{_sid(phone)}", headers=headers)).status_code == 204
    assert (await client.delete(f"{API}/sessions/{_sid(phone)}", headers=headers)).status_code == 404
    # Another user's session is not found, and stays in force.
    assert (await client.delete(f"{API}/sessions/{_sid(bob)}", headers=headers)).status_code == 404
    assert (await _refresh(client, phone)).status_code == 401
    assert (await _refresh(client, bob)).status_code == 200
    ended = await _row(database, phone)
    assert ended.revoked_by == (await _row(database, laptop)).user_id
    remaining = (await client.get(f"{API}/sessions", headers=headers)).json()["sessions"]
    assert [s["id"] for s in remaining] == [_sid(laptop)]


async def test_raising_the_session_version_ends_every_row(client, database) -> None:
    await _user(database, "ada@example.com")
    first, second = await _sign_in(client, "ada@example.com"), await _sign_in(client, "ada@example.com")

    ended = await client.post(f"{API}/auth/logout-all", headers={"Authorization": f"Bearer {first['access_token']}"})

    assert ended.status_code == 204
    for tokens in (first, second):
        row = await _row(database, tokens)
        assert row.revoked_at is not None and row.revoked_by == row.user_id


async def test_a_session_keeps_the_organization_and_a_truncated_address(client, database) -> None:
    user = await _user(database, "ada@example.com")
    row = await _row(database, await _sign_in(client, "ada@example.com", "x" * (USER_AGENT_LENGTH + 1)))
    async with database.system() as db:
        personal = await db.scalar(
            text("SELECT organization_id FROM organization_members WHERE user_id = :u"), {"u": user.id}
        )
    assert row.organization_id == personal
    assert len(row.user_agent) == USER_AGENT_LENGTH
    assert str(ip_prefix("203.0.113.77")) == "203.0.113.0/24"
    assert str(ip_prefix("::ffff:203.0.113.77")) == "203.0.113.0/24"
    assert str(ip_prefix("2001:db8:1234:5678::1")) == "2001:db8:1234::/48"
    assert ip_prefix("testclient") is None
