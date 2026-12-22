"""Access tokens stop when their session ends, against a real database (Keelstone, block B).

Every authenticated request checks the session of its access token (``sid``) against the cache of
ended sessions in Redis, in one round trip, so a sign-out, a device sign-out and a detected reuse
take effect at once instead of when the access token expires. A password change, a deactivation
and a sign-out from every device raise the session version, which the request reads with the user
(tests/test_session_revocation_postgres.py). When Redis does not answer the request is refused
with 503, not 401, so the browser keeps its session; when Redis has lost its keys the table
decides and the cache is filled again.
"""

from collections.abc import AsyncIterator
from typing import Any

import jwt
import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_redis
from app.core.config import settings
from app.core.revoked_tokens import LOADED_KEY, SESSION_PREFIX
from app.core.security import create_access_token, get_password_hash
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


class CountingRedis(MemoryRedis):
    """A ``MemoryRedis`` that counts the round trips of each request."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[str] = []

    async def get_many(self, *keys: str) -> list[str | None]:
        self.calls.append("get_many")
        return await super().get_many(*keys)

    async def exists(self, key: str) -> bool:
        self.calls.append("exists")
        return await super().exists(key)


@pytest.fixture
async def database() -> AsyncIterator[SegregatedDatabase]:
    await require_postgres("access revocation")
    async with segregated_database() as database:
        yield database


@pytest.fixture
def redis() -> CountingRedis:
    return CountingRedis()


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


async def _me(client: AsyncClient, tokens: dict[str, str], **headers: str) -> Any:
    return await client.get(
        f"{API}/auth/me", headers={"Authorization": f"Bearer {tokens['access_token']}", **headers}
    )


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


async def test_a_request_is_refused_with_503_when_redis_does_not_answer(client, database) -> None:
    await _user(database, "ada@example.com")
    tokens = await _sign_in(client, "ada@example.com")
    app.dependency_overrides[get_redis] = DownRedis

    refused = await _me(client, tokens, **{"Accept-Language": "it"})

    # Not 401: the frontend signs out only on 401, so the browser keeps its session.
    assert refused.status_code == 503, refused.text
    assert refused.json()["code"] == "SESSION_STORE_UNAVAILABLE"
    assert refused.headers["Retry-After"]
    assert refused.json()["detail"].startswith("Al momento")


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
    # The table filled the cache again: the next requests need Redis alone.
    assert SESSION_PREFIX + _sid(ended) in redis.values
    assert LOADED_KEY in redis.values


async def test_an_authenticated_request_costs_one_round_trip_to_redis(
    client, database, redis
) -> None:
    await _user(database, "ada@example.com")
    tokens = await _sign_in(client, "ada@example.com")
    await _me(client, tokens)  # the first request after a start may fill the cache
    redis.calls.clear()

    assert (await _me(client, tokens)).status_code == 200

    assert redis.calls == ["get_many"]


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
