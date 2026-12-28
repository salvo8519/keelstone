"""The principal and the end of a durable agent turn (Keelstone, decision record 0006).

What the turn worker (app/worker/turn_worker.py) and the API share, in system sessions (the
application login only reads turns, and cannot write an incomplete message):

- ``bind_turn_principal`` reads again, at every claim, that the principal of a turn is in force,
  and binds it in the task of the turn.
- ``admit_prompt`` is how a request begins a durable turn: admitted, then its prompt stored with
  its attachments.
- ``end_turn`` is the terminal write, in the order of the event log (app/services/turn_events.py):
  the caller holds the lock of the row; the final event is written to Redis; then the state and
  the last number are committed in one transaction, with the message of the turn. A writer
  other than the worker of the segment first takes the keys with the attempt plus one.
  The message is what the segment streamed (``Transcript``): its text, its thinking and its
  tool calls with their results, complete when the turn completed, incomplete otherwise.
- ``stop_turn`` is the stop control of the principal that started a turn: the flag, then a
  queued or waiting turn ends at once, and the worker of a running one is told.
- ``end_expired`` is the sweep: expired leases (``turn_interrupted``, with the text streamed so
  far stored as an incomplete message), expired waits, turns never claimed within the queue
  timeout (``turn_not_started``, their turn start withdrawn), and turns whose stop was requested
  but that no worker runs (``cancelled``). Every turn worker runs it; the API applies it to the
  turn a subscriber reads, so a turn also ends when no worker is alive.

A turn that was claimed is never run again: nothing here moves a turn back to ``queued``.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from ag_ui.core import BaseEvent, RunErrorEvent, RunFinishedEvent
from redis import asyncio as aioredis
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.api_keys import Scope, effective_scopes
from app.core.config import settings
from app.core.exceptions import NotFoundError
from app.core.security import sign_in_refusal
from app.core.turns import TERMINAL_STATUSES, MessageStatus, TurnErrorCode, TurnOptions, TurnStatus, segment_run_id
from app.db.session import SessionFactory
from app.db.tenancy import bind_organization, bind_service, bind_user, current_principal
from app.repositories import (
    agent_turn_repo,
    api_key_repo,
    chat_file_repo,
    conversation_repo,
    member_repo,
    session_repo,
    usage_event_repo,
    user_repo,
)
from app.services import usage_limits, usage_metering
from app.services.session import impersonator_in_force
from app.services.turn_events import Transcript, TurnEventWriter, request_cancel, streamed_transcript, turn_keys

logger = logging.getLogger(__name__)

# How the sweep ends a turn whose time has passed, by the status it is found in.
_EXPIRY_ENDINGS = {
    TurnStatus.RUNNING: (TurnStatus.FAILED, TurnErrorCode.TURN_INTERRUPTED),
    TurnStatus.WAITING_FOR_USER: (TurnStatus.CANCELLED, TurnErrorCode.ASK_USER_TIMEOUT),
    TurnStatus.QUEUED: (TurnStatus.FAILED, TurnErrorCode.TURN_NOT_STARTED),
}
# How the sweep ends a turn whose stop was requested, whatever its status: as the stop would have.
_STOP_ENDING: tuple[TurnStatus, TurnErrorCode | None] = (TurnStatus.CANCELLED, None)
# The turns a stop ends itself: no worker runs them. The sweep ends them as the stop would have
# when the stop could not; a running turn whose lease expired lost its worker and is interrupted.
_ENDED_BY_STOP = (TurnStatus.QUEUED, TurnStatus.WAITING_FOR_USER)


class StopOutcome(StrEnum):
    """What a stop did to its turn."""

    ENDED = "ended"  # a queued or waiting turn, ended as cancelled now
    SIGNALLED = "signalled"  # a running turn: its worker ends it at its next event or renewal
    DEFERRED = "deferred"  # flagged, but not ended now: the sweep ends it; its conversation waits
    ALREADY_ENDED = "already_ended"  # the turn had ended: nothing changed


@dataclass(frozen=True)
class TurnStop:
    """The status the turn had when its stop was recorded, and what the stop did."""

    status: TurnStatus
    outcome: StopOutcome


async def bind_turn_principal(db: AsyncSession, turn: Row[Any]) -> bool:
    """Bind, in the running task, the principal ``turn`` runs as, read again from the database;
    False when it is no longer in force, and nothing is bound.

    A person must be allowed to sign in (``sign_in_refusal``) with a membership in force, and the
    administrator of an impersonated turn must still be one in the session the turn names
    (``impersonator_in_force``, the rule of an impersonated request). A key lineage must have a
    usable key whose current scopes still allow a run; the turn acts with those scopes.

    Inside the metering of the turn (``usage_metering.metered_turn``) the same principal is
    named on its usage: the person, the key in force, the administrator of an impersonation.
    """
    organization_id: UUID = turn.organization_id
    usage = {"organization_id": organization_id, "conversation_id": turn.conversation_id}
    if turn.api_key_lineage_id is not None:
        key = await api_key_repo.usable_in_lineage(
            db, organization_id=organization_id, lineage_id=turn.api_key_lineage_id
        )
        scopes = effective_scopes(key.scopes) if key is not None else frozenset()
        if key is None or Scope.AGENT_RUN not in scopes:
            return False
        await bind_service(None, organization_id, scopes, key.id, key.lineage_id)
        usage_metering.attribute(**usage, api_key_id=key.id)
        return True
    actor_id: UUID | None = None
    user = await user_repo.get_by_id(db, turn.user_id) if turn.user_id is not None else None
    if user is None or sign_in_refusal(user) is not None:
        return False
    if await member_repo.get(db, organization_id=organization_id, user_id=user.id) is None:
        return False
    if turn.actor_session_id is not None:
        # The session ends with the administrator's session version (a trigger), so a session in
        # force is one of the version the impersonation was started in.
        actor_id = await session_repo.user_in_force(db, turn.actor_session_id)
        if actor_id is None or await impersonator_in_force(db, actor_id, turn.actor_session_id) is None:
            return False
    await bind_user(None, user.id)
    await bind_organization(None, organization_id)
    usage_metering.attribute(**usage, user_id=user.id, actor_user_id=actor_id)
    return True


class AttachmentRefused(Exception):
    """A file of the prompt that its principal may not attach: another person's, one of another
    organization, one already attached to a message (it stays there), or none. Raised by ``admit_prompt`` after it wrote; the caller rolls back."""


async def admit_prompt(
    db: AsyncSession, conversation_id: UUID, content: str, *, options: TurnOptions | None = None, **admission: Any
) -> usage_limits.Admission:
    """Admit a durable turn of the principal of ``db``, the request's session, in the
    conversation, then store its prompt: the turn first, then the conversation (the lock order
    of app/core/turns.py). ``options`` and ``admission`` are what ``usage_limits.admit_turn``
    takes. Nothing is committed here, and a turn refused or replayed stores nothing.

    The files of the prompt (``options.file_ids``) are linked to it as the WebSocket path links
    them (``chat_file_repo.link_to_message``), under the row level security of the principal: the
    one rule of whose files a prompt attaches. One that is not linked raises
    ``AttachmentRefused``, and the caller rolls back the turn with the prompt."""
    admitted = await usage_limits.admit_turn(db, conversation_id=conversation_id, options=options, **admission)
    if admitted.refusal is None and not admitted.replayed:
        prompt = await conversation_repo.create_message(db, conversation_id=conversation_id, role="user", content=content)
        attached = options.file_ids if options is not None else []
        if attached and len(await chat_file_repo.link_to_message(db, message_id=prompt.id, file_ids=attached)) != len(attached):
            raise AttachmentRefused
    return admitted


async def _store_answer(db: AsyncSession, turn: Row[Any], answer: Transcript, status: MessageStatus) -> None:
    """The message of a turn: what its segment streamed, with its thinking and its tool calls. A
    call that never returned is stored as failed, without a result."""
    message = await conversation_repo.create_message(
        db,
        conversation_id=turn.conversation_id,
        role="assistant",
        content=answer.content,
        thinking=answer.thinking,
        model_name=answer.model_name,
        turn_id=turn.id,
        status=status,
    )
    for call_id, call in answer.tool_calls.items():
        stored = await conversation_repo.create_tool_call(
            db, message_id=message.id, tool_call_id=call_id, tool_name=call.name, args=call.args, started_at=call.started_at
        )
        await conversation_repo.complete_tool_call(
            db,
            db_tool_call=stored,
            result=call.result or "",
            completed_at=call.completed_at or datetime.now(UTC),
            success=call.result is not None,
        )


async def end_turn(
    db: AsyncSession,
    redis: aioredis.Redis,
    turn: Row[Any],
    target: TurnStatus,
    code: TurnErrorCode | None = None,
    *,
    writer: TurnEventWriter | None = None,
    answer: Transcript | None = None,
) -> bool:
    """End ``turn``, whose row the caller locked in ``db`` with the fencing condition: store its
    text, write the final event, then the state with that event's number; the caller commits.

    The worker of the segment passes its ``writer`` and what the segment streamed (``answer``).
    Any other caller (the sweep, the API) passes none: it takes the keys with the attempt plus
    one, after which the worker is refused in Redis too, and stores what the stream holds of the
    segment, read by the same rule (``streamed_transcript``). A
    turn that completes stores a complete message, any other end an incomplete one; a segment
    that streamed no text and called no tool stores none.
    """
    source = TurnStatus(turn.status)
    if writer is None:
        writer = TurnEventWriter.for_turn(redis, turn, turn.attempt + 1)
        await writer.start(turn.last_seq, 0)
        if source is TurnStatus.RUNNING:
            answer = await streamed_transcript(redis, turn_keys(turn.organization_id, turn.id))
    if answer is not None and (answer.content or answer.tool_calls):
        status = MessageStatus.COMPLETE if target is TurnStatus.COMPLETED else MessageStatus.INCOMPLETE
        await _store_answer(db, turn, answer, status)
    if source is TurnStatus.QUEUED and turn.attempt == 0:
        # The turn never ran: it does not count toward the daily quota. A continuation did.
        await usage_event_repo.withdraw_turn_start(db, turn.id)
    reason = (code or target).value
    final: BaseEvent = RunErrorEvent(message=reason, code=reason)
    if target is TurnStatus.COMPLETED:
        final = RunFinishedEvent(thread_id=str(turn.conversation_id), run_id=segment_run_id(turn.id, turn.segment))
    seq = await writer.finish(final)
    # The row keeps its number when the stream gives none, or a lower one (a Redis restored from
    # an older snapshot): the sequence of a turn never decreases, and the turn still ends.
    last_seq = seq if isinstance(seq, int) and seq > turn.last_seq else None
    ended = await agent_turn_repo.transition(
        db, turn.id, attempt=turn.attempt, source=source, target=target, error_code=code, last_seq=last_seq
    )
    # Before the commit of the caller, as the admission's line (app/services/usage_limits.py).
    details = {
        "turn_id": str(turn.id),
        "attempt": turn.attempt,
        "segment": turn.segment,
        "code": reason,
        "from": source.value,
        "to": target.value,
    }
    logger.info("turn_ended" if ended else "turn_end_refused", extra=details)
    return ended


async def stop_turn(
    db: AsyncSession,
    sessions: SessionFactory,
    redis: aioredis.Redis,
    turn_id: UUID,
    *,
    impersonated: bool = False,
) -> TurnStop:
    """Stop ``turn_id`` for the principal of ``db``, the request's session, which is committed:
    the status the turn had when the stop was recorded, and what the stop did (``StopOutcome``).
    Only the principal that started the turn may stop it; any other caller gets
    ``NotFoundError``, as for a turn that does not exist. ``impersonated`` says the caller acts
    as an administrator impersonating the person, for the log line of the stop.

    The flag is committed first, so no worker claims the turn from then on
    (``agent_turn_repo.claim``). A queued or waiting turn is then ended as ``cancelled`` in a
    system session, under its lock (``end_turn``; a turn never claimed gives its start back). The
    worker of a running turn learns of the stop at its next event through the stop key of Redis,
    or at its next lease renewal through the flag, which covers a Redis that is down; it stores
    the partial answer as an incomplete message. A turn that could not be ended here is left to
    the sweep, which ends it as cancelled (``DEFERRED``). A turn that has ended is not changed."""
    stopped = await agent_turn_repo.request_stop(db, turn_id)
    if stopped is None:
        raise NotFoundError(message="Turn not found", details={"turn_id": str(turn_id)})
    status = TurnStatus(stopped.state)
    principal = current_principal()
    # Before the commit, as the admission's line; no organization, no person, no content.
    details = {
        "turn_id": str(turn_id),
        "state": status.value,
        "principal": "key" if principal is not None and principal.service else "person",
        "impersonated": impersonated,
    }
    logger.info("turn_stop_requested", extra=details)
    await db.commit()
    if status in TERMINAL_STATUSES:
        return TurnStop(status, StopOutcome.ALREADY_ENDED)
    if status in _ENDED_BY_STOP:
        try:
            async with sessions() as system:
                locked = await agent_turn_repo.lock(system, turn_id, attempt=stopped.attempt, status=status)
                ended = locked is not None and await end_turn(system, redis, locked, *_STOP_ENDING)
        except Exception as error:
            # The flag is committed: the sweep ends the turn.
            logger.error("turn_stop_deferred", extra={"turn_id": str(turn_id), "error_type": type(error).__name__})
            return TurnStop(status, StopOutcome.DEFERRED)
        if ended:
            return TurnStop(status, StopOutcome.ENDED)
    # A running turn, or one that moved on meanwhile (claimed before the flag, or answered).
    await request_cancel(redis, turn_keys(stopped.organization, turn_id))
    return TurnStop(status, StopOutcome.SIGNALLED)


def _sweep_ending(turn: Row[Any]) -> tuple[TurnStatus, TurnErrorCode | None]:
    """How the sweep ends ``turn``: as its stop would have when one was requested and no worker
    runs it; a running turn whose lease expired is interrupted, its stop requested or not."""
    status = TurnStatus(turn.status)
    if turn.cancel_requested_at is not None and status in _ENDED_BY_STOP:
        return _STOP_ENDING
    return _EXPIRY_ENDINGS[status]


async def end_expired(
    sessions: SessionFactory,
    redis: aioredis.Redis,
    *,
    queue_timeout_seconds: int | None = None,
    turn_id: UUID | None = None,
) -> int:
    """The sweep: end the turns whose lease, wait or time in the queue has passed by the clock of
    the database, or only ``turn_id`` if it is one of them. The number of turns ended.

    Each turn ends in a transaction of its own, its row locked while its final event is written;
    a row another transaction holds is left to it, and a turn that fails is logged
    (``turn_sweep_failed``) and left to the next sweep, so it stops no other."""
    timeout = queue_timeout_seconds or settings.AGENT_TURN_QUEUE_TIMEOUT_SECONDS
    async with sessions() as db:
        found = await agent_turn_repo.expired(db, queue_timeout_seconds=timeout, turn_id=turn_id)
    ended = 0
    for candidate in found:
        try:
            async with sessions() as db:
                locked = await agent_turn_repo.expired(
                    db, queue_timeout_seconds=timeout, turn_id=candidate.id, lock=True
                )
                if locked and await end_turn(db, redis, locked[0], *_sweep_ending(locked[0])):
                    ended += 1
        except Exception as error:
            # One turn that cannot be ended stops no other: the next sweep tries it again.
            details = {"turn_id": str(candidate.id), "error_type": type(error).__name__}
            logger.error("turn_sweep_failed", extra=details)
    return ended
