"""Database sessions in successive event loops (Keelstone, #88).

A Celery task runs its coroutine with ``asyncio.run``: a new event loop for every task. The
connections of a pooled engine belong to the loop that opened them, so a module-level engine
used by one task failed in the next (``RuntimeError``, then ``InterfaceError``): the scheduled
syncs, which read the budget through ``system_session``, stopped from the second tick on. The
command line, which runs several ``asyncio.run`` in one process, had the same defect.

A process declares the loop that keeps a pool (``declare_home_loop``: the API, a Taskiq or ARQ
worker); every other loop, and every loop of a process that declares none (a Celery worker, the
command line), uses an engine without a pool and leaves no connection behind.
"""

import asyncio
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.db import session as db_session
from tests.postgres import require_postgres


def _sessions(application_name: str) -> db_session.LoopSessions:
    """Sessions of the owner login whose connections are named ``application_name``."""
    return db_session.LoopSessions(
        db_session.settings.DATABASE_URL,
        {**db_session.ENGINE_SETTINGS["system"], "application_name": application_name},
    )


async def _connections(application_name: str) -> int:
    """The connections of ``application_name`` open on the server, read from another one."""
    engine = create_async_engine(db_session.settings.DATABASE_URL, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            query = text("SELECT count(*) FROM pg_stat_activity WHERE application_name = :name")
            return int((await connection.execute(query, {"name": application_name})).scalar_one())
    finally:
        await engine.dispose()


async def _select_one(sessions: db_session.LoopSessions) -> int:
    async with sessions.maker()() as db:
        return int((await db.execute(text("SELECT 1"))).scalar_one())


async def _require() -> None:
    await require_postgres("database sessions in successive event loops")


def test_system_sessions_work_in_successive_event_loops() -> None:
    async def one() -> int:
        await _require()
        async with db_session.system_session("test: successive event loops") as db:
            return int((await db.execute(text("SELECT 1"))).scalar_one())

    assert [asyncio.run(one()) for _ in range(3)] == [1, 1, 1]


def test_loops_of_a_process_that_declares_none_leave_no_connection() -> None:
    """A Celery worker: every task's loop opens and closes its connections."""
    asyncio.run(_require())
    name = f"loops-{uuid.uuid4().hex[:8]}"
    sessions = _sessions(name)

    assert [asyncio.run(_select_one(sessions)) for _ in range(4)] == [1, 1, 1, 1]
    assert asyncio.run(_connections(name)) == 0


@pytest.mark.anyio
async def test_the_declared_loop_keeps_its_pool_and_the_others_do_not() -> None:
    """The API's loop keeps its pooled connection between sessions; a loop it did not declare
    (a thread running ``asyncio.run``) leaves none."""
    await _require()
    name = f"home-{uuid.uuid4().hex[:8]}"
    sessions = _sessions(name)
    sessions.declare_home()
    try:
        assert await _select_one(sessions) == 1
        assert await _connections(name) == 1
        assert await asyncio.to_thread(lambda: asyncio.run(_select_one(sessions))) == 1
        assert await _connections(name) == 1
    finally:
        await sessions.engine.dispose()
    assert await _connections(name) == 0


@pytest.mark.anyio
async def test_a_second_live_loop_cannot_take_the_home_of_the_first() -> None:
    sessions = _sessions("never-connects")
    sessions.declare_home()

    async def declare() -> None:
        sessions.declare_home()

    with pytest.raises(RuntimeError, match="already declared"):
        await asyncio.to_thread(lambda: asyncio.run(declare()))


def test_a_loop_declares_its_home_once_the_previous_home_has_closed() -> None:
    """An application started again in the same process (the tests) declares its new loop."""
    sessions = _sessions("never-connects")

    async def declare() -> bool:
        sessions.declare_home()
        return sessions.maker() is sessions.home_maker

    assert asyncio.run(declare()) and asyncio.run(declare())
