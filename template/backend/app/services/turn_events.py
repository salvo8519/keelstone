"""The event log of an agent turn on Redis Streams (Keelstone, decision record 0006).

One stream per turn holds the AG-UI events of its segments, so any process can read a turn
and a client resumes from the last sequence number it received. PostgreSQL holds the state and
the result; the stream is a view of it, and a turn completes without it.

- **Keys.** Every key of a turn is under ``agent:{<organization>:turn:<turn>}:`` (``turn_keys``):
  ``events`` (the stream), ``owner`` (the token of the writer), ``seq`` (the last number) and
  ``cancel`` (the stop control). The braces are a hash tag: the four keys share one slot, so the
  script, which names all of them, also runs on a Redis Cluster. The server builds the keys; a
  client never names one.
- **One script writes** (``_SCRIPT``). Every write is refused unless ``owner`` holds the
  writer's token; an append is also refused once ``cancel`` exists. The entry id is ``<seq>-0``,
  so the numbers have one source and two writers never share one. Tokens are integers that only
  grow: the worker's is its attempt, and a winner of a terminal transition other than that
  worker (the sweep, the API) uses the attempt plus one. ``start`` takes the keys and refuses a
  token lower than the one stored, or equal to one whose segment ended, so a late writer writes
  nothing. ``start`` also clears ``cancel``: the claim in PostgreSQL already read the stop flag,
  which is the authority.
- **The terminal write.** Whoever performs a wait or terminal transition locks the turn row
  (``SELECT ... FOR UPDATE`` with the fencing condition), calls ``start`` (a winner other than
  the worker) and ``finish`` while holding the lock, then commits the state and the last number,
  the final event's included, in the same transaction. A reader that finds the turn ended in
  PostgreSQL therefore finds its final event in Redis. The residual risk: if that commit fails,
  the live view showed an end that was not saved; the turn is ended later (the sweep), and a new
  subscription reads that end, or resyncs from the row.
- **After a resync** the client reads the turn and the conversation from PostgreSQL (the HTTP
  API) and subscribes again only if the turn is still running; it never retries in a loop.
- **Expiry.** A running segment gives the keys a safety expiry (the time budget left, a margin
  and the retention), renewed by each write; the wait or terminal event sets the retention.
- **Batching.** Deltas are joined per part (``DeltaBatcher``), never dropped or cut.
- **Metadata.** Every event a writer stores carries the turn and the segment
  (``turn_metadata`` in app/core/turns.py); a reader adds the sequence number.
- **The answer.** ``Transcript`` reads the text, the thinking and the tool calls of a segment
  from the events it wrote, whatever framework produced them: what is stored is what was
  streamed. The worker records an event before it appends it, so the stored answer never says
  less than the stream; an append that was cancelled is a lost event, and its gap makes
  readers resync to the stored answer.
- **Failures.** A server that refuses a write (``noeviction`` on a full instance) or cannot be
  reached, or any other error, never raises into the turn: the writer reports
  ``WriteRefusal.UNAVAILABLE`` and stops writing for the segment. If it dropped events, its
  terminal event skips one number, so a reader sees a gap and resyncs instead of showing a text
  with a hole in it.
- **Clients.** Works with decoded responses (the application's client) and with bytes.
"""

import asyncio
import json
import logging
import math
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum, StrEnum
from typing import Any
from uuid import UUID

