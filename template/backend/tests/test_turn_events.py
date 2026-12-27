"""The event log of an agent turn (Keelstone, decision record 0006, Events and Delivery).

The batching of deltas is tested as a property, without a server. The script, the sequence, the
expiries and the resume read are tested against a live Redis or Valkey (``tests/redis_server.py``).
"""

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
import redis.exceptions
from ag_ui.core import (
    BaseEvent,
    CustomEvent,
    ReasoningMessageContentEvent,
    RunFinishedEvent,
    RunStartedEvent,
    TextMessageContentEvent,
    ToolCallArgsEvent,
    ToolCallStartEvent,
)
from hypothesis import given, settings
from hypothesis import strategies as st
from redis import asyncio as aioredis

from app.services.turn_events import (
    DELTA_FLUSH_CHARACTERS,
    DELTA_FLUSH_SECONDS,
    EVENTS_RETENTION_SECONDS,
    RESYNC_EVENT_NAME,
    DeltaBatcher,
    Resync,
    StreamEvent,
    TurnEventWriter,
    TurnKeys,
    TurnPhase,
    WriteRefusal,
    read_events,
    request_cancel,
    turn_keys,
)
from tests.redis_server import full_instance, live_redis, namespace

pytestmark = pytest.mark.anyio

BLOCK = 0.1  # seconds of one blocking read in these tests


# --- Batching, without a server ----------------------------------------------------------


def text(part: str, delta: str) -> TextMessageContentEvent:
    return TextMessageContentEvent(message_id=part, delta=delta)


def other(name: str = "step") -> BaseEvent:
    return ToolCallStartEvent(tool_call_id=name, tool_call_name=name)


def delta_of(event: BaseEvent) -> tuple[str, str] | None:
    if isinstance(event, TextMessageContentEvent | ReasoningMessageContentEvent):
        return f"{event.type}:{event.message_id}", event.delta
    if isinstance(event, ToolCallArgsEvent):
        return f"{event.type}:{event.tool_call_id}", event.delta
    return None


def deltas(events: Sequence[BaseEvent]) -> list[str]:
    return [delta[1] for event in events if (delta := delta_of(event)) is not None]


def seqs(items: Sequence[StreamEvent | Resync]) -> list[int]:
    return [item.seq for item in items if isinstance(item, StreamEvent)]


def joined(events: list[BaseEvent]) -> list[tuple[str, str] | BaseEvent]:
    """Consecutive deltas of the same part merged: the stream a reader reconstructs."""
    out: list[tuple[str, str] | BaseEvent] = []
    for event in events:
        delta = delta_of(event)
        if delta is None:
            out.append(event)
        elif out and isinstance(out[-1], tuple) and out[-1][0] == delta[0]:
            out[-1] = (delta[0], out[-1][1] + delta[1])
        else:
            out.append(delta)
    return out


_delta = st.builds(
    lambda kind, part, value: (
        text(part, value)
        if kind == 0
        else ReasoningMessageContentEvent(message_id=part, delta=value)
        if kind == 1
        else ToolCallArgsEvent(tool_call_id=part, delta=value)
    ),
    st.integers(0, 2),
    st.sampled_from(["a", "b"]),
    st.text(min_size=1, max_size=900),
)
_step = st.one_of(
    _delta.map(lambda event: ("add", event)),
    st.just(("add", other())),
    st.floats(0, 0.2).map(lambda seconds: ("tick", seconds)),
)


@settings(max_examples=300, deadline=None)
@given(st.lists(_step, max_size=60))
def test_batched_deltas_join_to_the_full_text(steps: list[tuple[str, Any]]) -> None:
    """Acceptance: for any deltas and flush points, the batched events carry the same text,
    in the same order, with every other event in its place."""
    batcher = DeltaBatcher()
    now, given_events, written = 0.0, [], []
    for action, value in steps:
        if action == "tick":
            now += value
            written += batcher.due(now)
        else:
            given_events.append(value)
            written += batcher.add(value, now)
    written += batcher.drain()
    assert joined(written) == joined(given_events)
    for event in written:  # never cut: only whole deltas are joined
        delta = delta_of(event)
        assert delta is None or delta[1]


