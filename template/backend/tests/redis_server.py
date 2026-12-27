"""A live Redis (or Valkey) for the tests that need one (Keelstone).

The event log of agent turns is tested against a real server: its script, streams and expiries
cannot be faked faithfully. Those tests call ``require_redis()``: without a reachable server they
are skipped locally, while the template's end-to-end suite fails on any skip, so CI always runs
them.
"""

import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import pytest
import redis.exceptions
from redis import asyncio as aioredis

from app.core.config import settings


def client() -> aioredis.Redis:
    """A client as the application builds it (decoded responses)."""
    return aioredis.from_url(settings.REDIS_URL, decode_responses=True)


async def reachable() -> bool:
    connection = client()
    try:
        await connection.ping()
    except (OSError, redis.exceptions.RedisError):
        return False
    finally:
        await connection.aclose()
    return True


@asynccontextmanager
async def live_redis(what: str) -> AsyncGenerator[aioredis.Redis]:
    """A connected client, or a skip when no server is reachable. The keys a test writes are
    under a random namespace (``namespace()``), and the test deletes them."""
    if not await reachable():
        pytest.skip(f"No live Redis for the {what} tests")
    connection = client()
    try:
        yield connection
    finally:
        await connection.aclose()


@asynccontextmanager
async def full_instance(connection: aioredis.Redis) -> AsyncGenerator[None]:
    """The server at its memory limit, as a full instance with ``noeviction`` behaves: every
    command that needs memory is refused. The limit is restored afterwards."""
    names = ("maxmemory", "maxmemory-policy")
    previous = [(await connection.execute_command("CONFIG", "GET", name))[name] for name in names]
    await connection.execute_command("CONFIG", "SET", "maxmemory-policy", "noeviction")
    await connection.execute_command("CONFIG", "SET", "maxmemory", "1")
    try:
        yield
    finally:
        for name, value in zip(names, previous, strict=True):
            await connection.execute_command("CONFIG", "SET", name, value)


def namespace() -> uuid.UUID:
    """A fresh organization id, so that tests never share keys."""
    return uuid.uuid4()
