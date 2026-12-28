"""The subscriber of a turn's event log (Keelstone, decision record 0006, Delivery).

A transport (the WebSocket, the server-sent events) delivers the events of a turn through
``TurnSubscribers.open`` and maps what it raises; this module knows no transport.

- **Capacity.** One pool per process, created in the lifespan of the API (app/main.py), never at
  import: at most ``AGENT_TURN_SUBSCRIBERS_PER_PROCESS`` subscriptions at once, and a Redis client
  of their own with as many blocking connections, so the blocking reads of subscribers never
  take a connection from the rest of the API. Within it, at most
  ``AGENT_TURN_SUBSCRIBERS_PER_PRINCIPAL`` for one principal (a user, or the lineage of an API
  key), so one client cannot take the capacity of the others. Above either cap a subscription is
  refused at once with ``SubscriptionRefused`` (503 with ``Retry-After``).
- **Authorization.** When the subscription opens, and every ``recheck_seconds`` of the
  transport, two checks: the transport's own (``still_allowed``: the session or the key is in
  force), and the turn row read in a request's session, under row level security
  (``agent_turn_repo.visible``). The policy of turns shows a row only in the active organization,
  to a member in force or a key of its lineage that may read the conversation. At the open a
  turn that does not exist, of another organization or without access, a transport check that
  refuses, and a task with no principal bound (refused before any count) are one
  ``NotFoundError``, the same for each. The row is read again between two
  blocks and every ``RECHECK_EVENTS`` events, so a membership suspended or an access to the
  conversation lost closes the subscription within a block of a quiet turn, and within
  ``RECHECK_EVENTS`` events of a turn that emits without a pause.
- **Keys.** Built from the organization of the row, never from the client.
- **Reading.** ``read_events`` reads the backlog then the live entries. Between two blocks the
  row gives the phase and the last number, and a turn the sweep would end (an expired lease, an
  expired wait, a turn never claimed) is ended here (``end_expired`` of that turn), so a turn
  whose worker is gone ends with its final event; a sweep that fails is tried again at most once
  every ``recheck_seconds``. The read ends after a terminal or wait event.
- **Closing.** A transport may read in one task and close in another: ``aclose`` cancels the
  reader blocked in its read, then closes the read, so its Redis connection goes back to the
  pool; the slot, the count and the close line do not depend on the outcome of ``aclose``.
- **Failures.** A stream server that cannot be read sends ``keelstone.resync``
  (``ResyncReason.UNAVAILABLE``): the client reads the turn from PostgreSQL. A check that fails
  during the read (the database) closes the subscription (``CloseReason.CHECK_UNAVAILABLE``).
- **Log lines.** ``turn_subscription_opened``, ``turn_subscription_closed`` and
  ``turn_subscription_refused`` name the turn, the transport, the reason, the duration and the
  subscribers of the process, never an organization or a user.
"""

import asyncio
import logging
import time
from collections import Counter
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from enum import StrEnum
from typing import Any
from uuid import UUID

import redis.exceptions
from redis import asyncio as aioredis

from app.core.config import settings
from app.core.exceptions import ExternalServiceError, NotFoundError
from app.core.turns import TERMINAL_STATUSES, TurnStatus
from app.db.session import SessionFactory, get_db_context, system_session
from app.db.tenancy import Principal, current_principal
from app.repositories import agent_turn_repo
from app.services.turn_events import (
    SUBSCRIBE_BLOCK_SECONDS,
    Resync,
    ResyncReason,
    StreamEvent,
    TurnKeys,
    TurnPhase,
    TurnView,
    logged_resync,
    read_events,
    turn_keys,
)
from app.services.turns import end_expired

logger = logging.getLogger(__name__)

# The events a subscriber delivers between two reads of the turn row while a turn emits without
# a pause (the row is also read between two blocks): the bound of a revocation mid-stream.
RECHECK_EVENTS = 50

# The phase of a turn a subscriber reads, by its status; a terminal status is ENDED.
_PHASES = {
    TurnStatus.QUEUED: TurnPhase.QUEUED,
    TurnStatus.RUNNING: TurnPhase.ACTIVE,
    TurnStatus.WAITING_FOR_USER: TurnPhase.WAITING,
}


class CloseReason(StrEnum):
    ENDED = "ended"  # after a terminal or wait event, or a turn with nothing more to read
    RESYNC = "resync"  # the client was sent keelstone.resync
    ACCESS_REVOKED = "access_revoked"  # a check found the session, the membership or the access gone
    CHECK_UNAVAILABLE = "check_unavailable"  # a check could not be made during the read
    CLIENT_GONE = "client_gone"  # the transport closed it first


