"""The memory policy of the Redis that holds the event log of agent turns (Keelstone, record 0006).

Valkey runs with a memory limit and ``noeviction``: a full instance refuses new writes and evicts
nothing, so sessions and rate limit counters are kept and a turn completes without a live view;
its answer is in PostgreSQL. A policy that evicts would drop the keys of running turns, whose
subscribers would then resync, and the sessions and counters of the API with them.

The turn worker reads the effective policy at start (``INFO memory``, which managed services
answer where ``CONFIG GET`` is often disabled). A deployed worker refuses a policy that evicts;
a missing or unreadable answer, a server without a limit and a development start only warn.
"""

import logging
from collections.abc import Awaitable
from typing import Any, Protocol

logger = logging.getLogger(__name__)

# The policy of the Compose stacks, and the one a deployed worker requires.
REQUIRED_POLICY = "noeviction"


class _Info(Protocol):
    """What the check needs of a client: ``INFO <section>`` (redis-py and the tests' fake)."""

    def info(self, section: str) -> Awaitable[Any]: ...


class StreamMemoryRefused(SystemExit):
    """A deployed worker on a Redis that evicts keys. An exit, with the reason."""


async def check_stream_memory(redis: _Info, *, deployed: bool) -> None:
    try:
        memory = await redis.info("memory")
    except Exception as error:
        # The worker starts: its writes to the stream are refused or retried as at any time.
        logger.warning("stream_memory_unknown", extra={"error_type": type(error).__name__})
        return
    policy = memory.get("maxmemory_policy") if isinstance(memory, dict) else None
    if not isinstance(policy, str):
        logger.warning("stream_memory_unknown", extra={"field": "maxmemory_policy"})
        return
    if policy != REQUIRED_POLICY:
        if deployed:
            raise StreamMemoryRefused(
                f"the Redis of the turn events runs with maxmemory-policy {policy}: set "
                f"{REQUIRED_POLICY} (docs/en/concepts/turn-worker.md, Valkey), or a full instance "
                "evicts the keys of running turns, sessions and rate limit counters"
            )
        logger.warning("stream_memory_evicts", extra={"policy": policy})
        return
    limit = memory.get("maxmemory")
    if limit is None:
        logger.warning("stream_memory_unknown", extra={"field": "maxmemory"})
    elif str(limit) == "0":
        # No limit: the instance grows until the host or the container kills it.
        logger.warning("stream_memory_unlimited", extra={"policy": policy})
