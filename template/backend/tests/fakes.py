"""In-memory stand-ins for the services some tests do not run (Keelstone)."""

import time
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.config import settings
from app.core.security import SessionClaims, issue_session_tokens


class MemoryRedis:
    """The few Redis operations the sign-in routes use (app/core/revoked_tokens.py), in memory.

    Lifetimes are recorded in ``ttls`` but not applied. ``now`` is the clock of this Redis
    (``TIME``): a test that needs time to pass moves it.
    """

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}
        self.now = time.time()

    async def set(self, key: str, value: str, ttl: int | None = None, *, only_if_absent: bool = False) -> bool:
        if only_if_absent and key in self.values:
            return False
        self.values[key] = value
        self.ttls[key] = ttl
        return True

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def exists(self, key: str) -> bool:
        return key in self.values

    async def time(self) -> float:
        return self.now


OPERATIONS = ("set", "get", "exists", "time")


class FailingRedis:
    """A ``MemoryRedis`` whose named operations fail as an unreachable Redis does; the others
    work. ``FailingRedis(*OPERATIONS)`` is a Redis that does not answer at all."""

    def __init__(self, *failing: str) -> None:
        assert set(failing) <= set(OPERATIONS), failing
        self.inner = MemoryRedis()
        self.failing = set(failing)

    def _check(self, operation: str) -> None:
        if operation in self.failing:
            raise ConnectionError("redis unavailable")

    async def set(self, key: str, value: str, ttl: int | None = None, *, only_if_absent: bool = False) -> bool:
        self._check("set")
        return await self.inner.set(key, value, ttl, only_if_absent=only_if_absent)

    async def get(self, key: str) -> str | None:
        self._check("get")
        return await self.inner.get(key)

    async def exists(self, key: str) -> bool:
        self._check("exists")
        return await self.inner.exists(key)

    async def time(self) -> float:
        self._check("time")
        return await self.inner.time()


class DownRedis(FailingRedis):
    """A Redis that does not answer at all (an outage)."""

    def __init__(self) -> None:
        super().__init__(*OPERATIONS)


class MemorySessionRegistry:
    """The session registry (app/services/session.py) without a database, for tests that mock
    the users: every session is in force until it is ended here. The registry itself is tested
    against PostgreSQL (tests/test_session_registry_postgres.py)."""

    def __init__(self) -> None:
        self.ended: set[str | None] = set()

    async def start(self, user: Any, request: Any) -> tuple[str, str]:
        return issue_session_tokens(user)

    async def renew(self, claims: SessionClaims) -> tuple[datetime, int] | None:
        if claims.session_id in self.ended:
            return None
        end = datetime.now(UTC) + timedelta(minutes=settings.SESSION_ABSOLUTE_LIFETIME_MINUTES)
        return end, (claims.generation or 0) + 1

    async def end(self, claims: SessionClaims) -> None:
        self.ended.add(claims.session_id)

    async def end_reused(self, claims: SessionClaims) -> None:
        self.ended.add(claims.session_id)


class FakeVectorStore:
    """The vector store calls of a deferred vector deletion (app/services/vector_cleanup.py),
    recorded. ``collections`` names the collections, or maps each to the documents whose vectors
    it holds (``vectors`` is then what is left)."""

    def __init__(self, collections: set[str] | dict[str, set[str]] | None = None) -> None:
        held = collections if isinstance(collections, dict) else {name: set() for name in collections or ()}
        self._held = {name: set(documents) for name, documents in held.items()}
        self.dropped: list[str] = []
        self.documents: list[tuple[str, str]] = []
        self.closed = 0

    # Each deletion uses its store as a context and closes it (BaseVectorStore).
    async def __aenter__(self) -> "FakeVectorStore":
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.closed += 1

    @property
    def collections(self) -> set[str]:
        return set(self._held)

    @property
    def vectors(self) -> set[tuple[str, str]]:
        return {(name, document) for name, documents in self._held.items() for document in documents}

    async def list_collections(self) -> list[str]:
        return sorted(self._held)

    async def delete_collection(self, name: str) -> None:
        self._held.pop(name, None)
        self.dropped.append(name)

    async def delete_document(self, collection: str, document: str) -> None:
        self._held.get(collection, set()).discard(document)
        self.documents.append((collection, document))


class ScriptedAgent:
    """A fake agent of the turn worker (app/worker/turn_worker.py): it starts the run, then
    follows its script. An event is emitted, an ``asyncio.Event`` is waited for (the test decides
    when the turn goes on), an exception is raised, anything else is awaited with the turn.
    ``calls`` names the turns it ran, in order."""

    def __init__(self, *script: Any) -> None:
        self.script = script
        self.calls: list[Any] = []

    async def __call__(self, turn: Any) -> Any:
        import asyncio

        from ag_ui.core import BaseEvent, EventType, TextMessageStartEvent

        self.calls.append(turn.id)
        yield turn.run_started()
        opened: set[str] = set()
        for step in self.script:
            if isinstance(step, BaseEvent):
                # A text delta of the main agent belongs to a message its start opened, as in
                # every AG-UI stream (the answer of a turn is read by that rule): opened here once.
                message = getattr(step, "message_id", None)
                main = getattr(step, "subagent_run_id", None) is None
                if step.type == EventType.TEXT_MESSAGE_CONTENT and main and message not in opened:
                    opened.add(message)
                    yield TextMessageStartEvent(message_id=message, role="assistant")
                yield step
            elif isinstance(step, asyncio.Event):
                await step.wait()
            elif isinstance(step, BaseException):
                raise step
            else:
                await step(turn)
