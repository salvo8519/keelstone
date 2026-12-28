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
- ``end_expired`` is the sweep: expired leases (``turn_interrupted``, with the text streamed so
  far stored as an incomplete message), expired waits, and turns never claimed within the queue
  timeout (``turn_not_started``, their turn start withdrawn). Every turn worker runs it; the
  API applies it to the turn a subscriber reads, so a turn also ends when no worker is alive.

A turn that was claimed is never run again: nothing here moves a turn back to ``queued``.
"""

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from ag_ui.core import BaseEvent, RunErrorEvent, RunFinishedEvent
from redis import asyncio as aioredis
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.api_keys import Scope, effective_scopes
from app.core.config import settings
from app.core.security import sign_in_refusal
from app.core.turns import MessageStatus, TurnErrorCode, TurnOptions, TurnStatus, segment_run_id
from app.db.session import SessionFactory
from app.db.tenancy import bind_organization, bind_service, bind_user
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
from app.services.turn_events import Transcript, TurnEventWriter, streamed_transcript, turn_keys

logger = logging.getLogger(__name__)

# How the sweep ends a turn whose time has passed, by the status it is found in.
_EXPIRY_ENDINGS = {
    TurnStatus.RUNNING: (TurnStatus.FAILED, TurnErrorCode.TURN_INTERRUPTED),
    TurnStatus.WAITING_FOR_USER: (TurnStatus.CANCELLED, TurnErrorCode.ASK_USER_TIMEOUT),
    TurnStatus.QUEUED: (TurnStatus.FAILED, TurnErrorCode.TURN_NOT_STARTED),
}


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
        if attached and await chat_file_repo.link_to_message(db, message_id=prompt.id, file_ids=attached) != len(attached):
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
                if locked and await end_turn(db, redis, locked[0], *_EXPIRY_ENDINGS[TurnStatus(locked[0].status)]):
                    ended += 1
        except Exception as error:
            # One turn that cannot be ended stops no other: the next sweep tries it again.
            details = {"turn_id": str(candidate.id), "error_type": type(error).__name__}
            logger.error("turn_sweep_failed", extra=details)
    return ended
