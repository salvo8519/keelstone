"""Deletions and the end of a turn take their locks in one order (Keelstone, record 0006, #137).

Whatever deletes or changes a conversation with its turns locks the turns first, then the
conversation (app/core/turns.py), as the end of a turn does. Each test holds one side at the
point where the other order made a cycle (``deadlock detected``, reproduced by the security
review of #145 and here before the fix), against a real PostgreSQL and a live Redis: nothing
waits for a timeout to decide the order.

The second half is what a deletion leaves of its turns (Deletion and retention of the record):
the turns that are not terminal are cancelled in the transaction of the deletion, the keys of the
event log are removed by the worker through the outbox, and the retention task deletes old
terminal turns and keeps their messages.
"""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import astuple, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.api_keys import Scope
from app.core.config import settings
from app.core.turns import (
    EVENTS_RETENTION_SECONDS,
    TURN_KEYS_REMOVAL,
    TURN_RETENTION_BATCH,
    TurnErrorCode,
    TurnStatus,
    keys_lifetime_seconds,
)
from app.db.base import Base
from app.db.session import _managed_session
from app.db.tenancy import (
    KEY_LINEAGE_END_TRIGGER,
    KEY_LINEAGE_LOCK_TRIGGER,
    KEY_TURN_LOCK_TRIGGER,
    TURN_KEYS_TRIGGER,
    Principal,
)
from app.repositories import agent_turn_repo, api_key_repo, conversation_repo
from app.services import account_deletion, organization_deletion, outbox, turn_deletion, usage_metering
from app.services.conversation import ConversationService
from app.services.turn_events import TurnEventWriter, WriteRefusal, turn_keys
from tests import test_turn_worker_postgres as worker_tests
from tests.fakes import ScriptedAgent
from tests.postgres import acting_as
from tests.test_turn_worker_postgres import WAIT, Stage, said, until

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


async def held_turn(
    stage: Stage, monkeypatch: pytest.MonkeyPatch, organization: uuid.UUID, user: uuid.UUID | None, key: uuid.UUID | None = None
) -> Held:
    """The turn of ``user``, or of the API key ``key`` in a conversation that key created."""
    reached, release = asyncio.Event(), asyncio.Event()
    create = conversation_repo.create_message

    async def paused(db: Any, **message: Any) -> Any:
        if message.get("turn_id") is not None:
            reached.set()
            await release.wait()
        return await create(db, **message)

    monkeypatch.setattr(conversation_repo, "create_message", paused)
    if user is not None:
        turn = await stage.prompt(organization, user)
    else:
        turn = await stage.admit(organization, None, api_key_lineage_id=key)
        await key_conversation(stage, turn, key)
    worker = asyncio.create_task(stage.worker(ScriptedAgent(said("the answer"))).run())
    await asyncio.wait_for(reached.wait(), WAIT)
    return Held(turn, (await stage.state(turn)).conversation_id, release, worker)


async def a_key(stage: Stage, organization: uuid.UUID, creator: uuid.UUID) -> uuid.UUID:
    """A first key, which is its own lineage, allowed to run the agent."""
    key = uuid.uuid4()
    await stage.row(
        "api_keys", id=key, lineage_id=key, organization_id=organization, created_by_user_id=creator, name="k",
        prefix=uuid.uuid4().hex[:8], secret_hash=uuid.uuid4().hex, scopes=[Scope.AGENT_RUN.value],
    )
    return key


async def key_conversation(stage: Stage, turn: uuid.UUID, key: uuid.UUID | None) -> uuid.UUID:
    """The conversation of ``turn`` as the key created it: it names the key and its lineage."""
    conversation = (await stage.state(turn)).conversation_id
    await stage.sql(
        "UPDATE conversations SET api_key_id = :k, api_key_lineage_id = :k WHERE id = :c", k=key, c=conversation
    )
    return conversation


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


async def count(stage: Stage, table: str, column: str, value: object) -> int:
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


