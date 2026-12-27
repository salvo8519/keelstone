"""The event log of an agent turn on Redis Streams (Keelstone, decision record 0006).

One stream per turn holds the AG-UI events of its segments, so any process can read a turn
and a client resumes from the last sequence number it received. PostgreSQL holds the state and
the result; the stream is a view of it, and a turn completes without it.

- **Keys.** Every key of a turn is under ``agent:<organization>:turn:<turn>:`` (``turn_keys``):
  ``events`` (the stream), ``owner`` (the token of the writer), ``seq`` (the last number) and
  ``cancel`` (the stop control). The server builds them; a client never names one.
- **One script writes** (``_SCRIPT``). An append is refused unless ``owner`` holds the writer's
  token and ``cancel`` does not exist; the entry id is ``<seq>-0``, so the numbers have one
  source and two writers never share one. The terminal or wait event is written by whoever won
  the transition in PostgreSQL, unconditionally; it releases ``owner``, so a writer that lost
  the turn is refused afterwards, and sets the expiry of the keys.
- **Batching.** Consecutive deltas of one part are joined (``DeltaBatcher``), never dropped or
  cut.
- **Failures.** A server that refuses a write (``noeviction`` on a full instance) or cannot be
  reached never raises into the turn: the writer reports ``WriteRefusal.UNAVAILABLE`` and stops
  writing for the segment. If it dropped events, its terminal event skips one number, so a
  reader sees a gap and resyncs instead of showing a text with a hole in it.
"""

import asyncio
import json
import logging
import math
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from enum import Enum, StrEnum
from typing import Any
from uuid import UUID

import redis.exceptions
from ag_ui.core import BaseEvent, CustomEvent, EventType
from redis import asyncio as aioredis

logger = logging.getLogger(__name__)

KEY_PREFIX = "agent:{organization}:turn:{turn}:"
# The keys expire as a whole this long after a wait or a terminal state (0006, Retention).
EVENTS_RETENTION_SECONDS = 15 * 60
# At most this many delta events a second; the batching interval follows from it.
DELTA_EVENTS_PER_SECOND = 20
DELTA_FLUSH_SECONDS = 1 / DELTA_EVENTS_PER_SECOND
# A batch is written once it holds this many characters (a single longer delta stays whole).
DELTA_FLUSH_CHARACTERS = 2_000
# One blocking read of a subscriber; the state of the turn is read between two of them.
SUBSCRIBE_BLOCK_SECONDS = 5.0
# Entries returned by one read at most.
READ_COUNT = 100
RESYNC_EVENT_NAME = "keelstone.resync"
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

# KEYS: owner, cancel, seq, events. ARGV: mode, token, payload, skip, retention, first number.
# start: take the turn for a segment, keep the numbers (or begin at the given one after an
# expiry) and remove the expiry. append: checked by owner and cancel. force: unchecked, for the
# winner of a transition. final: unchecked, then releases owner and sets the expiry.
# No shebang: on a full instance only the commands that need memory fail, so a final write
# still releases owner and sets the expiry. XADD runs before seq moves, so a refused entry
# consumes no number.
_SCRIPT = """
local mode = ARGV[1]
if mode == 'start' then
  redis.call('SET', KEYS[1], ARGV[2])
  if redis.call('EXISTS', KEYS[3]) == 0 then redis.call('SET', KEYS[3], ARGV[6]) end
  redis.call('PERSIST', KEYS[3])
  redis.call('PERSIST', KEYS[4])
  return 0
end
if mode == 'append' then
  if redis.call('GET', KEYS[1]) ~= ARGV[2] then return -1 end
  if redis.call('EXISTS', KEYS[2]) == 1 then return -2 end
end
local seq = tonumber(redis.call('GET', KEYS[3]) or '0') + 1 + tonumber(ARGV[4])
local added = redis.pcall('XADD', KEYS[4], seq .. '-0', 'EVENT_FIELD', ARGV[3])
local stored = type(added) ~= 'table'
if stored then redis.pcall('SET', KEYS[3], seq, 'KEEPTTL') end
if mode == 'final' then
  redis.call('DEL', KEYS[1])
  for i = 2, 4 do redis.call('EXPIRE', KEYS[i], ARGV[5]) end
end
if not stored then return -3 end
return seq
""".replace("EVENT_FIELD", _EVENT_FIELD)
_REFUSALS = {-1: "not_owner", -2: "cancelled", -3: "unavailable"}


@dataclass(frozen=True)
class TurnKeys:
    events: str
    owner: str
    seq: str
    cancel: str


def turn_keys(organization_id: UUID, turn_id: UUID) -> TurnKeys:
    """The keys of a turn, namespaced by its organization."""
    prefix = KEY_PREFIX.format(organization=organization_id, turn=turn_id)
    return TurnKeys(prefix + "events", prefix + "owner", prefix + "seq", prefix + "cancel")


class WriteRefusal(StrEnum):
    NOT_OWNER = "not_owner"  # the turn belongs to another writer: stop, write nothing more
    CANCELLED = "cancelled"  # the stop control: end the run and write the terminal event
    UNAVAILABLE = "unavailable"  # no live view for the segment; the turn goes on


