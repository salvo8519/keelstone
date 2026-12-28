"""What a deletion leaves of its turns (Keelstone, decision record 0006, Deletion and retention).

Deleting an organization or an account cancels its turns that are not terminal in the
transaction of the deletion (``forget_organizations``, ``forget_account``): a turn of a deleted
principal ends as ``principal_revoked``, its data row goes with the transition, and one that
never ran gives its turn start back. The caller holds the lock order of app/core/turns.py: the
turns are locked here, before the conversations.

The keys of the event log are in Redis, which no transaction reaches: they are removed by the
worker once the deletion is committed, through one kind of outbox event (``TURN_KEYS_REMOVAL``).
Its payload names organizations, whose keys are found by their namespace, and turns with their
organization, whose keys are named. The deletion of an organization writes the first, the purge
of an account the second for its turns that may still have keys, and the trigger of deleted turns
(``TURN_KEYS_TRIGGER`` in app/db/tenancy.py) the second for every turn deleted with its
conversation, by a request included. Removing keys that have expired removes nothing: the
event is delivered. A worker still writing to a cancelled turn is refused once its keys are gone.
"""

import logging
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from redis import asyncio as aioredis
from sqlalchemy import ColumnElement, Row
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.turns import TURN_KEYS_REMOVAL, TURN_REDIS_TIMEOUT_SECONDS, TurnErrorCode, TurnStatus
from app.db.models.agent_turn import AgentTurn
from app.repositories import agent_turn_repo, usage_event_repo
from app.services.outbox import Delivery, EventKind, Send, enqueue
from app.services.turn_events import delete_organization_keys, delete_turn_keys, turn_keys

logger = logging.getLogger(__name__)


async def cancel_open(db: AsyncSession, turns: ColumnElement[bool]) -> list[Row[Any]]:
    """Cancel the turns among ``turns`` that are not terminal, in the transaction of ``db`` (a
    system session); the turns cancelled. Each goes through its transition, fenced on the attempt
    read under the lock of its row."""
    cancelled = await agent_turn_repo.open_turns(db, turns)
    for turn in cancelled:
        source = TurnStatus(turn.status)
        await agent_turn_repo.transition(
            db, turn.id, attempt=turn.attempt, source=source, target=TurnStatus.CANCELLED,
            error_code=TurnErrorCode.PRINCIPAL_REVOKED,
        )
        if source is TurnStatus.QUEUED and turn.attempt == 0:
            # The turn never ran: it does not count toward the daily quota (as in ``end_turn``).
            await usage_event_repo.withdraw_turn_start(db, turn.id)
    if cancelled:
        logger.info("turns_cancelled_by_deletion", extra={"turns": len(cancelled)})
    return cancelled


async def forget_organizations(db: AsyncSession, organization_ids: Sequence[UUID]) -> None:
    """Cancel the open turns of the organizations about to be deleted, and queue the removal of
    every key of those that have a turn: an organization without one has no key."""
    with_turns = await agent_turn_repo.organizations_with_turns(db, organization_ids) if organization_ids else []
    if not with_turns:
        return
    await cancel_open(db, AgentTurn.organization_id.in_(with_turns))
    await enqueue(db, TURN_KEYS_REMOVAL, {"organizations": [str(organization) for organization in with_turns]})


async def forget_account(db: AsyncSession, user_id: UUID) -> None:
    """Cancel the open turns of the account about to be purged, in every conversation, and queue
    the removal of the keys of its turns that may still have some: those just cancelled, and
    those that ended a moment ago. Those in a conversation that is kept stay, without the
    person; the others are deleted with their conversation."""
    of_account = AgentTurn.user_id == user_id
    await cancel_open(db, of_account)
    named = [[str(turn.organization_id), str(turn.id)] for turn in await agent_turn_repo.with_keys(db, of_account)]
    if named:
        await enqueue(db, TURN_KEYS_REMOVAL, {"turns": named})


async def _prepare(db: AsyncSession, delivery: Delivery) -> Send:
    organizations = [UUID(organization) for organization in delivery.payload.get("organizations", [])]
    turns = [turn_keys(UUID(organization), UUID(turn)) for organization, turn in delivery.payload.get("turns", [])]

    async def send() -> None:
        # A Redis that fails raises, and the event is retried.
        client = aioredis.from_url(
            settings.REDIS_URL, socket_timeout=TURN_REDIS_TIMEOUT_SECONDS, socket_connect_timeout=TURN_REDIS_TIMEOUT_SECONDS
        )
        try:
            for organization in organizations:
                await delete_organization_keys(client, organization)
            await delete_turn_keys(client, turns)
        finally:
            await client.aclose()

    return send


EVENT_KINDS: dict[str, EventKind] = {TURN_KEYS_REMOVAL: EventKind(_prepare)}
