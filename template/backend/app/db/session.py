"""Async PostgreSQL sessions (Keelstone: two logins, see app/db/tenancy.py).

* ``get_db_session`` / ``get_db_context``: the **application login**, under row level
  security. Every transaction states the request's principal (user, organization or API key);
  without one it sees nothing.
* ``system_session(reason)``: the **owner login**, for work that has no user yet or spans
  tenants (sign-in, lookups by token, the platform administration, the command line). Each use
  is logged with its reason, so privileged access is visible in the logs and in review.
* ``get_worker_db_context``: the owner login for background workers, which act across
  organizations by design.
"""

import asyncio
import logging
import threading
import weakref
from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

from fastapi.exceptions import RequestValidationError, WebSocketRequestValidationError
from sqlalchemy.engine import make_url
from sqlalchemy.ext import asyncio as sqlalchemy_asyncio
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.core.exceptions import AppException

logger = logging.getLogger(__name__)
system_logger = logging.getLogger("app.db.system")

# Marks the sessions of the application login; read by the listener in app/db/tenancy.py.
REQUEST_SESSION = "keelstone_request"

# Keelstone (#108): errors that are an expected outcome of a request, rolled back without an error
# log: application errors (not found, forbidden, conflict) and a request that fails validation
# (422). The text of a validation error carries the values the client sent (a password that breaks
# the password rules, a token), and a rejected body is not a failure of the server.
EXPECTED_ERRORS: tuple[type[Exception], ...] = (
    AppException,
    RequestValidationError,
    WebSocketRequestValidationError,
)

# A way to open a session, for work that opens several (workers, the command line, tests).
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


def _engine(url: str, server_settings: dict[str, str], *, pooled: bool = True) -> AsyncEngine:
    pool: dict[str, Any] = (
        {"pool_size": settings.DB_POOL_SIZE, "max_overflow": settings.DB_MAX_OVERFLOW, "pool_timeout": settings.DB_POOL_TIMEOUT}
        if pooled
        else {"poolclass": NullPool}
    )
    # Keelstone (#88): through the module, so that the engines created after tracing is set up
    # (those of other event loops) are instrumented by the wrapper of OpenTelemetry.
    return sqlalchemy_asyncio.create_async_engine(
        url,
        echo=settings.DB_ECHO,
        # Keelstone: errors and echo carry the values of a statement (hashes, e-mail addresses,
        # message text); they reach the logs only when debugging.
        hide_parameters=not settings.DEBUG,
        connect_args={"server_settings": server_settings},
        **pool,
    )


class LoopSessions:
    """Keelstone (#88): the sessions of one login, safe in successive event loops.

    The connections of an asyncpg pool belong to the event loop that opened them. A Celery task
    runs its coroutine with ``asyncio.run``, a new loop for every task, and the command line runs
    several in one process: a module-level pooled engine used in one loop failed in the next
    (``RuntimeError``, then ``InterfaceError``).

    Only a loop that lives as long as its process keeps a pool, and it says so: the API's
    lifespan and the start of a Taskiq or ARQ worker call ``declare_home_loop``. Every other
    loop, and every loop of a process that declares none (a Celery worker, the command line),
    gets an engine of its own without a pool, which keeps no connection once a session ends, so
    nothing outlives its loop. Fixing it where the engine is chosen covers every caller of
    ``system_session`` and ``get_db_context``; one long-lived loop per Celery process would have
    covered the workers only.
    """

    def __init__(self, url: str, server_settings: dict[str, str], *, info: dict[str, Any] | None = None) -> None:
        self.url = url
        self.server_settings = server_settings
        self.info = info or {}
        self.home_maker = self._maker(pooled=True)
        self._home: weakref.ref[asyncio.AbstractEventLoop] | None = None
        self._others: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, async_sessionmaker[AsyncSession]] = (
            weakref.WeakKeyDictionary()
        )
        self._lock = threading.Lock()

    def _maker(self, *, pooled: bool) -> async_sessionmaker[AsyncSession]:
        engine = _engine(self.url, self.server_settings, pooled=pooled)
        return async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False, info=self.info)

    @property
    def engine(self) -> AsyncEngine:
        """The pooled engine of the home loop."""
        bind = self.home_maker.kw["bind"]
        assert isinstance(bind, AsyncEngine)  # noqa: S101 - set by _maker, for the type checker
        return bind

    def declare_home(self) -> None:
        """Make the running loop the one that keeps the pool. A loop that is still running keeps
        its home (``RuntimeError``); one that has closed gives it up to a new pool (an application
        started again in one process, as the tests do)."""
        loop = asyncio.get_running_loop()
        with self._lock:
            home = self._home() if self._home is not None else None
            if home is loop:
                return
            if home is not None and not home.is_closed():
                raise RuntimeError("the home event loop of these sessions is already declared")
            if self._home is not None:
                # The connections of the closed loop cannot be closed from this one: dropped.
                self.engine.sync_engine.dispose(close=False)
                self.home_maker = self._maker(pooled=True)
            self._home = weakref.ref(loop)
            self._others.pop(loop, None)

    def maker(self) -> async_sessionmaker[AsyncSession]:
        """The session maker of the running event loop."""
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._home is not None and self._home() is loop:
                return self.home_maker
            maker = self._others.get(loop)
            if maker is None:
                maker = self._maker(pooled=False)
                self._others[loop] = maker
            return maker


