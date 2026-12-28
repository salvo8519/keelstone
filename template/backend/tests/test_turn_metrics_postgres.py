"""The measures of the turns, read from a real PostgreSQL (Keelstone, record 0006, Operations).

Every time is the database's ``now()`` minus an interval, written when the row is inserted: when
the tests were collected never matters.
"""

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from prometheus_client import CollectorRegistry, generate_latest
from sqlalchemy import func, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.turns import TURN_METRICS_WINDOW_SECONDS, TurnErrorCode, TurnStatus
from app.repositories.agent_turn import finished_batch
from app.services import turn_metrics
from app.db.session import _managed_session
from app.services.turn_metrics import TurnMeasures, TurnMetrics, read_turn_measures
from tests.postgres import insert_row, require_postgres, segregated_database

pytestmark = pytest.mark.anyio


def ago(seconds: float) -> Any:
    """The database's now() minus ``seconds``, evaluated by the insert."""
    return func.now() - timedelta(seconds=seconds)


async def _people(session: AsyncSession, *names: str) -> tuple[uuid.UUID, list[uuid.UUID]]:
    user = await insert_row(session, "users", email=f"{names[0]}@example.com", hashed_password="x")
    organizations = [
        await insert_row(session, "organizations", name=name, slug=name, created_by_user_id=user) for name in names
    ]
    # Rows in their final states at once, with their times: the triggers of the state machine
    # (admitted queued, legal transitions only) are off in this throwaway schema.
    await session.execute(text("ALTER TABLE agent_turns DISABLE TRIGGER USER"))
    return user, organizations


async def test_the_measures_of_open_and_recent_turns() -> None:
    await require_postgres("turn metrics")
    async with segregated_database() as db, db.system() as session:
        user, (busy, quiet) = await _people(session, "busy", "quiet")

        async def turn(organization: uuid.UUID, status: TurnStatus, **values: object) -> None:
            conversation = await insert_row(session, "conversations", user_id=user, organization_id=organization)
            await insert_row(
                session,
                "agent_turns",
                organization_id=organization,
                user_id=user,
                conversation_id=conversation,
                status=status.value,
                **values,
            )

        running = {"lease_expires_at": ago(-30), "attempt": 1}
        # Now: three running in one organization (one lease expired), one in the other.
        await turn(busy, TurnStatus.RUNNING, created_at=ago(20), claimed_at=ago(19), **running)
        await turn(busy, TurnStatus.RUNNING, created_at=ago(20), claimed_at=ago(17), **running)
        await turn(busy, TurnStatus.RUNNING, created_at=ago(90), claimed_at=ago(80), lease_expires_at=ago(5), attempt=1)
        await turn(quiet, TurnStatus.RUNNING, created_at=ago(10), claimed_at=ago(9), **running)
        await turn(quiet, TurnStatus.QUEUED, created_at=ago(100))
        await turn(quiet, TurnStatus.QUEUED, created_at=ago(3))
        wait = {"wait_id": uuid.uuid4(), "wait_kind": "question", "wait_expires_at": ago(-600)}
        await turn(quiet, TurnStatus.WAITING_FOR_USER, created_at=ago(60), claimed_at=ago(50), attempt=1, **wait)
        # Ended in the window: their running time is what the worker recorded, not the time
        # since the claim. The superseded one ended from a wait of minutes after 2 seconds.
        ended = {"created_at": ago(40), "claimed_at": ago(30), "attempt": 1}
        await turn(busy, TurnStatus.COMPLETED, finished_at=ago(20), running_seconds=10, **ended)
        await turn(
            busy,
            TurnStatus.FAILED,
            finished_at=ago(10),
            error_code=TurnErrorCode.TURN_INTERRUPTED.value,
            running_seconds=20,
            **ended,
        )
        await turn(
            quiet,
            TurnStatus.CANCELLED,
            created_at=ago(400),
            claimed_at=ago(390),
            finished_at=ago(5),
            error_code=TurnErrorCode.SUPERSEDED.value,
            running_seconds=2,
            attempt=1,
        )
        # Ended from the queue, never claimed: it never ran, so it is not a running time of 0 s.
        await turn(
            quiet,
            TurnStatus.CANCELLED,
            created_at=ago(30),
            finished_at=ago(2),
        )
        old = {"created_at": ago(7300), "claimed_at": ago(7250), "attempt": 1, "running_seconds": 50}
        await turn(quiet, TurnStatus.FAILED, finished_at=ago(7200), error_code=TurnErrorCode.TURN_TIMEOUT.value, **old)
        await session.commit()

        measures = await read_turn_measures(session, organization_limit=3)
        assert (measures.queued, measures.running, measures.waiting, measures.lease_expired) == (2, 4, 1, 1)
        assert 99 <= measures.oldest_queued_seconds < 130
        assert (measures.busiest_organization, measures.organizations_at_limit) == (3, 1)
        assert measures.ends == {
            ("completed", ""): 1,
            ("failed", TurnErrorCode.TURN_INTERRUPTED.value): 1,
            ("cancelled", TurnErrorCode.SUPERSEDED.value): 1,
            ("cancelled", ""): 1,
        }
        # Claims in the window, first segments: 1, 3, 10 and 1 (running), 10 (waiting), 10 x2
        # (ended); the superseded turn was claimed before the window.
        assert measures.claim_delay[0.5] == pytest.approx(10, abs=0.5)
        assert 0 < measures.claim_delay[0.95] <= 10.5
        # Running time of the turns that ended in the window: 2, 10 and 20 seconds, not the 385
        # seconds between the claim and the end of the superseded one.
        assert measures.running_seconds[0.5] == pytest.approx(10)
        assert measures.running_seconds[0.95] == pytest.approx(19)


