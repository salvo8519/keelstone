"""The turn worker: one asyncio process that runs durable agent turns (Keelstone, record 0006).

    python -m app.worker.turn_worker

It is independent of the task backend (Taskiq, Celery, ARQ) and started as its own service.

- **Claim.** It claims queued turns from PostgreSQL (``agent_turn_repo.claim``), woken by
  ``LISTEN`` on ``TURN_NOTIFY_CHANNEL`` and by a poll every second: the poll alone is enough,
  with up to one second of delay (``LISTEN`` does not work behind PgBouncer in transaction mode).
  It runs ``AGENT_TURN_WORKER_CONCURRENCY`` turns at once at most.
- **A turn** runs in its own asyncio task, which binds the principal of its row, read again at
  every claim, so its sessions are under the row level security of a request and two turns never
  share a principal. It holds a lease, renewed every ``TURN_LEASE_RENEW_SECONDS`` while the
  segment is within its budget; the renewal also reads the stop flag. Every write names the attempt of the claim: one that changes no row
  means the turn belongs to someone else, and the worker stops and writes nothing more.
- **A segment** is one AG-UI run, whose id is derived from the turn and the segment
  (``segment_run_id``), so a continuation names the run before it (``parentRunId``). Its events
  carry the turn and the segment in their metadata. It runs with the options stored at
  admission (``TurnOptions``), under a span that continues the trace of the request.
- **The answer** is what the segment streamed (``Transcript``): text, thinking and tool calls,
  stored as one message, complete or incomplete. Once the segment has ended nothing more
  enters the answer or the stream, so an agent left behind cannot make them differ.
- **Usage.** The model calls of a segment are metered under the turn id
  (app/services/usage_metering.py) and written before the terminal write; the metering then
  closes, so an agent left behind writes no second row for a call already recorded.
- **The end** is the terminal write of app/services/turns.py. The running time of a turn is
  bounded by ``AGENT_TURN_TIME_BUDGET_SECONDS``, summed over its segments: at the budget the run
  is cancelled and the turn ends, also when the agent ignores its cancellation. Such an agent
  keeps its slot of the process until it ends, and loses its principal and the connections of
  its segment: the stream and the application login take nothing more from it. Code that opens
  a database connection of its own, with credentials of its own, is outside this guarantee.
- **The sweep** (``end_expired``) runs every ``TURN_SWEEP_SECONDS``. A claimed turn is never run
  again: a worker that dies leaves a lease that expires, and the sweep ends the turn.
- **Shutdown.** A termination signal stops the claims; the turns that run finish.

The agent of the process is the project's (``app/agents/turn_agent.py``): its framework once
that framework's slice of block F is merged, ``no_agent`` until then. Logs and spans carry the
turn, the attempt, the segment and codes, never content.
"""

import asyncio
import contextvars
import logging
import os
import signal
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, aclosing, asynccontextmanager, suppress
from dataclasses import dataclass, field
from functools import partial
from typing import Any
from uuid import UUID

import asyncpg
from ag_ui.core import BaseEvent, RunStartedEvent
from pydantic import ValidationError
from redis import asyncio as aioredis
from sqlalchemy import Row
from sqlalchemy.event import listen
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import telemetry_context
from app.core.config import DEPLOYED_ENVIRONMENTS, require_process, settings
from app.core.turns import (
    TURN_CANCEL_GRACE_SECONDS,
    TURN_LEASE_RENEW_SECONDS,
    TURN_LEASE_SECONDS,
    TURN_LISTEN_RETRY_SECONDS,
    TURN_NOTIFY_CHANNEL,
    TURN_POLL_SECONDS,
    TURN_REDIS_TIMEOUT_SECONDS,
    TURN_SWEEP_SECONDS,
    TurnErrorCode,
    TurnOptions,
    TurnStatus,
    segment_run_id,
)
from app.db.migration_state import ensure_migrated
from app.db.session import (
    SessionFactory,
    application_dsn,
    close_db,
    declare_home_loop,
    get_db_context,
    system_session,
    worker_sessions,
)
from app.db.tenancy import forget_principal
from app.repositories import agent_turn_repo
from app.services import usage_metering
from app.services.stream_memory import check_stream_memory
from app.services.turn_events import Transcript, TurnEventWriter, WriteRefusal
from app.services.turns import bind_turn_principal, end_expired, end_turn
from app.worker.telemetry import setup_worker, shutdown_worker

