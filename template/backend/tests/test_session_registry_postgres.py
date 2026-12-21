"""The session registry against a real database (Keelstone, block B; decision record 0001).

Every sign-in is a row of ``user_sessions``. A refresh is refused when the row is ended, past its
absolute lifetime or idle past its idle lifetime, whatever Redis remembers. Time passes by moving
a session's timestamps back, as the database would see them after that time.
"""

import asyncio
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import timedelta
from typing import Any

import jwt
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.api.deps import get_redis
from app.core.config import settings
from app.core.revoked_tokens import REUSE_GRACE, SESSION_PREFIX
from app.core.security import get_password_hash
from app.db.models.session import USER_AGENT_LENGTH
from app.db.models.user import User
from app.main import app
from app.repositories import user_repo
from app.services.organization import OrganizationService
from app.services.session import SESSION_ENDED, SESSION_STARTED, ip_prefix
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


async def _user(database: SegregatedDatabase, email: str, **fields: Any) -> User:
    async with database.system() as db:
        user = await user_repo.create(db, email=email, hashed_password=get_password_hash(PASSWORD), **fields)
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
                " idle_expires_at = idle_expires_at - CAST(:by AS interval),"
                " rotated_at = rotated_at - CAST(:by AS interval) WHERE id = :sid"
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
        # Neither token outlives the session.
        end = (await _row(database, tokens)).expires_at.timestamp() + 1
        for kind in ("access_token", "refresh_token"):
            assert jwt.decode(tokens[kind], options={"verify_signature": False})["exp"] <= end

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
    # 6to4 and Teredo carry an IPv4 address: its /24 is kept, not a /48 that holds all of it.
    assert str(ip_prefix("2002:cb00:714d::1")) == "203.0.113.0/24"
    assert str(ip_prefix("2001:0:4136:e378:8000:63bf:34ff:8cb2")) == "203.0.115.0/24"
    assert ip_prefix("testclient") is None


async def _audit(database: SegregatedDatabase, action: str) -> list[Any]:
    async with database.system() as db:
        return list(
            (
                await db.execute(
                    text("SELECT actor_user_id, target_id, details FROM app_admin_audit_logs WHERE action = :a"),
                    {"a": action},
                )
            ).all()
        )


async def test_a_reuse_redis_has_forgotten_ends_the_session(client, database, redis) -> None:
    """The row names the generation of the session's tokens: a token of an older generation,
    presented after the grace window and a restart of Redis, is still a reuse; the session ends,
    the legitimate token with it, and the system is recorded as the actor."""
    user = await _user(database, "ada@example.com")
    first = await _sign_in(client, "ada@example.com")
    second = (await _refresh(client, first)).json()
    await _age(database, second, REUSE_GRACE + timedelta(seconds=1))
    redis.values.clear()

    assert (await _refresh(client, first)).status_code == 401
    assert (await _row(database, second)).revoked_at is not None
    assert (await _refresh(client, second)).status_code == 401
    [(actor, target, details)] = await _audit(database, SESSION_ENDED)
    assert (actor, target) == (None, _sid(second))
    assert details["reason"] == "refresh_token_reused" and details["user_id"] == str(user.id)


async def _concurrent_renewals(client: AsyncClient, tokens: dict[str, str], count: int) -> list[int]:
    """``count`` renewals of the same token at once, as tabs whose access tokens expired
    together; bounded, so that a wait between them fails the test instead of hanging it."""
    renewals = [_refresh(client, tokens) for _ in range(count)]
    responses = await asyncio.wait_for(asyncio.gather(*renewals), timeout=30)
    return [response.status_code for response in responses]


@pytest.mark.parametrize("tabs", [3, 10])
async def test_tabs_renewing_the_same_token_at_once_all_keep_the_session(client, database, tabs: int) -> None:
    await _user(database, "ada@example.com")
    first = await _sign_in(client, "ada@example.com")

    assert await _concurrent_renewals(client, first, tabs) == [200] * tabs
    assert (await _row(database, first)).revoked_at is None
    assert (await _row(database, first)).token_generation == 1


async def test_a_reuse_during_concurrent_renewals_ends_the_session_without_waiting(client, database, redis) -> None:
    """Renewals of the current token and replays of a stolen older one, all at once: a replay
    refused while another renewal holds the row ends the session in its own transaction, never
    in a second one that would wait for it; every request completes, none with a server error."""
    await _user(database, "ada@example.com")
    stolen = await _sign_in(client, "ada@example.com")
    current = (await _refresh(client, stolen)).json()
    await _age(database, current, REUSE_GRACE + timedelta(seconds=1))
    redis.values.clear()

    requests = [_refresh(client, token) for token in (current, stolen) * 5]
    statuses = [r.status_code for r in await asyncio.wait_for(asyncio.gather(*requests), timeout=30)]

    assert set(statuses) <= {200, 401} and 401 in statuses, statuses
    assert (await _row(database, current)).revoked_at is not None


