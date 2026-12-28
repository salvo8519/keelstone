"""The event log of an agent turn (Keelstone, decision record 0006, Events and Delivery).

The batching of deltas is tested as a property, without a server. The script, the sequence, the
expiries and the resume read are tested against a live Redis or Valkey (``tests/redis_server.py``).
"""

import asyncio
import itertools
import json
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from ag_ui.core import (
    BaseEvent,
    CustomEvent,
    EventType,
    ReasoningMessageContentEvent,
    ReasoningMessageEndEvent,
    ReasoningMessageStartEvent,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from hypothesis import given, settings
from hypothesis import strategies as st
from redis import asyncio as aioredis

from app.core.turns import EVENTS_RETENTION_SECONDS, KEYS_EXPIRY_MARGIN_SECONDS
from app.services import turn_events
from app.services.turn_events import (
    DELTA_FLUSH_CHARACTERS,
    DELTA_FLUSH_SECONDS,
    RESYNC_EVENT_NAME,
    DeltaBatcher,
    Resync,
    ResyncReason,
    StreamEvent,
    TurnEventWriter,
    TurnKeys,
    TurnPhase,
    Transcript,
    TurnView,
    WriteRefusal,
    read_events,
    request_cancel,
    turn_keys,
)
from tests.redis_server import client, full_instance, live_redis, namespace

pytestmark = pytest.mark.anyio

BLOCK = 0.1  # seconds of one blocking read in these tests
BUDGET = 300  # seconds of running time left to a segment in these tests
END = RunFinishedEvent(thread_id="t", run_id="r")


# --- Batching, without a server ----------------------------------------------------------


def text(part: str, delta: str) -> TextMessageContentEvent:
    return TextMessageContentEvent(message_id=part, delta=delta)


def args(part: str, delta: str) -> ToolCallArgsEvent:
    return ToolCallArgsEvent(tool_call_id=part, delta=delta)


def other(name: str = "step") -> BaseEvent:
    return ToolCallStartEvent(tool_call_id=name, tool_call_name=name)


def delta_of(event: BaseEvent) -> tuple[str, str] | None:
    if isinstance(event, TextMessageContentEvent | ReasoningMessageContentEvent):
        return f"{EventType(event.type).value}:{event.message_id}", event.delta
    if isinstance(event, ToolCallArgsEvent):
        return f"{EventType(event.type).value}:{event.tool_call_id}", event.delta
    return None


def deltas(events: Sequence[BaseEvent]) -> list[str]:
    return [delta[1] for event in events if (delta := delta_of(event)) is not None]


def shape(events: Sequence[BaseEvent]) -> list[dict[str, str] | BaseEvent]:
    """What a reader rebuilds: between two other events, the text of each part."""
    out: list[dict[str, str] | BaseEvent] = []
    for event in events:
        delta = delta_of(event)
        if delta is None:
            out.append(event)
            continue
        texts = out[-1] if out and isinstance(out[-1], dict) else {}
        if texts is not (out[-1] if out else None):
            out.append(texts)
        texts[delta[0]] = texts.get(delta[0], "") + delta[1]
    return out


def test_the_transcript_keeps_the_words_of_the_open_messages_and_the_first_result_of_a_call() -> None:
    """Defence in depth, whatever framework wrote the stream: text and thinking count for the
    messages of their kind that a start opened and no end closed, side by side, and a call keeps
    its first result. A delta outside its message (never opened, or after its end) is not the
    assistant's answer."""
    answer = Transcript()
    for event in [
        TextMessageContentEvent(message_id="stray", delta="never opened "),
        TextMessageStartEvent(message_id="a", role="assistant"),
        TextMessageContentEvent(message_id="a", delta="A1 "),
        TextMessageStartEvent(message_id="b", role="assistant"),  # a second message, both open
        TextMessageContentEvent(message_id="b", delta="B1 "),
        ReasoningMessageStartEvent(message_id="r", role="reasoning"),
        ReasoningMessageContentEvent(message_id="r", delta="A thought"),
        ReasoningMessageContentEvent(message_id="q", delta=" never opened"),
        ReasoningMessageEndEvent(message_id="r"),
        ReasoningMessageContentEvent(message_id="r", delta=" after its end"),
        TextMessageContentEvent(message_id="a", delta="C1 "),
        TextMessageEndEvent(message_id="a"),
        TextMessageContentEvent(message_id="a", delta="after its end "),
        TextMessageContentEvent(message_id="b", delta="D1"),
        ToolCallStartEvent(tool_call_id="c", tool_call_name="search"),
        ToolCallResultEvent(message_id="m1", tool_call_id="c", content="the result", role="tool"),
        ToolCallResultEvent(message_id="m2", tool_call_id="c", content="a second result", role="tool"),
    ]:
        answer.add(event)
    assert (answer.content, answer.thinking) == ("A1 B1 C1 D1", "A thought")
    assert answer.tool_calls["c"].result == "the result"


_delta = st.builds(
    lambda kind, part, value: (
        text(part, value)
        if kind == 0
        else ReasoningMessageContentEvent(message_id=part, delta=value)
        if kind == 1
        else args(part, value)
    ),
    st.integers(0, 2),
    st.sampled_from(["a", "b"]),
    st.text(min_size=1, max_size=1500),
)
_step = st.one_of(
    _delta.map(lambda event: ("add", event)),
    st.just(("add", other())),
    st.floats(0, 0.2).map(lambda seconds: ("tick", seconds)),
)


@settings(max_examples=300, deadline=None)
@given(st.lists(_step, max_size=60))
def test_batched_deltas_join_to_the_full_text(steps: list[tuple[str, Any]]) -> None:
    """Acceptance: for any deltas and flush points, the batched events carry the same text of
    every part, with every other event in its place, and delta flushes keep the rate."""
    batcher = DeltaBatcher()
    now, given_events, written, flushed_at = 0.0, [], [], []
    for action, value in steps:
        if action == "tick":
            now += value
            out = batcher.due(now)
        else:
            given_events.append(value)
            out = batcher.add(value, now)
        written += out
        if out and delta_of(out[-1]) is not None:  # a flush not forced by another event
            flushed_at.append(now)
    written += batcher.drain()
    assert shape(written) == shape(given_events)
    assert all(deltas(written))  # never an empty or cut piece
    gaps = [later - earlier for earlier, later in itertools.pairwise(flushed_at)]
    assert all(gap >= DELTA_FLUSH_SECONDS - 1e-9 for gap in gaps)


def test_a_large_batch_waits_for_the_rate_and_is_never_cut() -> None:
    batcher = DeltaBatcher()
    huge = "z" * (DELTA_FLUSH_CHARACTERS + 500)
    assert deltas(batcher.add(text("m", huge), 0.0)) == [huge]  # the rate allows: at once
    assert batcher.add(text("m", huge), 0.01) == []  # over the size, but not before the rate
    assert batcher.due(DELTA_FLUSH_SECONDS - 0.001) == []
    assert deltas(batcher.due(DELTA_FLUSH_SECONDS)) == [huge]


def test_small_deltas_wait_for_the_interval() -> None:
    batcher = DeltaBatcher()
    assert batcher.add(text("m", "a"), 0.0) == []
    assert batcher.deadline == pytest.approx(DELTA_FLUSH_SECONDS)
    assert batcher.add(text("m", "b"), 0.02) == []
    assert deltas(batcher.due(DELTA_FLUSH_SECONDS)) == ["ab"]


def test_alternating_parts_are_flushed_together_within_the_rate() -> None:
    batcher, flushes, written = DeltaBatcher(), 0, []
    for step in range(1000):
        now = step / 1000
        for out in (batcher.add(args("ab"[step % 2], "x" * 300), now), batcher.due(now)):
            flushes += bool(out)
            written += out
    written += batcher.drain()
    assert flushes <= round(1 / DELTA_FLUSH_SECONDS) + 1
    assert shape(written) == [
        {"TOOL_CALL_ARGS:a": "x" * 150_000, "TOOL_CALL_ARGS:b": "x" * 150_000}
    ]


def test_every_buffer_is_flushed_before_another_event() -> None:
    batcher = DeltaBatcher()
    batcher.add(args("a", "1"), 0.0)
    batcher.add(text("m", "2"), 0.0)
    batcher.add(args("a", "3"), 0.0)
    flushed = batcher.add(other(), 0.01)
    assert [delta_of(event) for event in flushed[:2]] == [
        ("TOOL_CALL_ARGS:a", "13"),
        ("TEXT_MESSAGE_CONTENT:m", "2"),
    ]
    assert isinstance(flushed[2], ToolCallStartEvent)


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


def test_keys_are_namespaced_by_organization_in_one_slot() -> None:
    organization, turn = namespace(), namespace()
    made = turn_keys(organization, turn)
    prefix = f"agent:{{{organization}:turn:{turn}}}:"
    # The turn of the keys is a field set with them, not read back from a key.
    assert made.turn_id == turn and isinstance(made.turn_id, uuid.UUID)
    assert made.redis_keys() == (made.events, made.owner, made.seq, made.cancel)
    assert (made.events, made.owner, made.seq, made.cancel) == (
        prefix + "events",
        prefix + "owner",
        prefix + "seq",
        prefix + "cancel",
    )


async def started(
    server: aioredis.Redis, keys: TurnKeys, token: int = 1, last: int = 0
) -> TurnEventWriter:
    writer = TurnEventWriter(server, keys, token)
    assert await writer.start(last_seq=last, budget_seconds=BUDGET) is None
    return writer


def view(phase: TurnPhase, last_seq: int = 0) -> Callable[[], Awaitable[TurnView]]:
    async def current() -> TurnView:
        return TurnView(phase, last_seq)

    return current


async def collect(
    server: aioredis.Redis,
    keys: TurnKeys,
    after: int,
    phase: TurnPhase = TurnPhase.ENDED,
    last_seq: int = 0,
) -> list[StreamEvent | Resync]:
    """Every item a subscriber reads, by default from a turn that has ended."""
    stream = read_events(server, keys, after, view(phase, last_seq), block_seconds=BLOCK)
    return [item async for item in stream]


def seqs(items: Sequence[StreamEvent | Resync]) -> list[int]:
    return [item.seq for item in items if isinstance(item, StreamEvent)]


async def test_a_writer_without_the_owner_token_writes_nothing(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    await started(server, keys, token=2)
    stale = TurnEventWriter(server, keys, 1)
    assert await stale.emit(other()) is WriteRefusal.NOT_OWNER
    assert await stale.emit(other()) is WriteRefusal.NOT_OWNER
    assert await stale.finish(END) is WriteRefusal.NOT_OWNER
    assert await server.xlen(keys.events) == 0
    assert await server.get(keys.seq) == "0"


async def test_the_winner_of_a_terminal_transition_takes_the_turn(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    worker = await started(server, keys, token=1)
    await worker.emit(other())
    sweep = await started(server, keys, token=2, last=1)  # a winner other than the worker
    assert await sweep.finish(RunErrorEvent(message="interrupted", code="turn_interrupted")) == 2
    await worker.emit(text("m", "late"))  # buffered: the loser learns of it at its finish
    assert await worker.finish(END) is WriteRefusal.NOT_OWNER
    assert await worker.emit(other()) is WriteRefusal.NOT_OWNER
    assert seqs(await collect(server, keys, 0, last_seq=2)) == [1, 2]
    assert await server.xlen(keys.events) == 2


async def test_a_cancel_stops_the_writer_and_its_terminal_event_keeps_the_text(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    assert await writer.emit(other()) is None
    await request_cancel(server, keys)
    assert await writer.emit(other()) is WriteRefusal.CANCELLED
    assert await server.xlen(keys.events) == 1
    # What is refused after the stop is written with the terminal event, not lost.
    assert await writer.emit(text("m", "partial")) is WriteRefusal.CANCELLED
    assert await writer.finish(END) == 4
    items = await collect(server, keys, 0, last_seq=4)
    assert [item.event["type"] for item in items if isinstance(item, StreamEvent)] == [
        "TOOL_CALL_START",
        "TOOL_CALL_START",
        "TEXT_MESSAGE_CONTENT",
        "RUN_FINISHED",
    ]


async def test_events_held_after_a_stop_are_bounded(
    server: aioredis.Redis, keys: TurnKeys, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(turn_events, "MAX_HELD_EVENTS", 2)
    writer = await started(server, keys)
    await request_cancel(server, keys)
    for _ in range(5):
        await writer.emit(other())
    await writer.emit(text("m", "after the hole"))  # buffered after events already dropped
    assert await writer.finish(END) == 4  # two held, one number skipped for the rest
    items = await collect(server, keys, 0, last_seq=4)
    assert [item.event["type"] for item in items if isinstance(item, StreamEvent)] == [
        "TOOL_CALL_START",
        "TOOL_CALL_START",
    ]
    assert items[-1] == Resync(ResyncReason.GAP)
    assert await server.xlen(keys.events) == 3  # nothing written after the hole but the end


async def test_sequence_numbers_are_contiguous_across_writers(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    first, second = await started(server, keys), TurnEventWriter(server, keys, 1)
    await asyncio.gather(*(writer.emit(other()) for writer in (first, second) for _ in range(50)))
    assert seqs(await collect(server, keys, 0, last_seq=100)) == list(range(1, 101))
    assert max(first.last_seq or 0, second.last_seq or 0) == 100


async def test_deltas_through_the_log_equal_the_full_text(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    pieces = [f"token {index} " for index in range(400)]
    for piece in pieces:
        await writer.emit(text("m", piece))
        await asyncio.sleep(0)
    last = await writer.finish(END)
    assert isinstance(last, int)
    items = await collect(server, keys, 0, last_seq=last)
    written = [
        item.event["delta"]
        for item in items
        if isinstance(item, StreamEvent) and "delta" in item.event
    ]
    assert "".join(written) == "".join(pieces)
    assert len(written) < len(pieces)  # joined, not one event per token


async def test_closing_while_the_timer_writes_loses_nothing(
    server: aioredis.Redis, keys: TurnKeys, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = await started(server, keys)
    run = writer._run
    in_flight = asyncio.Event()

    async def slow(mode: str, payload: str, **options: int) -> int | WriteRefusal:
        if mode == "append":
            in_flight.set()
            await asyncio.sleep(0.2)
        return await run(mode, payload, **options)

    monkeypatch.setattr(writer, "_run", slow)
    await writer.emit(text("m", "kept by the timer"))
    await asyncio.wait_for(in_flight.wait(), 1)  # the timer has taken the batch
    assert await writer.finish(END) == 2
    items = await collect(server, keys, 0, last_seq=2)
    assert [item.event.get("delta") for item in items if isinstance(item, StreamEvent)] == [
        "kept by the timer",
        None,
    ]


async def test_an_unexpected_error_does_not_raise_and_leaves_a_gap(
    server: aioredis.Redis, keys: TurnKeys, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = await started(server, keys)
    await writer.emit(other())
    run = writer._run

    async def broken(mode: str, payload: str, **options: int) -> int | WriteRefusal:
        if mode == "append":
            raise ValueError("unexpected")
        return await run(mode, payload, **options)

    monkeypatch.setattr(writer, "_run", broken)
    assert await writer.emit(other()) is WriteRefusal.UNAVAILABLE
    assert await writer.finish(END) == 3
    assert (await collect(server, keys, 0, last_seq=3))[-1] == Resync(ResyncReason.GAP)


async def test_an_unexpected_error_of_the_timer_does_not_raise(
    server: aioredis.Redis, keys: TurnKeys, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = await started(server, keys)

    async def broken(mode: str, payload: str, **options: int) -> int | WriteRefusal:
        raise ValueError("unexpected")

    monkeypatch.setattr(writer, "_run", broken)
    assert await writer.emit(text("m", "by the timer")) is None
    await asyncio.sleep(3 * DELTA_FLUSH_SECONDS)
    assert writer.refusal is WriteRefusal.UNAVAILABLE


async def test_resume_from_any_number_returns_exactly_the_rest(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    for index in range(9):
        await writer.emit(CustomEvent(name="keelstone.test", value=index))
    await writer.finish(END)
    for after in range(10):
        items = await collect(server, keys, after, last_seq=10)
        events = [item for item in items if isinstance(item, StreamEvent)]
        assert events == items
        assert seqs(events) == list(range(after + 1, 11))
        assert events[-1].event["metadata"]["seq"] == 10


async def test_an_ended_turn_read_from_its_last_number_closes_at_once(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    await writer.finish(END)
    began = time.monotonic()
    assert await collect(server, keys, 1, last_seq=1) == []
    assert time.monotonic() - began < BLOCK


async def test_no_entry_is_missed_or_repeated_while_the_subscriber_reconnects(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    total = 120

    async def produce() -> None:
        for index in range(total - 1):
            await writer.emit(CustomEvent(name="keelstone.test", value=index))
            await asyncio.sleep(0.001)
        await writer.finish(END)

    producer = asyncio.create_task(produce())
    seen: list[int] = []
    while not seen or seen[-1] < total:
        after = seen[-1] if seen else 0
        stream = read_events(server, keys, after, view(TurnPhase.ACTIVE), block_seconds=BLOCK)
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
    assert await collect(server, keys, 5, TurnPhase.ACTIVE) == [Resync(ResyncReason.AHEAD)]
    assert Resync(ResyncReason.AHEAD).as_event() == {
        "type": "CUSTOM",
        "name": RESYNC_EVENT_NAME,
        "value": {"reason": "ahead"},
    }


async def test_a_client_ahead_of_the_turn_row_gets_resync_without_a_stream(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    assert await collect(server, keys, 4, TurnPhase.QUEUED, last_seq=3) == [
        Resync(ResyncReason.AHEAD)
    ]


async def test_a_missing_stream(server: aioredis.Redis, keys: TurnKeys) -> None:
    # A live turn: resync after one more block (the worker takes the keys right after its claim).
    began = time.monotonic()
    assert await collect(server, keys, 3, TurnPhase.ACTIVE, last_seq=3) == [
        Resync(ResyncReason.MISSING)
    ]
    assert time.monotonic() - began >= BLOCK
    # A waiting turn: the client reads the question from the turn, not a resync.
    assert await collect(server, keys, 3, TurnPhase.WAITING, last_seq=3) == []
    # An ended turn: nothing more to read, or a reload when the client has not got the end.
    assert await collect(server, keys, 3, TurnPhase.ENDED, last_seq=3) == []
    assert await collect(server, keys, 2, TurnPhase.ENDED, last_seq=3) == [
        Resync(ResyncReason.INCOMPLETE)
    ]


async def test_a_live_turn_whose_keys_appear_within_a_block_is_read(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    async def claim() -> None:
        await asyncio.sleep(BLOCK / 2)
        writer = await started(server, keys)
        await writer.finish(END)

    task = asyncio.create_task(claim())
    items = await collect(server, keys, 0, TurnPhase.ACTIVE)
    await task
    assert seqs(items) == [1]


async def test_a_queued_turn_is_read_once_its_writer_starts(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    async def later() -> None:
        await asyncio.sleep(2 * BLOCK)
        writer = await started(server, keys)
        await writer.finish(END)

    task = asyncio.create_task(later())
    items = await collect(server, keys, 0, TurnPhase.QUEUED)
    await task
    assert seqs(items) == [1]


async def test_a_gap_is_refused(server: aioredis.Redis, keys: TurnKeys) -> None:
    writer = await started(server, keys)
    await writer.emit(other())
    await server.xadd(keys.events, {"event": json.dumps({"type": "RAW"})}, id="3-0")
    await server.set(keys.seq, 3)
    items = await collect(server, keys, 0, last_seq=3)
    assert [type(item) for item in items] == [StreamEvent, Resync]
    assert items[-1] == Resync(ResyncReason.GAP)


async def test_an_ended_turn_without_its_end_event_gets_resync(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    await writer.emit(other())
    phases = iter([TurnPhase.ACTIVE, TurnPhase.ENDED])

    async def current() -> TurnView:
        return TurnView(next(phases), 2)  # the row names a final event the stream does not have

    items = [item async for item in read_events(server, keys, 0, current, block_seconds=BLOCK)]
    assert items[-1] == Resync(ResyncReason.INCOMPLETE)
    assert seqs(items) == [1]


@pytest.mark.parametrize("phase", [TurnPhase.ENDED, TurnPhase.WAITING])
async def test_an_end_committed_after_the_read_of_the_last_number_is_delivered(
    server: aioredis.Redis, keys: TurnKeys, phase: TurnPhase
) -> None:
    """The client has read every event; the final one is written and its state committed between
    the read of the last number and the read of the row. The reader delivers it, no resync."""
    writer = await started(server, keys)
    await writer.emit(other())

    async def committed_meanwhile() -> TurnView:
        final = await writer.finish(END)
        assert final == 2
        return TurnView(phase, final)

    items = [item async for item in read_events(server, keys, 1, committed_meanwhile, block_seconds=BLOCK)]
    assert seqs(items) == [2] and len(items) == 1


async def test_a_waiting_turn_ends_the_read_when_nothing_is_new(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    await writer.emit(other())
    assert seqs(await collect(server, keys, 0, TurnPhase.WAITING, last_seq=1)) == [1]


async def test_a_negative_number_is_refused(server: aioredis.Redis, keys: TurnKeys) -> None:
    with pytest.raises(ValueError, match="after"):
        await collect(server, keys, -1)


async def test_a_client_without_decoded_responses_reads_the_same(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    await writer.emit(text("m", "accents: perch\u00e9"))
    await writer.finish(END)
    raw = client(decode=False)
    try:
        stream = read_events(raw, keys, 0, view(TurnPhase.ENDED, 2), block_seconds=BLOCK)
        assert [item async for item in stream] == await collect(server, keys, 0, last_seq=2)
    finally:
        await raw.aclose()


async def test_keys_carry_a_safety_expiry_while_running_and_the_retention_after_the_end(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    safety = BUDGET + KEYS_EXPIRY_MARGIN_SECONDS + EVENTS_RETENTION_SECONDS
    writer = await started(server, keys)
    await writer.emit(RunStartedEvent(thread_id="t", run_id="r"))
    for key in (keys.events, keys.seq, keys.owner):
        assert safety - 5 <= await server.ttl(key) <= safety
    await server.expire(keys.events, 10)
    await writer.emit(other())  # each write renews it
    assert await server.ttl(keys.events) > safety - 5

    await request_cancel(server, keys)
    assert await writer.finish(END) == 3
    for key in (keys.events, keys.seq, keys.cancel):
        assert EVENTS_RETENTION_SECONDS - 5 <= await server.ttl(key) <= EVENTS_RETENTION_SECONDS
    assert await writer.emit(other()) is WriteRefusal.NOT_OWNER  # nobody writes after the end

    # The cancel key left by the stop does not refuse the continuation: the claim checked it.
    continuation = await started(server, keys, token=2, last=3)
    assert not await server.exists(keys.cancel)
    assert continuation.last_seq == 3
    assert await server.ttl(keys.events) > EVENTS_RETENTION_SECONDS
    assert await continuation.emit(other()) is None
    assert continuation.last_seq == 4


async def test_a_continuation_after_the_expiry_continues_the_sequence(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    await writer.emit(other())
    wait_event = await writer.finish(END)
    assert wait_event == 2
    for key in (keys.events, keys.seq):
        await server.pexpire(key, 1)
    await asyncio.sleep(0.05)
    assert not await server.exists(keys.events, keys.seq)

    async def continue_later() -> None:
        await asyncio.sleep(BLOCK / 2)
        continuation = await started(server, keys, token=2, last=2)
        await continuation.emit(RunStartedEvent(thread_id="t", run_id="r2"))
        await continuation.finish(END)

    task = asyncio.create_task(continue_later())
    items = await collect(server, keys, 2, TurnPhase.QUEUED, last_seq=2)
    await task
    assert seqs(items) == [3, 4]
    assert isinstance(items[0], StreamEvent)
    assert items[0].event["type"] == "RUN_STARTED"


async def test_a_full_instance_refuses_the_write_without_raising(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    await writer.emit(other())
    async with full_instance(server):
        assert await writer.emit(other()) is WriteRefusal.UNAVAILABLE
        assert await writer.emit(other()) is WriteRefusal.UNAVAILABLE  # dark for the segment
        # The terminal event cannot be stored, but the keys still get their retention.
        assert await writer.finish(END) is WriteRefusal.UNAVAILABLE
    assert await server.xlen(keys.events) == 1
    assert 0 < await server.ttl(keys.events) <= EVENTS_RETENTION_SECONDS


async def test_lost_events_leave_a_gap_that_readers_refuse(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    await writer.emit(other())
    async with full_instance(server):
        assert await writer.emit(other()) is WriteRefusal.UNAVAILABLE
    assert await writer.finish(END) == 3
    assert (await collect(server, keys, 0, last_seq=3))[-1] == Resync(ResyncReason.GAP)


async def test_an_unreachable_server_does_not_raise_into_the_turn() -> None:
    unreachable = aioredis.from_url("redis://127.0.0.1:9/0", decode_responses=True)
    keys = turn_keys(namespace(), namespace())
    try:
        writer = TurnEventWriter(unreachable, keys, 1)
        assert await writer.start(last_seq=0, budget_seconds=BUDGET) is WriteRefusal.UNAVAILABLE
        assert await writer.emit(other()) is WriteRefusal.UNAVAILABLE
        assert await writer.finish(END) is WriteRefusal.UNAVAILABLE
        assert await request_cancel(unreachable, keys) is False
    finally:
        await unreachable.aclose()


# --- The terminal write: Redis under the row lock, then the commit (record 0006) ----------


async def test_a_late_start_after_the_winner_writes_nothing(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    await started(server, keys, token=1)
    sweep = await started(server, keys, token=2)
    assert await sweep.finish(RunErrorEvent(message="interrupted", code="turn_interrupted")) == 1
    late = TurnEventWriter(server, keys, 1)
    assert await late.start(last_seq=0, budget_seconds=BUDGET) is WriteRefusal.NOT_OWNER
    assert await late.emit(other()) is WriteRefusal.NOT_OWNER
    assert await late.finish(END) is WriteRefusal.NOT_OWNER
    assert await server.xlen(keys.events) == 1


async def test_an_attempt_cannot_start_again_after_its_end(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys, token=1)
    assert await writer.finish(END) == 1  # a wait
    again = TurnEventWriter(server, keys, 1)
    assert await again.start(last_seq=1, budget_seconds=BUDGET) is WriteRefusal.NOT_OWNER
    continuation = await started(server, keys, token=2, last=1)
    assert await continuation.emit(other()) is None


async def test_a_leftover_cancel_key_does_not_refuse_a_new_segment(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    await request_cancel(server, keys)
    writer = await started(server, keys)
    assert await writer.emit(other()) is None


async def test_an_ended_turn_read_from_before_its_end_gets_the_end(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    writer = await started(server, keys)
    await writer.emit(other())
    await writer.finish(END)
    assert seqs(await collect(server, keys, 1, TurnPhase.ENDED, last_seq=2)) == [2]


async def test_the_end_committed_during_a_block_is_read(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    """The read times out empty, then the terminal writer writes the end and commits before the
    reader reads the row: one more read finds the end."""
    writer = await started(server, keys)
    await writer.emit(other())
    calls = 0

    async def current() -> TurnView:
        nonlocal calls
        calls += 1
        if calls == 1:
            return TurnView(TurnPhase.ACTIVE, 0)
        await writer.finish(END)  # under the row lock, then the commit
        return TurnView(TurnPhase.ENDED, 2)

    items = [item async for item in read_events(server, keys, 1, current, block_seconds=BLOCK)]
    assert seqs(items) == [2]
    assert isinstance(items[-1], StreamEvent)
    assert items[-1].event["type"] == "RUN_FINISHED"


async def test_an_end_whose_commit_failed_is_followed_by_the_sweep(
    server: aioredis.Redis, keys: TurnKeys
) -> None:
    """The residual risk: the live view showed an end that was not saved. The sweep ends the turn
    later and a new subscription reads its end."""
    worker = await started(server, keys, token=1)
    assert await worker.finish(END) == 1  # its commit fails afterwards
    assert seqs(await collect(server, keys, 0, TurnPhase.ACTIVE)) == [1]
    sweep = await started(server, keys, token=2, last=0)
    assert await sweep.finish(RunErrorEvent(message="interrupted", code="turn_interrupted")) == 2
    items = await collect(server, keys, 1, TurnPhase.ENDED, last_seq=2)
    assert [item.event["type"] for item in items if isinstance(item, StreamEvent)] == ["RUN_ERROR"]


def test_a_transcript_keeps_the_text_of_a_tool_result_in_parts_and_ignores_unknown_calls() -> None:
    from ag_ui.core import ToolCallArgsEvent, ToolCallResultEvent, ToolCallStartEvent

    parts = [
        {"type": "text", "text": "first"},
        {"type": "image", "source": {"type": "url", "value": "https://example.com/chart.png"}},
        {"type": "text", "text": "second"},
    ]
    transcript = turn_events.Transcript()
    for event in (
        ToolCallArgsEvent(tool_call_id="unknown", delta="{}"),
        ToolCallStartEvent(tool_call_id="c", tool_call_name="chart"),
        ToolCallArgsEvent(tool_call_id="c", delta="[1, 2]"),  # whole, and not the arguments of a call
        ToolCallResultEvent(message_id="m", tool_call_id="c", content=parts),
    ):
        transcript.add(event)
    (call,) = transcript.tool_calls.values()
    assert (call.name, call.args, call.result) == ("chart", {}, "first\nsecond")
    assert (transcript.content, transcript.thinking) == ("", None)


@pytest.mark.parametrize(
    "reply",
    [{"maxmemory-policy": "noeviction"}, ["maxmemory-policy", "noeviction"]],
    ids=["mapping", "flat list"],
)
def test_the_configuration_reply_is_read_in_either_shape(reply: object) -> None:
    """redis-py 5.3.1 (the ARQ answer) returns CONFIG GET as a flat list."""
    from tests.redis_server import config_value

    assert config_value(reply, "maxmemory-policy") == "noeviction"


async def test_the_first_event_of_a_writer_is_one_log_line(
    server: aioredis.Redis, keys: TurnKeys, caplog: pytest.LogCaptureFixture
) -> None:
    """The time from the admission and from the claim (the writer is built right after it) to the
    first event appended: a log line, once per writer, naming the turn and not its organization
    (record 0006, Operations)."""
    writer = TurnEventWriter(server, keys, 1, admitted_at=datetime.now(UTC) - timedelta(seconds=3))
    assert await writer.start(last_seq=0, budget_seconds=BUDGET) is None
    with caplog.at_level("INFO", logger="app.services.turn_events"):
        for delta in ("a", "b"):
            assert await writer.emit(RunStartedEvent(thread_id="t", run_id=delta)) is None
    await writer.aclose()
    lines = [record for record in caplog.records if record.getMessage() == "turn_first_event"]
    assert len(lines) == 1
    assert lines[0].turn_id == str(keys.turn_id)
    assert 0 <= lines[0].seconds_since_claim < lines[0].seconds_since_admission
    assert lines[0].seconds_since_admission >= 3
    assert "key" not in lines[0].__dict__


async def test_the_writer_of_a_continuation_has_no_admission_time(server: aioredis.Redis) -> None:
    """The admission starts the first segment only: a continuation was answered later."""
    turn = SimpleNamespace(organization_id=namespace(), id=namespace(), created_at=datetime.now(UTC))
    first = TurnEventWriter.for_turn(server, SimpleNamespace(**vars(turn), segment=0), 1)
    later = TurnEventWriter.for_turn(server, SimpleNamespace(**vars(turn), segment=1), 1)
    assert first._admitted_at == turn.created_at and later._admitted_at is None


async def test_every_resync_is_one_log_line(
    server: aioredis.Redis, keys: TurnKeys, caplog: pytest.LogCaptureFixture
) -> None:
    writer = await started(server, keys)
    await writer.finish(RunFinishedEvent(thread_id="t", run_id="r"))
    with caplog.at_level("INFO", logger="app.services.turn_events"):
        items = await collect(server, keys, after=99, last_seq=1)
    assert [item.reason for item in items if isinstance(item, Resync)] == [ResyncReason.AHEAD]
    lines = [record for record in caplog.records if record.getMessage() == "turn_resync"]
    assert [(line.turn_id, line.reason) for line in lines] == [(str(keys.turn_id), "ahead")]


async def test_the_write_lines_name_the_turn_and_not_its_organization(
    server: aioredis.Redis, keys: TurnKeys, caplog: pytest.LogCaptureFixture
) -> None:
    """A writer without the owner token is refused: its line names the turn only."""
    await started(server, keys, token=2)
    stale = TurnEventWriter(server, keys, 1)
    with caplog.at_level("INFO", logger="app.services.turn_events"):
        await stale.emit(RunStartedEvent(thread_id="t", run_id="r"))
    (line,) = [record for record in caplog.records if record.getMessage() == "turn_event_write_refused"]
    assert line.turn_id == str(keys.turn_id) and "key" not in line.__dict__