class SubscriptionRefused(ExternalServiceError):
    """The subscribers of this process are at their cap: 503, with ``Retry-After``."""

    RETRY_AFTER_SECONDS = 5

    def __init__(self) -> None:
        super().__init__(
            message="The service is busy right now. Try again in a few seconds.",
            code="TURN_SUBSCRIBERS_FULL",
            headers={"Retry-After": str(self.RETRY_AFTER_SECONDS)},
        )

    @property
    def retry_after(self) -> int:
        return self.RETRY_AFTER_SECONDS


class _Closed(Exception):
    def __init__(self, reason: CloseReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


def _holder(principal: Principal) -> tuple[str, UUID | None]:
    """Whom a subscription counts against: the lineage of an API key, the organization of a
    workload credential (a service without a key), the user of a person."""
    if principal.service:
        if principal.api_key_lineage is not None:
            return ("key", principal.api_key_lineage)
        return ("workload", principal.organization_id)
    return ("user", principal.user_id)


def _sweep_sessions() -> Any:
    return system_session("turn subscription: end an expired turn")


class Subscription:
    """The events of one turn for one client: iterate it for ``StreamEvent`` items and at most
    one ``Resync``, the last. ``reason`` says why it closed, None while it is open."""

    def __init__(
        self,
        subscribers: "TurnSubscribers",
        turn_id: UUID,
        after: int,
        still_allowed: Callable[[], Awaitable[bool]],
        recheck_seconds: float,
    ) -> None:
        self.turn_id = turn_id
        self.reason: CloseReason | None = None
        self._subscribers = subscribers
        self._after = after
        self._still_allowed = still_allowed
        self._recheck_seconds = recheck_seconds
        self._next_check = 0.0
        self._next_sweep = 0.0
        self._unchecked = 0  # events delivered since the row was last read
        self._keys: TurnKeys | None = None
        self._events: AsyncGenerator[StreamEvent | Resync] | None = None
        self._reader: asyncio.Task[Any] | None = None

    def __aiter__(self) -> AsyncIterator[StreamEvent | Resync]:
        return self

    async def __anext__(self) -> StreamEvent | Resync:
        if self._events is None:
            if self._keys is None:
                raise RuntimeError("a subscription is read after its open")
            self._events = self._read(self._keys)
            self._reader = asyncio.current_task()
        return await self._events.__anext__()

    async def open(self) -> None:
        """The checks of the open; the keys from the row. Errors of the checks are raised."""
        row = await self._authorize(guarded=False)
        self._keys = turn_keys(row.organization_id, row.id)

    async def aclose(self) -> None:
        """Close the read; a reader in another task is cancelled and awaited first, since a read
        that is running cannot be closed from outside it."""
        try:
            reader = self._reader
            if reader is not None and reader is not asyncio.current_task() and not reader.done():
                reader.cancel()
                await asyncio.wait([reader])
            if self._events is not None:
                await self._events.aclose()
        finally:
            self.reason = self.reason or CloseReason.CLIENT_GONE

    async def _read(self, keys: TurnKeys) -> AsyncGenerator[StreamEvent | Resync]:
        subscribers = self._subscribers
        events = read_events(subscribers.redis, keys, self._after, self._state, block_seconds=subscribers.block_seconds)
        try:
            async for item in events:
                if isinstance(item, Resync):
                    self.reason = CloseReason.RESYNC
                elif time.monotonic() >= self._next_check:
                    await self._authorize()
                elif self._unchecked >= RECHECK_EVENTS:
                    await self._row()
                self._unchecked += 1
                yield item
        except _Closed as closed:
            self.reason = closed.reason
        except (redis.exceptions.RedisError, OSError):
            self.reason = CloseReason.RESYNC
            yield logged_resync(ResyncReason.UNAVAILABLE, keys)
        finally:
            await events.aclose()
        self.reason = self.reason or CloseReason.ENDED

    async def _state(self) -> TurnView:
        """The row between two blocks; a turn the sweep would end is ended first."""
        row = await (self._authorize() if time.monotonic() >= self._next_check else self._row())
        due = row.expired and TurnStatus(row.status) not in TERMINAL_STATUSES
        if due and time.monotonic() >= self._next_sweep:  # a sweep that failed waits a recheck
            self._next_sweep = time.monotonic() + self._recheck_seconds
            with _checked(self.turn_id):
                subscribers = self._subscribers
                await end_expired(subscribers.system, subscribers.redis, turn_id=row.id)
            row = await self._row()
        return TurnView(_PHASES.get(TurnStatus(row.status), TurnPhase.ENDED), row.last_seq)

    async def _authorize(self, *, guarded: bool = True) -> Any:
        self._next_check = time.monotonic() + self._recheck_seconds
        with _checked(self.turn_id, guarded=guarded):
            allowed = await self._still_allowed()
        if not allowed:
            raise _Closed(CloseReason.ACCESS_REVOKED)
        return await self._row(guarded=guarded)

    async def _row(self, *, guarded: bool = True) -> Any:
        with _checked(self.turn_id, guarded=guarded):
            async with self._subscribers.requests() as db:
                row = await agent_turn_repo.visible(
                    db, self.turn_id, queue_timeout_seconds=settings.AGENT_TURN_QUEUE_TIMEOUT_SECONDS
                )
        if row is None:
            raise _Closed(CloseReason.ACCESS_REVOKED)
        self._unchecked = 0
        return row


@contextmanager
def _checked(turn_id: UUID, *, guarded: bool = True) -> Generator[None]:
    """During the read a check that fails closes the subscription, logged without its error; at
    the open (``guarded`` False) the error is raised to the transport."""
    try:
        yield
    except _Closed:
        raise
    except Exception as error:
        if not guarded:
            raise
        details = {"turn_id": str(turn_id), "error_type": type(error).__name__}
        logger.warning("turn_subscription_check_unavailable", extra=details)
        raise _Closed(CloseReason.CHECK_UNAVAILABLE) from error


def _not_found(turn_id: UUID, transport: str) -> NotFoundError:
    """The one refusal of a turn the principal may not read, logged."""
    refused = {"turn_id": str(turn_id), "transport": transport, "reason": "not_found"}
    logger.info("turn_subscription_refused", extra=refused)
    return NotFoundError(message="Turn not found", details={"turn_id": str(turn_id)})


class TurnSubscribers:
    """The subscriptions of one process: its cap and its Redis client (module docstring)."""

    def __init__(
        self,
        capacity: int | None = None,
        *,
        per_principal: int | None = None,
        url: str | None = None,
        requests: SessionFactory = get_db_context,
        system: SessionFactory = _sweep_sessions,
        block_seconds: float = SUBSCRIBE_BLOCK_SECONDS,
    ) -> None:
        self.capacity = capacity or settings.AGENT_TURN_SUBSCRIBERS_PER_PROCESS
        self.per_principal = per_principal or settings.AGENT_TURN_SUBSCRIBERS_PER_PRINCIPAL
        connections = aioredis.BlockingConnectionPool.from_url(
            url or settings.REDIS_URL, max_connections=self.capacity, decode_responses=True
        )
        self.redis = aioredis.Redis.from_pool(connections)
        self.requests = requests
        self.system = system
        self.block_seconds = block_seconds
        self._slots = asyncio.Semaphore(self.capacity)
        self._active = 0
        self._held: Counter[tuple[str, UUID | None]] = Counter()  # subscriptions of each principal

    async def aclose(self) -> None:
        await self.redis.aclose()

    @asynccontextmanager
    async def open(
        self,
        turn_id: UUID,
        *,
        after: int,
        still_allowed: Callable[[], Awaitable[bool]],
        recheck_seconds: float,
        transport: str,
    ) -> AsyncGenerator[Subscription]:
        """A subscription to ``turn_id`` after number ``after``, for the principal bound in the
        running task. Raises ``SubscriptionRefused`` above the cap of the process or of the
        principal and ``NotFoundError`` for a turn the principal may not read; closed, and its
        slots given back, when the block ends. With no principal bound it fails closed, before
        any count, as a turn it may not read."""
        principal = current_principal()
        if principal is None:
            raise _not_found(turn_id, transport)
        holder = _holder(principal)
        full = "process_capacity" if self._slots.locked() else None
        if full is None and self._held[holder] >= self.per_principal:
            full = "principal_capacity"
        if full is not None:
            logger.warning("turn_subscription_refused", extra={"transport": transport, "reason": full})
            raise SubscriptionRefused()
        await self._slots.acquire()  # free: no wait between the check and the count
        self._held[holder] += 1
        try:
            subscription = Subscription(self, turn_id, after, still_allowed, recheck_seconds)
            try:
                await subscription.open()
            except _Closed:
                raise _not_found(turn_id, transport) from None
            self._active += 1
            started = time.monotonic()
            details: dict[str, Any] = {"turn_id": str(turn_id), "transport": transport}
            logger.info("turn_subscription_opened", extra={**details, "subscribers": self._active})
            try:
                yield subscription
            finally:
                try:
                    await subscription.aclose()
                finally:
                    self._active -= 1
                    closed = {
                        "reason": subscription.reason,
                        "duration_seconds": round(time.monotonic() - started, 3),
                        "subscribers": self._active,
                    }
                    logger.info("turn_subscription_closed", extra={**details, **closed})
        finally:
            self._slots.release()
            self._held[holder] -= 1
            if not self._held[holder]:
                del self._held[holder]
