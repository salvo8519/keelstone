"""Deletions and the end of a turn take their locks in one order (Keelstone, record 0006, #137).

Whatever deletes or changes a conversation with its turns locks the turns first, then the
conversation (app/core/turns.py), as the end of a turn does. Each test holds one side at the
point where the other order made a cycle (``deadlock detected``, reproduced by the security
review of #145 and here before the fix), against a real PostgreSQL and a live Redis: nothing
waits for a timeout to decide the order.
"""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.turns import TurnStatus
from app.db.session import _managed_session
from app.db.tenancy import Principal
from app.repositories import agent_turn_repo, api_key_repo, conversation_repo
from app.services import account_deletion, organization_deletion
from app.services.conversation import ConversationService
from tests import test_turn_worker_postgres as worker_tests
from tests.fakes import ScriptedAgent
from tests.postgres import acting_as
from tests.test_turn_worker_postgres import WAIT, Stage, said

pytestmark = pytest.mark.anyio

stage = worker_tests.stage  # the fixture of the turn worker's tests: its database and its Redis
BLOCKED = 0.5  # seconds after which a statement that has not returned is waiting for a lock
INSUFFICIENT_PRIVILEGE = "42501"


@dataclass
class Held:
    """A turn whose worker holds the lock of its row, at the write of its answer."""

    turn: uuid.UUID
    conversation: uuid.UUID
    release: asyncio.Event
    worker: asyncio.Task[None]


async def held_turn(stage: Stage, monkeypatch: pytest.MonkeyPatch, organization: uuid.UUID, user: uuid.UUID) -> Held:
    reached, release = asyncio.Event(), asyncio.Event()
    create = conversation_repo.create_message

    async def paused(db: Any, **message: Any) -> Any:
        if message.get("turn_id") is not None:
            reached.set()
            await release.wait()
        return await create(db, **message)

    monkeypatch.setattr(conversation_repo, "create_message", paused)
    turn = await stage.prompt(organization, user)
    worker = asyncio.create_task(stage.worker(ScriptedAgent(said("the answer"))).run())
    await asyncio.wait_for(reached.wait(), WAIT)
    return Held(turn, (await stage.state(turn)).conversation_id, release, worker)


async def passes(held: Held, deletion: Callable[[], Awaitable[Any]], caplog: pytest.LogCaptureFixture) -> Any:
    """Run ``deletion`` while the turn is held: it waits for the turn, holding nothing the end of
    the turn needs, and both finish once the turn is released. What the deletion returned."""
    caplog.set_level(logging.ERROR)
    running = asyncio.create_task(deletion())
    await asyncio.sleep(BLOCKED)
    assert not running.done(), "the deletion waits for the turn that is ending"
    held.release.set()
    try:
        result = await asyncio.wait_for(running, WAIT)  # no deadlock: the deletion is not its victim
    finally:
        held.worker.cancel()
        await asyncio.gather(held.worker, return_exceptions=True)
    lost = [record.message for record in caplog.records if record.message in ("turn_abandoned", "account_purge_failed")]
    assert not lost, "neither the end of the turn nor the deletion was the victim of a deadlock"
    return result


async def count(stage: Stage, table: str, column: str, value: uuid.UUID) -> int:
    # Names of the tests' own tables; the value is bound.
    return (await stage.sql(f"SELECT count(*) FROM {table} WHERE {column} = :v", v=value))[0][0]  # noqa: S608


async def test_the_application_login_cannot_lock_a_turn_it_reads(stage: Stage) -> None:
    """Why the deletion of a conversation by a request locks its turns through a function of the
    owner: the application login reads its turns and holds no privilege that lets it lock one."""
    user, organization = await stage.member("a")
    turn = await stage.admit(organization, user)
    with acting_as(Principal(user_id=user, organization_id=organization)):
        async with stage.db.app() as session:
            read = await session.execute(text("SELECT id FROM agent_turns WHERE id = :t"), {"t": turn})
            assert read.scalar_one() == turn
            with pytest.raises(DBAPIError) as refused:
                await session.execute(text("SELECT id FROM agent_turns WHERE id = :t FOR UPDATE"), {"t": turn})
    assert refused.value.orig.sqlstate == INSUFFICIENT_PRIVILEGE  # type: ignore[union-attr]


