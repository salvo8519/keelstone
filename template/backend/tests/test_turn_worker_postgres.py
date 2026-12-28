"""The turn worker, against a real PostgreSQL and a live Redis (Keelstone, decision record 0006).

The worker runs a fake agent (``tests/fakes.ScriptedAgent``): claim, notification and poll,
limits, lease, sweep, time budget, fenced result and the principal of each turn are proven
before any framework runs on it. Turns are admitted as the admission function commits them, in
a system session. The failure injections are deterministic: a test moves a lease or a creation
time in the database and calls the sweep; no test waits for a real expiry.
"""

import asyncio
import inspect
import io
import json
import logging
import os
import signal
import sys
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from ag_ui.core import (
    BaseEvent,
    ReasoningMessageContentEvent,
    ReasoningMessageStartEvent,
    RunStartedEvent,
    TextMessageContentEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from redis import asyncio as aioredis
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.api_keys import Scope, effective_scopes
from app.core import telemetry_context
from app.core.config import settings
from app.core.exceptions import NotFoundError
from app.core.logging import _AppHandler, setup_logging
from app.core.turns import (
    TERMINAL_STATUSES,
    TURN_NOTIFY_CHANNEL,
    TurnErrorCode,
    TurnOptions,
    TurnStatus,
    WaitKind,
    segment_run_id,
    turn_metadata,
)
from app.db.session import SessionFactory, _managed_session, application_dsn
from app.db.tenancy import Principal, current_principal
from app.repositories import agent_turn_repo, conversation_repo
from app.repositories.agent_turn import Wait
from app.services import turn_events, usage_limits, usage_metering
from app.services import turns as turns_service
from app.services.turn_events import Resync, ResyncReason, TurnEventWriter, TurnPhase, TurnView, read_events, turn_keys
from app.services.turns import StopOutcome, TurnStop, admit_prompt, end_expired, end_turn
from app.worker import turn_worker
from app.worker.turn_worker import TurnContext, TurnWorker, serve
from tests.fakes import ScriptedAgent
from tests.postgres import (
    SegregatedDatabase,
    acting_as,
    create_segregated_schema,
    dsn,
    insert_row,
    require_postgres,
    segregated_database,
)
from tests.redis_server import live_redis
from tests.tracing import global_spans

pytestmark = pytest.mark.anyio

WAIT = 10.0  # seconds a test waits for the worker, at most
QUEUE_TIMEOUT = 60  # seconds a turn may stay queued in these tests
QUEUED, RUNNING, WAITING = TurnStatus.QUEUED, TurnStatus.RUNNING, TurnStatus.WAITING_FOR_USER


def said(delta: str) -> TextMessageContentEvent:
    return TextMessageContentEvent(message_id="m", delta=delta)


async def until(condition: Callable[[], Any], seconds: float = WAIT) -> Any:
    """What ``condition`` returns once it is true."""
    async with asyncio.timeout(seconds):
        while True:
            found = condition()
            if inspect.isawaitable(found):
                found = await found
            if found:
                return found
            await asyncio.sleep(0.01)


@dataclass
class Stage:
    db: SegregatedDatabase
    redis: aioredis.Redis
    organizations: dict[uuid.UUID, uuid.UUID] = field(default_factory=dict)  # of each turn

    @property
    def system(self) -> SessionFactory:
        return lambda: _managed_session(self.db.system)

    async def sql(self, statement: str, **params: object) -> list[Any]:
        async with self.db.system() as session:
            result = await session.execute(text(statement), params)
            rows = list(result) if result.returns_rows else []
            await session.commit()
        return rows

    async def row(self, table: str, **values: object) -> uuid.UUID:
        async with self.db.system() as session:
            created = await insert_row(session, table, **values)
            await session.commit()
        return created

    async def member(self, name: str, organization: uuid.UUID | None = None) -> tuple[uuid.UUID, uuid.UUID]:
        """A user with a membership in force, in a new organization unless one is given."""
        user = await self.row("users", email=f"{name}@example.com", hashed_password="x")
        organization = organization or await self.row(
            "organizations", name=name, slug=name, created_by_user_id=user
        )
        await self.row("organization_members", organization_id=organization, user_id=user, role="owner")
        return user, organization

    async def admit(self, organization: uuid.UUID, user: uuid.UUID | None = None, **turn: object) -> uuid.UUID:
        """What admission commits, in one transaction: the conversation, the turn queued at
        attempt 0, its data, its turn start and the notification."""
        async with self.db.system() as session:
            conversation = await insert_row(session, "conversations", user_id=user, organization_id=organization)
            created = await insert_row(
                session, "agent_turns", organization_id=organization, user_id=user, conversation_id=conversation, **turn
            )
            await session.execute(text("INSERT INTO agent_turn_data (turn_id) VALUES (:t)"), {"t": created})
            await insert_row(session, "turn_starts", organization_id=organization, user_id=user, turn_id=created)
            await session.execute(text("SELECT pg_notify(:c, :t)"), {"c": TURN_NOTIFY_CHANNEL, "t": str(created)})
            await session.commit()
        self.organizations[created] = organization
        return created

    async def prompt(
        self, organization: uuid.UUID, user: uuid.UUID, conversation: uuid.UUID | None = None, content: str = "hello",
        file_ids: list[uuid.UUID] | None = None,
    ) -> uuid.UUID:
        """A prompt as a request sends it, with its attached files: admitted by
        ``app_security.admit_turn`` and stored, in one transaction of the application login
        (``admit_prompt``); the turn it admitted."""
        conversation = conversation or await self.row("conversations", user_id=user, organization_id=organization)
        with acting_as(Principal(user_id=user, organization_id=organization)):
            async with self.db.app() as session:
                options = TurnOptions(file_ids=file_ids or [])
                admission = await admit_prompt(session, conversation, content, options=options)
                await session.commit()
        assert admission.refusal is None and admission.turn_id is not None
        self.organizations[admission.turn_id] = organization
        return admission.turn_id

    async def waited(self, turn: uuid.UUID, *, ran: float, answered: bool = True) -> None:
        """The turn's segment ran ``ran`` seconds and waited for the user; once ``answered`` it is
        queued again, as a continuation."""
        wait = Wait(uuid.uuid4(), WaitKind.QUESTION, 600)
        steps: tuple[tuple[TurnStatus, TurnStatus, dict[str, Any]], ...] = (
            (QUEUED, RUNNING, {"lease_seconds": 30}), (RUNNING, WAITING, {"wait": wait}), (WAITING, QUEUED, {})
        )
        for source, target, needs in steps if answered else steps[:2]:
            await self.sql(
                "UPDATE agent_turns SET claimed_at = now() - make_interval(secs => :s) WHERE id = :t AND status = :r",
                s=ran, t=turn, r=RUNNING.value,
            )
            attempt = (await self.state(turn)).attempt
            async with self.system() as session:
                assert await agent_turn_repo.transition(
                    session, turn, attempt=attempt, source=source, target=target, **needs
                )

    async def interrupted(
        self, organization: uuid.UUID, user: uuid.UUID, *deltas: str | BaseEvent | None
    ) -> uuid.UUID:
        """A turn whose worker died after it streamed ``deltas`` (None: a new run begins; an
        event: as it is): claimed, its lease expired."""
        turn = await self.admit(organization, user)
        async with self.system() as session:
            claimed = await agent_turn_repo.claim(session, lease_seconds=30, organization_limit=99)
        assert claimed is not None and claimed.id == turn
        writer = TurnEventWriter.for_turn(self.redis, claimed, claimed.attempt)
        await writer.start(0, 300)
        flush = ToolCallStartEvent(tool_call_id="c", tool_call_name="flush")
        started = RunStartedEvent(thread_id="t", run_id="r")
        opened = TextMessageStartEvent(message_id="m", role="assistant")  # each run opens its message
        streamed: list[BaseEvent] = [started, opened]
        for delta in deltas:
            if delta is None:
                streamed += [started, opened]
            else:
                streamed.append(said(delta) if isinstance(delta, str) else delta)
        for event in (*streamed, flush):
            await writer.emit(event)
        await writer.aclose()
        await self.sql("UPDATE agent_turns SET lease_expires_at = now() - interval '1 second' WHERE id = :t", t=turn)
        return turn

    async def stop(self, principal: Principal, turn: uuid.UUID, redis: aioredis.Redis | None = None) -> TurnStop:
        """The stop control as a request uses it: the request's session of ``principal``, which the
        service commits, and the system sessions of the stage."""
        with acting_as(principal):
            async with self.db.app() as session:
                return await turns_service.stop_turn(session, self.system, redis or self.redis, turn)

    def worker(self, agent: ScriptedAgent, **options: Any) -> TurnWorker:
        """A worker on the throwaway schema: without a listener, and without a sweep of its own,
        unless a test asks for them."""
        defaults = {"poll_seconds": 0.05, "sweep_seconds": 3 * WAIT, "queue_timeout": QUEUE_TIMEOUT}
        return TurnWorker(
            agent=agent, redis=self.redis, housekeeping=self.system, system=self.system,
            requests=lambda: _managed_session(self.db.app), **{**defaults, **options},
        )

    @asynccontextmanager
    async def running(self, worker: TurnWorker) -> AsyncIterator[None]:
        task = asyncio.create_task(worker.run())
        try:
            yield
        except BaseException:
            task.cancel()  # the failure of the test shows, not a wait for the turns it left running
            raise
        worker.stop()
        await asyncio.wait_for(task, WAIT)

    async def sweep(self, turn: uuid.UUID | None = None) -> int:
        return await end_expired(self.system, self.redis, queue_timeout_seconds=QUEUE_TIMEOUT, turn_id=turn)

    async def state(self, turn: uuid.UUID) -> Any:
        return (await self.sql("SELECT * FROM agent_turns WHERE id = :t", t=turn))[0]

    async def ended(self, turn: uuid.UUID) -> Any:
        """The turn's row once it is terminal."""

        async def terminal() -> Any:
            state = await self.state(turn)
            return state if state.status in TERMINAL_STATUSES else None

        return await until(terminal)

    async def events(self, turn: uuid.UUID) -> list[dict[str, Any]]:
        entries = await self.redis.xrange(turn_keys(self.organizations[turn], turn).events)
        return [json.loads(fields["event"]) for _, fields in entries]

    async def messages(self, turn: uuid.UUID) -> list[tuple[str, str, str]]:
        rows = await self.sql("SELECT role, content, status FROM messages WHERE turn_id = :t", t=turn)
        return [tuple(row) for row in rows]

    async def usage(self, turn: uuid.UUID) -> list[tuple[Any, ...]]:
        """The model calls recorded for the turn: tokens in and out, and whether estimated."""
        rows = await self.sql(
            "SELECT input_tokens, output_tokens, estimated FROM usage_events WHERE turn_id = :t ORDER BY estimated", t=turn
        )
        return [tuple(row) for row in rows]

    @contextmanager
    def metering(self) -> Iterator[None]:
        """Metering's system sessions, and those of its budget check, on the throwaway schema."""

        @asynccontextmanager
        async def system(reason: str) -> AsyncIterator[AsyncSession]:
            async with self.system() as session:
                yield session

        with patch.object(usage_metering, "system_session", system), patch.object(usage_limits, "system_session", system):
            yield


@pytest.fixture
async def stage() -> AsyncIterator[Stage]:
    await require_postgres("turn worker")
    async with live_redis("turn worker") as redis, segregated_database() as db:
        created = Stage(db, redis)
        try:
            yield created
        finally:
            for turn, organization in created.organizations.items():
                await redis.delete(*turn_keys(organization, turn).redis_keys())


def outcome(state: Any) -> tuple[str, str | None]:
    return state.status, state.error_code


async def test_a_notified_turn_completes_with_its_events_and_its_message(stage: Stage) -> None:
    user, organization = await stage.member("a")
    # A poll longer than the test: only the notification can wake this worker.
    worker = stage.worker(ScriptedAgent(said("Hello, "), said("world")), listen_dsn=dsn(), poll_seconds=3 * WAIT)
    async with stage.running(worker):
        await until(lambda: worker.listening)
        admitted = time.monotonic()
        turn = await stage.admit(organization, user)
        stream = turn_keys(organization, turn).events
        first = await stage.redis.xread({stream: "0-0"}, count=1, block=int(WAIT * 1000))
        elapsed = time.monotonic() - admitted
        done = await stage.ended(turn)

    assert first, "no event reached the stream"
    print(f"admission to first event: {elapsed * 1000:.1f} ms")  # reported in the pull request
    assert elapsed < 1.0, "slower than one poll of production: the notification did not wake the worker"
    events = await stage.events(turn)
    assert [events[0]["type"], events[-1]["type"]] == ["RUN_STARTED", "RUN_FINISHED"]
    assert events[0]["runId"] == events[-1]["runId"] and events[0]["threadId"] == str(done.conversation_id)
    assert "".join(event.get("delta", "") for event in events) == "Hello, world"
    assert (*outcome(done), done.attempt, done.last_seq) == ("completed", None, 1, len(events))
    assert done.lease_expires_at is None and done.finished_at is not None
    assert await stage.messages(turn) == [("assistant", "Hello, world", "complete")]
    assert await stage.sql("SELECT count(*) FROM agent_turn_data") == [(0,)]
    assert await stage.sql("SELECT turn_id FROM turn_starts") == [(turn,)], "a turn that ran counts as one"


async def test_a_turn_admitted_by_admit_turn_completes_with_its_events_and_its_message(stage: Stage) -> None:
    """The whole path: the function that admits a turn notifies, the worker claims and ends it."""
    user, organization = await stage.member("a")
    worker = stage.worker(ScriptedAgent(said("an answer")), listen_dsn=dsn(), poll_seconds=3 * WAIT)
    async with stage.running(worker):
        await until(lambda: worker.listening)
        turn = await stage.prompt(organization, user)
        done = await stage.ended(turn)
    events = await stage.events(turn)
    assert [event["type"] for event in events] == ["RUN_STARTED", "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "RUN_FINISHED"]
    assert (*outcome(done), done.attempt, done.last_seq) == ("completed", None, 1, len(events))
    assert await stage.messages(turn) == [("assistant", "an answer", "complete")]
    stored = await stage.sql("SELECT role, status, turn_id FROM messages ORDER BY created_at")
    assert [tuple(row) for row in stored] == [("user", "complete", None), ("assistant", "complete", turn)]
    assert await stage.sql("SELECT turn_id FROM turn_starts") == [(turn,)]


async def test_a_superseded_turn_is_never_claimed_and_a_late_one_gives_back_the_start_admit_turn_recorded(
    stage: Stage,
) -> None:
    user, organization = await stage.member("a")
    # A turn waiting for the user, then a new prompt of the same person in its conversation.
    waiting = await stage.prompt(organization, user)
    conversation = (await stage.state(waiting)).conversation_id
    await stage.waited(waiting, ran=1.0, answered=False)
    replacing = await stage.prompt(organization, user, conversation)
    superseded = await stage.state(waiting)
    assert outcome(superseded) == ("cancelled", "superseded")
    # A turn admitted and never claimed within the queue timeout.
    late = await stage.prompt(organization, user)
    await stage.sql(
        "UPDATE agent_turns SET created_at = now() - make_interval(secs => :s) WHERE id = :t",
        s=QUEUE_TIMEOUT + 1, t=late,
    )
    assert await stage.sweep() == 1
    assert outcome(await stage.state(late)) == ("failed", "turn_not_started")
    starts = {row[0] for row in await stage.sql("SELECT turn_id FROM turn_starts")}
    assert starts == {waiting, replacing}, "the start of the turn that never ran is withdrawn"

    agent = ScriptedAgent(said("the new answer"))
    async with stage.running(stage.worker(agent)):
        assert outcome(await stage.ended(replacing)) == ("completed", None)
        await asyncio.sleep(0.2)
    assert agent.calls == [replacing] and await stage.state(waiting) == superseded


async def test_the_poll_alone_claims_a_turn(stage: Stage) -> None:
    user, organization = await stage.member("a")
    turn = await stage.admit(organization, user)
    worker = stage.worker(ScriptedAgent(said("polled")))
    assert not worker.listening
    async with stage.running(worker):
        assert outcome(await stage.ended(turn)) == ("completed", None)
    assert await stage.messages(turn) == [("assistant", "polled", "complete")]


async def test_an_organization_at_its_limit_blocks_no_other_and_a_process_keeps_its_limit(stage: Stage) -> None:
    gate = asyncio.Event()
    agent = ScriptedAgent(gate, said("done"))
    (a, crowded), (b, other), (c, third) = [await stage.member(name) for name in "abc"]
    turns = [await stage.admit(*who) for who in ((crowded, a), (crowded, a), (other, b), (third, c))]
    async with stage.running(stage.worker(agent, concurrency=2, organization_limit=1)):
        await until(lambda: len(agent.calls) == 2)
        await asyncio.sleep(0.3)  # several polls: nothing more may start
        # The second turn of the crowded organization waits; the other organization's runs. The
        # process then runs its two turns and leaves the third organization's queued.
        assert sorted(agent.calls) == sorted([turns[0], turns[2]])
        assert [(await stage.state(turn)).status for turn in turns] == ["running", "queued", "running", "queued"]
        gate.set()
        for turn in turns:
            assert outcome(await stage.ended(turn)) == ("completed", None)
    assert sorted(agent.calls) == sorted(turns)


async def test_the_time_budget_is_summed_over_the_segments_of_a_turn(stage: Stage) -> None:
    """Asserted on what the worker records, not on how long the test took: the running time of
    the first segment is written to the row as an exact value, the budget of the continuation
    is the time budget minus that value, and the running time of a turn stopped at its budget
    has a lower bound only by the clock (it ran what was left). The one upper bound is the time
    the test itself waits for a turn to end, which holds however loaded the machine is: a
    margin of one second failed on a busy runner (#137)."""
    budget = 5.0
    user, organization = await stage.member("a")
    left, spent, over = [await stage.admit(organization, user) for _ in range(3)]
    ran = {left: 1.0, spent: 4.6, over: 6.0}
    for turn, seconds in ran.items():
        await stage.waited(turn, ran=seconds)
        # What the first segment measured is at least ``seconds`` plus the time its two
        # statements took; the exact value makes what is left independent of that time.
        await stage.sql("UPDATE agent_turns SET running_seconds = :s WHERE id = :t", s=seconds, t=turn)
    budgets: dict[uuid.UUID, float] = {}

    async def work(turn: TurnContext) -> None:
        budgets[turn.id] = turn.budget_seconds
        if turn.id != left:
            await asyncio.Event().wait()  # longer than any budget

    agent = ScriptedAgent(said("so far"), work, said(", and the rest"))
    async with stage.running(stage.worker(agent, time_budget=budget)):
        states = {turn: await stage.ended(turn) for turn in (left, spent, over)}

    # A continuation gets what is left of the budget, and completes within it.
    assert outcome(states[left]) == ("completed", None) and budgets[left] == budget - ran[left]
    assert (states[left].attempt, states[left].segment) == (2, 1) and states[left].running_seconds >= ran[left]
    assert await stage.messages(left) == [("assistant", "so far, and the rest", "complete")]
    # One that outlasts what is left fails when the sum reaches the budget, its text kept.
    assert outcome(states[spent]) == ("failed", "turn_timeout") and budgets[spent] == budget - ran[spent]
    assert budget <= states[spent].running_seconds < budget + len(ran) * WAIT
    assert await stage.messages(spent) == [("assistant", "so far", "incomplete")]
    assert (await stage.events(spent))[-1]["code"] == "turn_timeout"
    # A turn already over the budget is not run at all.
    assert outcome(states[over]) == ("failed", "turn_timeout") and over not in agent.calls
    assert await stage.messages(over) == []


@pytest.mark.parametrize(
    "late", [said(" and late"), ToolCallStartEvent(tool_call_id="c", tool_call_name="late")],
    ids=["the worker's commit", "the worker's next event"],
)
async def test_a_lease_expired_while_the_worker_lives_ends_the_turn_and_the_worker_changes_nothing(
    stage: Stage, late: Any
) -> None:
    """The failure injection of the record. A text delta is buffered, so the worker reaches its
    terminal commit, refused by PostgreSQL; any other event is appended at once, refused by Redis."""
    user, organization = await stage.member("a")
    gate = asyncio.Event()
    agent = ScriptedAgent(said("partial"), gate, late)
    turn = await stage.admit(organization, user)
    keys = turn_keys(organization, turn)
    worker = stage.worker(agent)  # the lease is renewed every 10 seconds: not during this test
    async with stage.running(worker):
        await until(lambda: _has_text(stage, turn))  # the partial text is in the stream
        assert await stage.sweep() == 0, "a lease in force is not swept"
        await stage.sql("UPDATE agent_turns SET lease_expires_at = now() - interval '1 second' WHERE id = :t", t=turn)
        assert await stage.sweep() == 1

        swept, events, messages = await stage.state(turn), await stage.events(turn), await stage.messages(turn)
        assert (*outcome(swept), swept.attempt) == ("failed", "turn_interrupted", 1)
        assert (events[-1]["type"], events[-1]["code"]) == ("RUN_ERROR", "turn_interrupted")
        assert swept.last_seq == len(events) and messages == [("assistant", "partial", "incomplete")]
        assert await stage.redis.get(keys.owner) == "2!", "the sweep took the keys with the attempt plus one"

        gate.set()  # the worker that lost the turn goes on
        await until(lambda: worker.idle)
        assert await stage.state(turn) == swept, "PostgreSQL"
        assert await stage.events(turn) == events and await stage.redis.get(keys.owner) == "2!", "Redis"
        assert await stage.messages(turn) == messages
        # A claimed turn is never run a second time.
        await asyncio.sleep(0.3)
        assert await stage.sweep() == 0 and agent.calls == [turn] and await stage.state(turn) == swept


async def _has_text(stage: Stage, turn: uuid.UUID) -> bool:
    return any(event["type"] == "TEXT_MESSAGE_CONTENT" for event in await stage.events(turn))


async def test_a_turn_past_the_queue_timeout_fails_and_its_start_is_withdrawn(stage: Stage) -> None:
    user, organization = await stage.member("a")
    queued, late = await stage.admit(organization, user), await stage.admit(organization, user)
    await stage.sql(
        "UPDATE agent_turns SET created_at = now() - make_interval(secs => :s) WHERE id = :t",
        s=QUEUE_TIMEOUT + 1, t=late,
    )
    assert await stage.sweep(queued) == 0, "the sweep of one turn, as the API applies it, ends that turn only"
    assert await stage.sweep() == 1

    state, events = await stage.state(late), await stage.events(late)
    assert (*outcome(state), state.attempt, state.last_seq) == ("failed", "turn_not_started", 0, 1)
    assert [(event["type"], event["code"]) for event in events] == [("RUN_ERROR", "turn_not_started")]
    assert await stage.sql("SELECT turn_id FROM turn_starts") == [(queued,)], "the start is withdrawn"
    # It was never claimed and never will be: a worker runs the turn still queued, and only it.
    agent = ScriptedAgent()
    async with stage.running(stage.worker(agent)):
        assert outcome(await stage.ended(queued)) == ("completed", None)
        await asyncio.sleep(0.2)
    assert agent.calls == [queued] and await stage.state(late) == state


async def test_two_interleaved_turns_of_two_organizations_each_read_only_their_own_rows(stage: Stage) -> None:
    members = [await stage.member(name) for name in "ab"]
    together = asyncio.Barrier(2)
    seen: dict[uuid.UUID, list[tuple[Principal | None, list[uuid.UUID]]]] = {}

    async def read(turn: TurnContext) -> None:
        for _ in range(2):
            await together.wait()  # both turns are in flight, each time, before either reads
            async with turn.sessions() as db:
                rows = list((await db.execute(text("SELECT id FROM conversations"))).scalars())
            seen.setdefault(turn.id, []).append((current_principal(), rows))

    turns = [await stage.admit(organization, user) for user, organization in members]
    async with stage.running(stage.worker(ScriptedAgent(read))):
        states = [await stage.ended(turn) for turn in turns]
    for (user, organization), state in zip(members, states, strict=True):
        own = (Principal(user_id=user, organization_id=organization), [state.conversation_id])
        assert seen[state.id] == [own, own]
    assert current_principal() is None, "nothing of a turn's principal leaves its task"


async def test_a_principal_no_longer_in_force_ends_the_turn_without_a_call_to_the_agent(stage: Stage) -> None:
    user, organization = await stage.member("a")
    administrator = await stage.row("users", email="root@example.com", hashed_password="x", role="admin")
    session = await stage.row(
        "user_sessions", user_id=administrator,
        **dict.fromkeys(("expires_at", "idle_expires_at"), text("now() + interval '1 hour'")),
    )
    key = uuid.uuid4()
    await stage.row(
        "api_keys", id=key, lineage_id=key, organization_id=organization, name="k", prefix="k", secret_hash="x",
        scopes=[Scope.AGENT_RUN.value],
    )
    principals: list[dict[str, Any]] = [
        {"user": user},
        {"user": user, "actor_session_id": session},
        {"api_key_lineage_id": key},
    ]
    bound: dict[uuid.UUID, Principal | None] = {}

    async def note(turn: TurnContext) -> None:
        bound[turn.id] = current_principal()

    agent = ScriptedAgent(note, said("answer"))
    async with stage.running(stage.worker(agent)):
        # In force: each principal runs, bound as a request binds it, a key with its scopes.
        turns = [await stage.admit(organization, **principal) for principal in principals]
        assert [outcome(await stage.ended(turn)) for turn in turns] == [("completed", None)] * 3
        person = Principal(user_id=user, organization_id=organization)
        service = Principal(
            organization_id=organization, service=True, api_key=key, api_key_lineage=key,
            scopes=effective_scopes([Scope.AGENT_RUN]),
        )
        assert [bound[turn] for turn in turns] == [person, person, service]

        # No longer in force, each for one reason; the turns were admitted before.
        suspended, _ = await stage.member("s", organization)
        inactive, _ = await stage.member("i", organization)
        leaving, _ = await stage.member("l", organization)  # deletion scheduled: may not sign in
        demoted = await stage.row("users", email="was-root@example.com", hashed_password="x", role="admin")
        former = await stage.row(
            "user_sessions", user_id=demoted,
            **dict.fromkeys(("expires_at", "idle_expires_at"), text("now() + interval '1 hour'")),
        )
        narrowed = uuid.uuid4()
        await stage.row(
            "api_keys", id=narrowed, lineage_id=narrowed, organization_id=organization, name="n", prefix="n",
            secret_hash="x", scopes=[Scope.KNOWLEDGE_READ.value],
        )
        for statement, value in (
            ("UPDATE user_sessions SET revoked_at = now() WHERE id = :v", session),
            ("UPDATE api_keys SET revoked_at = now() WHERE id = :v", key),
            ("UPDATE organization_members SET suspended_at = now() WHERE user_id = :v", suspended),
            ("UPDATE users SET is_active = false WHERE id = :v", inactive),
            ("UPDATE users SET deletion_requested_at = now() WHERE id = :v", leaving),
            ("UPDATE users SET role = 'user' WHERE id = :v", demoted),
        ):
            await stage.sql(statement, v=value)
        refused = [
            {"user": user, "actor_session_id": session}, {"api_key_lineage_id": key},
            {"user": suspended}, {"user": inactive}, {"api_key_lineage_id": narrowed},
            {"user": leaving}, {"user": user, "actor_session_id": former},
        ]
        calls = list(agent.calls)
        turns = [await stage.admit(organization, **principal) for principal in refused]
        states = [await stage.ended(turn) for turn in turns]
    assert [outcome(state) for state in states] == [("cancelled", "principal_revoked")] * len(refused)
    assert agent.calls == calls, "no call to the agent"
    for turn in turns:
        assert await stage.messages(turn) == []
        assert [event["code"] for event in await stage.events(turn)] == ["principal_revoked"]


async def test_a_stopped_worker_claims_nothing_more_and_lets_its_turns_finish(stage: Stage) -> None:
    user, organization = await stage.member("a")
    gate = asyncio.Event()
    agent = ScriptedAgent(gate, said("finished"))
    first = await stage.admit(organization, user)
    worker = stage.worker(agent)
    run = asyncio.create_task(worker.run())
    await until(lambda: agent.calls)
    worker.stop()  # what a termination signal does
    second = await stage.admit(organization, user)
    await asyncio.sleep(0.3)
    assert not run.done(), "the worker waits for its turn"
    gate.set()
    await asyncio.wait_for(run, WAIT)
    assert outcome(await stage.state(first)) == ("completed", None)
    assert (await stage.state(second)).status == "queued" and agent.calls == [first]


async def test_the_lease_is_renewed_and_a_stop_or_a_lost_turn_ends_the_run(stage: Stage) -> None:
    user, organization = await stage.member("a")
    agent = ScriptedAgent(said("so far"), asyncio.Event(), said(" never"))
    worker = stage.worker(agent, renew_seconds=0.05)
    async with stage.running(worker):
        stopped = await stage.admit(organization, user)
        lease = (await until(lambda: _running(stage, stopped))).lease_expires_at
        await until(lambda: _renewed(stage, stopped, lease))
        # The stop control: the flag is read at the next renewal.
        await stage.sql("UPDATE agent_turns SET cancel_requested_at = now() WHERE id = :t", t=stopped)
        assert outcome(await stage.ended(stopped)) == ("cancelled", None)
        assert await stage.messages(stopped) == [("assistant", "so far", "incomplete")]

        # Another writer ends the turn: the next renewal changes no row and the run stops.
        lost = await stage.admit(organization, user)
        await until(lambda: _running(stage, lost))
        async with stage.system() as session:
            assert await agent_turn_repo.transition(
                session, lost, attempt=1, source=RUNNING, target=TurnStatus.FAILED,
                error_code=TurnErrorCode.TURN_FAILED,
            )
        ended = await stage.state(lost)
        await until(lambda: worker.idle)
    assert await stage.state(lost) == ended and await stage.messages(lost) == []


async def _terminal(stage: Stage, turn: uuid.UUID) -> Any:
    state = await stage.state(turn)
    return state if state.status in TERMINAL_STATUSES else None


async def _running(stage: Stage, turn: uuid.UUID) -> Any:
    state = await stage.state(turn)
    return state if state.status == RUNNING else None


async def _renewed(stage: Stage, turn: uuid.UUID, lease: Any) -> bool:
    return bool((await stage.state(turn)).lease_expires_at > lease)


async def test_an_error_of_the_agent_fails_the_turn_and_keeps_its_text_out_of_the_logs(
    stage: Stage, caplog: pytest.LogCaptureFixture
) -> None:
    user, organization = await stage.member("a")
    turn = await stage.admit(organization, user)
    with caplog.at_level("DEBUG"):
        async with stage.running(stage.worker(ScriptedAgent(said("so far"), RuntimeError("a private detail")))):
            assert outcome(await stage.ended(turn)) == ("failed", "turn_failed")
    assert await stage.messages(turn) == [("assistant", "so far", "incomplete")]
    assert "a private detail" not in caplog.text and "so far" not in caplog.text
    logged = {(record.message, getattr(record, "turn_id", None)) for record in caplog.records}
    assert {("turn_claimed", str(turn)), ("turn_ended", str(turn))} <= logged, "one line per transition"


async def test_the_sweep_ends_every_expired_turn_whatever_one_of_them_holds(
    stage: Stage, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """One turn that cannot be ended, or whose stream cannot be read, stops no other."""
    (a, first), (b, second) = [await stage.member(name) for name in "ab"]
    whole = await stage.interrupted(first, a, "kept ", "whole")
    unreadable = await stage.interrupted(first, a, "lost")
    await stage.redis.xadd(turn_keys(first, unreadable).events, {"other": "not an event"})
    long = await stage.interrupted(first, a, "x" * 50)
    resumed = await stage.interrupted(first, a, "y" * 50, None, "the last run")  # only the last run counts
    behind = await stage.interrupted(first, a, "old")  # a Redis restored from an older snapshot
    await stage.sql("UPDATE agent_turns SET last_seq = 99 WHERE id = :t", t=behind)
    broken = await stage.interrupted(first, a, "never ended")
    theirs = await stage.interrupted(second, b, "theirs")
    monkeypatch.setattr(turn_events, "READ_COUNT", 1)  # one entry per page
    monkeypatch.setattr(turn_events, "SWEEP_TRANSCRIPT_MAX_CHARACTERS", 20)

    async def failing(db: Any, redis: Any, turn: Any, *args: Any, **options: Any) -> bool:
        if turn.id == broken:
            raise RuntimeError("a private detail")
        return await end_turn(db, redis, turn, *args, **options)

    monkeypatch.setattr(turns_service, "end_turn", failing)
    with caplog.at_level("INFO"):
        assert await stage.sweep() == 6

    for turn in (whole, unreadable, long, resumed, behind, theirs):
        assert outcome(await stage.state(turn)) == ("failed", "turn_interrupted")
    assert (await stage.state(broken)).status == "running", "left to the next sweep"
    assert await stage.messages(whole) == [("assistant", "kept whole", "incomplete")], "read in pages"
    assert await stage.messages(theirs) == [("assistant", "theirs", "incomplete")]
    assert await stage.messages(resumed) == [("assistant", "the last run", "incomplete")]
    # A stream that cannot be read, or a text over the cap, stores nothing: never a cut text.
    assert await stage.messages(unreadable) == [] and await stage.messages(long) == []
    # The row is ahead of the stream: the turn ends and its last number does not decrease.
    assert (await stage.state(behind)).last_seq == 99
    logged = {(record.message, getattr(record, "turn_id", None)) for record in caplog.records}
    assert ("turn_sweep_failed", str(broken)) in logged
    assert ("turn_sweep_transcript_dropped", str(long)) in logged
    # The sweep's own line names the error type only (the session's rollback log is not its own).
    own = [record for record in caplog.records if record.message == "turn_sweep_failed"]
    assert [record.error_type for record in own] == ["RuntimeError"] and not own[0].exc_info


async def test_an_agent_that_ignores_its_cancellation_keeps_its_slot_and_writes_nothing_more(stage: Stage) -> None:
    """At the time budget the turn ends, whatever its agent does. The agent left behind still
    counts in the limit of the process, and neither PostgreSQL nor Redis takes what it writes."""
    user, organization = await stage.member("a")
    first, second, third = [await stage.admit(organization, user) for _ in range(3)]
    releases = {first: asyncio.Event(), third: asyncio.Event()}
    refused: list[str] = []
    acting: list[Principal | None] = []

    async def write(db: AsyncSession, turn: TurnContext, content: str) -> None:
        await insert_row(db, "messages", conversation_id=turn.conversation_id, role="assistant", content=content)

    async def attempt(name: str, way: Callable[[], Any]) -> None:
        try:
            await way()
        except Exception:
            refused.append(name)

    async def stubborn(turn: TurnContext) -> None:
        if turn.id not in releases:
            return

        async def by_its_connection(db: AsyncSession) -> None:
            await (await db.connection()).commit()

        async def in_a_new_session(open_session: Callable[[], Any], content: str) -> None:
            async with open_session() as db:
                await write(db, turn, content)

        async def in_the_open_session() -> None:
            async with turn.sessions() as db:  # a session open across the end of the segment
                await write(db, turn, "open")  # in a transaction the end of the segment finds open
                try:
                    await releases[turn.id].wait()
                except asyncio.CancelledError:
                    await releases[turn.id].wait()  # swallows the cancellation and goes on
                # Every way to commit it: the session, a statement, then a new write and the
                # commit of its connection, which may pass only because it has nothing to commit.
                await attempt("commit", db.commit)
                await attempt("statement", lambda: db.execute(text("COMMIT")))
                await attempt("write", lambda: write(db, turn, "again"))
                await attempt("connection", lambda: by_its_connection(db))

        await attempt("block", in_the_open_session)  # the commit at the end of the block
        await attempt("new", lambda: in_a_new_session(turn.sessions, "new"))
        # A session of the application login opened by another way: the agent acts as no one.
        await attempt("outside", lambda: in_a_new_session(lambda: _managed_session(stage.db.app), "outside"))
        acting.append(current_principal())

    agent = ScriptedAgent(said("in time"), stubborn, said(", too late"))
    worker = stage.worker(agent, concurrency=1, time_budget=0.5, cancel_grace=0.1)
    async with stage.running(worker):
        done = await stage.ended(first)
        events = await stage.events(first)
        await asyncio.sleep(0.3)  # several polls
        assert agent.calls == [first] and not worker.idle, "the slot is not free while the agent lives"
        assert (await stage.state(second)).status == "queued"
        releases[first].set()  # the agent left behind goes on, and ends
        assert outcome(await stage.ended(second)) == ("completed", None)
        assert outcome(await stage.ended(third)) == ("failed", "turn_timeout")
    # The worker stopped with the third agent still alive: it was cancelled again and awaited.
    assert worker.idle
    assert outcome(done) == ("failed", "turn_timeout") and done.running_seconds < 2.0
    assert await stage.messages(first) == [("assistant", "in time", "incomplete")]
    assert await stage.events(first) == events and await stage.state(first) == done
    # Every way to write after the end of the segment is refused, and nothing is stored.
    assert [way for way in refused if way != "connection"] == ["commit", "statement", "write", "block", "new", "outside"]
    assert acting == [None]
    late = "SELECT count(*) FROM messages WHERE content IN ('open', 'again', 'new', 'outside')"
    assert await stage.sql(late) == [(0,)]


async def test_a_turn_stopped_or_taken_before_its_agent_starts_never_calls_the_agent(
    stage: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    user, organization = await stage.member("a")
    agent = ScriptedAgent(said("never"))
    # A stop that arrives between the claim and the start of the writer, which clears the stop
    # key of Redis: the flag of the row is read again before the agent.
    racing = await stage.admit(organization, user)
    start = TurnEventWriter.start

    async def stopped_meanwhile(writer: TurnEventWriter, *arguments: Any) -> Any:
        await stage.sql("UPDATE agent_turns SET cancel_requested_at = now() WHERE id = :t", t=racing)
        return await start(writer, *arguments)

    async with stage.running(stage.worker(agent)):
        monkeypatch.setattr(TurnEventWriter, "start", stopped_meanwhile)
        assert outcome(await stage.ended(racing)) == ("cancelled", None)
    monkeypatch.setattr(TurnEventWriter, "start", start)
    # A stop requested between the admission and the claim: the turn is never claimed, and the
    # sweep ends it as the stop would have, its start given back.
    stopped = await stage.admit(organization, user)
    await stage.sql("UPDATE agent_turns SET cancel_requested_at = now() WHERE id = :t", t=stopped)
    # Another writer already holds the keys of this turn with a higher token.
    taken = await stage.admit(organization, user)
    await stage.redis.set(turn_keys(organization, taken).owner, "5")
    worker = stage.worker(agent)
    async with stage.running(worker):
        await until(lambda: _running(stage, taken))
        await until(lambda: worker.idle)
    assert (await stage.state(stopped)).status == "queued", "never claimed"
    assert agent.calls == []
    # The turn it does not own is left to the sweep, once its lease has expired.
    assert await stage.sweep() == 1
    assert (*outcome(await stage.state(stopped)), (await stage.state(stopped)).attempt) == ("cancelled", None, 0)
    assert await stage.messages(stopped) == []
    assert await stage.sql("SELECT turn_id FROM turn_starts WHERE turn_id = :t", t=stopped) == []
    await stage.sql("UPDATE agent_turns SET lease_expires_at = now() - interval '1 second' WHERE id = :t", t=taken)
    assert await stage.sweep() == 1
    assert outcome(await stage.state(taken)) == ("failed", "turn_interrupted")


async def test_only_a_turn_never_claimed_gives_its_start_back(stage: Stage) -> None:
    user, organization = await stage.member("a")
    continued = await stage.admit(organization, user)
    await stage.waited(continued, ran=1.0)  # queued again, after a segment that ran
    async with stage.system() as session:
        assert await end_turn(session, stage.redis, await stage.state(continued), TurnStatus.CANCELLED)
    assert await stage.sql("SELECT turn_id FROM turn_starts") == [(continued,)], "a turn that ran counts as one"


def test_the_worker_listens_with_the_application_login() -> None:
    """``LISTEN`` needs no right of the owner: the connection is the application login's."""
    url = make_url(application_dsn())
    assert (url.username, url.drivername) == (settings.POSTGRES_APP_USER, "postgresql")
    assert inspect.signature(serve).parameters["listen_dsn"].default is application_dsn


@pytest.mark.parametrize("ender", ["worker", "sweep"])
async def test_a_new_prompt_and_the_end_of_a_turn_take_their_locks_in_one_order(
    stage: Stage, monkeypatch: pytest.MonkeyPatch, ender: str
) -> None:
    """A request admits a turn in a conversation while the worker, or the sweep, ends the open
    one: both lock the turn, then the conversation, so neither waits for the other in a circle,
    and the answer of the turn that ends is kept."""
    user, organization = await stage.member("a")
    reached, resume = asyncio.Event(), asyncio.Event()
    create = conversation_repo.create_message

    async def paused(db: Any, **message: Any) -> Any:
        if message.get("turn_id") is not None:  # the end of the turn holds the lock of its row
            reached.set()
            await resume.wait()
        return await create(db, **message)

    monkeypatch.setattr(conversation_repo, "create_message", paused)
    if ender == "worker":
        ending = await stage.prompt(organization, user)
        running = asyncio.create_task(stage.worker(ScriptedAgent(said("the answer"))).run())
    else:
        ending = await stage.interrupted(organization, user, "the answer")
        running = asyncio.create_task(stage.sweep())
    conversation = (await stage.state(ending)).conversation_id
    await asyncio.wait_for(reached.wait(), WAIT)
    request = asyncio.create_task(stage.prompt(organization, user, conversation))
    await asyncio.sleep(0.5)
    assert not request.done(), "the request waits for the turn that is ending"
    resume.set()
    following = await asyncio.wait_for(request, WAIT)  # no deadlock, no lock timeout
    ended = await stage.ended(ending)
    assert ended.status == ("completed" if ender == "worker" else "failed")
    kind = "complete" if ender == "worker" else "incomplete"
    assert await stage.messages(ending) == [("assistant", "the answer", kind)], "the answer is not lost"
    assert (await stage.state(following)).conversation_id == conversation
    running.cancel()
    await asyncio.gather(running, return_exceptions=True)


# The real process (``serve``, as ``python -m app.worker.turn_worker`` runs it) with a scripted
# agent: its turn says a word, then waits for the file the test creates.
PROCESS = """
import asyncio, pathlib, sys
from ag_ui.core import TextMessageContentEvent
from app.worker.turn_worker import serve
from tests.fakes import ScriptedAgent

async def gate(turn):
    while not pathlib.Path(sys.argv[1]).exists():
        try:
            await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            if sys.argv[2] != "shielding":
                raise

limits = {"time_budget": 1.0, "cancel_grace": 0.5} if sys.argv[2] == "shielding" else {}
asyncio.run(serve(ScriptedAgent(TextMessageContentEvent(message_id="m", delta="started"), gate), **limits))
"""
PROCESS_START = 60.0  # seconds a new interpreter may take to import the application


@asynccontextmanager
async def process_database() -> AsyncIterator[tuple[str, SegregatedDatabase]]:
    """A database of its own for a worker process, which reads its database from the environment
    (``POSTGRES_DB``) and so cannot be given a throwaway schema; dropped afterwards."""
    name = f"{settings.POSTGRES_DB}_worker_{uuid.uuid4().hex[:8]}"
    admin = create_async_engine(settings.DATABASE_URL, isolation_level="AUTOCOMMIT")
    engine = create_async_engine(make_url(settings.DATABASE_URL).set(database=name))
    try:
        async with admin.connect() as connection:
            await connection.execute(text(f'CREATE DATABASE "{name}"'))
        async with engine.begin() as connection:
            await connection.run_sync(create_segregated_schema, "public")
        maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        yield name, SegregatedDatabase(system=maker, app=maker)
    finally:
        await engine.dispose()
        async with admin.connect() as connection:
            await connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await admin.dispose()


@pytest.mark.parametrize("agent", ["cooperative", "shielding"])
async def test_the_worker_process_stops_claiming_on_sigterm_and_exits_once_its_turn_ended(
    tmp_path: Path, agent: str
) -> None:
    await require_postgres("turn worker")
    gate, log = tmp_path / "gate", tmp_path / "worker.log"
    async with live_redis("turn worker") as redis, process_database() as (name, db):
        stage = Stage(db, redis)
        user, organization = await stage.member("a")
        with log.open("wb") as output:
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-c", PROCESS, str(gate), agent, cwd=Path(__file__).resolve().parents[1],
                env={**os.environ, "POSTGRES_DB": name, "APP_PROCESS": "turn_worker"}, stdout=output, stderr=output,
            )
        try:
            first = await stage.admit(organization, user)
            if agent == "shielding":
                # An agent that ignores every cancellation: its turn ends at the budget, and the
                # process still exits, within its grace and a margin, without waiting for it.
                assert outcome(await until(lambda: _terminal(stage, first), PROCESS_START)) == ("failed", "turn_timeout")
                process.send_signal(signal.SIGTERM)
                assert await asyncio.wait_for(process.wait(), 0.5 + 5.0) == 0, log.read_text()
                assert "turn_worker_abandoned_agents" in log.read_text()
                return
            await until(lambda: _has_text(stage, first), PROCESS_START)  # the turn runs, at its gate
            process.send_signal(signal.SIGTERM)
            second = await stage.admit(organization, user)
            await asyncio.sleep(1.5)  # longer than one poll of the process
            assert process.returncode is None, "the process waits for its turn"
            gate.touch()
            assert await asyncio.wait_for(process.wait(), WAIT) == 0, log.read_text()
            assert outcome(await stage.state(first)) == ("completed", None)
            assert await stage.messages(first) == [("assistant", "started", "complete")]
            waiting = await stage.state(second)
            assert (waiting.status, waiting.attempt) == ("queued", 0), "nothing is claimed after the signal"
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
            for turn, owner in stage.organizations.items():
                await redis.delete(*turn_keys(owner, turn).redis_keys())


# --- The run of a segment, the stored answer and the usage of a turn (#130) ---------------------


async def test_a_continuation_names_the_run_before_it_and_every_event_its_turn_and_segment(stage: Stage) -> None:
    user, organization = await stage.member("a")
    first, continued = [await stage.admit(organization, user) for _ in range(2)]
    await stage.waited(continued, ran=1)  # its second segment is queued
    async with stage.running(stage.worker(ScriptedAgent(said("Hello")))):
        done = [await stage.ended(turn) for turn in (first, continued)]

    for turn, state, parent in ((first, done[0], None), (continued, done[1], segment_run_id(continued, 0))):
        events = await stage.events(turn)
        run = segment_run_id(turn, state.segment)
        assert [events[0]["type"], events[-1]["type"]] == ["RUN_STARTED", "RUN_FINISHED"]
        assert (events[0]["runId"], events[-1]["runId"], events[0].get("parentRunId")) == (run, run, parent)
        assert events[0]["threadId"] == str(state.conversation_id)
        assert all(event["metadata"] == turn_metadata(turn, state.segment) for event in events), events

        async def view(state: Any = state) -> TurnView:
            return TurnView(TurnPhase.ENDED, state.last_seq)

        read = [item async for item in read_events(stage.redis, turn_keys(organization, turn), 0, view)]
        assert [item.event["metadata"] for item in read] == [  # type: ignore[union-attr]
            {**turn_metadata(turn, state.segment), "seq": number} for number in range(1, len(events) + 1)
        ]
    assert done[1].segment == 1 and segment_run_id(continued, 1) != segment_run_id(continued, 0)
    assert segment_run_id(first, 0) != segment_run_id(continued, 0), "a run belongs to one turn"


async def test_the_answer_is_stored_with_its_thinking_and_its_tool_calls(stage: Stage) -> None:
    """What is stored is what was streamed: the text deltas joined, the thinking, each tool call
    with its result. A failed segment stores the same as an incomplete message."""
    user, organization = await stage.member("a")
    completed, failed = [await stage.admit(organization, user) for _ in range(2)]
    model = (settings.AI_AVAILABLE_MODELS or [None])[0]  # the model chosen for the turn
    options = json.dumps({"model": model, "a key of a later version": 1})
    await stage.sql("UPDATE agent_turn_data SET options = CAST(:o AS jsonb) WHERE turn_id = :t", o=options, t=completed)

    async def fail_the_second(turn: TurnContext) -> None:
        if turn.id == failed:
            raise RuntimeError("a private detail")
        turn.ran_model(f"ran-{turn.options.model}")  # the agent says which model it ran

    agent = ScriptedAgent(
        ReasoningMessageStartEvent(message_id="r1"),
        ReasoningMessageContentEvent(message_id="r1", delta="First, the sources."),
        said("Hello, "),
        ToolCallStartEvent(tool_call_id="c1", tool_call_name="search_documents"),
        ToolCallArgsEvent(tool_call_id="c1", delta='{"query": '),
        ToolCallArgsEvent(tool_call_id="c1", delta='"returns"}'),
        ToolCallResultEvent(message_id="t1", tool_call_id="c1", content="returns-policy.md: 30 days"),
        ToolCallStartEvent(tool_call_id="c2", tool_call_name="never_returned"),
        ToolCallArgsEvent(tool_call_id="c2", delta='{"cut": '),
        TextMessageContentEvent(message_id="other", delta="a subagent", subagent_run_id="s"),
        ReasoningMessageStartEvent(message_id="r2"),
        ReasoningMessageContentEvent(message_id="r2", delta="Then the answer."),
        fail_the_second,
        said("world"),
    )
    async with stage.running(stage.worker(agent)):
        states = [await stage.ended(turn) for turn in (completed, failed)]

    assert [outcome(state) for state in states] == [("completed", None), ("failed", "turn_failed")]
    thinking = "First, the sources.\n\nThen the answer."
    calls = [("search_documents", {"query": "returns"}, "returns-policy.md: 30 days", "completed"), ("never_returned", {}, "", "failed")]
    expected = {
        completed: ("Hello, world", thinking, f"ran-{model}", "complete"),
        failed: ("Hello, ", thinking, None, "incomplete"),  # its agent named no model
    }
    for turn, stored in expected.items():
        rows = await stage.sql("SELECT id, content, thinking, model_name, status FROM messages WHERE turn_id = :t", t=turn)
        assert [tuple(row)[1:] for row in rows] == [stored]
        streamed = [e["delta"] for e in await stage.events(turn) if e["type"] == "TEXT_MESSAGE_CONTENT" and "subagentRunId" not in e]
        assert "".join(streamed) == stored[0], "the stored text is the text of the stream"
        tools = await stage.sql(
            "SELECT tool_name, args, result, status FROM tool_calls WHERE message_id = :m ORDER BY tool_call_id", m=rows[0].id
        )
        assert [tuple(row) for row in tools] == calls


async def test_a_segment_that_only_called_tools_stores_them_and_one_that_said_nothing_stores_nothing(stage: Stage) -> None:
    user, organization = await stage.member("a")
    silent, tools_only = [await stage.admit(organization, user) for _ in range(2)]

    async def call_a_tool(turn: TurnContext) -> None:
        if turn.id == silent:
            raise RuntimeError("before anything")

    agent = ScriptedAgent(call_a_tool, ToolCallStartEvent(tool_call_id="c", tool_call_name="current_datetime"), RuntimeError())
    async with stage.running(stage.worker(agent)):
        assert [outcome(await stage.ended(turn)) for turn in (silent, tools_only)] == [("failed", "turn_failed")] * 2
    assert await stage.messages(silent) == []
    assert await stage.messages(tools_only) == [("assistant", "", "incomplete")]


@pytest.mark.parametrize(
    "options", ['{"model": ["not", "a", "name"]}', '{"model": "not-offered:any-model"}'], ids=["unreadable", "not offered"]
)
async def test_options_that_cannot_be_read_fail_the_turn_before_its_agent(stage: Stage, options: str) -> None:
    """Options that are not a ``TurnOptions``, or name a model outside ``AI_AVAILABLE_MODELS``
    (stored before the model was withdrawn, or by a writer that skipped admission)."""
    user, organization = await stage.member("a")
    turn = await stage.admit(organization, user)
    await stage.sql("UPDATE agent_turn_data SET options = CAST(:o AS jsonb) WHERE turn_id = :t", o=options, t=turn)
    agent = ScriptedAgent(said("never"))
    async with stage.running(stage.worker(agent)):
        assert outcome(await stage.ended(turn)) == ("failed", "turn_failed")
    assert agent.calls == [] and await stage.messages(turn) == []


async def test_usage_is_written_under_the_turn_before_its_end_and_counted_once(
    stage: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A call that ended is written with the counts of its provider, one still running when the
    segment ends is estimated; both are in the database when the terminal write begins."""
    user, organization = await stage.member("a")
    turn = await stage.admit(organization, user)
    found_at_the_end: list[list[tuple[Any, ...]]] = []

    async def model_calls(context: TurnContext) -> None:
        usage_metering.start_call("ended", provider="p", model="m", input_characters=400)
        usage_metering.end_call("ended", provider="p", model="m", input_tokens=10, output_tokens=5)
        usage_metering.start_call("running", provider="p", model="m", input_characters=400)
        usage_metering.add_output("running", 40)

    async def ending(db: Any, redis: Any, row: Any, *args: Any, **options: Any) -> bool:
        found_at_the_end.append(await stage.usage(row.id))
        return await end_turn(db, redis, row, *args, **options)

    monkeypatch.setattr(turn_worker, "end_turn", ending)
    with stage.metering():
        async with stage.running(stage.worker(ScriptedAgent(model_calls, said("done")))):
            done = await stage.ended(turn)
        await usage_metering.finish_writes()

    assert outcome(done) == ("completed", None)
    assert found_at_the_end == [[(10, 5, False), (100, 10, True)]], "written before the terminal write"
    assert await stage.usage(turn) == found_at_the_end[0], "and nothing more after it"
    named = await stage.sql("SELECT DISTINCT organization_id, user_id, conversation_id FROM usage_events WHERE turn_id = :t", t=turn)
    assert [tuple(row) for row in named] == [(organization, user, done.conversation_id)]
    assert await stage.sql("SELECT turn_id FROM turn_starts") == [(turn,)], "one turn start, admitted"


async def test_an_agent_left_behind_writes_no_second_row_for_a_call_already_recorded(
    stage: Stage, caplog: pytest.LogCaptureFixture
) -> None:
    """The call still running at the time budget is recorded, estimated, before the turn ends.
    When the agent that ignored its cancellation ends it later, nothing more is written."""
    user, organization = await stage.member("a")
    turn = await stage.admit(organization, user)
    release = asyncio.Event()
    late: list[str] = []

    async def stubborn(context: TurnContext) -> None:
        usage_metering.start_call("slow", provider="p", model="m", input_characters=400)
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()  # swallows the cancellation and goes on
        usage_metering.end_call("slow", provider="p", model="m", input_tokens=999, output_tokens=999)
        usage_metering.start_call("another", provider="p", model="m", input_characters=400)
        usage_metering.end_call("another", provider="p", model="m", input_tokens=7, output_tokens=7)
        try:
            usage_metering.require_payer()
        except usage_metering.UnattributedUsageError:
            late.append("refused")

    worker = stage.worker(ScriptedAgent(stubborn), time_budget=0.3, cancel_grace=0.1)
    with stage.metering():
        async with stage.running(worker):
            assert outcome(await stage.ended(turn)) == ("failed", "turn_timeout")
            recorded = await stage.usage(turn)
            release.set()
            await until(lambda: worker.idle)
        await usage_metering.finish_writes()

    assert recorded == [(100, 0, True)]
    assert late == ["refused"], "a model call of an agent whose turn ended has no payer"
    refusals = [record for record in caplog.records if record.message == "usage_unattributed_call"]
    assert [(record.in_turn, record.reason) for record in refusals] == [(True, "turn_ended")]  # type: ignore[attr-defined]
    assert await stage.usage(turn) == recorded


async def test_an_agent_left_behind_adds_nothing_to_the_answer_or_to_the_stream(
    stage: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent that ignored its cancellation goes on while the answer of its turn is being
    stored: what it says then enters neither the message nor the stream, so the stored text is
    still the text of the stream (review of #147)."""
    user, organization = await stage.member("a")
    turn = await stage.admit(organization, user)
    release = asyncio.Event()
    create_message = conversation_repo.create_message

    async def stubborn(context: TurnContext) -> None:
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()  # swallows the cancellation and goes on

    async def slow_create_message(db: AsyncSession, **message: Any) -> Any:
        release.set()  # the agent goes on while the terminal write is in progress
        await asyncio.sleep(0.3)
        return await create_message(db, **message)

    monkeypatch.setattr(conversation_repo, "create_message", slow_create_message)
    late = (said("late"), ToolCallStartEvent(tool_call_id="late", tool_call_name="late"))
    worker = stage.worker(ScriptedAgent(said("before "), stubborn, *late), time_budget=0.3, cancel_grace=0.1)
    async with stage.running(worker):
        assert outcome(await stage.ended(turn)) == ("failed", "turn_timeout")
        await until(lambda: worker.idle)

    events = await stage.events(turn)
    streamed = "".join(event["delta"] for event in events if event["type"] == "TEXT_MESSAGE_CONTENT")
    assert release.is_set() and streamed == "before "
    assert await stage.messages(turn) == [("assistant", streamed, "incomplete")]
    assert "TOOL_CALL_START" not in {event["type"] for event in events}
    assert await stage.sql("SELECT count(*) FROM tool_calls") == [(0,)]


async def test_the_sweep_stores_what_the_stream_holds_by_the_rule_of_the_worker(stage: Stage) -> None:
    """Thinking and tool calls too, a subagent's text left out: one rule (``Transcript``) for the
    worker of a segment and for whoever ends a turn without it."""
    user, organization = await stage.member("a")
    turn = await stage.interrupted(
        organization,
        user,
        "an earlier run",
        None,
        ReasoningMessageStartEvent(message_id="r"),
        ReasoningMessageContentEvent(message_id="r", delta="The sources first."),
        "kept ",
        TextMessageContentEvent(message_id="other", delta="a subagent", subagent_run_id="s"),
        ToolCallStartEvent(tool_call_id="c1", tool_call_name="search_documents"),
        ToolCallArgsEvent(tool_call_id="c1", delta='{"query": "returns"}'),
        ToolCallResultEvent(message_id="t", tool_call_id="c1", content="returns-policy.md: 30 days"),
        "whole",
    )
    assert await stage.sweep() == 1

    rows = await stage.sql("SELECT id, content, thinking, model_name, status FROM messages WHERE turn_id = :t", t=turn)
    assert [tuple(row)[1:] for row in rows] == [("kept whole", "The sources first.", None, "incomplete")]
    tools = await stage.sql("SELECT tool_name, args, result, status FROM tool_calls WHERE message_id = :m ORDER BY tool_call_id", m=rows[0].id)
    assert [tuple(row) for row in tools] == [
        ("flush", {}, "", "failed"),  # the call the stream ends with never returned
        ("search_documents", {"query": "returns"}, "returns-policy.md: 30 days", "completed"),
    ]
    assert all(event["metadata"] == turn_metadata(turn, 0) for event in await stage.events(turn))


@pytest.mark.parametrize("fmt", ["json", "text"])
async def test_a_whole_turn_leaves_no_content_in_its_logs_or_its_spans(stage: Stage, fmt: str) -> None:
    """The log trap over whole turns (threat model of 0006): one that completes, one that fails,
    one whose options cannot be read and one ended by the sweep. Their text, thinking, tool
    arguments and results, the message of the error and the options are in no log line, at any
    level, and in no span."""
    canary = {name: f"canary-{name}-{uuid.uuid4().hex}" for name in ("text", "thinking", "arguments", "result", "error", "option")}
    said_all = (
        ReasoningMessageStartEvent(message_id="r"),
        ReasoningMessageContentEvent(message_id="r", delta=canary["thinking"]),
        said(canary["text"]),
        ToolCallStartEvent(tool_call_id="c", tool_call_name="search_documents"),
        ToolCallArgsEvent(tool_call_id="c", delta=json.dumps({"query": canary["arguments"]})),
        ToolCallResultEvent(message_id="t", tool_call_id="c", content=canary["result"]),
    )
    user, organization = await stage.member("a")
    completed, failed, unreadable = [await stage.admit(organization, user) for _ in range(3)]
    options = json.dumps({"model": [canary["option"]]})
    await stage.sql("UPDATE agent_turn_data SET options = CAST(:o AS jsonb) WHERE turn_id = :t", o=options, t=unreadable)

    async def model_call(turn: TurnContext) -> None:
        usage_metering.start_call("call", provider="p", model="m", input_characters=len(canary["text"]))
        if turn.id == failed:
            raise RuntimeError(canary["error"])

    spans = global_spans()
    setup_logging(level="DEBUG", fmt=fmt)
    written = io.StringIO()
    next(h for h in logging.getLogger().handlers if isinstance(h, _AppHandler)).setStream(written)
    try:
        with stage.metering():
            async with stage.running(stage.worker(ScriptedAgent(*said_all, model_call))):
                states = [await stage.ended(turn) for turn in (completed, failed, unreadable)]
            await usage_metering.finish_writes()
        swept = await stage.interrupted(organization, user, *said_all)
        assert await stage.sweep() == 1
        stopped = await stage.prompt(organization, user, content=canary["text"])
        await stage.stop(Principal(user_id=user, organization_id=organization), stopped)
    finally:
        setup_logging()

    assert [outcome(state) for state in states] == [("completed", None), ("failed", "turn_failed"), ("failed", "turn_failed")]
    stored = await stage.sql("SELECT content, thinking FROM messages WHERE turn_id = ANY(:t) ORDER BY turn_id", t=[completed, failed, swept])
    assert [tuple(row) for row in stored] == [(canary["text"], canary["thinking"])] * 3, "the content was there to leak"
    logs = written.getvalue()
    requested = [json.loads(line) for line in logs.splitlines() if fmt == "json" and "turn_stop_requested" in line]
    if fmt == "json":
        # The stop names the turn, its state and the kind of principal: no organization, no user.
        assert [{k: v for k, v in line.items() if k in ("turn_id", "state", "principal", "impersonated")} for line in requested] == [
            {"turn_id": str(stopped), "state": "queued", "principal": "person", "impersonated": False}
        ]
        assert not {"organization_id", "user_id"} & set(requested[0])
    for line in ("turn_claimed", "turn_ended", "turn_agent_failed", "turn_options_invalid", "turn_stop_requested"):
        assert line in logs, f"{line} was not logged: the trap would pass vacuously"
    turn_spans = [span for span in spans.get_finished_spans() if span.name == telemetry_context.TURN_SPAN]
    assert len(turn_spans) == 2, "a span for each turn whose agent ran"
    traces = "".join(span.to_json() for span in spans.get_finished_spans())
    # The identifiers are there (a text line carries the message only), the content is not.
    assert str(completed) in traces and (str(completed) in logs) == (fmt == "json")
    leaked = [name for name, value in canary.items() if value in logs or value in traces]
    assert leaked == [], f"content of a turn in its logs or spans: {leaked}"


async def test_an_append_cancelled_in_flight_leaves_a_gap_so_readers_resync_to_the_stored_answer(
    stage: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The time budget cancels the run while an append is in flight: the event is in the stored
    answer and may not be in the stream. The terminal event then skips a number, so a reader
    sees a gap and reloads the conversation: stored and streamed are equal, or the reader
    resyncs (confirmation review of #147)."""
    user, organization = await stage.member("a")
    turn = await stage.admit(organization, user)
    append = TurnEventWriter._run

    async def slow_append(writer: TurnEventWriter, mode: str, payload: str, **options: Any) -> Any:
        if mode == "append" and "inflight" in payload:
            await asyncio.sleep(WAIT)  # never answers within the budget of the turn
        return await append(writer, mode, payload, **options)

    monkeypatch.setattr(TurnEventWriter, "_run", slow_append)
    agent = ScriptedAgent(said("inflight "), ToolCallStartEvent(tool_call_id="c", tool_call_name="inflight"))
    async with stage.running(stage.worker(agent, time_budget=0.3, cancel_grace=0.5)):
        done = await stage.ended(turn)

    assert outcome(done) == ("failed", "turn_timeout")
    events = await stage.events(turn)
    assert [event["type"] for event in events] == ["RUN_STARTED", "TEXT_MESSAGE_START", "RUN_ERROR"], "no text was streamed"
    rows = await stage.sql("SELECT id, content, status FROM messages WHERE turn_id = :t", t=turn)
    assert [tuple(row)[1:] for row in rows] == [("inflight ", "incomplete")], "the stored answer has it"
    assert done.last_seq == 4, "the terminal event skipped a number"

    async def view() -> TurnView:
        return TurnView(TurnPhase.ENDED, done.last_seq)

    read = [item async for item in read_events(stage.redis, turn_keys(organization, turn), 0, view)]
    assert [getattr(item, "seq", item) for item in read] == [1, 2, Resync(ResyncReason.GAP)]


# The stop control (#132): only the principal that started a turn stops it.


async def test_a_stop_of_a_queued_turn_ends_it_and_gives_its_start_back(stage: Stage) -> None:
    user, organization = await stage.member("a")
    me = Principal(user_id=user, organization_id=organization)
    turn = await stage.prompt(organization, user)
    assert await stage.stop(me, turn) == TurnStop(QUEUED, StopOutcome.ENDED)
    state = await stage.state(turn)
    assert (*outcome(state), state.attempt) == ("cancelled", None, 0) and state.cancel_requested_at is not None
    assert [(event["type"], event["code"]) for event in await stage.events(turn)] == [("RUN_ERROR", "cancelled")]
    assert await stage.sql("SELECT turn_id FROM turn_starts") == [], "a turn never claimed counts for nothing"
    # A turn that has ended is not changed by a second stop, and no worker claims it.
    assert await stage.stop(me, turn) == TurnStop(TurnStatus.CANCELLED, StopOutcome.ALREADY_ENDED)
    assert await stage.state(turn) == state
    agent = ScriptedAgent(said("never"))
    async with stage.running(stage.worker(agent)):
        await asyncio.sleep(0.2)
    assert agent.calls == []


async def test_a_stop_of_a_running_turn_keeps_its_partial_answer_bills_its_calls_and_keeps_its_start(
    stage: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stop key of Redis reaches the worker at its next event that is written (a delta waits
    for its batch): the renewal is too slow here to be the one that tells it."""
    user, organization = await stage.member("a")
    me = Principal(user_id=user, organization_id=organization)
    turn = await stage.prompt(organization, user)
    gate = asyncio.Event()
    found_at_the_end: list[list[tuple[Any, ...]]] = []

    async def model_call(context: TurnContext) -> None:
        usage_metering.start_call("ended", provider="p", model="m", input_characters=400)
        usage_metering.end_call("ended", provider="p", model="m", input_tokens=10, output_tokens=5)

    async def ending(db: Any, redis: Any, row: Any, *args: Any, **options: Any) -> bool:
        found_at_the_end.append(await stage.usage(row.id))
        return await end_turn(db, redis, row, *args, **options)

    monkeypatch.setattr(turn_worker, "end_turn", ending)
    refused = ToolCallStartEvent(tool_call_id="c", tool_call_name="never_run")
    agent = ScriptedAgent(model_call, said("so far"), gate, refused, asyncio.Event())
    with stage.metering():
        async with stage.running(stage.worker(agent, renew_seconds=3 * WAIT)):
            await until(lambda: _streamed(stage, turn, "so far"))
            assert await stage.stop(me, turn) == TurnStop(RUNNING, StopOutcome.SIGNALLED)
            gate.set()
            done = await stage.ended(turn)
        await usage_metering.finish_writes()

    assert (*outcome(done), done.attempt) == ("cancelled", None, 1)
    assert await stage.messages(turn) == [("assistant", "so far", "incomplete")]
    assert found_at_the_end == [[(10, 5, False)]], "the calls made are billed before the terminal write"
    assert await stage.usage(turn) == found_at_the_end[0]
    assert await stage.sql("SELECT turn_id FROM turn_starts") == [(turn,)], "a turn that ran counts as one"
    assert (await stage.events(turn))[-1]["type"] == "RUN_ERROR"


async def test_with_redis_unavailable_a_stop_reaches_the_worker_at_its_next_lease_renewal(stage: Stage) -> None:
    user, organization = await stage.member("a")
    me = Principal(user_id=user, organization_id=organization)
    turn = await stage.prompt(organization, user)
    renew = 0.2
    unreachable = aioredis.from_url("redis://127.0.0.1:9/0", decode_responses=True)
    try:
        async with stage.running(stage.worker(ScriptedAgent(said("so far"), asyncio.Event()), renew_seconds=renew)):
            await until(lambda: _streamed(stage, turn, "so far"))
            assert await stage.stop(me, turn, unreachable) == TurnStop(RUNNING, StopOutcome.SIGNALLED)
            stopped_at = time.monotonic()
            done = await stage.ended(turn)
            elapsed = time.monotonic() - stopped_at
    finally:
        await unreachable.aclose()
    assert not await stage.redis.exists(turn_keys(organization, turn).cancel), "the stop never reached Redis"
    assert outcome(done) == ("cancelled", None)
    assert elapsed < renew + 1.0, "the flag is read at the next renewal"
    assert await stage.messages(turn) == [("assistant", "so far", "incomplete")]


async def test_a_stop_and_a_claim_at_once_end_the_turn_once_whichever_comes_first(stage: Stage) -> None:
    user, organization = await stage.member("a")
    me = Principal(user_id=user, organization_id=organization)
    # The claim holds the row: the stop waits for it, then finds the turn running and flags it.
    claimed = await stage.prompt(organization, user)
    async with stage.system() as session:
        row = await agent_turn_repo.claim(session, lease_seconds=30, organization_limit=99)
        assert row is not None and row.id == claimed
        stop = asyncio.create_task(stage.stop(me, claimed))
        await asyncio.sleep(0.3)
        assert not stop.done(), "the stop waits for the claim"
    assert await stop == TurnStop(RUNNING, StopOutcome.SIGNALLED)
    async with stage.system() as session:
        assert await agent_turn_repo.renew_lease(session, claimed, attempt=1, lease_seconds=30) is True
    # The stop holds the row first: the flag is committed before the claim, which skips the turn.
    stopped = await stage.prompt(organization, user, content="again")
    request_stop = agent_turn_repo.request_stop
    claims: list[Any] = []

    async def claim_in_between(db: Any, turn_id: uuid.UUID) -> Any:
        found = await request_stop(db, turn_id)
        await db.commit()
        async with stage.system() as session:
            claims.append(await agent_turn_repo.claim(session, lease_seconds=30, organization_limit=99))
        return found

    with patch.object(agent_turn_repo, "request_stop", claim_in_between):
        assert await stage.stop(me, stopped) == TurnStop(QUEUED, StopOutcome.ENDED)
    assert claims == [None]
    assert outcome(await stage.state(stopped)) == ("cancelled", None)


async def test_only_the_principal_that_started_a_turn_stops_it(stage: Stage) -> None:
    """Maintainer decision (#132): another editor of the conversation, a member of another
    organization or another key of the organization gets the refusal of a turn that does not
    exist, and nothing changes."""
    owner, organization = await stage.member("a")
    editor, _ = await stage.member("b", organization)
    outsider, elsewhere = await stage.member("c")
    chat = await stage.row("conversations", user_id=owner, organization_id=organization)
    await stage.row("conversation_shares", conversation_id=chat, shared_by=owner, shared_with=editor, permission="edit")
    mine = await stage.prompt(organization, owner, chat)
    key = await stage.row(
        "api_keys", organization_id=organization, name="erp", prefix=f"key_{uuid.uuid4().hex[:12]}",
        secret_hash="0" * 64, scopes=[Scope.AGENT_RUN.value],
    )
    others = [
        Principal(user_id=editor, organization_id=organization),
        Principal(user_id=outsider, organization_id=elsewhere),
        Principal(user_id=outsider, organization_id=organization),  # not a member there
        Principal(organization_id=organization, service=True, scopes=effective_scopes([Scope.AGENT_RUN]),
                  api_key=key, api_key_lineage=key),
    ]
    for principal in others:
        with pytest.raises(NotFoundError):
            await stage.stop(principal, mine)
    with pytest.raises(NotFoundError):
        await stage.stop(Principal(user_id=owner, organization_id=organization), uuid.uuid4())
    state = await stage.state(mine)
    assert (state.status, state.cancel_requested_at) == ("queued", None)
    # A turn the editor started on the same conversation is the editor's to stop, not the owner's.
    await stage.stop(Principal(user_id=owner, organization_id=organization), mine)
    theirs = await stage.prompt(organization, editor, chat, content="mine")
    with pytest.raises(NotFoundError):
        await stage.stop(Principal(user_id=owner, organization_id=organization), theirs)
    assert (await stage.stop(Principal(user_id=editor, organization_id=organization), theirs)).outcome is StopOutcome.ENDED


async def _streamed(stage: Stage, turn: uuid.UUID, text: str) -> bool:
    return text in "".join(event.get("delta", "") for event in await stage.events(turn))


async def test_a_stop_that_cannot_end_its_turn_says_so_and_the_sweep_ends_it(
    stage: Stage, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The conversation keeps its turn in progress until the sweep: the caller is told the stop
    was deferred, not that it ended the turn."""
    user, organization = await stage.member("a")
    turn = await stage.prompt(organization, user)

    async def failing(*args: Any, **options: Any) -> bool:
        raise RuntimeError("the database went away")

    monkeypatch.setattr(turns_service, "end_turn", failing)
    with caplog.at_level("INFO"):
        stopped = await stage.stop(Principal(user_id=user, organization_id=organization), turn)
    assert stopped == TurnStop(QUEUED, StopOutcome.DEFERRED)
    assert "turn_stop_deferred" in {record.message for record in caplog.records}
    state = await stage.state(turn)
    assert state.status == "queued" and state.cancel_requested_at is not None
    monkeypatch.setattr(turns_service, "end_turn", end_turn)
    assert await stage.sweep() == 1
    assert outcome(await stage.state(turn)) == ("cancelled", None)


async def test_a_running_turn_whose_stop_was_requested_and_whose_lease_expired_ends_as_interrupted(
    stage: Stage,
) -> None:
    """Record 0006: an expired lease is a worker that died; the sweep ends it as
    ``turn_interrupted`` whatever the flag, so the interruption is counted and logged."""
    user, organization = await stage.member("a")
    turn = await stage.interrupted(organization, user, "so far")
    await stage.sql("UPDATE agent_turns SET cancel_requested_at = now() WHERE id = :t", t=turn)
    assert await stage.sweep() == 1
    assert outcome(await stage.state(turn)) == ("failed", "turn_interrupted")
    assert await stage.messages(turn) == [("assistant", "so far", "incomplete")]
