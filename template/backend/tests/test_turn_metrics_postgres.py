"""The measures of the turns, read from a real PostgreSQL (Keelstone, record 0006, Operations)."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.core.turns import TERMINAL_STATUSES, TURN_METRICS_WINDOW_SECONDS, TurnErrorCode, TurnStatus, sql_list
from app.services.turn_metrics import read_turn_measures
from tests.postgres import insert_row, require_postgres, segregated_database

pytestmark = pytest.mark.anyio

NOW = datetime.now(UTC)


def ago(seconds: float) -> datetime:
    return NOW - timedelta(seconds=seconds)


async def test_the_measures_of_open_and_recent_turns() -> None:
    await require_postgres("turn metrics")
    async with segregated_database() as db, db.system() as session:
        user = await insert_row(session, "users", email="metrics@example.com", hashed_password="x")
        organizations = [
            await insert_row(
                session, "organizations", name=name, slug=name, created_by_user_id=user
            )
            for name in ("busy", "quiet")
        ]

        async def turn(organization: uuid.UUID, status: TurnStatus, **values: object) -> None:
            conversation = await insert_row(
                session, "conversations", user_id=user, organization_id=organization
            )
            await insert_row(
                session,
                "agent_turns",
                organization_id=organization,
                user_id=user,
                conversation_id=conversation,
                status=status.value,
                **values,
            )

        busy, quiet = organizations
        # Rows in their final states at once, with their times: the triggers of the state machine
        # (admitted queued, legal transitions only) are off in this throwaway schema.
        await session.execute(text("ALTER TABLE agent_turns DISABLE TRIGGER USER"))
        running = {"lease_expires_at": ago(-30), "attempt": 1}
        # Now: three running in one organization (one lease expired), one in the other.
        await turn(busy, TurnStatus.RUNNING, created_at=ago(20), claimed_at=ago(19), **running)
        await turn(busy, TurnStatus.RUNNING, created_at=ago(20), claimed_at=ago(17), **running)
        await turn(
            busy,
            TurnStatus.RUNNING,
            created_at=ago(90),
            claimed_at=ago(80),
            lease_expires_at=ago(5),
            attempt=1,
        )
        await turn(quiet, TurnStatus.RUNNING, created_at=ago(10), claimed_at=ago(9), **running)
        await turn(quiet, TurnStatus.QUEUED, created_at=ago(100))
        await turn(quiet, TurnStatus.QUEUED, created_at=ago(3))
        wait = {"wait_id": uuid.uuid4(), "wait_kind": "question", "wait_expires_at": ago(-600)}
        await turn(
            quiet,
            TurnStatus.WAITING_FOR_USER,
            created_at=ago(60),
            claimed_at=ago(50),
            attempt=1,
            **wait,
        )
        # Ended in the window, and one ended long before it.
        ended = {"created_at": ago(40), "claimed_at": ago(30), "attempt": 1}
        await turn(busy, TurnStatus.COMPLETED, finished_at=ago(20), **ended)
        await turn(
            busy,
            TurnStatus.FAILED,
            finished_at=ago(10),
            error_code=TurnErrorCode.TURN_INTERRUPTED.value,
            **ended,
        )
        await turn(quiet, TurnStatus.CANCELLED, finished_at=ago(25), **ended)
        old = {"created_at": ago(7300), "claimed_at": ago(7250), "attempt": 1}
        await turn(
            quiet,
            TurnStatus.FAILED,
            finished_at=ago(7200),
            error_code=TurnErrorCode.TURN_TIMEOUT.value,
            **old,
        )
        await session.commit()

        measures = await read_turn_measures(session, organization_limit=3)
        assert (measures.queued, measures.running, measures.waiting, measures.lease_expired) == (
            2,
            4,
            1,
            1,
        )
        assert 99 <= measures.oldest_queued_seconds < 130
        assert (measures.busiest_organization, measures.organizations_at_limit) == (3, 1)
        assert measures.ends == {
            ("completed", ""): 1,
            ("failed", TurnErrorCode.TURN_INTERRUPTED.value): 1,
            ("cancelled", ""): 1,
        }
        # Claims in the window, first segments: 1, 3, 1 and 10 seconds (open), 10 (ended) x3.
        assert measures.claim_delay[0.5] == pytest.approx(10, abs=0.5)
        assert 0 < measures.claim_delay[0.95] <= 10.5
        # Segments that ended in the window: 10, 20 and 5 seconds.
        assert measures.segment_seconds[0.5] == pytest.approx(10, abs=0.5)
        assert measures.segment_seconds[0.95] == pytest.approx(19, abs=1)


async def test_an_empty_window_gives_no_quantile() -> None:
    await require_postgres("turn metrics")
    async with segregated_database() as db, db.system() as session:
        measures = await read_turn_measures(session, organization_limit=3)
    assert measures.claim_delay == {} and measures.segment_seconds == {} and measures.ends == {}
    assert (measures.queued, measures.oldest_queued_seconds, measures.busiest_organization) == (
        0,
        0.0,
        0,
    )


async def test_the_reads_use_the_indexes_on_many_ended_turns() -> None:
    """With many ended turns, the window and the retention batches are read through the index of
    finished_at (k0054) and the open turns through theirs: no plan scans the table."""
    await require_postgres("turn metrics")
    async with segregated_database() as db, db.system() as session:
        user = await insert_row(session, "users", email="plans@example.com", hashed_password="x")
        organization = await insert_row(
            session, "organizations", name="plans", slug="plans", created_by_user_id=user
        )
        await session.execute(text("ALTER TABLE agent_turns DISABLE TRIGGER USER"))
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
        from app.services import turn_metrics

        window = {"window": TURN_METRICS_WINDOW_SECONDS, "quantiles": list(turn_metrics.QUANTILES)}
        terminal = sql_list(TERMINAL_STATUSES)
        for statement, params in (
            (turn_metrics._OPEN, {}),
            (turn_metrics._ORGANIZATIONS, {"limit": 3}),
            (turn_metrics._CLAIM_DELAY, window),
            (turn_metrics._SEGMENTS, window),
            (turn_metrics._ENDS, window),
            # A batch of the retention task (agent_turn_repo.delete_finished): none is due yet.
            (text(f"SELECT id FROM agent_turns WHERE status IN {terminal} AND finished_at < now() - interval '30 days' LIMIT 1000"), {}),
        ):
            plan = "\n".join(
                row[0] for row in await session.execute(text(f"EXPLAIN {statement.text}"), params)
            )
            assert "Seq Scan on agent_turns" not in plan, plan
