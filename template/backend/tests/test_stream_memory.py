"""The turn worker reads the memory policy of the Redis of the event log at start (Keelstone,
record 0006, Memory): a deployed worker refuses a policy that evicts keys; a missing or
unreadable answer, a server without a limit and a development start only warn."""

import logging
from typing import Any

import pytest
import redis.exceptions

from app.services.stream_memory import REQUIRED_POLICY, StreamMemoryRefused, check_stream_memory
from tests.redis_server import _config_value, live_redis


class FakeRedis:
    def __init__(self, memory: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        self.memory, self.error = memory, error

    async def info(self, section: str) -> dict[str, Any]:
        assert section == "memory"
        if self.error is not None:
            raise self.error
        return self.memory or {}


LIMITED = {"maxmemory": 201326592, "maxmemory_policy": REQUIRED_POLICY}


@pytest.mark.anyio
@pytest.mark.parametrize("deployed", [True, False])
async def test_a_limited_instance_without_eviction_starts_quietly(
    deployed: bool, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        await check_stream_memory(FakeRedis(LIMITED), deployed=deployed)
    assert not caplog.records


@pytest.mark.anyio
async def test_a_deployed_worker_refuses_a_policy_that_evicts() -> None:
    evicting = {**LIMITED, "maxmemory_policy": "allkeys-lru"}
    with pytest.raises(StreamMemoryRefused, match="allkeys-lru") as refused:
        await check_stream_memory(FakeRedis(evicting), deployed=True)
    assert "noeviction" in str(refused.value)
    assert isinstance(refused.value, SystemExit)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("fake", "deployed", "event"),
    [
        (FakeRedis({**LIMITED, "maxmemory_policy": "allkeys-lru"}), False, "stream_memory_evicts"),
        (FakeRedis({"maxmemory": 201326592}), True, "stream_memory_unknown"),
        (FakeRedis(error=redis.exceptions.ResponseError("unknown command")), True, "stream_memory_unknown"),
        (FakeRedis(error=redis.exceptions.ConnectionError("refused")), True, "stream_memory_unknown"),
        (FakeRedis({"maxmemory": 0, "maxmemory_policy": REQUIRED_POLICY}), True, "stream_memory_unlimited"),
    ],
    ids=["development evicts", "no policy field", "INFO refused", "unreachable", "no limit"],
)
async def test_other_answers_only_warn(
    fake: FakeRedis, deployed: bool, event: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        await check_stream_memory(fake, deployed=deployed)
    assert [record.getMessage() for record in caplog.records] == [event]


@pytest.mark.anyio
async def test_the_answer_of_a_live_server_is_read() -> None:
    """The fields that a real server returns: the check passes with the policy of the stacks and
    refuses another one."""
    async with live_redis("stream memory") as connection:
        names = ("maxmemory", "maxmemory-policy")
        previous = [_config_value(await connection.execute_command("CONFIG", "GET", name), name) for name in names]
        try:
            await connection.execute_command("CONFIG", "SET", "maxmemory", "64mb")
            await connection.execute_command("CONFIG", "SET", "maxmemory-policy", REQUIRED_POLICY)
            await check_stream_memory(connection, deployed=True)
            await connection.execute_command("CONFIG", "SET", "maxmemory-policy", "volatile-lru")
            with pytest.raises(StreamMemoryRefused, match="volatile-lru"):
                await check_stream_memory(connection, deployed=True)
        finally:
            for name, value in zip(names, previous, strict=True):
                await connection.execute_command("CONFIG", "SET", name, value)