def timeout_settings() -> dict[str, str]:
    """Keelstone: the lock and statement timeouts of the application login's connections, as
    PostgreSQL settings. A request waits for a lock, and runs, for a bounded time; its error is a
    503 (app/api/exception_handlers.py). System work (sign-in, the command line, the deletion of an
    organization) is not bounded: one long statement is its normal case."""
    return {
        "lock_timeout": str(settings.DB_LOCK_TIMEOUT_MS),
        "statement_timeout": str(settings.DB_STATEMENT_TIMEOUT_MS),
    }


# The PostgreSQL settings each login's connections start with (tests/test_db_timeouts.py).
ENGINE_SETTINGS: dict[str, dict[str, str]] = {"application": timeout_settings(), "system": {}}

# Requests: the application login.
_request_sessions = LoopSessions(
    settings.APP_DATABASE_URL, ENGINE_SETTINGS["application"], info={REQUEST_SESSION: True}
)
engine = _request_sessions.engine
async_session_maker = _request_sessions.home_maker

# System work: the owner login.
_system_sessions = LoopSessions(settings.DATABASE_URL, ENGINE_SETTINGS["system"])
system_engine = _system_sessions.engine
system_session_maker = _system_sessions.home_maker


def _asyncpg_dsn(url: str) -> str:
    return make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)


def owner_dsn() -> str:
    """Keelstone: the owner login as asyncpg takes it, for a connection outside SQLAlchemy that
    needs the owner's rights (the rotation of the database passwords)."""
    return _asyncpg_dsn(settings.DATABASE_URL)


def application_dsn() -> str:
    """Keelstone: the application login as asyncpg takes it, for a connection outside SQLAlchemy
    that needs no right (the ``LISTEN`` of the turn worker)."""
    return _asyncpg_dsn(settings.APP_DATABASE_URL)


def declare_home_loop() -> None:
    """Keelstone (#88): the running event loop lives as long as the process (the API's lifespan,
    a Taskiq or ARQ worker's start), so its sessions keep a pool (``LoopSessions``). A Celery
    worker never declares one: each task's loop opens and closes its own connections."""
    _request_sessions.declare_home()
    _system_sessions.declare_home()


@asynccontextmanager
async def _managed_session(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession, None]:
    """Shared session lifecycle: commit on success, rollback on error."""
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except EXPECTED_ERRORS:
            # An expected outcome (EXPECTED_ERRORS): undo, no error log.
            await session.rollback()
            raise
        except Exception:
            logger.exception("DB session error, rolling back")
            try:
                await session.rollback()
            except Exception:
                logger.exception("DB session rollback failed")
            raise


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """Session of the application login, for FastAPI dependencies."""
    async with _managed_session(_request_sessions.maker()) as session:
        yield session


@asynccontextmanager
async def get_db_context() -> AsyncGenerator[AsyncSession, None]:
    """Session of the application login, as a context manager (WebSockets, agent turns)."""
    async with _managed_session(_request_sessions.maker()) as session:
        yield session


@asynccontextmanager
async def system_session(reason: str) -> AsyncGenerator[AsyncSession, None]:
    """Session of the owner login, outside row level security. ``reason`` is logged."""
    system_logger.info("system session: %s", reason, extra={"reason": reason})
    async with _managed_session(_system_sessions.maker()) as session:
        yield session


@asynccontextmanager
async def worker_engine(*, pooled: bool = True) -> AsyncGenerator[AsyncEngine, None]:
    """Keelstone: an owner engine for one unit of worker work (a task run).

    Created in the running event loop and disposed when the block ends, so no connection crosses
    a fork or an event loop (Celery runs each task in its own loop). With ``pooled`` it keeps at
    most two connections, reused within the block.
    """
    pool: dict[str, Any] = {"pool_size": 1, "max_overflow": 1} if pooled else {"poolclass": NullPool}
    engine = sqlalchemy_asyncio.create_async_engine(
        settings.DATABASE_URL, echo=False, hide_parameters=not settings.DEBUG, **pool
    )
    try:
        yield engine
    finally:
        await engine.dispose()


@asynccontextmanager
async def worker_sessions(*, pooled: bool = True) -> AsyncGenerator[SessionFactory, None]:
    """Keelstone: owner sessions for one unit of worker work (a task run), on one engine
    (``worker_engine``): with ``pooled`` one connection is reused from session to session,
    instead of an engine and a connection for each (the outbox opens three sessions per event).
    """
    async with worker_engine(pooled=pooled) as engine:
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        yield lambda: _managed_session(factory)


@asynccontextmanager
async def get_worker_db_context() -> AsyncGenerator[AsyncSession, None]:
    """Get a short-lived owner session for background workers (Celery/Taskiq/ARQ).

    Creates a fresh engine with NullPool on every call so there are no
    cross-fork / cross-event-loop connection issues.  The engine is disposed
    automatically when the context manager exits.
    """
    # Keelstone: the session lifecycle of every other session (commit, rollback, logs).
    async with worker_sessions(pooled=False) as sessions, sessions() as session:
        yield session


async def close_db() -> None:
    """Close database connections (the pools of the home loop, ``declare_home_loop``)."""
    await _request_sessions.engine.dispose()
    await _system_sessions.engine.dispose()