async def test_only_the_owner_of_a_conversation_locks_its_turns(stage: Stage) -> None:
    """The function a request calls locks the turns of a conversation its caller may delete, and
    none for anyone else: a member of another organization, or one the conversation is shared with."""
    owner, organization = await stage.member("a")
    reader, _ = await stage.member("b", organization)
    stranger, elsewhere = await stage.member("c")
    turn = await stage.admit(organization, owner)
    conversation = (await stage.state(turn)).conversation_id
    await stage.row(
        "conversation_shares", conversation_id=conversation, shared_by=owner, shared_with=reader, permission="edit"
    )

    async def locked(user: uuid.UUID, active: uuid.UUID) -> int:
        with acting_as(Principal(user_id=user, organization_id=active)):
            async with stage.db.app() as session:
                return await agent_turn_repo.lock_for_deletion(session, conversation)

    assert await locked(stranger, elsewhere) == 0
    assert await locked(reader, organization) == 0
    assert await locked(owner, organization) == 1


async def test_a_conversation_deleted_by_a_request_waits_for_the_turn_that_is_ending(
    stage: Stage, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    user, organization = await stage.member("a")
    held = await held_turn(stage, monkeypatch, organization, user)

    async def delete() -> None:
        with acting_as(Principal(user_id=user, organization_id=organization)):
            async with _managed_session(stage.db.app) as session:
                await ConversationService(session).delete_conversation(held.conversation, user_id=user)

    await passes(held, delete, caplog)
    assert await count(stage, "conversations", "id", held.conversation) == 0
    assert await count(stage, "agent_turns", "id", held.turn) == 0


async def test_an_organization_deleted_by_its_owner_waits_for_the_turn_that_is_ending(
    stage: Stage, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    user, organization = await stage.member("a")
    held = await held_turn(stage, monkeypatch, organization, user)
    monkeypatch.setattr(organization_deletion, "system_session", lambda reason: _managed_session(stage.db.system))

    await passes(held, lambda: organization_deletion.delete_organization(organization, actor_id=user), caplog)
    assert await count(stage, "organizations", "id", organization) == 0
    assert await count(stage, "agent_turns", "organization_id", organization) == 0


async def test_the_purge_of_an_account_waits_for_the_turn_that_is_ending_in_a_conversation_it_keeps(
    stage: Stage, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The purge changes the conversations it keeps (they lose their author) and then the turns
    of the account (they lose their person): the turns are locked before both."""
    user, organization = await stage.member("a")
    other, _ = await stage.member("b", organization)
    held = await held_turn(stage, monkeypatch, organization, user)
    await stage.row(
        "conversation_shares", conversation_id=held.conversation, shared_by=user, shared_with=other, permission="view"
    )
    await stage.sql(
        "UPDATE users SET is_active = false, deletion_requested_at = now() - interval '10 years' WHERE id = :u", u=user
    )

    report = await passes(held, lambda: account_deletion.purge_due(stage.db.system, ids=[user]), caplog)
    assert (report.purged, report.failed) == (1, 0)
    kept = await stage.state(held.turn)
    assert (kept.status, kept.user_id) == (TurnStatus.COMPLETED.value, None), "the turn stays without the person"
    assert await stage.messages(held.turn) == [("assistant", "the answer", "complete")], "the answer is not lost"


async def test_a_deleted_conversation_and_the_retention_of_its_turns_lock_in_one_order(stage: Stage) -> None:
    """The retention of terminal turns deletes a turn, then takes it from its messages; a deleted
    conversation deletes its messages, then its turns. With the turns locked first the deletion
    waits for the retention instead of meeting it half way. The retention step is the statement
    of the slice that follows, run here as it will run: the turn locked by its delete, then the
    messages changed when the statement ends."""
    user, organization = await stage.member("a")
    turn = await stage.admit(organization, user)
    conversation = (await stage.state(turn)).conversation_id
    await stage.sql("UPDATE agent_turns SET status = 'cancelled', finished_at = now() WHERE id = :t", t=turn)
    async with stage.system() as session:
        await conversation_repo.create_message(
            session, conversation_id=conversation, role="assistant", content="kept", turn_id=turn
        )

    async def delete() -> None:
        with acting_as(Principal(user_id=user, organization_id=organization)):
            async with _managed_session(stage.db.app) as session:
                await ConversationService(session).delete_conversation(conversation, user_id=user)

    async with stage.db.system() as retention:
        await retention.execute(text("SELECT id FROM agent_turns WHERE id = :t FOR UPDATE"), {"t": turn})
        deletion = asyncio.create_task(delete())
        await asyncio.sleep(BLOCKED)
        assert not deletion.done(), "the deletion waits for the retention"
        await retention.execute(text("DELETE FROM agent_turns WHERE id = :t"), {"t": turn})  # no deadlock
        await retention.commit()
    await asyncio.wait_for(deletion, WAIT)
    assert await count(stage, "conversations", "id", conversation) == 0


async def test_the_other_deletions_of_conversations_lock_the_turns_before_the_conversations(stage: Stage) -> None:
    """The conversations no member reads any more, those of a key lineage left without a key, and
    those the retention deletes with their lineage: while a turn is held, each waits for it and
    has not touched its conversation, which another transaction can still lock."""
    user, organization = await stage.member("a")

    async def turn_of(lineage: uuid.UUID | None = None) -> tuple[uuid.UUID, uuid.UUID]:
        turn = await stage.admit(organization, None, api_key_lineage_id=lineage)
        of = (await stage.state(turn)).conversation_id
        await stage.sql(
            "UPDATE conversations SET api_key_lineage_id = :l, author_deleted = :d WHERE id = :c",
            l=lineage, d=lineage is None, c=of,
        )
        return turn, of

    lineage = uuid.uuid4()  # a first key is its own lineage
    key = await stage.row(
        "api_keys", id=lineage, organization_id=organization, created_by_user_id=user, name="k", lineage_id=lineage,
        prefix=uuid.uuid4().hex[:8], secret_hash=uuid.uuid4().hex,
    )

    async def unread_dropped(session: Any) -> Any:
        return await conversation_repo.drop_unread_kept_conversations(session)

    async def key_deleted(session: Any) -> Any:
        return await session.execute(text("DELETE FROM api_keys WHERE id = :k"), {"k": key})

    async def unheld_deleted(session: Any) -> Any:
        return await api_key_repo.delete_conversations_unheld_since(session, before=datetime.now(UTC))

    cases = (
        (await turn_of(), unread_dropped),
        (await turn_of(lineage), key_deleted),
        (await turn_of(uuid.uuid4()), unheld_deleted),
    )
    for (turn, conversation), deletion in cases:

        async def run(work: Callable[[Any], Awaitable[Any]] = deletion) -> None:
            async with stage.system() as session:
                await work(session)

        async with stage.db.system() as holder:
            await holder.execute(text("SELECT id FROM agent_turns WHERE id = :t FOR UPDATE"), {"t": turn})
            running = asyncio.create_task(run())
            await asyncio.sleep(BLOCKED)
            assert not running.done(), f"{deletion.__name__} waits for the turn"
            # Not yet deleted, nor locked: the deletion holds nothing the end of a turn needs.
            await stage.sql("SELECT id FROM conversations WHERE id = :c FOR UPDATE NOWAIT", c=conversation)
            await holder.rollback()
        await asyncio.wait_for(running, WAIT)
        assert await count(stage, "agent_turns", "id", turn) == 0, deletion.__name__
