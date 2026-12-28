"""A live Redis (or Valkey) for the tests that need one (Keelstone).

The event log of agent turns is tested against a real server: its script, streams and expiries
cannot be faked faithfully. Those tests use ``live_redis()``: without a reachable server they are
skipped locally, while the checks of a generated project in Keelstone's pipeline fail on any skip.
Both pipelines, Keelstone's and the generated project's, run a Valkey service for them.
"""

import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import pytest
import redis.exceptions
from redis import asyncio as aioredis

from app.core.config import settings


def client(*, decode: bool = True) -> aioredis.Redis:
    """A client as the application builds it (decoded responses), or one that returns bytes."""
    return aioredis.from_url(settings.REDIS_URL, decode_responses=decode)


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
async def server_settings(connection: aioredis.Redis, **values: str) -> AsyncGenerator[None]:
    """The server with these settings (``maxmemory_policy`` for ``maxmemory-policy``), set in
    the given order and restored afterwards."""
    names = [name.replace("_", "-") for name in values]
    previous = [config_value(await connection.execute_command("CONFIG", "GET", name), name) for name in names]
    try:
        for name, value in zip(names, values.values(), strict=True):
            await connection.execute_command("CONFIG", "SET", name, value)
        yield
    finally:
        for name, value in zip(names, previous, strict=True):
            await connection.execute_command("CONFIG", "SET", name, value)


@asynccontextmanager
async def full_instance(connection: aioredis.Redis) -> AsyncGenerator[None]:
    """The server at its memory limit, as a full instance with ``noeviction`` behaves: every
    command that needs memory is refused. The limit is restored afterwards."""
    async with server_settings(connection, maxmemory_policy="noeviction", maxmemory="1"):
        yield


def config_value(reply: object, name: str) -> object:
    """The value of a ``CONFIG GET`` reply: a mapping, or the flat list of names and values that
    some releases of redis-py return (5.3.1 does, for the ARQ answer)."""
    if isinstance(reply, dict):
        return reply[name]
    assert isinstance(reply, list | tuple), reply
    return dict(zip(reply[::2], reply[1::2], strict=True))[name]


def namespace() -> uuid.UUID:
    """A fresh organization id, so that tests never share keys."""
    return uuid.uuid4()