def _part(event: BaseEvent) -> tuple[str, str, str | None] | None:
    field = _DELTA_PARTS.get(EventType(event.type))
    if field is None:
        return None
    return event.type, getattr(event, field), getattr(event, "subagent_run_id", None)


class DeltaBatcher:
    """Joins consecutive deltas of one part. Pure: the caller gives the time.

    A batch is written when ``DELTA_FLUSH_SECONDS`` have passed since the last delta event (the
    first delta after a pause goes at once), when it reaches ``DELTA_FLUSH_CHARACTERS``, and
    before any other event or a delta of another part. The text is never cut or dropped.
    """

    def __init__(self) -> None:
        self._first: BaseEvent | None = None
        self._pieces: list[str] = []
        self._size = 0
        self._last_flush = -math.inf

    @property
    def deadline(self) -> float | None:
        """When the pending batch is due, or None without one."""
        return self._last_flush + DELTA_FLUSH_SECONDS if self._first is not None else None

    def add(self, event: BaseEvent, now: float) -> list[BaseEvent]:
        """The events to write now, in order."""
        part = _part(event)
        if part is None:
            return [*self._flush(now), event]
        out = self._flush(now) if self._first is not None and _part(self._first) != part else []
        if self._first is None:
            self._first = event
        delta: str = getattr(event, "delta", "")
        self._pieces.append(delta)
        self._size += len(delta)
        deadline = self._last_flush + DELTA_FLUSH_SECONDS
        if self._size >= DELTA_FLUSH_CHARACTERS or now >= deadline:
            out += self._flush(now)
        return out

    def due(self, now: float) -> list[BaseEvent]:
        """The pending batch, if its time has come."""
        deadline = self.deadline
        return self._flush(now) if deadline is not None and now >= deadline else []

    def drain(self) -> list[BaseEvent]:
        """The pending batch, whatever the time (the end of a segment)."""
        return self._flush(None)

    def _flush(self, now: float | None) -> list[BaseEvent]:
        if self._first is None:
            return []
        batch = self._first.model_copy(update={"delta": "".join(self._pieces)})
        self._first, self._pieces, self._size = None, [], 0
        if now is not None:
            self._last_flush = now
        return [batch]


def _payload(event: BaseEvent) -> str:
    return event.model_dump_json(by_alias=True, exclude_none=True)