async def test_the_purge_of_an_account_waits_for_the_turn_that_is_ending_of_a_key_it_created(
    stage: Stage, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The purge deletes the keys the account created. A conversation a key created names it, and
    loses that name with the key (``ON DELETE SET NULL``) before its lineage ends: the turns of
    the conversations that name a key are locked before the key goes (security review of #149)."""
    user, organization = await stage.member("a")
    await stage.member("b", organization)  # the organization stays
    key = await a_key(stage, organization, user)
    held = await held_turn(stage, monkeypatch, organization, None, key)
    await stage.sql(
        "UPDATE users SET is_active = false, deletion_requested_at = now() - interval '10 years' WHERE id = :u", u=user
    )

    report = await passes(held, lambda: account_deletion.purge_due(stage.db.system, ids=[user]), caplog)
    assert (report.purged, report.failed) == (1, 0)
    assert await count(stage, "conversations", "id", held.conversation) == 0, "deleted with its lineage's last key"


async def test_a_deleted_conversation_and_the_retention_of_its_turns_lock_in_one_order(stage: Stage) -> None:
    """The retention of terminal turns deletes a turn, then takes it from its messages; a deleted
    conversation deletes its messages, then its turns. With the turns locked first the deletion
    waits for the retention instead of meeting it half way. The retention step is the one of the
    daily task (``agent_turn_repo.delete_finished``), held here at its first lock: the turn locked
    by its delete, then the messages changed when the statement ends."""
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
        assert await agent_turn_repo.delete_finished(retention, before=datetime.now(UTC)) == 1  # no deadlock
        await retention.commit()
    await asyncio.wait_for(deletion, WAIT)
    assert await count(stage, "conversations", "id", conversation) == 0


@pytest.mark.parametrize("path", ["unread", "lineage", "key_retention"])
async def test_the_other_deletions_of_conversations_lock_the_turns_before_the_conversations(
    stage: Stage, path: str
) -> None:
    """The conversations no member reads any more (``unread``), those of a key lineage left without
    a key (``lineage``), and those the retention deletes with their lineage (``key_retention``):
    while a turn is held, each waits for it and has not touched its conversation, which another
    transaction can still lock."""
    user, organization = await stage.member("a")
    lineage = {"unread": None, "lineage": await a_key(stage, organization, user), "key_retention": uuid.uuid4()}[path]
    turn = await stage.admit(organization, None, api_key_lineage_id=lineage)
    conversation = (await stage.state(turn)).conversation_id
    if path == "lineage":
        await key_conversation(stage, turn, lineage)  # it names its key, which the deletion takes from it
    await stage.sql(
        "UPDATE conversations SET api_key_lineage_id = :l, author_deleted = :d WHERE id = :c",
        l=lineage, d=lineage is None, c=conversation,
    )

    async def delete() -> None:
        async with stage.system() as session:
            if path == "unread":
                await conversation_repo.drop_unread_kept_conversations(session)
            elif path == "lineage":
                await session.execute(text("DELETE FROM api_keys WHERE id = :k"), {"k": lineage})
            else:
                await api_key_repo.delete_conversations_unheld_since(session, before=datetime.now(UTC))

    async with stage.db.system() as holder:
        await holder.execute(text("SELECT id FROM agent_turns WHERE id = :t FOR UPDATE"), {"t": turn})
        running = asyncio.create_task(delete())
        await asyncio.sleep(BLOCKED)
        assert not running.done(), "the deletion waits for the turn"
        # Not yet deleted, nor locked: the deletion holds nothing the end of a turn needs.
        await stage.sql("SELECT id FROM conversations WHERE id = :c FOR UPDATE NOWAIT", c=conversation)
        await holder.rollback()
    await asyncio.wait_for(running, WAIT)
    assert await count(stage, "conversations", "id", conversation) == 0
    assert await count(stage, "agent_turns", "id", turn) == 0


# --- What a deletion leaves of its turns -----------------------------------------------------


async def keys_of(stage: Stage, organization: uuid.UUID) -> set[str]:
    """The keys of the event log of ``organization`` that exist, without their prefix."""
    prefix = "agent:{" + str(organization)
    return {key.removeprefix(prefix) for key in await stage.redis.keys(prefix + "*")}


async def delivered(stage: Stage) -> tuple[int, int]:
    """Drain the outbox as the worker does: events delivered, and events left to a retry."""
    report = await outbox.drain(stage.system)
    assert report.discarded == report.abandoned == 0
    return report.delivered, report.retried


async def test_a_deleted_organization_leaves_no_turn_no_data_and_no_key(
    stage: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    user, organization = await stage.member("a")
    neighbour, elsewhere = await stage.member("b")
    running = await stage.interrupted(organization, user, "said")
    kept = await stage.interrupted(elsewhere, neighbour, "kept")
    queued = await stage.admit(organization, user)  # last: a claim takes the oldest queued turn
    # A key no row names any more (its turn ended and was deleted earlier): found by the namespace.
    stray = turn_keys(organization, uuid.uuid4()).owner
    await stage.redis.set(stray, "1")
    monkeypatch.setattr(organization_deletion, "system_session", lambda reason: _managed_session(stage.db.system))
    cancelled: list[Any] = []
    cancel = turn_deletion.cancel_open

    async def recorded(db: Any, turns: Any) -> Any:
        cancelled.extend(await cancel(db, turns))
        return cancelled

    monkeypatch.setattr(turn_deletion, "cancel_open", recorded)

    await organization_deletion.delete_organization(organization, actor_id=user)

    assert {turn.id for turn in cancelled} == {running, queued}, "cancelled in the transaction of the deletion"
    assert await count(stage, "agent_turns", "organization_id", organization) == 0
    assert (await stage.sql("SELECT count(*) FROM agent_turn_data WHERE turn_id IN (:a, :b)", a=running, b=queued))[0][0] == 0
    assert await keys_of(stage, organization), "the keys go once the deletion is committed, through the outbox"
    assert (await delivered(stage))[1] == 0
    try:
        assert await keys_of(stage, organization) == set(), "the stray key included"
    finally:
        await stage.redis.delete(stray)
    assert await keys_of(stage, elsewhere), "the keys of another organization stay"
    assert (await stage.state(kept)).status == TurnStatus.RUNNING.value
    assert await delivered(stage) == (0, 0), "each event is delivered once"


async def test_a_purged_account_leaves_its_turns_cancelled_and_no_key_of_theirs(stage: Stage) -> None:
    """The turns of the account on a conversation that is kept stay without the person; those of
    its private conversations go with them; a turn that never ran gives its start back; the turns
    of other people are not touched. The event is delivered when the keys have already expired."""
    user, organization = await stage.member("a")
    other, _ = await stage.member("b", organization)
    shared = await stage.interrupted(organization, user, "said")
    conversation = (await stage.state(shared)).conversation_id
    await stage.row(
        "conversation_shares", conversation_id=conversation, shared_by=user, shared_with=other, permission="view"
    )
    private = await stage.interrupted(organization, user, "private")
    theirs = await stage.interrupted(organization, other, "theirs")
    ended = await stage.interrupted(organization, user, "ended a moment ago, in another kept conversation")
    assert await stage.sweep(ended) == 1
    await stage.row(
        "conversation_shares", conversation_id=(await stage.state(ended)).conversation_id, shared_by=user,
        shared_with=other, permission="view",
    )
    never_ran = await stage.admit(organization, user)  # last: a claim takes the oldest queued turn
    await stage.sql(
        "UPDATE users SET is_active = false, deletion_requested_at = now() - interval '10 years' WHERE id = :u", u=user
    )

    report = await account_deletion.purge_due(stage.db.system, ids=[user])

    assert (report.purged, report.failed) == (1, 0)
    kept = await stage.state(shared)
    assert (kept.status, kept.error_code, kept.user_id) == ("cancelled", TurnErrorCode.PRINCIPAL_REVOKED.value, None)
    assert await count(stage, "agent_turn_data", "turn_id", shared) == 0
    assert await count(stage, "agent_turns", "id", private) == await count(stage, "agent_turns", "id", never_ran) == 0
    assert await count(stage, "turn_starts", "turn_id", never_ran) == 0, "a turn that never ran gives its start back"
    assert (await stage.state(theirs)).status == TurnStatus.RUNNING.value
    assert (await stage.state(ended)).user_id is None, "kept, without the person; its keys go too"
    await stage.redis.delete(*astuple(turn_keys(organization, shared)))  # expired before the worker came
    assert (await delivered(stage))[1] == 0
    assert await keys_of(stage, organization) == {f":turn:{theirs}}}:{name}" for name in ("events", "owner", "seq")}
    assert await delivered(stage) == (0, 0)


async def test_a_deleted_conversation_leaves_no_turn_and_no_key(stage: Stage) -> None:
    user, organization = await stage.member("a")
    turn = await stage.interrupted(organization, user, "said")
    conversation = (await stage.state(turn)).conversation_id
    with acting_as(Principal(user_id=user, organization_id=organization)):
        async with _managed_session(stage.db.app) as session:
            await ConversationService(session).delete_conversation(conversation, user_id=user)

    assert await count(stage, "agent_turns", "id", turn) == await count(stage, "agent_turn_data", "turn_id", turn) == 0
    queued = await stage.sql("SELECT payload FROM outbox_events WHERE kind = :k", k=TURN_KEYS_REMOVAL)
    assert [event.payload for event in queued] == [{"turns": [[str(organization), str(turn)]]}]
    assert await delivered(stage) == (1, 0)
    assert await keys_of(stage, organization) == set()


async def test_a_turn_whose_final_write_failed_is_named_while_its_keys_may_live(
    stage: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The final write to Redis failed (security review of #153): the keys keep the expiry of the
    running segment, longer than the retention of the event log. A conversation deleted in that
    gap still names its turn; one deleted once the keys cannot live any more does not. The
    retention step, at one day at least, stays well outside the window."""
    user, organization = await stage.member("a")
    write = TurnEventWriter._run

    async def final_fails(writer: TurnEventWriter, mode: str, payload: str, **options: Any) -> Any:
        return WriteRefusal.UNAVAILABLE if mode == "final" else await write(writer, mode, payload, **options)

    monkeypatch.setattr(TurnEventWriter, "_run", final_fails)
    worker = stage.worker(ScriptedAgent(said("an answer")))
    async with stage.running(worker):
        in_gap = await stage.prompt(organization, user)
        await stage.ended(in_gap)
        expired = await stage.prompt(organization, user)
        await stage.ended(expired)
    window = keys_lifetime_seconds(settings.AGENT_TURN_TIME_BUDGET_SECONDS)
    for turn in (in_gap, expired):
        assert (await stage.state(turn)).status == TurnStatus.COMPLETED.value
        assert EVENTS_RETENTION_SECONDS < await stage.redis.ttl(turn_keys(organization, turn).events) <= window
    for turn, age in ((in_gap, EVENTS_RETENTION_SECONDS + 60), (expired, window + 60)):
        await stage.sql(
            "UPDATE agent_turns SET finished_at = now() - make_interval(secs => :s) WHERE id = :t", s=age, t=turn
        )
        conversation = (await stage.state(turn)).conversation_id
        with acting_as(Principal(user_id=user, organization_id=organization)):
            async with _managed_session(stage.db.app) as session:
                await ConversationService(session).delete_conversation(conversation, user_id=user)

    queued = await stage.sql("SELECT payload FROM outbox_events WHERE kind = :k", k=TURN_KEYS_REMOVAL)
    assert [event.payload for event in queued] == [{"turns": [[str(organization), str(in_gap)]]}]
    assert await delivered(stage) == (1, 0)
    assert await keys_of(stage, organization) == {f":turn:{expired}}}:{name}" for name in ("events", "owner", "seq")}
    minimum = next(rule.ge for rule in type(settings).model_fields["AGENT_TURN_RETENTION_DAYS"].metadata if hasattr(rule, "ge"))
    assert window * 10 < timedelta(days=minimum).total_seconds(), "the retention step never meets a turn with keys"


async def test_the_retention_deletes_old_terminal_turns_and_keeps_their_messages(stage: Stage) -> None:
    user, organization = await stage.member("a")
    old, recent, waiting = [await stage.admit(organization, user) for _ in range(3)]
    await stage.waited(waiting, ran=0.0, answered=False)
    days = settings.AGENT_TURN_RETENTION_DAYS
    for turn, age in ((old, days + 1), (recent, days - 1)):
        async with stage.system() as session:
            await conversation_repo.create_message(
                session, conversation_id=(await stage.state(turn)).conversation_id, role="assistant", content="kept",
                turn_id=turn,
            )
        await stage.sql(
            "UPDATE agent_turns SET status = 'cancelled', finished_at = now() - make_interval(days => :d) WHERE id = :t",
            d=age, t=turn,
        )
    await stage.sql(
        "UPDATE agent_turns SET created_at = now() - make_interval(days => :d) WHERE id = :t", d=days + 9, t=waiting
    )

    result = await usage_metering.maintain(stage.db.system.kw["bind"])

    assert (days, result["agent_turns_deleted"], result["failed_steps"]) == (30, 1, [])
    left = {row.id for row in await stage.sql("SELECT id FROM agent_turns")}
    assert left == {recent, waiting}, "terminal turns past the retention, and no other"
    messages = await stage.sql("SELECT turn_id FROM messages WHERE content = 'kept' ORDER BY turn_id NULLS FIRST")
    assert [row.turn_id for row in messages] == [None, recent], "the message of a deleted turn stays, without it"
    assert await count(stage, "outbox_events", "kind", TURN_KEYS_REMOVAL) == 0, "their keys expired long ago"


async def test_the_retention_deletes_a_backlog_in_batches_each_in_its_own_transaction(
    stage: Stage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More old turns than one batch: every one is deleted, a batch per transaction."""
    user, organization = await stage.member("a")
    backlog = TURN_RETENTION_BATCH + 5
    conversations = [{"id": uuid.uuid4(), "user_id": user, "organization_id": organization} for _ in range(backlog)]
    turns = [
        {"id": uuid.uuid4(), "user_id": user, "organization_id": organization, "conversation_id": conversation["id"]}
        for conversation in conversations
    ]
    async with stage.db.system() as session:
        await session.execute(Base.metadata.tables["conversations"].insert(), conversations)
        await session.execute(Base.metadata.tables["agent_turns"].insert(), turns)
        await session.execute(text("UPDATE agent_turns SET status = 'cancelled', finished_at = now() - interval '1 year'"))
        await session.commit()
    batches: list[tuple[int, int]] = []
    delete = agent_turn_repo.delete_finished

    async def counted(connection: Any, **options: Any) -> int:
        deleted = await delete(connection, **options)
        transaction = (await connection.execute(text("SELECT txid_current()"))).scalar_one()
        batches.append((deleted, transaction))
        return deleted

    monkeypatch.setattr(agent_turn_repo, "delete_finished", counted)

    result = await usage_metering.maintain(stage.db.system.kw["bind"])

    assert (result["agent_turns_deleted"], result["failed_steps"]) == (backlog, [])
    assert [deleted for deleted, _ in batches] == [TURN_RETENTION_BATCH, 5]
    assert len({transaction for _, transaction in batches}) == 2, "each batch in a transaction of its own"
    assert (await stage.sql("SELECT count(*) FROM agent_turns"))[0][0] == 0


async def test_a_worker_still_writing_after_the_keys_were_removed_is_refused_and_writes_nothing(stage: Stage) -> None:
    """The purge cancels a turn while its agent runs, and the worker of the outbox removes its
    keys. The agent's next event finds no owner: nothing is written to Redis again, and nothing to
    PostgreSQL, where the turn is already cancelled."""
    user, organization = await stage.member("a")
    other, _ = await stage.member("b", organization)
    writing, go_on = asyncio.Event(), asyncio.Event()

    async def reached(turn: Any) -> None:
        writing.set()

    worker = stage.worker(ScriptedAgent(said("before"), reached, go_on, said(" and after")))
    async with stage.running(worker):
        turn = await stage.prompt(organization, user)
        conversation = (await stage.state(turn)).conversation_id
        await stage.row(
            "conversation_shares", conversation_id=conversation, shared_by=user, shared_with=other, permission="view"
        )
        await asyncio.wait_for(writing.wait(), WAIT)  # the agent runs, as its principal, and has written
        assert await keys_of(stage, organization)
        await stage.sql(
            "UPDATE users SET is_active = false, deletion_requested_at = now() - interval '10 years' WHERE id = :u",
            u=user,
        )
        report = await account_deletion.purge_due(stage.db.system, ids=[user])
        assert (report.purged, report.failed) == (1, 0)
        assert (await delivered(stage))[1] == 0
        assert await keys_of(stage, organization) == set()
        go_on.set()
        await until(lambda: worker.idle)
    ended = await stage.state(turn)
    assert (ended.status, ended.error_code) == ("cancelled", TurnErrorCode.PRINCIPAL_REVOKED.value)
    assert await stage.messages(turn) == [], "the text of the refused agent is not stored"
    assert await keys_of(stage, organization) == set(), "the refused writer creates no key again"


async def test_a_key_deleted_in_replica_mode_still_locks_its_turns_and_ends_its_lineage(stage: Stage) -> None:
    """A real deletion as the owner with ``session_replication_role = replica``, which skips
    ordinary triggers and the actions of foreign keys: the key waits for a turn of a conversation
    that names it, then its lineage ends and the conversation goes; a turn deleted there still
    queues the removal of its keys."""
    user, organization = await stage.member("a")
    key = await a_key(stage, organization, user)
    turn = await stage.admit(organization, None, api_key_lineage_id=key)
    conversation = await key_conversation(stage, turn, key)

    async def delete(statement: str, **values: object) -> None:
        async with stage.db.system() as session:
            await session.execute(text("SET LOCAL session_replication_role = replica"))
            await session.execute(text(statement), values)
            await session.commit()

    async with stage.db.system() as holder:
        await holder.execute(text("SELECT id FROM agent_turns WHERE id = :t FOR UPDATE"), {"t": turn})
        running = asyncio.create_task(delete("DELETE FROM api_keys WHERE id = :k", k=key))
        await asyncio.sleep(BLOCKED)
        assert not running.done(), "the trigger that locks the turns of the key fired"
        await holder.rollback()
    await asyncio.wait_for(running, WAIT)
    assert await count(stage, "conversations", "id", conversation) == 0, "the trigger of the lineage's end fired"
    # The cascade to the turn is an action of a foreign key, skipped in replica mode: the turn is
    # still there, and deleting it there queues the removal of its keys.
    await delete("DELETE FROM agent_turns WHERE id = :t", t=turn)
    queued = await stage.sql("SELECT payload FROM outbox_events WHERE kind = :k", k=TURN_KEYS_REMOVAL)
    assert [event.payload for event in queued] == [{"turns": [[str(organization), str(turn)]]}]


async def test_the_deletion_triggers_of_keys_and_turns_fire_in_replica_mode(stage: Stage) -> None:
    """``session_replication_role = replica`` skips ordinary triggers: those that lock the turns
    of a key, end its lineage and remove the keys of deleted turns are enabled always."""
    rows = await stage.sql(
        "SELECT c.relname, t.tgname, t.tgenabled::text AS tgenabled FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid"
        " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = current_schema() AND t.tgname = ANY(:names)",
        names=[KEY_LINEAGE_LOCK_TRIGGER, KEY_TURN_LOCK_TRIGGER, KEY_LINEAGE_END_TRIGGER, TURN_KEYS_TRIGGER],
    )
    assert sorted((row.relname, row.tgenabled) for row in rows) == [("agent_turns", "A")] + [("api_keys", "A")] * 3