import redis.exceptions
from ag_ui.core import (
    BaseEvent,
    CustomEvent,
    Event,
    EventType,
    ReasoningMessageContentEvent,
    ReasoningMessageEndEvent,
    ReasoningMessageStartEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from pydantic import TypeAdapter
from redis import asyncio as aioredis

from app.core.turns import EVENTS_RETENTION_SECONDS, keys_lifetime_seconds, turn_metadata

logger = logging.getLogger(__name__)

KEY_PREFIX = "agent:{{{organization}:turn:{turn}}}:"
# How many keys one step of the scan of an organization's keys asks the server for.
SCAN_COUNT = 500
# At most this many delta flushes a second; the batching interval follows from it.
DELTA_FLUSH_PER_SECOND = 20
DELTA_FLUSH_SECONDS = 1 / DELTA_FLUSH_PER_SECOND
# Buffered deltas are flushed at this size as soon as the rate allows (a delta stays whole).
DELTA_FLUSH_CHARACTERS = 2_000
# Events refused by a stop and kept for the terminal event; beyond it they are dropped (a gap).
MAX_HELD_EVENTS = 1_000
# One blocking read of a subscriber; the state of the turn is read between two of them.
SUBSCRIBE_BLOCK_SECONDS = 5.0
# Entries returned by one read at most.
READ_COUNT = 100
RESYNC_EVENT_NAME = "keelstone.resync"
# A memory guard of the sweep, not a limit of an answer: what it rebuilds from a stream (text,
# thinking, tool arguments and results) is held in memory, so above this many characters it
# stores nothing, never a part. The worker of a segment stores its answer without this bound.
SWEEP_TRANSCRIPT_MAX_CHARACTERS = 200_000
# An entry of a stream read back as the AG-UI event it is, or refused.
_EVENT = TypeAdapter[BaseEvent](Event)
# The metadata field of an event that carries its sequence number.
SEQ_METADATA_KEY = "seq"
# The field of a stream entry that holds the event.
_EVENT_FIELD = "event"

# Deltas that are joined, with the field that names their part.
_DELTA_PARTS = {
    EventType.TEXT_MESSAGE_CONTENT: "message_id",
    EventType.REASONING_MESSAGE_CONTENT: "message_id",
    EventType.TOOL_CALL_ARGS: "tool_call_id",
}
# A subscription ends after the end of a run: a segment that ended, waits or failed.
ENDING_EVENT_TYPES = frozenset({EventType.RUN_FINISHED.value, EventType.RUN_ERROR.value})

# KEYS: owner, cancel, seq, events. ARGV: mode, token, payload, skip, expiry, first number.
# start: refused for a lower token, or the same one once its segment ended ("<token>!"); takes
# the keys (owner, the numbers, or the given number after an expiry), clears cancel, returns the
# last number. append: refused after a stop. force: not refused by a stop. final: marks the
# segment ended. Every write renews the expiry. No shebang: on a full instance only the commands that
# need memory fail, so a final write still releases owner and sets the retention. XADD runs
# before seq moves, so a refused entry consumes no number.
_SCRIPT = """
local mode, token, expiry = ARGV[1], ARGV[2], ARGV[5]
if mode == 'start' then
  local held = redis.call('GET', KEYS[1])
  if held then
    local number = tonumber(string.match(held, '^%d+'))
    if tonumber(token) < number or (tonumber(token) == number and string.sub(held, -1) == '!') then
      return -1
    end
  end
  redis.call('SET', KEYS[1], token, 'EX', expiry)
  redis.call('DEL', KEYS[2])
  if redis.call('EXISTS', KEYS[3]) == 0 then redis.call('SET', KEYS[3], ARGV[6]) end
  redis.call('EXPIRE', KEYS[3], expiry)
  redis.call('EXPIRE', KEYS[4], expiry)
  return tonumber(redis.call('GET', KEYS[3]))
end
if redis.call('GET', KEYS[1]) ~= token then return -1 end
if mode == 'append' and redis.call('EXISTS', KEYS[2]) == 1 then return -2 end
local seq = tonumber(redis.call('GET', KEYS[3]) or '0') + 1 + tonumber(ARGV[4])
local added = redis.pcall('XADD', KEYS[4], seq .. '-0', 'EVENT_FIELD', ARGV[3])
local stored = type(added) ~= 'table'
if stored then redis.pcall('SET', KEYS[3], seq) end
if mode == 'final' then redis.pcall('SET', KEYS[1], token .. '!') end
for i = 1, 4 do redis.call('EXPIRE', KEYS[i], expiry) end
if not stored then return -3 end
return seq
""".replace("EVENT_FIELD", _EVENT_FIELD)


@dataclass(frozen=True)
class TurnKeys:
    events: str
    owner: str
    seq: str
    cancel: str
    # The turn of these keys: what a log line names, never the organization of the keys.
    turn_id: UUID

    def redis_keys(self) -> tuple[str, str, str, str]:
        """The keys themselves, without the turn."""
        return self.events, self.owner, self.seq, self.cancel


def turn_keys(organization_id: UUID, turn_id: UUID) -> TurnKeys:
    """The keys of a turn, namespaced by its organization, in one slot."""
    prefix = KEY_PREFIX.format(organization=organization_id, turn=turn_id)
    return TurnKeys(prefix + "events", prefix + "owner", prefix + "seq", prefix + "cancel", turn_id)


async def delete_turn_keys(client: aioredis.Redis, turns: Iterable[TurnKeys]) -> None:
    """Delete the keys of ``turns``: one command per turn, whose keys share a slot. Keys that have
    expired are not an error. A worker still writing to a turn is refused from then on, since
    the append script finds no owner."""
    for keys in turns:
        await client.delete(*keys.redis_keys())


async def delete_organization_keys(client: aioredis.Redis, organization_id: UUID) -> None:
    """Delete every turn key of the organization, found by its namespace with ``SCAN``: the keys
    of turns that ended a moment ago included, which no row names any more. On a Redis Cluster
    ``SCAN`` reads one node: the client must be a cluster client, which scans every primary."""
    pattern = KEY_PREFIX.format(organization=organization_id, turn="*") + "*"
    async for key in client.scan_iter(match=pattern, count=SCAN_COUNT):
        await client.delete(key)


class WriteRefusal(StrEnum):
    NOT_OWNER = "not_owner"  # the turn belongs to another writer: stop, write nothing more
    CANCELLED = "cancelled"  # the stop control: end the run and write the terminal event
    UNAVAILABLE = "unavailable"  # no live view for the segment; the turn goes on


_REFUSALS = {-1: WriteRefusal.NOT_OWNER, -2: WriteRefusal.CANCELLED, -3: WriteRefusal.UNAVAILABLE}


def _part(event: BaseEvent) -> tuple[str, str, str | None] | None:
    name = _DELTA_PARTS.get(EventType(event.type))
    if name is None:
        return None
    return event.type, getattr(event, name), getattr(event, "subagent_run_id", None)


@dataclass
class _Buffer:
    first: BaseEvent
    pieces: list[str] = field(default_factory=list)


class DeltaBatcher:
    """Joins the deltas of each part. Pure: the caller gives the time.

    Each part has its own buffer, and the buffers are flushed together: once
    ``DELTA_FLUSH_SECONDS`` have passed since the first buffered delta, or once they hold
    ``DELTA_FLUSH_CHARACTERS``, and never sooner than ``DELTA_FLUSH_SECONDS`` after the last
    flush. Before any other event they are flushed whatever the time. The text of a part is never
    cut or dropped.
    """

    def __init__(self) -> None:
        self._buffers: dict[tuple[str, str, str | None], _Buffer] = {}
        self._first_at = 0.0
        self._size = 0
        self._last_flush = -math.inf

    @property
    def deadline(self) -> float | None:
        """When the buffered deltas are due, or None without any."""
        if not self._buffers:
            return None
        allowed = self._last_flush + DELTA_FLUSH_SECONDS
        wanted = (
            allowed
            if self._size >= DELTA_FLUSH_CHARACTERS
            else self._first_at + DELTA_FLUSH_SECONDS
        )
        return max(allowed, wanted)

    def add(self, event: BaseEvent, now: float) -> list[BaseEvent]:
        """The events to write now, in order."""
        part = _part(event)
        if part is None:
            return [*self._flush(now), event]
        if not self._buffers:
            self._first_at = now
        delta: str = getattr(event, "delta", "")
        self._buffers.setdefault(part, _Buffer(event)).pieces.append(delta)
        self._size += len(delta)
        return self.due(now)

    def due(self, now: float) -> list[BaseEvent]:
        """The buffered deltas, if their time has come."""
        deadline = self.deadline
        return self._flush(now) if deadline is not None and now >= deadline else []

    def drain(self) -> list[BaseEvent]:
        """The buffered deltas, whatever the time (the end of a segment)."""
        return self._flush(None)

    def _flush(self, now: float | None) -> list[BaseEvent]:
        batches = [
            buffer.first.model_copy(update={"delta": "".join(buffer.pieces)})
            for buffer in self._buffers.values()
        ]
        self._buffers, self._size = {}, 0
        if batches and now is not None:
            self._last_flush = now
        return batches


@dataclass
class ToolCallRecord:
    """A tool call of a segment: its arguments as they were streamed, and its result once it
    returned (the sources of a knowledge base answer are the result of its search)."""

    name: str
    started_at: datetime
    arguments: list[str] = field(default_factory=list)
    result: str | None = None
    completed_at: datetime | None = None

    @property
    def args(self) -> dict[str, Any]:
        """The arguments, when they are whole and a JSON object, as a tool call stores them: a
        call cut by the end of its segment has none, and neither has one whose arguments are
        any other JSON value (a list, a string, a number)."""
        try:
            parsed = json.loads("".join(self.arguments) or "{}")
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}