class TurnEventWriter:
    """Writes the events of one segment through the script, with batching.

    ``start`` takes the turn when a worker claims it or continues it; ``emit`` appends, checked
    by the owner token and the cancel key; ``finish`` writes the wait or terminal event and is
    called only by the winner of that transition in PostgreSQL (the worker, the sweep, the API).
    Each call returns the refusal that stopped the writer, or None. Nothing raises into the turn.
    """

    def __init__(
        self,
        client: aioredis.Redis,
        keys: TurnKeys,
        token: str,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._script = client.register_script(_SCRIPT)
        self._keys = keys
        self._token = token
        self._clock = clock
        self._batcher = DeltaBatcher()
        self._lock = asyncio.Lock()
        self._timer: asyncio.Task[None] | None = None
        self._refusal: WriteRefusal | None = None
        self._held: list[BaseEvent] = []  # refused by a stop: written with the terminal event
        self._lost = False  # events dropped: the terminal event leaves a gap

    @property
    def refusal(self) -> WriteRefusal | None:
        return self._refusal

    async def start(self, last_seq: int) -> WriteRefusal | None:
        """Take the turn for a segment; after an expiry the numbers continue from ``last_seq``."""
        async with self._lock:
            self._refusal = await self._run("start", "", first=last_seq)
        return self._refusal

    async def emit(self, event: BaseEvent) -> WriteRefusal | None:
        async with self._lock:
            await self._write(self._batcher.add(event, self._clock()))
            self._arm()
        return self._refusal

    async def finish(self, event: BaseEvent) -> WriteRefusal | None:
        """Write what is pending and the wait or terminal event, release the turn and let its
        keys expire after ``EVENTS_RETENTION_SECONDS``."""
        await self.aclose()
        async with self._lock:
            if self._refusal is WriteRefusal.NOT_OWNER:
                return self._refusal
            pending = [*self._held, *self._batcher.drain()]
            self._held = []
            if self._refusal is WriteRefusal.UNAVAILABLE:
                self._lost = self._lost or bool(pending)
            else:
                for item in pending:
                    if await self._run("force", _payload(item)) is not None:
                        # Nothing after a lost event: the gap must come right where it is.
                        self._lost = True
                        break
            self._refusal = await self._run("final", _payload(event), skip=int(self._lost))
        return self._refusal

    async def aclose(self) -> None:
        """Stop the flush timer (``finish`` calls it)."""
        if self._timer is not None and self._timer is not asyncio.current_task():
            self._timer.cancel()
            await asyncio.gather(self._timer, return_exceptions=True)
        self._timer = None

    async def _write(self, events: list[BaseEvent]) -> None:
        for event in events:
            if self._refusal is None:
                self._refusal = await self._run("append", _payload(event))
            if self._refusal is WriteRefusal.CANCELLED:
                self._held.append(event)
            elif self._refusal is WriteRefusal.UNAVAILABLE:
                self._lost = True

    def _arm(self) -> None:
        if self._batcher.deadline is not None and self._timer is None:
            self._timer = asyncio.create_task(self._tick())

    async def _tick(self) -> None:
        while (deadline := self._batcher.deadline) is not None:
            await asyncio.sleep(max(0.0, deadline - self._clock()))
            async with self._lock:
                await self._write(self._batcher.due(self._clock()))
        self._timer = None

    async def _run(
        self, mode: str, payload: str, *, skip: int = 0, first: int = 0
    ) -> WriteRefusal | None:
        keys = self._keys
        try:
            result = await self._script(
                keys=[keys.owner, keys.cancel, keys.seq, keys.events],
                args=[mode, self._token, payload, skip, EVENTS_RETENTION_SECONDS, first],
            )
        except (redis.exceptions.RedisError, OSError) as error:
            logger.warning(
                "turn_event_write_failed",
                extra={"key": keys.events, "mode": mode, "error": type(error).__name__},
            )
            return WriteRefusal.UNAVAILABLE
        refusal = _REFUSALS.get(int(result))
        if refusal is not None:
            logger.info(
                "turn_event_write_refused",
                extra={"key": keys.events, "mode": mode, "reason": refusal},
            )
            return WriteRefusal(refusal)
        return None


async def request_cancel(client: aioredis.Redis, keys: TurnKeys) -> bool:
    """Set the stop control of a turn; the writer learns of it at its next append. The database
    flag is the authority: a server that cannot be reached returns False and does not raise."""
    try:
        await client.set(keys.cancel, "1", ex=EVENTS_RETENTION_SECONDS)
    except (redis.exceptions.RedisError, OSError):
        return False
    return True


class TurnPhase(Enum):
    """The state of a turn as a subscriber needs it, read from PostgreSQL by the caller."""

    QUEUED = "queued"  # not claimed yet: its stream does not exist yet
    ACTIVE = "active"  # running or waiting: its stream must exist
    ENDED = "ended"  # terminal


@dataclass(frozen=True)
class StreamEvent:
    seq: int
    event: dict[str, Any]  # the AG-UI event, with ``metadata.seq``


@dataclass(frozen=True)
class Resync:
    """The subscription cannot continue: the client reloads the conversation.

    ``ahead``: the client has a number the stream never gave; ``missing``: the stream of a live
    turn is gone; ``gap``: an entry is not the last plus one.
    """

    reason: str

    def as_event(self) -> dict[str, Any]:
        resync = CustomEvent(name=RESYNC_EVENT_NAME, value={"reason": self.reason})
        return resync.model_dump(mode="json", by_alias=True, exclude_none=True)


async def _last_number(client: aioredis.Redis, keys: TurnKeys) -> int | None:
    # ``seq`` moves with every entry in the script: it is the stream's last generated id, and it
    # exists from the claim on, before the first entry.
    value = await client.get(keys.seq)
    return None if value is None else int(value)


async def read_events(
    client: aioredis.Redis,
    keys: TurnKeys,
    after: int,
    phase: Callable[[], Awaitable[TurnPhase]],
    *,
    block_seconds: float = SUBSCRIBE_BLOCK_SECONDS,
) -> AsyncGenerator[StreamEvent | Resync]:
    """The events after number ``after``: the backlog, then the live entries, with no window
    between them, until the end of a run. ``phase`` is read between two blocking reads.

    A client ahead of the stream, the missing stream of a live turn and a gap end with a
    ``Resync``. The caller checks the authorization of the subscriber.
    """
    last = after
    newest = await _last_number(client, keys)
    if newest is None:
        current = await phase()
        if current is TurnPhase.ENDED:
            return
        if current is TurnPhase.ACTIVE:
            yield Resync("missing")
            return
    elif after > newest:
        yield Resync("ahead")
        return
    ending = False
    while True:
        # Decoded responses: [[key, [(id, {field: value})]]], or nothing after the block.
        reply: Any = await client.xread(
            {keys.events: f"{last}-0"}, count=READ_COUNT, block=int(block_seconds * 1000)
        )
        entries: list[tuple[str, dict[str, str]]] = reply[0][1] if reply else []
        for entry_id, fields in entries:
            seq = int(entry_id.split("-")[0])
            if seq != last + 1:
                yield Resync("gap")
                return
            event = json.loads(fields[_EVENT_FIELD])
            event["metadata"] = {**(event.get("metadata") or {}), SEQ_METADATA_KEY: seq}
            last = seq
            yield StreamEvent(seq, event)
            if event.get("type") in ENDING_EVENT_TYPES:
                return
        if entries:
            continue
        if ending:
            return
        current = await phase()
        if current is TurnPhase.ENDED:
            ending = True  # one more read: the end is written after the commit
        elif current is TurnPhase.ACTIVE and await _last_number(client, keys) is None:
            yield Resync("missing")
            return
