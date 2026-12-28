"""The agent WebSocket of durable turns (Keelstone, decision records 0002 and 0006, Migration).

``TurnChannel`` serves ``/ws/agent`` for the framework that runs on the turn worker (Pydantic
AI): a prompt is admitted as a durable turn and the connection subscribes to its event log, so a
turn outlives its connection and any API process serves it.

- **Client frames.** One JSON object per text frame, at most ``TURN_FRAME_MAX_BYTES``, read by
  one validation layer (``CLIENT_FRAME``: closed models, no field beyond those declared, strict
  types) before anything else runs. A frame that does not validate, a binary frame and an unknown
  ``type`` get ``keelstone.error`` with ``invalid_frame`` and reach neither the database nor
  Redis. A frame is a request of the client, never an event of a stream: one shaped like an
  AG-UI event is refused like any other.
- **message** admits a turn (``admit_chat_turn``) after the session check and the agent rate
  limit; the client gets ``keelstone.turn`` before the turn's events, then is subscribed from 0.
  A prompt needs text: files without text are refused with ``empty_message``, since the worker
  takes the prompt of a turn from the stored history, which keeps no empty message.
- **subscribe** names a turn and the last sequence number the client received (``lastSeq``).
- **stop** stops a turn of the principal (``stop_turn``); ``keelstone.stop`` says what it did.
- **ask_user_response** and **tool_decisions** answer a wait, which no turn has before durable
  waits (slice 9): ``nothing_to_resume``, without a read.
- **Server events.** The AG-UI events of the stream as they are stored, each with its number
  (``metadata.seq``), and the custom events of ``EVENT_VALUES``, whose schemas the API contract
  publishes (``event_schemas``).
- **One subscription per connection**, read in a task of its own; a new one closes the one
  before. A disconnect closes the subscription and never stops the turn.
- **Checks.** ``message``, ``subscribe`` and ``stop`` first check the session: one that ended
  closes the connection with the close code of the handshake. A subscription is authorized when
  it opens and every ``recheck_seconds`` (``TurnSubscribers``): a turn the principal may not
  read, for any reason, is ``turn_not_found``; above the cap of the process or of the principal,
  ``subscribers_full`` with ``retryAfter``.
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Annotated, Any, Literal
from uuid import UUID

from ag_ui.core import CustomEvent
from fastapi import WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, ValidationError
from pydantic.alias_generators import to_camel
from redis import asyncio as aioredis

from app.core.config import ThinkingEffort
from app.core.exceptions import NotFoundError
from app.core.turns import TURN_FRAME_MAX_BYTES, model_offered
from app.db.session import get_db_context, system_session
from app.schemas.base import StoredText
from app.services.agent import AgentError, TurnRefused, admit_chat_turn, error_message
from app.services.turn_events import RESYNC_EVENT_NAME, Resync, ResyncReason
from app.services.turn_subscription import CloseReason, SubscriptionRefused, TurnSubscribers
from app.services.turns import StopOutcome, stop_turn

logger = logging.getLogger(__name__)

# The transport named by the log lines of the subscriptions (app/services/turn_subscription.py).
TRANSPORT = "websocket"
TURN_EVENT_NAME = "keelstone.turn"
STOP_EVENT_NAME = "keelstone.stop"
ERROR_EVENT_NAME = "keelstone.error"


class _Frame(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, alias_generator=to_camel, frozen=True)


class MessageFrame(_Frame):
    type: Literal["message"]
    message: StoredText
    conversation_id: UUID | None = None
    model: str | None = Field(default=None, max_length=200)
    thinking_effort: ThinkingEffort | None = None
    knowledge_base_ids: list[UUID] | None = None
    file_ids: list[UUID] = []
    idempotency_key: StoredText | None = None


class SubscribeFrame(_Frame):
    type: Literal["subscribe"]
    turn_id: UUID
    last_seq: int = Field(default=0, ge=0)


class StopFrame(_Frame):
    type: Literal["stop"]
    turn_id: UUID


class AskUserResponseFrame(_Frame):
    type: Literal["ask_user_response"]
    turn_id: UUID
    answers: list[JsonValue] = Field(max_length=100)


class ToolDecisionsFrame(_Frame):
    type: Literal["tool_decisions"]
    turn_id: UUID
    decisions: list[JsonValue] = Field(max_length=100)


Frame = MessageFrame | SubscribeFrame | StopFrame | AskUserResponseFrame | ToolDecisionsFrame
CLIENT_FRAME = TypeAdapter[Frame](Annotated[Frame, Field(discriminator="type")])


class _Value(BaseModel):
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)


class KeelstoneTurn(_Value):
    """``keelstone.turn``: the turn a ``message`` admitted, sent before its events."""

    turn_id: UUID
    conversation_id: UUID
    conversation_created: bool


class KeelstoneStop(_Value):
    """``keelstone.stop``: what a ``stop`` did to its turn."""

    turn_id: UUID
    outcome: StopOutcome


class KeelstoneError(_Value):
    """``keelstone.error``: a stable code and a message in the reader's language, never the
    text of an exception, with the fields its code names."""

    code: AgentError
    message: str
    turn_id: UUID | None = None
    retry_after: int | None = None  # seconds to wait before trying again
    resets_at: str | None = None  # ISO 8601, in UTC: when a budget or a quota renews
    organization_id: UUID | None = None  # where the conversation may be continued


class KeelstoneResync(_Value):
    """``keelstone.resync``: the client reads the turn and the conversation from the HTTP API and
    subscribes again only if the turn is still running."""

    reason: ResyncReason


# The custom events of this transport, by name. Version 1 of an event is its name; a change that
# breaks a client gives the event a new name (``keelstone.turn.v2``), announced in the release notes.
EVENT_VALUES: dict[str, type[_Value]] = {
    TURN_EVENT_NAME: KeelstoneTurn,
    STOP_EVENT_NAME: KeelstoneStop,
    ERROR_EVENT_NAME: KeelstoneError,
    RESYNC_EVENT_NAME: KeelstoneResync,
}


def event_schemas() -> dict[str, Any]:
    """The JSON schemas of the values of ``EVENT_VALUES``, as components of the API contract,
    each with its event name (``x-event-name``)."""
    schemas: dict[str, Any] = {}
    for name, model in EVENT_VALUES.items():
        schema = model.model_json_schema(by_alias=True, ref_template="#/components/schemas/{model}")
        schemas.update(schema.pop("$defs", {}))
        schemas[model.__name__] = {**schema, "x-event-name": name}
    return schemas


def _stop_sessions() -> Any:
    return system_session("turn stop: end a queued or waiting turn")


class TurnChannel:
    """One connection of ``/ws/agent`` (module docstring). The checks that need the handshake
    (the session, the rate limit, the access of a subscriber) are given by the route."""

    def __init__(
        self,
        websocket: WebSocket,
        user: Any,
        *,
        subscribers: TurnSubscribers,
        redis: aioredis.Redis,
        session_refusal: Callable[[], Awaitable[tuple[int, str] | None]],
        rate_problem: Callable[[], Awaitable[AgentError | None]],
        still_allowed: Callable[[], Awaitable[bool]],
        recheck_seconds: float,
        impersonated: bool,
    ) -> None:
        self.websocket = websocket
        self.user = user
        self.subscribers = subscribers
        self.redis = redis
        self._session_refusal = session_refusal
        self._rate_problem = rate_problem
        self._still_allowed = still_allowed
        self._recheck_seconds = recheck_seconds
        self._impersonated = impersonated
        self._reader: asyncio.Task[None] | None = None
        self._sending = asyncio.Lock()

    async def serve(self) -> None:
        """Answer the frames of the client until the connection ends; then close the
        subscription, never the turn."""
        try:
            while (received := await self.websocket.receive())["type"] != "websocket.disconnect":
                frame = await self._frame(received)
                if frame is not None:
                    await self._handle(frame)
        finally:
            await self._unsubscribe()

    async def _frame(self, received: MutableMapping[str, Any]) -> Frame | None:
        """The frame, or None once its refusal is sent."""
        text = received.get("text")
        if text is not None and len(text.encode()) > TURN_FRAME_MAX_BYTES:
            await self._refuse_frame(
                AgentError.FRAME_TOO_LARGE, max_kb=str(TURN_FRAME_MAX_BYTES // 1024)
            )
            return None
        try:
            if text is None:  # a binary frame
                raise ValueError("binary frame")
            return CLIENT_FRAME.validate_json(text)
        except (ValidationError, ValueError):
            await self._refuse_frame(AgentError.INVALID_FRAME)
            return None

    async def _handle(self, frame: Frame) -> None:
        match frame:
            case AskUserResponseFrame() | ToolDecisionsFrame():
                await self._error(AgentError.NOTHING_TO_RESUME, turn_id=frame.turn_id)
            case MessageFrame():
                await self._message(frame)
            case SubscribeFrame() if await self._session_in_force():
                await self._subscribe(frame.turn_id, frame.last_seq)
            case StopFrame() if await self._session_in_force():
                await self._stop(frame.turn_id)

    async def _session_in_force(self) -> bool:
        """False once the connection is closed with the code of a session that ended."""
        refusal = await self._session_refusal()
        if refusal is not None:
            await self._close(*refusal)
        return refusal is None

    async def _message(self, frame: MessageFrame) -> None:
        # The checks without a read first, as for a turn bound to its connection: a frame they
        # refuse costs no turn of the rate limit.
        if not frame.message:
            await self._error(AgentError.EMPTY_MESSAGE)
            return
        if not model_offered(frame.model):
            await self._error(AgentError.MODEL_NOT_AVAILABLE)
            return
        if not await self._session_in_force():
            return
        if problem := await self._rate_problem():
            await self._error(problem)
            return
        try:
            admitted = await admit_chat_turn(
                self.user,
                frame.message,
                str(frame.conversation_id) if frame.conversation_id is not None else None,
                model=frame.model,
                thinking_effort=frame.thinking_effort,
                knowledge_base_ids=frame.knowledge_base_ids,
                file_ids=list(frame.file_ids),
                idempotency_key=frame.idempotency_key,
            )
        except TurnRefused as refused:
            await self._error(refused.code, values=refused.values, **refused.details)
            return
        await self._unsubscribe()  # its events must not follow the announcement of this turn
        announced = KeelstoneTurn(
            turn_id=admitted.turn_id,
            conversation_id=UUID(admitted.conversation_id),
            conversation_created=admitted.created,
        )
        await self._event(TURN_EVENT_NAME, announced)
        await self._subscribe(admitted.turn_id, 0)

    async def _subscribe(self, turn_id: UUID, after: int) -> None:
        await self._unsubscribe()
        self._reader = asyncio.create_task(self._read(turn_id, after))

    async def _unsubscribe(self) -> None:
        reader, self._reader = self._reader, None
        if reader is not None and not reader.done():
            reader.cancel()
            await asyncio.wait([reader])

    async def _read(self, turn_id: UUID, after: int) -> None:
        """Deliver the events of ``turn_id`` after number ``after``; tell the client why the
        subscription could not open or go on."""
        checks = {"still_allowed": self._still_allowed, "recheck_seconds": self._recheck_seconds}
        try:
            async with self.subscribers.open(
                turn_id, after=after, transport=TRANSPORT, **checks
            ) as subscription:
                async for item in subscription:
                    if not await self._send(
                        item.as_event() if isinstance(item, Resync) else item.event
                    ):
                        return
                reason = subscription.reason
        except SubscriptionRefused as refused:
            await self._error(
                AgentError.SUBSCRIBERS_FULL, turn_id=turn_id, retry_after=refused.retry_after
            )
            return
        except NotFoundError:
            await self._error(AgentError.TURN_NOT_FOUND, turn_id=turn_id)
            return
        except Exception as error:  # a check of the open that could not run (the database)
            await self._unavailable(turn_id, error)
            return
        if reason is CloseReason.ACCESS_REVOKED and await self._session_in_force():
            await self._error(AgentError.TURN_NOT_FOUND, turn_id=turn_id)
        elif reason is CloseReason.CHECK_UNAVAILABLE:
            await self._unavailable(turn_id)

    async def _stop(self, turn_id: UUID) -> None:
        try:
            async with get_db_context() as db:
                stopped = await stop_turn(
                    db, _stop_sessions, self.redis, turn_id, impersonated=self._impersonated
                )
        except NotFoundError:
            await self._error(AgentError.TURN_NOT_FOUND, turn_id=turn_id)
            return
        except Exception as error:
            await self._unavailable(turn_id, error)
            return
        await self._event(STOP_EVENT_NAME, KeelstoneStop(turn_id=turn_id, outcome=stopped.outcome))

    async def _unavailable(self, turn_id: UUID, error: Exception | None = None) -> None:
        """``service_unavailable``; the error that caused it is logged without its text."""
        if error is not None:
            details = {"turn_id": str(turn_id), "error_type": type(error).__name__}
            logger.warning("turn_channel_unavailable", extra=details)
        retry = SubscriptionRefused.RETRY_AFTER_SECONDS
        await self._error(AgentError.SERVICE_UNAVAILABLE, turn_id=turn_id, retry_after=retry)

    async def _refuse_frame(self, code: AgentError, **values: str) -> None:
        logger.info("turn_channel_frame_refused", extra={"code": code.value})
        await self._error(code, values=values)

    async def _error(
        self, code: AgentError, *, values: dict[str, str] | None = None, **details: Any
    ) -> None:
        message = error_message(code, values or {})
        await self._event(ERROR_EVENT_NAME, KeelstoneError(code=code, message=message, **details))

    async def _event(self, name: str, value: _Value) -> None:
        body = value.model_dump(mode="json", by_alias=True, exclude_none=True)
        await self._send(
            CustomEvent(name=name, value=body).model_dump(
                mode="json", by_alias=True, exclude_none=True
            )
        )

    async def _send(self, event: dict[str, Any]) -> bool:
        """False when the connection has ended: the reader stops."""
        async with self._sending:
            try:
                await self.websocket.send_json(event)
            except (WebSocketDisconnect, RuntimeError):
                return False
        return True

    async def _close(self, code: int, reason: str) -> None:
        async with self._sending:
            with contextlib.suppress(RuntimeError):  # already closed
                await self.websocket.close(code=code, reason=reason)
