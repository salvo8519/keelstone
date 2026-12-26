"""System sessions work in successive event loops (Keelstone, #88).

A Celery task runs its coroutine with ``asyncio.run``: a new event loop for every task. The
connections of a pooled engine belong to the loop that opened them, so a module-level engine
used by one task failed in the next (``RuntimeError``, then ``InterfaceError``): the scheduled
syncs, which read the budget through ``system_session``, stopped from the second tick on. The
command line, which runs several ``asyncio.run`` in one process, had the same defect.
"""

import asyncio

import pytest
from sqlalchemy import text

from app.db import session as db_session
from tests.postgres import require_postgres


async def _one() -> int:
    await require_postgres("system sessions in successive event loops")
    async with db_session.system_session("test: successive event loops") as db:
        return int((await db.execute(text("SELECT 1"))).scalar_one())


def test_system_sessions_work_in_successive_event_loops() -> None:
    assert [asyncio.run(_one()) for _ in range(3)] == [1, 1, 1]


@pytest.mark.anyio
async def test_the_loop_of_the_application_keeps_its_pooled_engine() -> None:
    """The process's first loop (the API's) uses the pooled engine of the module; the others get
    an engine of their own, which keeps no connection once their session ends."""
    await require_postgres("system sessions in successive event loops")
    sessions = db_session.LoopSessions(db_session.settings.DATABASE_URL, db_session.ENGINE_SETTINGS["system"])
    assert sessions.maker() is sessions.home_maker
    assert sessions.maker() is sessions.home_maker

    def other_loop() -> bool:
        async def maker_of_this_loop() -> bool:
            return sessions.maker() is not sessions.home_maker

        return asyncio.run(maker_of_this_loop())

    assert await asyncio.to_thread(other_loop)
    await sessions.home_maker.kw["bind"].dispose()