@dataclass
class Transcript:
    """What a segment said, read from its events: the text, the thinking and the tool calls of
    the main agent (a subagent's are its own). ``content`` is the concatenation of the text
    deltas, so the stored message is the text the stream carried.

    Whatever framework wrote the stream, a text or thinking delta counts for a message of its
    kind that is open: a start opened it and no end has closed it, side by side with another; a
    delta outside its message is dropped, and a call keeps its first result. The stream of a
    turn keeps every delta inside its message, and the events a tool returns are filtered where
    it is written (app/agents/turn_agent.py).
    """

    model_name: str | None = None
    text: list[str] = field(default_factory=list)
    reasoning: list[str] = field(default_factory=list)
    tool_calls: dict[str, ToolCallRecord] = field(default_factory=dict)
    characters: int = 0  # of everything kept: what the sweep's memory guard measures
    _open_text: set[str] = field(default_factory=set, repr=False)  # the messages open now
    _open_reasoning: set[str] = field(default_factory=set, repr=False)

    @property
    def content(self) -> str:
        return "".join(self.text)

    @property
    def thinking(self) -> str | None:
        return "".join(self.reasoning) or None

    def add(self, event: BaseEvent) -> None:
        if getattr(event, "subagent_run_id", None) is not None:
            return
        if isinstance(event, TextMessageStartEvent):
            self._open_text.add(event.message_id)
        elif isinstance(event, TextMessageEndEvent):
            self._open_text.discard(event.message_id)
        elif isinstance(event, TextMessageContentEvent):
            if event.message_id in self._open_text:
                self.text.append(event.delta)
                self.characters += len(event.delta)
        elif isinstance(event, ReasoningMessageStartEvent):
            self._open_reasoning.add(event.message_id)
            if self.reasoning:
                self.reasoning.append("\n\n")  # one paragraph per reasoning message
        elif isinstance(event, ReasoningMessageEndEvent):
            self._open_reasoning.discard(event.message_id)
        elif isinstance(event, ReasoningMessageContentEvent):
            if event.message_id in self._open_reasoning:
                self.reasoning.append(event.delta)
                self.characters += len(event.delta)
        elif isinstance(event, ToolCallStartEvent):
            self.tool_calls[event.tool_call_id] = ToolCallRecord(event.tool_call_name, datetime.now(UTC))
        elif isinstance(event, ToolCallArgsEvent | ToolCallResultEvent):
            call = self.tool_calls.get(event.tool_call_id)
            if call is None or call.completed_at is not None:  # unknown, or its result is in
                return
            if isinstance(event, ToolCallArgsEvent):
                call.arguments.append(event.delta)
                self.characters += len(event.delta)
            else:
                content = event.content
                if not isinstance(content, str):  # a result in parts: its text, not its files
                    content = "\n".join(part.text for part in content if part.type == "text")
                call.result, call.completed_at = content, datetime.now(UTC)
                self.characters += len(content)