def test_a_batch_is_flushed_at_the_character_limit_and_never_cut() -> None:
    batcher = DeltaBatcher()
    assert len(batcher.add(text("m", "first"), 0.0)) == 1  # after a pause a delta goes at once
    assert batcher.add(text("m", "x" * (DELTA_FLUSH_CHARACTERS - 1)), 0.0) == []
    flushed = batcher.add(text("m", "yy"), 0.0)
    assert deltas(flushed) == ["x" * (DELTA_FLUSH_CHARACTERS - 1) + "yy"]
    huge = "z" * (3 * DELTA_FLUSH_CHARACTERS)
    assert deltas(batcher.add(text("m", huge), 0.0)) == [huge]


def test_deltas_are_flushed_on_the_interval_and_before_any_other_event() -> None:
    batcher = DeltaBatcher()
    assert len(batcher.add(text("m", "a"), 0.0)) == 1  # the first delta goes at once
    assert batcher.add(text("m", "b"), 0.01) == []
    assert batcher.due(DELTA_FLUSH_SECONDS / 2) == []
    assert batcher.deadline == pytest.approx(DELTA_FLUSH_SECONDS)
    assert deltas(batcher.due(DELTA_FLUSH_SECONDS)) == ["b"]
    batcher.add(text("m", "c"), DELTA_FLUSH_SECONDS + 0.01)
    flushed = batcher.add(other(), DELTA_FLUSH_SECONDS + 0.02)
    assert [type(event) for event in flushed] == [TextMessageContentEvent, ToolCallStartEvent]


def test_timed_flushes_stay_within_twenty_a_second() -> None:
    batcher, now, flushes = DeltaBatcher(), 0.0, 0
    while now < 1.0:
        flushes += len(batcher.add(text("m", "t"), now)) + len(batcher.due(now))
        now += 0.001
    assert flushes <= round(1 / DELTA_FLUSH_SECONDS) + 1


# --- The log on a live server ------------------------------------------------------------


@pytest.fixture
async def server() -> AsyncIterator[aioredis.Redis]:
    async with live_redis("turn event log") as connection:
        yield connection


@pytest.fixture
async def keys(server: aioredis.Redis) -> AsyncIterator[TurnKeys]:
    made = turn_keys(namespace(), namespace())
    yield made
    await server.delete(made.events, made.owner, made.seq, made.cancel)


def test_keys_are_namespaced_by_organization() -> None:
    organization, turn = namespace(), namespace()
    made = turn_keys(organization, turn)
    prefix = f"agent:{organization}:turn:{turn}:"
    assert (made.events, made.owner, made.seq, made.cancel) == (
        prefix + "events",
        prefix + "owner",
        prefix + "seq",
        prefix + "cancel",
    )


async def started(server: aioredis.Redis, keys: TurnKeys, token: str = "1") -> TurnEventWriter:
    writer = TurnEventWriter(server, keys, token)
    assert await writer.start(last_seq=0) is None
    return writer


async def collect(
    server: aioredis.Redis, keys: TurnKeys, after: int, phase: TurnPhase = TurnPhase.ENDED
) -> list[StreamEvent | Resync]:
    """Every item a subscriber reads, by default from a turn that has ended."""

    async def current() -> TurnPhase:
        return phase

    return [item async for item in read_events(server, keys, after, current, block_seconds=BLOCK)]