logger = logging.getLogger(__name__)

# How a segment ends: the status and its error code.
Ending = tuple[TurnStatus, TurnErrorCode | None]
# What a session of a segment that has ended answers.
SEGMENT_ENDED = "the segment of this turn has ended"


class SegmentSessions:
    """The sessions of the application login an agent works with during one segment. When the
    segment ends (``close``) the connections of those still open are invalidated, which rolls
    their transactions back whatever way a commit would take; from then on a new session is
    refused, and one still open refuses to begin a transaction, to flush and to commit. An agent
    that outlives its segment writes nothing through them."""

    # The session events refused once the segment has ended.
    REFUSED = ("after_begin", "before_flush", "before_commit")

    def __init__(self, factory: SessionFactory) -> None:
        self._factory = factory
        self._closed = False
        self._open_sessions: set[AsyncSession] = set()

    async def close(self) -> None:
        self._closed = True
        for session in list(self._open_sessions):
            with suppress(Exception):  # a connection already gone is what is wanted
                await session.invalidate()

    def _refuse_once_closed(self, *_: Any) -> None:
        if self._closed:
            raise RuntimeError(SEGMENT_ENDED)

    def __call__(self) -> AbstractAsyncContextManager[AsyncSession]:
        return self._open()

    @asynccontextmanager
    async def _open(self) -> AsyncGenerator[AsyncSession]:
        self._refuse_once_closed()
        async with self._factory() as session:
            for name in self.REFUSED:
                listen(session.sync_session, name, self._refuse_once_closed)
            self._open_sessions.add(session)
            try:
                yield session
            finally:
                self._open_sessions.discard(session)


@dataclass(frozen=True)
class TurnContext:
    """What an agent receives to run one segment of a turn."""

    id: UUID
    organization_id: UUID
    conversation_id: UUID
    segment: int
    budget_seconds: float  # what is left of the turn's time budget
    sessions: SessionFactory  # of the application login, as the principal of the turn, for this segment
    options: TurnOptions = field(default_factory=TurnOptions)  # what the turn was admitted with
    # The agent tells the worker the model it ran, stored on the message of the turn.
    ran_model: Callable[[str], None] = field(default=lambda name: None, repr=False, compare=False)

    @property
    def run_id(self) -> str:
        """The AG-UI run of this segment."""
        return segment_run_id(self.id, self.segment)

    def run_started(self) -> RunStartedEvent:
        """The first event of the segment: its run, in the thread of the conversation, after
        the run of the previous segment."""
        return RunStartedEvent(
            thread_id=str(self.conversation_id),
            run_id=self.run_id,
            parent_run_id=segment_run_id(self.id, self.segment - 1) if self.segment else None,
        )


# An agent yields the events of one segment, ``RUN_STARTED`` included, and not its end: the
# worker writes the end with the terminal write.
TurnAgent = Callable[[TurnContext], AsyncGenerator[BaseEvent]]


async def no_agent(turn: TurnContext) -> AsyncGenerator[BaseEvent]:
    """Until the framework of the project runs on the worker, a turn claimed by it fails with
    ``turn_failed``."""
    raise RuntimeError("the agent framework of this project does not run on the turn worker yet")
    yield  # an async generator, as every agent is


def project_agent() -> TurnAgent:
    """The agent of the project. Imported when the process starts, not with this module, which
    that module imports."""
    from app.agents.turn_agent import turn_agent

    return turn_agent