class TurnEventWriter:
    """Writes the events of one segment through the script, with batching.

    ``start`` takes the keys: the worker right after its claim and at each continuation, and a
    winner of a terminal transition other than the worker before ``finish``. ``emit`` appends;
    ``finish`` writes what is pending and the wait or terminal event, and returns its number.
    Each call returns the refusal that stopped the writer when there is one. Nothing raises into
    the turn.
    """

    def __init__(
        self,
        client: aioredis.Redis,
        keys: TurnKeys,
        token: int,
        *,
        metadata: dict[str, Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        admitted_at: datetime | None = None,
    ) -> None:
        self._script = client.register_script(_SCRIPT)
        self._keys = keys
        self._token = token
        self._metadata = metadata or {}
        self._clock = clock
        self._expiry = keys_lifetime_seconds(0)
        self._batcher = DeltaBatcher()
        self._lock = asyncio.Lock()
        self._timer: asyncio.Task[None] | None = None
        self._refusal: WriteRefusal | None = None
        self._last_seq: int | None = None
        self._held: list[BaseEvent] = []  # refused by a stop: written with the terminal event
        self._lost = False  # events dropped: the terminal event leaves a gap
        # The worker builds its writer right after the claim: the first event it appends gives
        # the time from admission (``admitted_at``, first segments) and from the claim to the
        # first event, one log line (record 0006, Operations: not a metric).
        self._created = clock()
        self._admitted_at = admitted_at
        self._first_written = False

    @classmethod
    def for_turn(cls, client: aioredis.Redis, turn: Any, token: int) -> "TurnEventWriter":
        """The writer of a segment of ``turn`` (its row): the keys of the turn, and the turn and
        the segment in the metadata of every event. The one constructor of the worker and of
        whoever ends a turn, so no event of a turn is written without them."""
        keys = turn_keys(turn.organization_id, turn.id)
        # The admission is the start of the first segment only: a continuation was answered later.
        admitted_at = turn.created_at if turn.segment == 0 else None
        return cls(client, keys, token, metadata=turn_metadata(turn.id, turn.segment), admitted_at=admitted_at)

    @property
    def refusal(self) -> WriteRefusal | None:
        return self._refusal

    @property
    def last_seq(self) -> int | None:
        """The last number this writer wrote or found at its start."""
        return self._last_seq

    async def start(self, last_seq: int, budget_seconds: float) -> WriteRefusal | None:
        """Take the keys for a segment that may run ``budget_seconds``; after an expiry the
        numbers continue from ``last_seq``, the last number of the turn row."""
        self._expiry = keys_lifetime_seconds(budget_seconds)
        async with self._lock:
            try:
                self._record(await self._run("start", "", first=last_seq))
            except Exception:
                self._fail()
        return self._refusal

    async def emit(self, event: BaseEvent) -> WriteRefusal | None:
        """Append ``event``. The caller records what it emits before this call (the answer of
        the segment), so a call that is cancelled (the time budget, a stop, a lost lease), while
        it waits for the lock or with its append in flight, leaves an event that may not be in
        the stream: the writer then counts it as lost, and the terminal event leaves a gap, so a
        reader resyncs and reads the stored answer instead of a stream that says less."""
        try:
            async with self._lock:
                try:
                    await self._write(self._batcher.add(event, self._clock()))
                    self._arm()
                except Exception:
                    self._fail()
        except asyncio.CancelledError:
            self._lost = True
            raise
        return self._refusal

    async def finish(self, event: BaseEvent) -> int | WriteRefusal:
        """Write what is pending and the wait or terminal event, release the turn and let its
        keys expire after ``EVENTS_RETENTION_SECONDS``. Returns the number of that event.

        Called while holding the lock of the turn row, before the commit that records the state
        and this number (module docstring, The terminal write)."""
        async with self._lock:
            await self._stop_timer()
            try:
                result = await self._finish(event)
            except Exception:
                self._fail()
                return WriteRefusal.UNAVAILABLE
        self._record(result)
        return result

    async def aclose(self) -> None:
        """Stop the flush timer, after a write it has in flight."""
        async with self._lock:
            await self._stop_timer()

    def _payload(self, event: BaseEvent) -> str:
        if self._metadata:
            event = event.model_copy(update={"metadata": {**(event.metadata or {}), **self._metadata}})
        return event.model_dump_json(by_alias=True, exclude_none=True)

    async def _finish(self, event: BaseEvent) -> int | WriteRefusal:
        if self._refusal is WriteRefusal.NOT_OWNER:
            return self._refusal
        buffered = self._batcher.drain()
        # The held events come before any hole; what was buffered after one is lost with it.
        pending = self._held if self._lost else [*self._held, *buffered]
        self._held = []
        if self._refusal is WriteRefusal.UNAVAILABLE:
            self._lost = self._lost or bool(pending)
        else:
            for item in pending:
                result = await self._run("force", self._payload(item))
                if result is WriteRefusal.NOT_OWNER:
                    return result
                if isinstance(result, WriteRefusal):
                    self._lost = True  # nothing after a lost event: the gap comes where it is
                    break
                self._last_seq = result
        return await self._run("final", self._payload(event), skip=int(self._lost))

    def _record(self, result: int | WriteRefusal) -> None:
        if isinstance(result, WriteRefusal):
            self._refusal = result
        else:
            self._last_seq = result
            if self._refusal is not WriteRefusal.NOT_OWNER:
                self._refusal = None

    def _log_first_event(self) -> None:
        details: dict[str, Any] = {
            "turn_id": str(self._keys.turn_id),
            "seconds_since_claim": round(self._clock() - self._created, 3),
        }
        if self._admitted_at is not None:
            details["seconds_since_admission"] = round((datetime.now(UTC) - self._admitted_at).total_seconds(), 3)
        logger.info("turn_first_event", extra=details)

    def _fail(self) -> None:
        logger.exception("turn_event_write_error", extra={"turn_id": str(self._keys.turn_id)})
        if self._refusal is not WriteRefusal.NOT_OWNER:
            self._refusal = WriteRefusal.UNAVAILABLE
        self._lost = True

    async def _write(self, events: list[BaseEvent]) -> None:
        for event in events:
            if self._refusal is None:
                result = await self._run("append", self._payload(event))
                if not isinstance(result, WriteRefusal):
                    self._last_seq = result
                    if not self._first_written:
                        self._first_written = True
                        self._log_first_event()
                    continue
                self._refusal = result
            if self._refusal is WriteRefusal.CANCELLED and len(self._held) < MAX_HELD_EVENTS:
                self._held.append(event)
            elif self._refusal is not WriteRefusal.NOT_OWNER:
                self._lost = True

    def _arm(self) -> None:
        if self._batcher.deadline is not None and self._timer is None:
            self._timer = asyncio.create_task(self._tick())

    async def _tick(self) -> None:
        try:
            while (deadline := self._batcher.deadline) is not None:
                await asyncio.sleep(max(0.0, deadline - self._clock()))
                async with self._lock:
                    await self._write(self._batcher.due(self._clock()))
        except Exception:
            self._fail()
        finally:
            self._timer = None

    async def _stop_timer(self) -> None:
        # Called with the lock held, so the timer is not in the middle of a write.
        timer, self._timer = self._timer, None
        if timer is not None and timer is not asyncio.current_task():
            timer.cancel()
            await asyncio.gather(timer, return_exceptions=True)

    async def _run(
        self, mode: str, payload: str, *, skip: int = 0, first: int = 0
    ) -> int | WriteRefusal:
        keys = self._keys
        expiry = EVENTS_RETENTION_SECONDS if mode == "final" else self._expiry
        try:
            result = await self._script(
                keys=[keys.owner, keys.cancel, keys.seq, keys.events],
                args=[mode, str(self._token), payload, skip, expiry, first],
            )
        except (redis.exceptions.RedisError, OSError) as error:
            logger.warning(
                "turn_event_write_failed",
                extra={"turn_id": str(keys.turn_id), "mode": mode, "error": type(error).__name__},
            )
            return WriteRefusal.UNAVAILABLE
        refusal = _REFUSALS.get(int(result))
        if refusal is not None:
            logger.info(
                "turn_event_write_refused",
                extra={"turn_id": str(keys.turn_id), "mode": mode, "reason": refusal},
            )
            return refusal
        return int(result)


async def request_cancel(client: aioredis.Redis, keys: TurnKeys) -> bool:
    """Set the stop control of a turn; the writer learns of it at its next append. The database
    flag is the authority: a server that cannot be reached returns False and does not raise."""
    try:
        await client.set(keys.cancel, "1", ex=EVENTS_RETENTION_SECONDS)
    except (redis.exceptions.RedisError, OSError):
        return False
    return True


async def streamed_transcript(client: aioredis.Redis, keys: TurnKeys) -> Transcript:
    """What the last run in the stream said, as its readers received it: what the sweep stores
    as an incomplete message for a turn whose worker is gone. Each entry is read as the AG-UI
    event it is and added to a ``Transcript``, the one rule of what a segment said, which the
    worker of a segment applies to the events it writes. Read after ``start`` took the keys, so
    nothing is appended later, in pages of ``READ_COUNT`` entries.

    Whole or nothing: it is empty when the stream is missing, when it or one of its entries
    cannot be read, and when that run holds more than ``SWEEP_TRANSCRIPT_MAX_CHARACTERS``, the
    memory guard of the sweep (logged as ``turn_sweep_transcript_dropped``). A cut text is never
    returned."""
    transcript, too_long, first = Transcript(), False, "-"
    try:
        while True:
            entries: Any = await client.xrange(keys.events, min=first, count=READ_COUNT)
            if not entries:
                break
            for _, fields in entries:
                event = _EVENT.validate_json(fields.get(_EVENT_FIELD, fields.get(_EVENT_FIELD.encode())))
                if event.type == EventType.RUN_STARTED:
                    # An earlier run, however long, does not count.
                    transcript = Transcript()
                    too_long = False
                if not too_long:
                    transcript.add(event)
                    too_long = transcript.characters > SWEEP_TRANSCRIPT_MAX_CHARACTERS
            milliseconds, _, sequence = _text(entries[-1][0]).partition("-")
            first = f"{milliseconds}-{int(sequence) + 1}"
    except (redis.exceptions.RedisError, OSError, ValueError, TypeError, AttributeError, LookupError) as error:
        logger.warning(
            "turn_sweep_transcript_dropped", extra={"turn_id": str(keys.turn_id), "reason": type(error).__name__}
        )
        return Transcript()
    if too_long:
        logger.warning(
            "turn_sweep_transcript_dropped", extra={"turn_id": str(keys.turn_id), "reason": "too_long"}
        )
        return Transcript()
    return transcript


class TurnPhase(Enum):
    """The state of a turn as a subscriber needs it, read from PostgreSQL by the caller."""

    QUEUED = "queued"  # not claimed yet: its keys may not exist yet
    ACTIVE = "active"  # running: the worker took its keys right after the claim
    WAITING = "waiting"  # waiting for the user: the client reads the question from the turn
    ENDED = "ended"  # terminal


@dataclass(frozen=True)
class TurnView:
    """The turn row as a subscriber reads it. ``last_seq`` is committed with a wait or terminal
    state and includes that final event's number, which Redis already holds (the terminal write
    of the module docstring)."""

    phase: TurnPhase
    last_seq: int


class ResyncReason(StrEnum):
    AHEAD = "ahead"  # the client has a number the turn never gave
    MISSING = "missing"  # the stream of a running turn is gone
    GAP = "gap"  # an entry is not the last plus one
    INCOMPLETE = "incomplete"  # the turn ended and its end cannot be read
    UNAVAILABLE = "unavailable"  # the server of the stream cannot be read (app/services/turn_subscription.py)


@dataclass(frozen=True)
class StreamEvent:
    seq: int
    event: dict[str, Any]  # the AG-UI event, with ``metadata.seq``


@dataclass(frozen=True)
class Resync:
    """The subscription cannot continue: the client reloads the conversation."""

    reason: ResyncReason

    def as_event(self) -> dict[str, Any]:
        resync = CustomEvent(name=RESYNC_EVENT_NAME, value={"reason": self.reason.value})
        return resync.model_dump(mode="json", by_alias=True, exclude_none=True)


def _text(value: str | bytes) -> str:
    return value.decode() if isinstance(value, bytes) else value


async def _last_number(client: aioredis.Redis, keys: TurnKeys) -> int | None:
    # ``seq`` moves with every entry in the script: it is the stream's last generated id, and it
    # exists from the start of a segment, before the first entry.
    value = await client.get(keys.seq)
    return None if value is None else int(value)


# The phases after a wait or terminal event: the row names that event's number.
_SETTLED = frozenset({TurnPhase.WAITING, TurnPhase.ENDED})


def _closing(view: TurnView, last: int) -> Resync | bool:
    """For a turn with nothing new after ``last``: True to end the read, a ``Resync`` when its
    end cannot be read, False to go on reading."""
    if view.phase is TurnPhase.WAITING:
        return True
    if view.phase is TurnPhase.ENDED:
        return True if last >= view.last_seq else Resync(ResyncReason.INCOMPLETE)
    return False


def logged_resync(reason: ResyncReason, keys: TurnKeys) -> Resync:
    """A resync for the reader, with its one log line (the stream key and the reason)."""
    logger.info("turn_resync", extra={"turn_id": str(keys.turn_id), "reason": reason.value})
    return Resync(reason)


async def read_events(
    client: aioredis.Redis,
    keys: TurnKeys,
    after: int,
    state: Callable[[], Awaitable[TurnView]],
    *,
    block_seconds: float = SUBSCRIBE_BLOCK_SECONDS,
) -> AsyncGenerator[StreamEvent | Resync]:
    """The events after number ``after``: the backlog, then the live entries, with no window
    between them, until the end of a run. ``state`` is read between two blocking reads.

    The terminal write puts the final event in Redis before the commit of the wait or ended state
    (module docstring), so a turn whose row names a number the client has not read has that event
    in the stream; reads without blocking cover a wait or an end committed during a block, or
    after the first read of the last number. It ends with
    a ``Resync`` when the client is ahead of the stream or of the row, when the stream of a
    running turn is still missing after one more block, at a gap, and when an ended turn's final
    event cannot be read. It ends without one when a waiting turn has nothing new, and when an
    ended turn has nothing after the row's last number. The caller checks the authorization of
    the subscriber.
    """
    if after < 0:
        raise ValueError("after must be zero or more")
    newest = await _last_number(client, keys)
    if newest is not None and after > newest:
        yield logged_resync(ResyncReason.AHEAD, keys)
        return
    last, missing_once = after, False
    # A wait or an end whose final event the client has not read: then reads without blocking.
    settled: TurnView | None = None
    if newest is None or after == newest:
        view = await state()
        if newest is None and after > view.last_seq:
            yield logged_resync(ResyncReason.AHEAD, keys)
            return
        if view.phase in _SETTLED and after < view.last_seq:
            settled = view  # committed after the read of the last number: its event is in the stream
        else:
            closing = _closing(view, after)
            if isinstance(closing, Resync):
                yield logged_resync(closing.reason, keys)
            if closing is not False:
                return
    while True:
        # [[key, [(id, {field: value})]]], or nothing after the block; bytes without decoding.
        reply: Any = await client.xread(
            {keys.events: f"{last}-0"},
            count=READ_COUNT,
            block=None if settled else int(block_seconds * 1000),
        )
        entries: list[tuple[Any, dict[Any, Any]]] = reply[0][1] if reply else []
        for entry_id, fields in entries:
            seq = int(_text(entry_id).split("-")[0])
            if seq != last + 1:
                yield logged_resync(ResyncReason.GAP, keys)
                return
            raw = fields.get(_EVENT_FIELD, fields.get(_EVENT_FIELD.encode()))
            event = json.loads(raw)
            event["metadata"] = {**(event.get("metadata") or {}), SEQ_METADATA_KEY: seq}
            last = seq
            yield StreamEvent(seq, event)
            if event.get("type") in ENDING_EVENT_TYPES:
                return
        if entries:
            continue
        view = settled or await state()
        if view.phase in _SETTLED and settled is None and last < view.last_seq:
            settled = view
            continue
        closing = _closing(view, last)
        if isinstance(closing, Resync):
            yield logged_resync(closing.reason, keys)
        if closing is not False:
            return
        if view.phase is TurnPhase.ACTIVE and await _last_number(client, keys) is None:
            if missing_once:
                yield logged_resync(ResyncReason.MISSING, keys)
                return
            missing_once = True
