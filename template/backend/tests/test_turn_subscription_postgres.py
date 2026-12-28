"""The subscriber of a turn's event log, against a real PostgreSQL and a live Redis (Keelstone,
decision record 0006, Delivery).

Turns run on the turn worker with a scripted agent (``tests/fakes.ScriptedAgent``); a gate (an
``asyncio.Event`` in its script) holds a turn mid-answer while a test subscribes, resumes, fills
the pool or suspends a member. A subscription reads as a request does, in the application
login under row level security, with its principal bound.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import patch

import pytest
from ag_ui.core import CustomEvent, Event, ToolCallArgsEvent, ToolCallResultEvent, ToolCallStartEvent
from pydantic import TypeAdapter

from app.api import deps
from app.core.exceptions import NotFoundError
from app.core.turns import turn_metadata
from app.db.session import _managed_session
from app.db.tenancy import Principal
from app.services.turn_events import Resync, ResyncReason, StreamEvent, Transcript, turn_keys
from app.services import turn_subscription
from app.services import turns as turns_service
from app.services.turn_subscription import (
    RECHECK_EVENTS,
    CloseReason,
    Subscription,
    SubscriptionRefused,
    TurnSubscribers,
)
from tests import test_turn_worker_postgres as worker_tests
from tests.fakes import ScriptedAgent
from tests.postgres import acting_as

pytestmark = pytest.mark.anyio

Stage = worker_tests.Stage
stage = worker_tests.stage  # the fixture: a segregated database and a live Redis
said, until = worker_tests.said, worker_tests.until
BLOCK = 0.2  # seconds of one blocking read in these tests
WAIT = worker_tests.WAIT
EVENT = TypeAdapter[Any](Event)
LOGGER = "app.services.turn_subscription"
Item = StreamEvent | Resync


async def always() -> bool:
    return True


@asynccontextmanager
async def pool(stage: Stage, capacity: int = 10, **options: Any) -> AsyncIterator[TurnSubscribers]:
    """The subscribers of one process, on the throwaway schema."""
    requests = lambda: _managed_session(stage.db.app)  # noqa: E731 - a session factory
    options = {"system": stage.system, "block_seconds": BLOCK, **options}
    subscribers = TurnSubscribers(capacity, requests=requests, **options)
    try:
        yield subscribers
    finally:
        await subscribers.aclose()


@asynccontextmanager
async def subscription(
    subscribers: TurnSubscribers, turn: uuid.UUID, principal: Principal, after: int = 0, **checks: Any
) -> AsyncIterator[Subscription]:
    checks = {"still_allowed": always, "recheck_seconds": 3600.0, **checks}
    with acting_as(principal):
        async with subscribers.open(turn, after=after, transport="test", **checks) as opened:
            yield opened


async def read(source: Subscription, count: int | None = None) -> list[Item]:
    """The next ``count`` items, or every item to the end of the subscription."""
    items: list[Item] = []
    async with asyncio.timeout(WAIT):
        async for item in source:
            items.append(item)
            if count is not None and len(items) == count:
                break
    return items


def in_use(subscribers: TurnSubscribers) -> int:
    """The Redis connections of the pool held by a subscription now."""
    return len(subscribers.redis.connection_pool._in_use_connections)  # type: ignore[attr-defined]


async def stored(stage: Stage, turn: uuid.UUID) -> list[StreamEvent]:
    """The entries of the turn's stream, as a subscriber must deliver them: the event with its
    number, the number of the entry the server assigned."""
    entries = await stage.redis.xrange(turn_keys(stage.organizations[turn], turn).events)
    events = []
    for entry_id, fields in entries:
        seq = int(entry_id.split("-")[0])
        event = json.loads(fields["event"])
        events.append(StreamEvent(seq, {**event, "metadata": {**event["metadata"], "seq": seq}}))
    return events


async def test_a_client_that_resumes_mid_turn_gets_the_rest_without_a_gap_or_a_repeat(stage: Stage) -> None:
    user, organization = await stage.member("a")
    gate = asyncio.Event()
    worker = stage.worker(ScriptedAgent(said("one "), gate, said("two")))
    me = Principal(user_id=user, organization_id=organization)
    async with stage.running(worker), pool(stage) as subscribers:
        turn = await stage.admit(organization, user)
        async with subscription(subscribers, turn, me) as first:
            before: list[Item] = []
            while not any(isinstance(item, StreamEvent) and item.event.get("delta") == "one " for item in before):
                before += await read(first, 1)
            assert first.reason is None, "the subscription is still open"
        assert first.reason is CloseReason.CLIENT_GONE
        gate.set()
        last = before[-1].seq  # type: ignore[union-attr]
        async with subscription(subscribers, turn, me, after=last) as second:
            after = await read(second)
        await stage.ended(turn)
    assert second.reason is CloseReason.ENDED
    assert before + after == await stored(stage, turn)
    numbers = [item.seq for item in before + after]  # type: ignore[union-attr]
    assert numbers == list(range(1, len(numbers) + 1))
    assert after[-1].event["type"] == "RUN_FINISHED"  # type: ignore[union-attr]


async def test_live_delivery_and_a_replay_from_zero_are_the_stream_event_by_event(
    stage: Stage, caplog: pytest.LogCaptureFixture
) -> None:
    """Subscribed before the claim, the client receives the turn live; a replay from 0 after the
    end receives the same events, each with the number of its entry. The log lines name the
    turn, never its organization or its user."""
    user, organization = await stage.member("a")
    gate = asyncio.Event()
    worker = stage.worker(ScriptedAgent(said("Hello, "), gate, said("world")))
    me = Principal(user_id=user, organization_id=organization)
    with caplog.at_level(logging.INFO, logger=LOGGER):
        async with pool(stage) as subscribers:
            turn = await stage.admit(organization, user)
            async with subscription(subscribers, turn, me) as live, stage.running(worker):
                first = await read(live, 2)
                gate.set()
                rest = await read(live)
            async with subscription(subscribers, turn, me) as replay:
                replayed = await read(replay)
    expected = await stored(stage, turn)
    assert first + rest == replayed == expected
    assert [item.event["metadata"] for item in expected] == [
        {**turn_metadata(turn, 0), "seq": number} for number in range(1, len(expected) + 1)
    ]
    lines = [record for record in caplog.records if record.name == LOGGER]
    assert [(line.message, line.reason) for line in lines if line.message.endswith("closed")] == [  # type: ignore[attr-defined]
        ("turn_subscription_closed", "ended"),
        ("turn_subscription_closed", "ended"),
    ]
    assert [line.message for line in lines].count("turn_subscription_opened") == 2
    for line in lines:
        assert (line.turn_id, line.transport) == (str(turn), "test")  # type: ignore[attr-defined]
        written = json.dumps(vars(line), default=str)
        assert str(organization) not in written and str(user) not in written
    closed = [line for line in lines if line.message == "turn_subscription_closed"]
    assert all(line.duration_seconds >= 0 and line.subscribers == 0 for line in closed)  # type: ignore[attr-defined]


async def test_a_subscription_above_the_cap_is_refused_with_retry_after(
    stage: Stage, caplog: pytest.LogCaptureFixture
) -> None:
    """The cap is per process: a second pool, another instance of the application, still serves
    the same turn, and a slot comes back when its subscription closes."""
    user, organization = await stage.member("a")
    gate = asyncio.Event()
    worker = stage.worker(ScriptedAgent(said("held"), gate))
    me = Principal(user_id=user, organization_id=organization)
    async with stage.running(worker), pool(stage, 1) as subscribers, pool(stage, 1) as other:
        turn = await stage.admit(organization, user)
        async with subscription(subscribers, turn, me) as held:
            first = await read(held, 1)
            with caplog.at_level(logging.INFO, logger=LOGGER), pytest.raises(SubscriptionRefused) as refused:
                async with subscription(subscribers, turn, me):
                    pytest.fail("a subscription above the cap was opened")
            async with subscription(other, turn, me) as elsewhere:
                assert await read(elsewhere, 1) == first
        gate.set()
        async with subscription(subscribers, turn, me) as again:
            assert (await read(again))[0] == first[0]
        await stage.ended(turn)
    error = refused.value
    assert (error.status_code, error.retry_after) == (503, SubscriptionRefused.RETRY_AFTER_SECONDS)
    assert error.headers == {"Retry-After": str(SubscriptionRefused.RETRY_AFTER_SECONDS)}
    lines = [record for record in caplog.records if record.message == "turn_subscription_refused"]
    assert [(line.reason, line.transport) for line in lines] == [("process_capacity", "test")]  # type: ignore[attr-defined]


async def test_a_principal_at_its_cap_is_refused_while_another_of_its_organization_subscribes(
    stage: Stage, caplog: pytest.LogCaptureFixture
) -> None:
    user, organization = await stage.member("a")
    colleague, _ = await stage.member("c", organization)
    turn = await stage.admit(organization, user)
    share = {"conversation_id": (await stage.state(turn)).conversation_id, "shared_by": user, "permission": "view"}
    await stage.row("conversation_shares", shared_with=colleague, **share)
    me = Principal(user_id=user, organization_id=organization)
    other = Principal(user_id=colleague, organization_id=organization)
    async with pool(stage, 10, per_principal=2) as subscribers:
        async with subscription(subscribers, turn, me), subscription(subscribers, turn, me):
            with caplog.at_level(logging.INFO, logger=LOGGER), pytest.raises(SubscriptionRefused) as refused:
                async with subscription(subscribers, turn, me):
                    pytest.fail("a subscription above the cap of its principal was opened")
            async with subscription(subscribers, turn, other) as colleagues:
                assert colleagues.reason is None
        async with subscription(subscribers, turn, me) as again:
            assert again.reason is None, "the slots of the principal were given back"
        assert subscribers._held == {}
        with pytest.raises(LookupError):  # an error in the body of the transport
            async with subscription(subscribers, turn, me):
                raise LookupError("the transport failed")
        assert subscribers._held == {}

        async def held_until_cancelled() -> None:
            async with subscription(subscribers, turn, me):
                opened.set()
                await asyncio.Event().wait()

        opened = asyncio.Event()
        task = asyncio.create_task(held_until_cancelled())
        await asyncio.wait_for(opened.wait(), WAIT)
        assert subscribers._held == {("user", user): 1}
        task.cancel()
        await asyncio.wait([task])
        assert task.cancelled() and subscribers._held == {}
    assert refused.value.headers == {"Retry-After": str(SubscriptionRefused.RETRY_AFTER_SECONDS)}
    lines = [record for record in caplog.records if record.message == "turn_subscription_refused"]
    assert [line.reason for line in lines] == ["principal_capacity"]  # type: ignore[attr-defined]


async def test_a_subscription_counts_against_its_user_or_its_key_lineage() -> None:
    organization, lineage = uuid.uuid4(), uuid.uuid4()
    key = Principal(organization_id=organization, service=True, api_key=uuid.uuid4(), api_key_lineage=lineage)
    rotated = Principal(organization_id=organization, service=True, api_key=uuid.uuid4(), api_key_lineage=lineage)
    person = Principal(user_id=uuid.uuid4(), organization_id=organization)
    assert turn_subscription._holder(key) == turn_subscription._holder(rotated) == ("key", lineage)
    assert turn_subscription._holder(person) == ("user", person.user_id)
    assert turn_subscription._holder(Principal(organization_id=organization, service=True)) == ("workload", organization)


@pytest.mark.parametrize("lost", ["membership", "session"])
async def test_a_member_who_loses_access_mid_subscription_is_closed_at_the_next_check(stage: Stage, lost: str) -> None:
    """A suspended membership hides the turn under row level security, read between two blocks;
    a session that ended is found by the check of the transport, every ``recheck_seconds``."""
    user, organization = await stage.member("a")
    gate = asyncio.Event()
    worker = stage.worker(ScriptedAgent(said("before"), gate, said("after")))
    me = Principal(user_id=user, organization_id=organization)
    account = (await stage.sql("SELECT id, token_epoch, is_active FROM users WHERE id = :u", u=user))[0]

    async def session_in_force() -> bool:
        return await deps.access_still_current(account, account.token_epoch, None, organization)

    # The checks of the session (access_still_current) read the throwaway schema.
    with patch.object(deps, "system_session", lambda reason: stage.system()):
        async with stage.running(worker), pool(stage) as subscribers:
            turn = await stage.admit(organization, user)
            async with subscription(
                subscribers, turn, me, still_allowed=session_in_force, recheck_seconds=BLOCK
            ) as open_:
                delivered = await read(open_, 2)
                if lost == "membership":
                    await stage.sql("UPDATE organization_members SET suspended_at = now() WHERE user_id = :u", u=user)
                else:
                    await stage.sql("UPDATE users SET token_epoch = token_epoch + 1 WHERE id = :u", u=user)
                gate.set()
                await stage.ended(turn)
                await asyncio.sleep(2 * BLOCK)  # the next check is due before the next event
                rest = await read(open_)
    assert open_.reason is CloseReason.ACCESS_REVOKED
    assert "after" not in json.dumps([item.event for item in delivered + rest])  # type: ignore[union-attr]


async def test_another_organization_and_a_member_without_access_get_not_found(stage: Stage) -> None:
    owner, organization = await stage.member("a")
    stranger, elsewhere = await stage.member("b")
    colleague, _ = await stage.member("c", organization)
    turn = await stage.admit(organization, owner)
    refusals = []
    async with pool(stage, 1) as subscribers:
        for principal, turn_id in (
            (Principal(user_id=stranger, organization_id=elsewhere), turn),
            (Principal(user_id=stranger, organization_id=organization), turn),
            (Principal(user_id=colleague, organization_id=organization), turn),
            (Principal(user_id=owner, organization_id=organization), uuid.uuid4()),
        ):
            with pytest.raises(NotFoundError) as refused:
                async with subscription(subscribers, turn_id, principal):
                    pytest.fail("a turn was read without access")
            refusals.append((refused.value.status_code, refused.value.code, refused.value.message))
            assert subscribers._held == {}, "a refusal kept a count"
        async with subscription(subscribers, turn, Principal(user_id=owner, organization_id=organization)) as own:
            assert own.reason is None, "no refusal kept a slot"
            # No principal bound in the task: refused the same way, before any cap is counted,
            # so a full process answers it with not found too, and no shared count exists.
            with acting_as(None), pytest.raises(NotFoundError) as unbound:
                async with subscribers.open(turn, after=0, still_allowed=always, recheck_seconds=3600.0, transport="test"):
                    pytest.fail("a turn was read with no principal")
            refusals.append((unbound.value.status_code, unbound.value.code, unbound.value.message))
            assert subscribers._held == {("user", owner): 1}
    assert len(set(refusals)) == 1, refusals


async def test_an_expired_lease_during_the_read_ends_the_subscription_with_the_final_event(stage: Stage) -> None:
    """The worker is gone: the subscriber applies the sweep to its turn between two blocks, so
    the turn ends as ``turn_interrupted`` and the client receives that end."""
    user, organization = await stage.member("a")
    turn = await stage.interrupted(organization, user, "so far")
    await stage.sql("UPDATE agent_turns SET lease_expires_at = now() + interval '1 hour' WHERE id = :t", t=turn)
    backlog = len(await stored(stage, turn))
    me = Principal(user_id=user, organization_id=organization)
    async with pool(stage) as subscribers, subscription(subscribers, turn, me) as reading:
        delivered = await read(reading, backlog)
        await stage.sql("UPDATE agent_turns SET lease_expires_at = now() - interval '1 second' WHERE id = :t", t=turn)
        delivered += await read(reading)
    assert reading.reason is CloseReason.ENDED
    assert delivered == await stored(stage, turn) and len(delivered) == backlog + 1
    final = delivered[-1].event  # type: ignore[union-attr]
    assert (final["type"], final["code"]) == ("RUN_ERROR", "turn_interrupted")
    done = await stage.state(turn)
    assert (done.status, done.error_code, done.last_seq) == ("failed", "turn_interrupted", backlog + 1)
    assert await stage.messages(turn) == [("assistant", "so far", "incomplete")]


async def test_a_custom_event_of_a_tool_reaches_the_subscriber_unchanged_and_the_answer_is_what_it_received(
    stage: Stage,
) -> None:
    user, organization = await stage.member("a")
    progress = CustomEvent(name="acme.progress", value={"step": 1, "of": 2, "note": "reading"})
    script = (
        ToolCallStartEvent(tool_call_id="c1", tool_call_name="lookup"),
        ToolCallArgsEvent(tool_call_id="c1", delta='{"query": "invoices"}'),
        progress,
        ToolCallResultEvent(message_id="r1", tool_call_id="c1", content="3 invoices"),
        said("There are "),
        said("3 invoices."),
    )
    worker = stage.worker(ScriptedAgent(*script))
    me = Principal(user_id=user, organization_id=organization)
    async with pool(stage) as subscribers:
        turn = await stage.admit(organization, user)
        async with subscription(subscribers, turn, me) as live, stage.running(worker):
            delivered = await read(live)
    events = [item.event for item in delivered]  # type: ignore[union-attr]
    custom = [event for event in events if event["type"] == "CUSTOM"]
    sent = progress.model_dump(mode="json", by_alias=True, exclude_none=True)
    seq = custom[0]["metadata"]["seq"]
    assert custom == [{**sent, "metadata": {**turn_metadata(turn, 0), "seq": seq}}]
    received = Transcript()
    for event in events:
        received.add(EVENT.validate_python(event))
    message = (await stage.sql("SELECT id, content, thinking FROM messages WHERE turn_id = :t", t=turn))[0]
    calls = await stage.sql(
        "SELECT tool_call_id, tool_name, args, result FROM tool_calls WHERE message_id = :m", m=message.id
    )
    assert (
        (message.content, message.thinking) == (received.content, received.thinking) == ("There are 3 invoices.", None)
    )
    assert (
        [tuple(call) for call in calls]
        == [(call_id, call.name, call.args, call.result) for call_id, call in received.tool_calls.items()]
        == [("c1", "lookup", {"query": "invoices"}, "3 invoices")]
    )


async def test_a_stream_server_that_cannot_be_read_sends_a_resync(stage: Stage) -> None:
    """The client reloads the conversation from PostgreSQL instead of waiting on a dead read."""
    user, organization = await stage.member("a")
    turn = await stage.admit(organization, user)
    me = Principal(user_id=user, organization_id=organization)
    unreachable = "redis://127.0.0.1:9/0"  # the discard port: refused
    async with pool(stage, url=unreachable) as subscribers, subscription(subscribers, turn, me) as reading:
        assert await read(reading) == [Resync(ResyncReason.UNAVAILABLE)]
    assert reading.reason is CloseReason.RESYNC


async def test_a_subscription_closed_from_another_task_than_its_reader_gives_back_all_it_holds(
    stage: Stage, caplog: pytest.LogCaptureFixture
) -> None:
    """A transport reads in a send task and leaves the block in its main task: the reader blocked
    in its read is cancelled, then the subscription is closed, its slot, its connection and the
    count of subscribers given back, and the close logged."""
    user, organization = await stage.member("a")
    turn = await stage.admit(organization, user)  # queued, no worker: the reader blocks
    me = Principal(user_id=user, organization_id=organization)
    delivered: list[Item] = []

    async def reader(source: Subscription) -> None:
        async for item in source:
            delivered.append(item)

    with caplog.at_level(logging.INFO, logger=LOGGER):
        async with pool(stage, 1) as subscribers:
            async with subscription(subscribers, turn, me) as reading:
                task = asyncio.create_task(reader(reading))
                await until(lambda: in_use(subscribers) == 1)
            assert task.cancelled()
            assert (in_use(subscribers), subscribers._active, subscribers._slots.locked()) == (0, 0, False)
            assert subscribers._held == {}
            async with subscription(subscribers, turn, me) as again:
                assert again.reason is None, "the slot was given back"
    assert (reading.reason, delivered) == (CloseReason.CLIENT_GONE, [])
    closed = [record for record in caplog.records if record.message == "turn_subscription_closed"]
    assert [(line.reason, line.subscribers) for line in closed] == [  # type: ignore[attr-defined]
        (CloseReason.CLIENT_GONE, 0),
        (CloseReason.CLIENT_GONE, 0),
    ]


async def test_a_share_revoked_while_events_flow_closes_the_subscription_within_the_recheck_of_events(
    stage: Stage,
) -> None:
    """A turn that emits without a pause never leaves a block empty: the row is read again every
    ``RECHECK_EVENTS`` events as well, so a lost share closes the read before the turn ends."""
    owner, organization = await stage.member("a")
    colleague, _ = await stage.member("c", organization)
    progress = [CustomEvent(name="acme.progress", value={"step": step}) for step in range(3 * RECHECK_EVENTS)]
    turn = await stage.interrupted(organization, owner, *progress)
    await stage.sql("UPDATE agent_turns SET lease_expires_at = now() + interval '1 hour' WHERE id = :t", t=turn)
    conversation = (await stage.state(turn)).conversation_id
    share = await stage.row(
        "conversation_shares", conversation_id=conversation, shared_by=owner, shared_with=colleague, permission="view"
    )
    backlog = len(await stored(stage, turn))
    reader = Principal(user_id=colleague, organization_id=organization)
    async with pool(stage) as subscribers, subscription(subscribers, turn, reader) as reading:
        before = await read(reading, 3)
        await stage.sql("DELETE FROM conversation_shares WHERE id = :s", s=share)
        after = await read(reading)
    assert reading.reason is CloseReason.ACCESS_REVOKED
    assert len(after) <= RECHECK_EVENTS < backlog - len(before)


async def test_an_expired_turn_that_cannot_be_ended_is_swept_once_per_recheck(
    stage: Stage, caplog: pytest.LogCaptureFixture
) -> None:
    """A sweep that fails leaves the turn expired: the subscriber does not try it again at every
    block, with a system session and an error line each time, but once per ``recheck_seconds``."""
    user, organization = await stage.member("a")
    turn = await stage.interrupted(organization, user, "so far")
    backlog = len(await stored(stage, turn))
    me = Principal(user_id=user, organization_id=organization)
    sweeps = 0

    async def counted(*args: Any, **kwargs: Any) -> int:
        nonlocal sweeps
        sweeps += 1
        return await turns_service.end_expired(*args, **kwargs)

    async def refused(*args: Any, **kwargs: Any) -> bool:
        raise ConnectionError("the stream server refused the final event")

    with (
        patch.object(turn_subscription, "end_expired", counted),
        patch.object(turns_service, "end_turn", refused),
        caplog.at_level(logging.ERROR, logger="app.services.turns"),
    ):
        async with pool(stage) as subscribers, subscription(subscribers, turn, me) as reading:
            assert len(await read(reading, backlog)) == backlog
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(6 * BLOCK):
                    await read(reading)
    failed = [record for record in caplog.records if record.message == "turn_sweep_failed"]
    assert (sweeps, len(failed)) == (1, 1)
    assert (await stage.state(turn)).status == "running"