class TurnWorker:
    """Claims and runs turns until ``stop``. ``housekeeping`` opens the owner sessions of the
    claim, the lease renewals and the sweep; ``system`` those of the principal check and the
    terminal write; ``requests`` the sessions of the application login an agent works with.
    Without ``listen_dsn`` the worker only polls."""

    def __init__(
        self,
        *,
        agent: TurnAgent,
        redis: aioredis.Redis,
        housekeeping: SessionFactory,
        system: SessionFactory,
        requests: SessionFactory,
        listen_dsn: str | None = None,
        concurrency: int = settings.AGENT_TURN_WORKER_CONCURRENCY,
        organization_limit: int = settings.AGENT_TURN_ORGANIZATION_CONCURRENCY,
        time_budget: float = settings.AGENT_TURN_TIME_BUDGET_SECONDS,
        queue_timeout: int = settings.AGENT_TURN_QUEUE_TIMEOUT_SECONDS,
        lease_seconds: int = TURN_LEASE_SECONDS,
        renew_seconds: float = TURN_LEASE_RENEW_SECONDS,
        poll_seconds: float = TURN_POLL_SECONDS,
        sweep_seconds: float = TURN_SWEEP_SECONDS,
        cancel_grace: float = TURN_CANCEL_GRACE_SECONDS,
    ) -> None:
        self.agent, self.redis = agent, redis
        self.housekeeping, self.system, self.requests = housekeeping, system, requests
        self.listen_dsn = listen_dsn
        self.concurrency, self.organization_limit = concurrency, organization_limit
        self.time_budget, self.queue_timeout = time_budget, queue_timeout
        self.lease_seconds, self.renew_seconds = lease_seconds, renew_seconds
        self.poll_seconds, self.sweep_seconds, self.cancel_grace = poll_seconds, sweep_seconds, cancel_grace
        self._wake = asyncio.Event()
        self._stopping = False
        self._tasks: set[asyncio.Task[None]] = set()
        # Agents that ignored their cancellation: their turns ended, they still hold a slot.
        self._abandoned: set[asyncio.Task[Ending | None]] = set()
        self._listener: asyncpg.Connection | None = None
        self._sweep_at = time.monotonic() + sweep_seconds
        self._listen_at = 0.0  # when to try to listen again

    @property
    def listening(self) -> bool:
        return self._listener is not None and not self._listener.is_closed()

    @property
    def idle(self) -> bool:
        return not self._tasks and not self._abandoned

    @property
    def abandoned(self) -> int:
        """The agents that ignored their cancellation and are still alive."""
        return len(self._abandoned)

    def stop(self) -> None:
        """Stop claiming; ``run`` returns once the running turns have finished."""
        self._stopping = True
        self._wake.set()

    async def run(self) -> None:
        try:
            while not self._stopping:
                self._wake.clear()
                await self._listen()
                try:
                    await self._claim()
                    if time.monotonic() >= self._sweep_at:
                        self._sweep_at = time.monotonic() + self.sweep_seconds
                        await end_expired(self.housekeeping, self.redis, queue_timeout_seconds=self.queue_timeout)
                except Exception as error:
                    # The database does not answer: the next poll tries again.
                    logger.warning("turn_worker_poll_failed", extra={"error_type": type(error).__name__})
                with suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), self.poll_seconds)
            while self._tasks:
                await asyncio.wait(self._tasks)
            if self._abandoned:
                # Cancelled again and awaited for a moment; the process ends without one that
                # still ignores it (``serve``).
                for run in self._abandoned:
                    run.cancel()
                await asyncio.wait(self._abandoned, timeout=self.cancel_grace)
        finally:
            if self._listener is not None:
                await self._listener.close()

    async def _listen(self) -> None:
        """Hold the connection that listens to the notifications; without it the poll goes on."""
        if self.listen_dsn is None or self.listening or time.monotonic() < self._listen_at:
            return
        self._listen_at = time.monotonic() + TURN_LISTEN_RETRY_SECONDS
        try:
            self._listener = await asyncpg.connect(self.listen_dsn, timeout=self.poll_seconds + 5)
            await self._listener.add_listener(TURN_NOTIFY_CHANNEL, lambda *_: self._wake.set())
        except (OSError, TimeoutError, asyncpg.PostgresError) as error:
            self._listener = None
            logger.warning("turn_worker_listen_unavailable", extra={"error_type": type(error).__name__})

    async def _claim(self) -> None:
        # The bound of the process counts the agents alive, those left behind included, not the
        # turns: one loop claims, so nothing races.
        while not self._stopping and len(self._tasks) + len(self._abandoned) < self.concurrency:
            async with self.housekeeping() as db:
                turn = await agent_turn_repo.claim(
                    db, lease_seconds=self.lease_seconds, organization_limit=self.organization_limit
                )
            if turn is None:
                return
            task = asyncio.create_task(self._run(turn))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _run(self, turn: Row[Any]) -> None:
        """One claimed turn, in its own task: its segment, then its terminal write."""
        details = {"turn_id": str(turn.id), "attempt": turn.attempt, "segment": turn.segment}
        logger.info("turn_claimed", extra=details)
        writer = TurnEventWriter.for_turn(self.redis, turn, turn.attempt)
        left = self.time_budget - turn.running_seconds
        answer = Transcript()
        try:
            ending = None
            # Keys held by a higher token: another writer is ending this turn. No agent runs.
            if await writer.start(turn.last_seq, max(left, 0.0)) is not WriteRefusal.NOT_OWNER:
                # The calls still pending when the segment ends are written here, estimated,
                # before the terminal write below.
                async with usage_metering.metered_turn(turn.id):
                    ending = await self._segment(turn, writer, answer, left)
            if ending is not None:
                async with self.system() as db:
                    locked = await agent_turn_repo.lock(db, turn.id, attempt=turn.attempt)
                    if locked is not None:
                        await end_turn(db, self.redis, locked, *ending, writer=writer, answer=answer)
                        return
            logger.info("turn_lost", extra=details)
        except Exception as error:
            # Nothing more is written: the lease expires and the sweep ends the turn.
            logger.error("turn_abandoned", extra={**details, "error_type": type(error).__name__})
        finally:
            await writer.aclose()
            self._wake.set()

    async def _segment(
        self, turn: Row[Any], writer: TurnEventWriter, answer: Transcript, left: float
    ) -> Ending | None:
        """Run the agent for one segment. How the turn ends, or None when it is no longer ours."""
        async with self.system() as db:
            stored = await agent_turn_repo.options(db, turn.id)
            # A stop that arrived before the writer started, which cleared the stop key of Redis.
            if await agent_turn_repo.stop_requested(db, turn.id):
                return TurnStatus.CANCELLED, None
            if not await bind_turn_principal(db, turn):
                return TurnStatus.CANCELLED, TurnErrorCode.PRINCIPAL_REVOKED
        if left <= 0:
            return TurnStatus.FAILED, TurnErrorCode.TURN_TIMEOUT
        try:
            options = TurnOptions.model_validate(stored)
        except ValidationError:
            # Never run with other options than those admitted (another model, another effort).
            logger.error("turn_options_invalid", extra={"turn_id": str(turn.id), "attempt": turn.attempt})
            return TurnStatus.FAILED, TurnErrorCode.TURN_FAILED
        sessions = SegmentSessions(self.requests)
        context = TurnContext(
            turn.id, turn.organization_id, turn.conversation_id, turn.segment, left, sessions, options,
            ran_model=partial(setattr, answer, "model_name"),
        )
        with telemetry_context.agent_turn(str(turn.id), options.trace_context):
            telemetry_context.bind(
                organization_id=turn.organization_id, conversation_id=turn.conversation_id, user_id=turn.user_id
            )
            return await self._supervise(turn, context, sessions, writer, answer)

    async def _supervise(
        self, turn: Row[Any], context: TurnContext, sessions: SegmentSessions, writer: TurnEventWriter, answer: Transcript
    ) -> Ending | None:
        """Run the agent of ``context`` under the lease and the budget of its turn."""
        left = context.budget_seconds
        ended = asyncio.Event()  # set when the segment ends: its agent adds nothing after it
        stopped: list[Ending | None] = []  # set by the renewal when it stops the run
        # The context of the run is kept, to take its principal away if it is left behind.
        own = contextvars.copy_context()
        run = asyncio.create_task(self._events(context, writer, answer, ended), context=own)
        run.add_done_callback(lambda task: task.cancelled() or task.exception())  # never unread
        renewal = asyncio.create_task(self._renew(turn, stopped))
        try:
            # The run ends, the renewal stops it (a stop, a lost turn), or the budget is spent.
            await asyncio.wait({run, renewal}, timeout=left, return_when=asyncio.FIRST_COMPLETED)
            if not run.done():
                # The agent gets a moment to end. One that ignores its cancellation is left
                # behind: it keeps its slot of the process until it ends, it loses its principal
                # and the connections of its segment (closed below), and the stream refuses it.
                run.cancel()
                await asyncio.wait({run}, timeout=self.cancel_grace)
                if not run.done():
                    # It acts as no one from now on: a session it opens by any other way of
                    # the application login sees nothing (row level security, fail closed).
                    forget_principal(own)
                    self._abandoned.add(run)
                    run.add_done_callback(self._release)
                    logger.warning("turn_agent_abandoned", extra={"turn_id": str(turn.id), "attempt": turn.attempt})
                return stopped[0] if stopped else (TurnStatus.FAILED, TurnErrorCode.TURN_TIMEOUT)
            if run.cancelled():
                raise asyncio.CancelledError
            if (error := run.exception()) is not None:
                details = {"turn_id": str(turn.id), "error_type": type(error).__name__}
                logger.warning("turn_agent_failed", extra=details)
                return TurnStatus.FAILED, TurnErrorCode.TURN_FAILED
            return run.result()
        finally:
            # Before anything is awaited: what the answer and the stream hold now is the segment.
            ended.set()
            await sessions.close()
            renewal.cancel()
            if run not in self._abandoned:
                run.cancel()

    def _release(self, run: asyncio.Task[Ending | None]) -> None:
        """An agent left behind has ended: its slot is free."""
        self._abandoned.discard(run)
        self._wake.set()

    async def _events(
        self, context: TurnContext, writer: TurnEventWriter, answer: Transcript, ended: asyncio.Event
    ) -> Ending | None:
        async with aclosing(self.agent(context)) as events:
            async for event in events:
                if ended.is_set():
                    # The segment ended without this agent (left behind): the stored answer is
                    # what was streamed before, and neither takes anything more.
                    return None
                answer.add(event)
                refusal = await writer.emit(event)
                if refusal is WriteRefusal.NOT_OWNER:
                    return None
                if refusal is WriteRefusal.CANCELLED:
                    return TurnStatus.CANCELLED, None
        return TurnStatus.COMPLETED, None

    async def _renew(self, turn: Row[Any], stopped: list[Ending | None]) -> None:
        """Renew the lease while the segment runs, and return to stop the run: when a renewal
        changes no row (the turn is no longer ours) or reads the stop flag."""
        while True:
            await asyncio.sleep(self.renew_seconds)
            try:
                async with self.housekeeping() as db:
                    stop = await agent_turn_repo.renew_lease(
                        db, turn.id, attempt=turn.attempt, lease_seconds=self.lease_seconds
                    )
            except Exception as error:
                # The next renewal tries again; a lease that expires meanwhile is the sweep's.
                details = {"turn_id": str(turn.id), "error_type": type(error).__name__}
                logger.warning("turn_lease_not_renewed", extra=details)
                continue
            if stop is not False:
                stopped.append(None if stop is None else (TurnStatus.CANCELLED, None))
                return


