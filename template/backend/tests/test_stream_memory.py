"""The turn worker reads the memory policy of the Redis of the event log at start (Keelstone,
record 0006, Memory): a deployed worker refuses a policy that evicts keys and a server without a
limit; a missing or unreadable answer and a development start only warn."""

import logging
from typing import Any

import pytest
import redis.exceptions

from app.core.config import settings
from app.services.stream_memory import REQUIRED_POLICY, StreamMemoryRefused, check_stream_memory
from app.worker import turn_worker
from tests.redis_server import live_redis, server_settings


class FakeRedis:
    def __init__(self, memory: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        self.memory, self.error = memory, error
        self.closed = False

    async def info(self, section: str) -> dict[str, Any]:
        assert section == "memory"
        if self.error is not None:
            raise self.error
        return self.memory or {}

    async def aclose(self) -> None:
        self.closed = True


LIMITED = {"maxmemory": 201326592, "maxmemory_policy": REQUIRED_POLICY}
EVICTING = {**LIMITED, "maxmemory_policy": "allkeys-lru"}
UNLIMITED = {**LIMITED, "maxmemory": 0}


@pytest.mark.anyio
@pytest.mark.parametrize("deployed", [True, False])
async def test_a_limited_instance_without_eviction_starts_quietly(
    deployed: bool, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        await check_stream_memory(FakeRedis(LIMITED), deployed=deployed)
    assert not caplog.records


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("fake", "reason"),
    [
        (FakeRedis(EVICTING), "allkeys-lru"),
        (FakeRedis(UNLIMITED), "maxmemory 0"),
        (FakeRedis(error=redis.exceptions.AuthenticationError("invalid password")), "AuthenticationError"),
        (FakeRedis(error=redis.exceptions.ConnectionError("refused")), "ConnectionError"),
    ],
    ids=["evicts", "no limit", "wrong password", "refused connection"],
)
async def test_a_deployed_worker_refuses_eviction_no_limit_and_no_access(
    fake: FakeRedis, reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR), pytest.raises(StreamMemoryRefused, match=reason) as refused:
        await check_stream_memory(fake, deployed=True)
    assert isinstance(refused.value, SystemExit)
    assert [record.getMessage() for record in caplog.records] == ["stream_memory_refused"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("fake", "deployed", "event"),
    [
        (FakeRedis(EVICTING), False, "stream_memory_evicts"),
        (FakeRedis(UNLIMITED), False, "stream_memory_unlimited"),
        (FakeRedis({"maxmemory": 201326592}), True, "stream_memory_unknown"),
        (FakeRedis({"maxmemory_policy": REQUIRED_POLICY}), True, "stream_memory_unknown"),
        (FakeRedis(error=redis.exceptions.ResponseError("unknown command")), True, "stream_memory_unknown"),
        (FakeRedis(error=redis.exceptions.TimeoutError("timeout")), True, "stream_memory_unknown"),
        (FakeRedis(error=redis.exceptions.AuthenticationError("invalid password")), False, "stream_memory_unreachable"),
    ],
    ids=["development evicts", "development no limit", "no policy", "no limit field", "INFO refused", "timeout", "development wrong password"],
)
async def test_other_answers_only_warn(
    fake: FakeRedis, deployed: bool, event: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        await check_stream_memory(fake, deployed=deployed)
    assert [record.getMessage() for record in caplog.records] == [event]


class Reached(Exception):
    """The worker went past the check and opened its sessions."""


@pytest.fixture
def worker_process(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    """``serve`` as the process runs it, with a Redis that evicts, no database and no telemetry:
    reaching the worker's sessions raises ``Reached``."""
    fake = FakeRedis(EVICTING)
    monkeypatch.setattr(settings, "APP_PROCESS", "turn_worker")
    monkeypatch.setattr(turn_worker.aioredis, "from_url", lambda *_, **__: fake)

    async def nothing() -> None:
        return None

    def opened() -> None:
        raise Reached

    monkeypatch.setattr(turn_worker, "ensure_migrated", nothing)
    monkeypatch.setattr(turn_worker, "close_db", nothing)
    monkeypatch.setattr(turn_worker, "setup_worker", lambda: None)
    monkeypatch.setattr(turn_worker, "shutdown_worker", lambda: None)
    monkeypatch.setattr(turn_worker, "worker_sessions", opened)
    return fake


@pytest.mark.anyio
async def test_a_deployed_worker_process_stops_before_its_sessions(
    worker_process: FakeRedis, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    with pytest.raises(StreamMemoryRefused, match="allkeys-lru"):
        await turn_worker.serve()
    assert worker_process.closed


@pytest.mark.anyio
async def test_a_development_worker_process_warns_and_goes_on(
    worker_process: FakeRedis, caplog: pytest.LogCaptureFixture
) -> None:
    assert settings.ENVIRONMENT not in ("staging", "production")
    with caplog.at_level(logging.WARNING), pytest.raises(Reached):
        await turn_worker.serve()
    assert "stream_memory_evicts" in [record.getMessage() for record in caplog.records]


@pytest.mark.anyio
async def test_the_answer_of_a_live_server_is_read() -> None:
    """The fields that a real server returns: the check passes with the settings of the stacks
    and refuses another policy and no limit."""
    async with live_redis("stream memory") as connection:
        async with server_settings(connection, maxmemory="64mb", maxmemory_policy=REQUIRED_POLICY):
            await check_stream_memory(connection, deployed=True)
        async with server_settings(connection, maxmemory="64mb", maxmemory_policy="volatile-lru"):
            with pytest.raises(StreamMemoryRefused, match="volatile-lru"):
                await check_stream_memory(connection, deployed=True)
        async with server_settings(connection, maxmemory="0", maxmemory_policy=REQUIRED_POLICY):
            with pytest.raises(StreamMemoryRefused, match="maxmemory 0"):
                await check_stream_memory(connection, deployed=True)


@pytest.mark.anyio
async def test_a_wrong_password_on_a_live_server_is_refused_when_deployed() -> None:
    """The error a real client raises for a wrong password stops a deployed worker. The server
    gets a password of its own for a moment, whatever it runs with (CI's has none): a server
    without one accepts any password. It changes the shared server, so it runs serially."""
    import secrets

    from redis import asyncio as aioredis

    async with live_redis("stream memory") as connection, server_settings(connection, requirepass=secrets.token_hex(16)):
        kwargs = connection.connection_pool.connection_kwargs
        wrong = aioredis.from_url(f"redis://:wrong-password@{kwargs['host']}:{kwargs['port']}/0")
        try:
            with pytest.raises(StreamMemoryRefused, match="AuthenticationError"):
                await check_stream_memory(wrong, deployed=True)
        finally:
            await wrong.aclose()