async def test_a_writer_without_the_owner_token_writes_nothing(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    await started(server, keys, token="2")
    stale = TurnEventWriter(server, keys, "1")
    assert await stale.emit(other()) is WriteRefusal.NOT_OWNER
    assert await stale.emit(other()) is WriteRefusal.NOT_OWNER
    assert await stale.finish(RunFinishedEvent(thread_id="t", run_id="r")) is WriteRefusal.NOT_OWNER
    assert await server.xlen(keys.events) == 0
    assert await server.get(keys.seq) == "0"


async def test_a_cancel_stops_the_writer_and_its_terminal_event_keeps_the_text(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    assert await writer.emit(other()) is None
    await request_cancel(server, keys)
    assert await writer.emit(other()) is WriteRefusal.CANCELLED
    assert await server.xlen(keys.events) == 1
    # The deltas refused after the stop are written with the terminal event, not lost.
    assert await writer.emit(text("m", "partial")) is WriteRefusal.CANCELLED
    assert await writer.finish(RunFinishedEvent(thread_id="t", run_id="r")) is None
    items = await collect(server, keys, 0)
    assert [item.event["type"] for item in items if isinstance(item, StreamEvent)] == [
        "TOOL_CALL_START",
        "TOOL_CALL_START",
        "TEXT_MESSAGE_CONTENT",
        "RUN_FINISHED",
    ]


async def test_sequence_numbers_are_contiguous_across_writers(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    first, second = await started(server, keys), TurnEventWriter(server, keys, "1")
    await asyncio.gather(*(writer.emit(other()) for writer in (first, second) for _ in range(50)))
    items = await collect(server, keys, 0)
    assert seqs(items) == list(range(1, 101))


async def test_deltas_through_the_log_equal_the_full_text(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    pieces = [f"token {index} " for index in range(400)]
    for piece in pieces:
        await writer.emit(text("m", piece))
        await asyncio.sleep(0)
    await writer.finish(RunFinishedEvent(thread_id="t", run_id="r"))
    items = await collect(server, keys, 0)
    written = [
        item.event["delta"]
        for item in items
        if isinstance(item, StreamEvent) and "delta" in item.event
    ]
    assert "".join(written) == "".join(pieces)
    assert len(written) < len(pieces)  # joined, not one event per token


async def test_resume_from_any_number_returns_exactly_the_rest(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    for index in range(9):
        await writer.emit(CustomEvent(name="keelstone.test", value=index))
    await writer.finish(RunFinishedEvent(thread_id="t", run_id="r"))
    for after in range(11):
        items = await collect(server, keys, after)
        events = [item for item in items if isinstance(item, StreamEvent)]
        assert events == items
        assert seqs(events) == list(range(after + 1, 11))
        if events:
            assert events[-1].event["metadata"]["seq"] == 10


async def test_no_entry_is_missed_or_repeated_while_the_subscriber_reconnects(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    total = 120

    async def produce() -> None:
        for index in range(total - 1):
            await writer.emit(CustomEvent(name="keelstone.test", value=index))
            await asyncio.sleep(0.001)
        await writer.finish(RunFinishedEvent(thread_id="t", run_id="r"))

    async def current() -> TurnPhase:
        return TurnPhase.ACTIVE

    producer = asyncio.create_task(produce())
    seen: list[int] = []
    while not seen or seen[-1] < total:
        stream = read_events(server, keys, seen[-1] if seen else 0, current, block_seconds=BLOCK)
        async for item in stream:  # disconnect after a few events, then resume
            assert isinstance(item, StreamEvent)
            seen.append(item.seq)
            if len(seen) % 7 == 0:
                break
        await stream.aclose()
    await producer
    assert seen == list(range(1, total + 1))


async def test_a_client_ahead_of_the_stream_gets_resync(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    await writer.emit(other())
    items = await collect(server, keys, 5, TurnPhase.ACTIVE)
    assert items == [Resync("ahead")]
    assert Resync("ahead").as_event() == {
        "type": "CUSTOM",
        "name": RESYNC_EVENT_NAME,
        "value": {"reason": "ahead"},
    }


async def test_a_missing_stream_gets_resync_only_while_the_turn_is_live(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    assert await collect(server, keys, 3, TurnPhase.ACTIVE) == [Resync("missing")]
    assert await collect(server, keys, 3, TurnPhase.ENDED) == []


async def test_a_queued_turn_is_read_once_its_writer_starts(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    async def later() -> None:
        await asyncio.sleep(2 * BLOCK)
        writer = await started(server, keys)
        await writer.finish(RunFinishedEvent(thread_id="t", run_id="r"))

    task = asyncio.create_task(later())
    items = await collect(server, keys, 0, TurnPhase.QUEUED)
    await task
    assert seqs(items) == [1]


async def test_a_gap_is_refused(server: aioredis.Redis, keys: TurnKeys) -> None:
    writer = await started(server, keys)
    await writer.emit(other())
    await server.xadd(keys.events, {"event": json.dumps({"type": "RAW"})}, id="3-0")
    await server.set(keys.seq, 3)
    items = await collect(server, keys, 0)
    assert [type(item) for item in items] == [StreamEvent, Resync]
    assert items[-1] == Resync("gap")


async def test_the_state_is_read_between_blocks_and_an_ended_turn_ends_the_read(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    await writer.emit(other())
    phases = iter([TurnPhase.ACTIVE, TurnPhase.ENDED])

    async def current() -> TurnPhase:
        return next(phases)

    items = [item async for item in read_events(server, keys, 0, current, block_seconds=BLOCK)]
    assert seqs(items) == [1]


async def test_keys_expire_after_the_end_and_a_continuation_removes_the_expiry(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    await writer.emit(RunStartedEvent(thread_id="t", run_id="r"))
    await request_cancel(server, keys)
    assert await writer.finish(RunFinishedEvent(thread_id="t", run_id="r")) is None
    for key in (keys.events, keys.seq, keys.cancel):
        assert EVENTS_RETENTION_SECONDS - 5 <= await server.ttl(key) <= EVENTS_RETENTION_SECONDS
    assert not await server.exists(keys.owner)  # nobody writes after the end
    await server.delete(keys.cancel)

    continuation = TurnEventWriter(server, keys, "2")
    assert await continuation.start(last_seq=2) is None
    assert await server.ttl(keys.events) == -1
    assert await server.ttl(keys.seq) == -1
    assert await continuation.emit(other()) is None
    assert await server.get(keys.seq) == "3"


async def test_a_continuation_after_the_expiry_continues_the_sequence(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    await writer.emit(other())
    await writer.finish(RunFinishedEvent(thread_id="t", run_id="r"))
    for key in (keys.events, keys.seq):
        await server.pexpire(key, 1)
    await asyncio.sleep(0.05)
    assert not await server.exists(keys.events, keys.seq)

    continuation = TurnEventWriter(server, keys, "2")
    assert await continuation.start(last_seq=2) is None
    await continuation.emit(other())
    items = await collect(server, keys, 2)
    assert seqs(items) == [3]


async def test_a_full_instance_refuses_the_write_without_raising(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    await writer.emit(other())
    async with full_instance(server):
        assert await writer.emit(other()) is WriteRefusal.UNAVAILABLE
        assert await writer.emit(other()) is WriteRefusal.UNAVAILABLE  # dark for the segment
        # The terminal event cannot be stored, but the keys still get their expiry.
        assert (
            await writer.finish(RunFinishedEvent(thread_id="t", run_id="r"))
            is WriteRefusal.UNAVAILABLE
        )
    assert await server.xlen(keys.events) == 1
    assert 0 < await server.ttl(keys.events) <= EVENTS_RETENTION_SECONDS


async def test_lost_events_leave_a_gap_that_readers_refuse(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    await writer.emit(other())
    async with full_instance(server):
        assert await writer.emit(other()) is WriteRefusal.UNAVAILABLE
    assert await writer.finish(RunFinishedEvent(thread_id="t", run_id="r")) is None
    items = await collect(server, keys, 0)
    assert items[-1] == Resync("gap")


async def test_an_unreachable_server_does_not_raise_into_the_turn(keys: TurnKeys) -> None:
    unreachable = aioredis.from_url("redis://127.0.0.1:9/0", decode_responses=True)
    try:
        writer = TurnEventWriter(unreachable, keys, "1")
        assert await writer.start(last_seq=0) is WriteRefusal.UNAVAILABLE
        assert await writer.emit(other()) is WriteRefusal.UNAVAILABLE
        assert (
            await writer.finish(RunFinishedEvent(thread_id="t", run_id="r"))
            is WriteRefusal.UNAVAILABLE
        )
    finally:
        await unreachable.aclose()
    with pytest.raises(redis.exceptions.ConnectionError):
        await unreachable.ping()