async def serve(
    agent: TurnAgent | None = None, listen_dsn: Callable[[], str] = application_dsn, **limits: Any
) -> None:
    """The process: its event loop keeps the database pools, and a termination signal stops it.
    It listens with the application login: ``LISTEN`` needs no right of the owner. ``limits``
    are options of ``TurnWorker`` other than the settings' (the tests of the process).

    An agent that ignores every cancellation would keep the process alive for ever: when the
    event loop closes, asyncio cancels the tasks left and waits for them without a limit. With
    such agents left after the cleanup, the process therefore logs their number and exits at
    once (``os._exit``): its turns have ended and nothing of its own is left to flush."""
    require_process("turn_worker")
    left_behind = 0
    declare_home_loop()
    await ensure_migrated()
    setup_worker()
    redis = aioredis.from_url(
        settings.REDIS_URL,
        decode_responses=True,
        socket_timeout=TURN_REDIS_TIMEOUT_SECONDS,
        socket_connect_timeout=TURN_REDIS_TIMEOUT_SECONDS,
    )
    try:
        # A deployed worker does not start on a Redis that evicts the keys of running turns.
        await check_stream_memory(redis, deployed=settings.ENVIRONMENT in DEPLOYED_ENVIRONMENTS)
        # One reused owner connection for the short statements of the loop; the terminal writes
        # use the pool of the process, and each is logged with its reason.
        async with worker_sessions() as housekeeping:
            worker = TurnWorker(
                agent=agent or project_agent(),
                redis=redis,
                housekeeping=housekeeping,
                system=lambda: system_session("turn worker: principal and end of a turn"),
                requests=get_db_context,
                listen_dsn=listen_dsn(),
                **limits,
            )
            for name in (signal.SIGTERM, signal.SIGINT):
                asyncio.get_running_loop().add_signal_handler(name, worker.stop)
            logger.info("turn_worker_started", extra={"concurrency": worker.concurrency})
            await worker.run()
            left_behind = worker.abandoned
            logger.info("turn_worker_stopped")
    finally:
        await redis.aclose()
        shutdown_worker()
        await close_db()
    if left_behind:
        logger.error("turn_worker_abandoned_agents", extra={"count": left_behind})
        logging.shutdown()
        os._exit(0)


if __name__ == "__main__":
    asyncio.run(serve())