async def test_a_renewal_refused_after_waiting_for_another_one_ends_the_session_at_once(client, database) -> None:
    """A renewal waits for the row another transaction is renewing; when that one commits a
    generation the waiting token does not belong to, the refusal ends the session in its own
    transaction (a second one would wait for the row it still holds) and answers 401 at once."""
    await _user(database, "ada@example.com")
    tokens = await _sign_in(client, "ada@example.com")
    async with database.system() as other:
        # Another renewal, not committed yet, whose window has already passed.
        await other.execute(
            text(
                "UPDATE user_sessions SET token_generation = token_generation + 1,"
                " rotated_at = now() - CAST(:old AS interval) WHERE id = :sid"
            ),
            {"old": REUSE_GRACE * 2, "sid": _sid(tokens)},
        )
        waiting = asyncio.create_task(_refresh(client, tokens))
        await asyncio.sleep(1)
        assert not waiting.done(), "the renewal waits for the row"
        await other.commit()

    refused = await asyncio.wait_for(waiting, timeout=settings.DB_LOCK_TIMEOUT_MS / 2000)

    assert refused.status_code == 401, refused.text
    assert (await _row(database, tokens)).revoked_at is not None


async def test_any_sibling_token_of_the_window_renews_whatever_order_the_tabs_stored(
    client, database, redis
) -> None:
    """Three tabs renewed one after the other within the window, Redis forgotten in between:
    each sibling token renews, the first stored as well as the last."""
    await _user(database, "ada@example.com")
    first = await _sign_in(client, "ada@example.com")
    siblings = []
    for _ in range(3):
        renewed = await _refresh(client, first)
        assert renewed.status_code == 200, renewed.text
        siblings.append(renewed.json())
        redis.values.clear()

    for sibling in reversed(siblings):
        assert (await _refresh(client, sibling)).status_code == 200
    assert (await _row(database, first)).revoked_at is None


async def test_a_stolen_older_token_ends_the_session_outside_the_window(client, database, redis) -> None:
    await _user(database, "ada@example.com")
    stolen = await _sign_in(client, "ada@example.com")
    current = (await _refresh(client, stolen)).json()
    await _age(database, current, REUSE_GRACE + timedelta(seconds=1))
    current = (await _refresh(client, current)).json()
    redis.values.clear()

    assert (await _refresh(client, stolen)).status_code == 401
    assert (await _row(database, current)).revoked_at is not None
    assert (await _refresh(client, current)).status_code == 401


async def test_an_open_chat_stops_when_its_device_is_signed_out_or_its_token_expires(client, database) -> None:
    from app.api.deps import session_still_current
    from app.core.security import ACCESS, read_session_token

    user = await _user(database, "ada@example.com")
    laptop, phone = await _sign_in(client, "ada@example.com"), await _sign_in(client, "ada@example.com")
    claims = read_session_token(phone["access_token"], ACCESS)
    assert claims is not None and await session_still_current(user, user.token_epoch, claims)

    expired = replace(claims, expires_at=int(time.time()) - 1)
    assert not await session_still_current(user, user.token_epoch, expired)

    headers = {"Authorization": f"Bearer {laptop['access_token']}"}
    assert (await client.delete(f"{API}/sessions/{_sid(phone)}", headers=headers)).status_code == 204
    assert not await session_still_current(user, user.token_epoch, claims)


async def test_sign_ins_and_ends_are_audited(client, database) -> None:
    user = await _user(database, "ada@example.com")
    laptop, phone = await _sign_in(client, "ada@example.com"), await _sign_in(client, "ada@example.com")
    headers = {"Authorization": f"Bearer {laptop['access_token']}"}
    await client.delete(f"{API}/sessions/{_sid(phone)}", headers=headers)
    await client.post(f"{API}/auth/logout", json={"refresh_token": laptop["refresh_token"]})

    started = await _audit(database, SESSION_STARTED)
    ended = await _audit(database, SESSION_ENDED)
    assert {(actor, target) for actor, target, _ in started} == {(user.id, _sid(laptop)), (user.id, _sid(phone))}
    assert {(target, details["reason"]) for _, target, details in ended} == {
        (_sid(phone), "device_sign_out"),
        (_sid(laptop), "sign_out"),
    }


async def test_an_administrator_acting_as_the_user_cannot_sign_devices_out(client, database) -> None:
    target = await _user(database, "ada@example.com")
    await _user(database, "root@example.com", role="admin", is_app_admin=True)
    device = await _sign_in(client, "ada@example.com")
    admin = await _sign_in(client, "root@example.com")
    issued = await client.post(
        f"{API}/admin/users/{target.id}/impersonate", headers={"Authorization": f"Bearer {admin['access_token']}"}
    )
    acting = {"Authorization": f"Bearer {issued.json()['access_token']}"}

    refused = await client.delete(f"{API}/sessions/{_sid(device)}", headers=acting)

    assert refused.status_code == 403, refused.text
    assert (await _row(database, device)).revoked_at is None