async def test_an_empty_window_gives_no_quantile() -> None:
    await require_postgres("turn metrics")
    async with segregated_database() as db, db.system() as session:
        measures = await read_turn_measures(session, organization_limit=3)
    assert measures.claim_delay == {} and measures.running_seconds == {} and measures.ends == {}
    assert (measures.queued, measures.oldest_queued_seconds, measures.busiest_organization) == (0, 0.0, 0)


async def test_a_held_lock_ends_the_read_and_the_scrape_says_so(caplog: pytest.LogCaptureFixture) -> None:
    """A read that waits for a lock stops at the statement timeout, an expected outcome: through
    the session wrapper of the application (``_managed_session``, as ``system_session`` uses it),
    the scrape answers in time with agent_turn_metrics_up 0 and one warning, no error line."""
    await require_postgres("turn metrics")
    async with segregated_database() as db, db.system() as holder:
        await holder.execute(text("LOCK TABLE agent_turns IN ACCESS EXCLUSIVE MODE"))

        async def read() -> TurnMeasures | None:
            async with _managed_session(db.system) as reader:
                return await read_turn_measures(reader, organization_limit=3)

        registry = CollectorRegistry()
        metrics = TurnMetrics(registry, read=read)
        limit = turn_metrics.TURN_METRICS_STATEMENT_TIMEOUT_MS / 1000 + 5
        with caplog.at_level(logging.WARNING):
            await asyncio.wait_for(metrics.refresh(), timeout=limit)
        await holder.rollback()
    assert "agent_turn_metrics_up 0.0" in generate_latest(registry).decode()
    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [
        ("WARNING", "turn_metrics_unavailable")
    ]


def _compiled(statement: Any) -> str:
    return str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


async def test_the_reads_use_the_indexes_on_many_ended_turns() -> None:
    """With many ended turns, the window is read through the index of finished_at (k0054) and the
    open turns through theirs: no plan scans the table. The retention batch reads through it too
    while few turns are past its cutoff, the usual case; when most are, a sequential scan is the
    planner's right choice, and nothing is asserted then."""
    await require_postgres("turn metrics")
    async with segregated_database() as db, db.system() as session:
        user, (organization,) = await _people(session, "plans")
        await session.execute(
            text(
                "INSERT INTO conversations (id, user_id, organization_id, created_at)"
                " SELECT gen_random_uuid(), :u, :o, now() FROM generate_series(1, 20000)"
            ),
            {"u": user, "o": organization},
        )
        await session.execute(
            text(
                "INSERT INTO agent_turns (id, organization_id, user_id, conversation_id, status, attempt,"
                " created_at, claimed_at, finished_at)"
                " SELECT gen_random_uuid(), organization_id, user_id, id, 'completed', 1,"
                " now() - interval '3 days', now() - interval '3 days', now() - interval '2 days'"
                " FROM conversations"
            )
        )
        await session.execute(text("ANALYZE agent_turns"))
        window = {"window": TURN_METRICS_WINDOW_SECONDS, "quantiles": list(turn_metrics.QUANTILES)}
        retention = _compiled(finished_batch(before=datetime.now(UTC) - timedelta(days=30)))
        for statement, params in (
            (turn_metrics._OPEN.text, {}),
            (turn_metrics._ORGANIZATIONS.text, {"limit": 3}),
            (turn_metrics._CLAIM_DELAY.text, window),
            (turn_metrics._RUNNING_TIME.text, window),
            (turn_metrics._ENDS.text, window),
            (retention, {}),
        ):
            plan = "\n".join(row[0] for row in await session.execute(text(f"EXPLAIN {statement}"), params))
            assert "Seq Scan on agent_turns" not in plan, plan
