"""The agent WebSocket on durable turns, against a real PostgreSQL and a live Redis (Keelstone,
decision record 0006, Delivery and Migration).

The application runs as the API serves it, with the handshake's authentication, and its sessions
on the throwaway schema; an in-process ASGI client drives ``/ws/agent`` in the loop of the test,
next to a turn worker that runs a scripted agent (``tests/fakes.ScriptedAgent``). Each
``Instance`` is one API process: its own application and its own subscribers.
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from ag_ui.core import ToolCallStartEvent
from fastapi import FastAPI

from app.api.routes.v1 import agent as agent_route
from app.clients.redis import RedisClient
from app.core.config import settings
from app.core.exceptions import RateLimitError
from app.core.security import issue_session_tokens
from app.core.turns import TURN_FRAME_MAX_BYTES
from app.db import session as db_session
from app.main import create_app
from app.services import turn_channel
from app.services.turn_subscription import SubscriptionRefused, TurnSubscribers
from tests import test_turn_worker_postgres as worker_tests
from tests.fakes import ScriptedAgent

pytestmark = pytest.mark.anyio

Stage = worker_tests.Stage
stage = worker_tests.stage  # the fixture: a segregated database and a live Redis
said, until, WAIT = worker_tests.said, worker_tests.until, worker_tests.WAIT
PATH = f"{settings.API_V1_STR}{agent_route.AGENT_WEBSOCKET_PATH}"
BLOCK = 0.2  # seconds of one blocking read of a subscriber in these tests


class Closed(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


class Socket:
    """A WebSocket client of an ASGI application, in the running loop."""

    def __init__(
        self,
        application: FastAPI,
        query: str,
        headers: list[tuple[bytes, bytes]],
        state: dict[str, Any],
    ):
        self._scope = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "scheme": "ws",
            "http_version": "1.1",
            "path": PATH,
            "raw_path": PATH.encode(),
            "root_path": "",
            "query_string": query.encode(),
            "headers": [(b"host", b"testserver"), *headers],
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
            "subprotocols": [],
            "state": state,
            "extensions": {},
        }
        self._application = application
        self._to_server: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._to_client: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.closed: int | None = None

    async def __aenter__(self) -> "Socket":
        self._task = asyncio.create_task(
            self._application(self._scope, self._to_server.get, self._to_client.put)
        )
        await self._to_server.put({"type": "websocket.connect"})
        await self.receive(accepted=True)
        return self

    async def __aexit__(self, *_: object) -> None:
        if self.closed is None:
            await self._to_server.put({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(self._task, WAIT)

    async def send(self, frame: Any) -> None:
        if isinstance(frame, bytes):
            await self._to_server.put({"type": "websocket.receive", "bytes": frame})
        else:
            text = frame if isinstance(frame, str) else json.dumps(frame)
            await self._to_server.put({"type": "websocket.receive", "text": text})

    async def receive(self, *, accepted: bool = False) -> dict[str, Any]:
        message = await asyncio.wait_for(self._to_client.get(), WAIT)
        if message["type"] == "websocket.close":
            self.closed = message["code"]
            await self._to_server.put({"type": "websocket.disconnect", "code": message["code"]})
            raise Closed(message["code"])
        if accepted:
            assert message["type"] == "websocket.accept"
            return message
        return json.loads(message["text"])

    async def until(self, *found: Callable[[dict[str, Any]], bool]) -> list[dict[str, Any]]:
        """Every event received until each of ``found`` has accepted one, in any order."""
        events = [await self.receive()]
        while not all(any(accepts(event) for event in events) for accepts in found):
            events.append(await self.receive())
        return events


def custom(name: str) -> Callable[[dict[str, Any]], bool]:
    return lambda event: event["type"] == "CUSTOM" and event["name"] == name


def ending(event: dict[str, Any]) -> bool:
    return event["type"] in ("RUN_FINISHED", "RUN_ERROR")


def streamed(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The events of the turn's stream among ``events``: those with a sequence number."""
    return [event for event in events if "seq" in (event.get("metadata") or {})]


@dataclass
class Instance:
    application: FastAPI
    state: dict[str, Any]


@dataclass
class Chat:
    stage: Stage
    instances: list[Instance] = field(default_factory=list)

    async def instance(self, capacity: int = 10) -> Instance:
        """One API process: an application and its lifespan state, the subscribers included."""
        redis = RedisClient()
        await redis.connect()
        subscribers = TurnSubscribers(capacity, block_seconds=BLOCK)
        created = Instance(create_app(), {"redis": redis, "turn_subscribers": subscribers})
        self.instances.append(created)
        return created

    async def member(
        self, name: str, organization: uuid.UUID | None = None
    ) -> tuple[uuid.UUID, uuid.UUID, str]:
        """A member in force, and the access token of a session of theirs in force."""
        user, organization = await self.stage.member(name, organization)
        until = datetime.now(UTC) + timedelta(hours=1)
        session = await self.stage.row(
            "user_sessions", user_id=user, expires_at=until, idle_expires_at=until
        )
        access, _ = issue_session_tokens(SimpleNamespace(id=user, token_epoch=0), str(session))
        return user, organization, access

    def connect(self, instance: Instance, organization: uuid.UUID, access: str | None) -> Socket:
        headers = [(b"sec-websocket-protocol", f"access_token.{access}".encode())] if access else []
        return Socket(
            instance.application, f"organization_id={organization}", headers, instance.state
        )

    async def message(self, socket: Socket, organization: uuid.UUID, **frame: Any) -> uuid.UUID:
        """A prompt sent and its turn announced; the turn's id."""
        await socket.send({"type": "message", "message": "hello", **frame})
        announced = await socket.receive()
        assert custom(turn_channel.TURN_EVENT_NAME)(announced), announced
        turn = uuid.UUID(announced["value"]["turnId"])
        self.stage.organizations[turn] = organization
        return turn

    async def turns(self) -> int:
        return (await self.stage.sql("SELECT count(*) AS n FROM agent_turns"))[0].n


@pytest.fixture
async def chat(stage: Stage, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Chat]:
    # Every session of the application on the throwaway schema: requests and system work.
    monkeypatch.setattr(db_session._request_sessions, "maker", lambda: stage.db.app)
    monkeypatch.setattr(db_session._system_sessions, "maker", lambda: stage.db.system)
    created = Chat(stage)
    try:
        yield created
    finally:
        for instance in created.instances:
            await instance.state["turn_subscribers"].aclose()
            await instance.state["redis"].close()


async def test_a_turn_outlives_its_connection_and_another_instance_delivers_the_rest(
    chat: Chat,
) -> None:
    """A disconnect mid-turn stops nothing; a client that comes back on another API process
    subscribes from its last number and receives the rest without a gap or a repeat."""
    user, organization, access = await chat.member("a")
    gate = asyncio.Event()
    worker = chat.stage.worker(ScriptedAgent(said("one "), gate, said("two")))
    first, second = await chat.instance(), await chat.instance()
    async with chat.stage.running(worker):
        async with chat.connect(first, organization, access) as socket:
            turn = await chat.message(socket, organization)
            before = await socket.until(lambda event: event.get("delta") == "one ")
        assert (await chat.stage.state(turn)).status == "running"
        gate.set()
        async with chat.connect(second, organization, access) as socket:
            await socket.send(
                {"type": "subscribe", "turnId": str(turn), "lastSeq": before[-1]["metadata"]["seq"]}
            )
            after = await socket.until(ending)
        await chat.stage.ended(turn)
    events = await chat.stage.events(turn)
    numbered = [
        {**event, "metadata": {**event["metadata"], "seq": n}} for n, event in enumerate(events, 1)
    ]
    assert before + after == numbered
    assert after[-1]["type"] == "RUN_FINISHED"
    assert await chat.stage.messages(turn) == [("assistant", "one two", "complete")]
    assert (await chat.stage.state(turn)).user_id == user


async def test_a_stop_keeps_the_partial_answer_and_only_the_principal_of_the_turn_may_stop_it(
    chat: Chat,
) -> None:
    owner, organization, access = await chat.member("a")
    _, _, colleague = await chat.member("c", organization)
    _, elsewhere, stranger = await chat.member("b")
    gate = asyncio.Event()
    # The append after the gate finds the stop; the run is cancelled in the wait after it.
    worker = chat.stage.worker(
        ScriptedAgent(
            said("one "),
            gate,
            ToolCallStartEvent(tool_call_id="c", tool_call_name="refused"),
            asyncio.Event(),
        )
    )
    instance = await chat.instance()
    async with chat.stage.running(worker), chat.connect(instance, organization, access) as socket:
        turn = await chat.message(socket, organization)
        await socket.until(lambda event: event.get("delta") == "one ")
        for organization_of, token, frame in (
            (organization, colleague, "stop"),
            (organization, colleague, "subscribe"),
            (elsewhere, stranger, "stop"),
        ):
            async with chat.connect(instance, organization_of, token) as other:
                await other.send({"type": frame, "turnId": str(turn)})
                refused = await other.receive()
            assert refused["value"] == {
                "code": "turn_not_found",
                "message": "This turn is not available to you.",
                "turnId": str(turn),
            }
        assert (await chat.stage.state(turn)).cancel_requested_at is None
        await socket.send({"type": "stop", "turnId": str(turn)})
        stopped = await socket.until(custom(turn_channel.STOP_EVENT_NAME))
        assert stopped[-1]["value"] == {"turnId": str(turn), "outcome": "signalled"}
        gate.set()
        received = await socket.until(ending)
    assert (received[-1]["type"], received[-1]["code"]) == ("RUN_ERROR", "cancelled")
    assert (await chat.stage.ended(turn)).status == "cancelled"
    assert await chat.stage.messages(turn) == [("assistant", "one ", "incomplete")]
    assert (await chat.stage.state(turn)).user_id == owner


async def test_a_client_frame_shaped_like_an_event_changes_nothing_in_the_stream(
    chat: Chat,
) -> None:
    """The return channel carries requests, never events: a second subscriber of the turn sees
    the sequence the first one does, which is the stream, and no injected text."""
    _, organization, access = await chat.member("a")
    gate = asyncio.Event()
    worker = chat.stage.worker(ScriptedAgent(said("one "), gate, said("two")))
    instance = await chat.instance()
    injected = [
        {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m", "delta": "injected"},
        {"type": "RUN_FINISHED", "threadId": "t", "runId": "r"},
        {"type": "CUSTOM", "name": "keelstone.turn", "value": {"turnId": str(uuid.uuid4())}},
    ]
    async with chat.stage.running(worker), chat.connect(instance, organization, access) as socket:
        turn = await chat.message(socket, organization)
        async with chat.connect(instance, organization, access) as watcher:
            await watcher.send({"type": "subscribe", "turnId": str(turn)})
            for frame in injected:
                await socket.send(frame)
            gate.set()
            first, second = await socket.until(ending), await watcher.until(ending)
    refusals = [
        event["value"]["code"] for event in first if custom(turn_channel.ERROR_EVENT_NAME)(event)
    ]
    assert refusals == ["invalid_frame"] * len(injected)
    assert streamed(first) == streamed(second) == second
    assert len(streamed(first)) == len(await chat.stage.events(turn))
    assert "injected" not in json.dumps(second)


async def test_malformed_frames_are_refused_before_any_read(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One validation layer: types, ids, numbers, unknown fields and types, frames of the old
    protocol, binary and oversized frames. None reaches the session check or the database."""
    _, organization, access = await chat.member("a")
    instance = await chat.instance()
    checks: list[Any] = []

    async def counted(*args: Any) -> None:
        checks.append(args)

    monkeypatch.setattr(agent_route, "turn_refusal", counted)
    turn = str(uuid.uuid4())
    invalid: list[Any] = [
        "not json",
        b'{"type": "stop"}',
        "[]",
        "null",
        {"message": "hi"},  # the old frame, without a type
        {"type": "resume", "decisions": []},  # the old resume of Deep Agents
        {"type": "TEXT_MESSAGE_CONTENT", "messageId": "m", "delta": "x"},
        {"type": "message", "message": "hi", "conversation_id": turn},  # the old field name
        {"type": "message", "message": "hi", "fileIds": {"0": turn}},
        {"type": "message", "message": "hi", "fileIds": ["not-an-id"]},
        {"type": "message", "message": ["hi"]},
        {"type": "message", "message": "a\x00b"},
        {"type": "message", "message": "hi", "thinkingEffort": "maximum"},
        {"type": "message", "message": "hi", "model": "m" * 201},
        {"type": "subscribe", "turnId": "not-an-id"},
        {"type": "subscribe", "turnId": turn, "lastSeq": -1},
        {"type": "subscribe", "turnId": turn, "lastSeq": "3"},
        {"type": "subscribe", "turnId": turn, "lastSeq": True},
        {"type": "subscribe", "turnId": turn, "lastSeq": 1.5},
        {"type": "stop"},
        {"type": "stop", "turnId": 5},
        {"type": "ask_user_response", "turnId": turn, "answers": {"a": 1}},
        {"type": "tool_decisions", "turnId": turn, "decisions": [{}] * 101},
    ]
    refused = [
        *((frame, "invalid_frame") for frame in invalid),
        ({"type": "message", "message": "x" * TURN_FRAME_MAX_BYTES}, "frame_too_large"),
        ({"type": "ask_user_response", "turnId": turn, "answers": ["yes"]}, "nothing_to_resume"),
        (
            {"type": "tool_decisions", "turnId": turn, "decisions": [{"type": "approve"}]},
            "nothing_to_resume",
        ),
        ({"type": "message", "message": "", "fileIds": [turn]}, "empty_message"),
        (
            {"type": "message", "message": "hi", "model": "someone/most-expensive"},
            "model_not_available",
        ),
    ]
    async with chat.connect(instance, organization, access) as socket:
        for frame, code in refused:
            await socket.send(frame)
            answer = await socket.receive()
            assert (
                custom(turn_channel.ERROR_EVENT_NAME)(answer) and answer["value"]["code"] == code
            ), frame
    assert checks == []
    assert await chat.turns() == 0


async def test_a_subscription_above_the_cap_is_refused_and_a_queued_turn_stops_at_once(
    chat: Chat,
) -> None:
    _, organization, access = await chat.member("a")
    instance = await chat.instance(capacity=1)
    subscribers: TurnSubscribers = instance.state["turn_subscribers"]
    async with chat.connect(instance, organization, access) as holder:
        turn = await chat.message(holder, organization)  # queued, no worker: its subscription holds
        await until(lambda: subscribers._active == 1)
        async with chat.connect(instance, organization, access) as socket:
            await socket.send({"type": "subscribe", "turnId": str(turn)})
            refused = await socket.receive()
        await holder.send({"type": "stop", "turnId": str(turn)})
        received = await holder.until(custom(turn_channel.STOP_EVENT_NAME), ending)
    assert refused["value"] == {
        "code": "subscribers_full",
        "message": "The service is busy right now. Try again in a few seconds.",
        "turnId": str(turn),
        "retryAfter": SubscriptionRefused.RETRY_AFTER_SECONDS,
    }
    stopped = [event["value"] for event in received if custom(turn_channel.STOP_EVENT_NAME)(event)]
    assert stopped == [{"turnId": str(turn), "outcome": "ended"}]
    assert [event["code"] for event in received if ending(event)] == ["cancelled"]
    assert (await chat.stage.state(turn)).status == "cancelled"


async def test_the_handshake_the_rate_limit_and_an_ended_session_keep_their_answers(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Path, authentication and close codes of /ws/agent are those of the connection-bound chat."""
    user, organization, access = await chat.member("a")
    instance = await chat.instance()
    with pytest.raises(Closed) as missing:
        async with chat.connect(instance, organization, None):
            pass
    with pytest.raises(Closed) as elsewhere:
        async with chat.connect(instance, uuid.uuid4(), access):
            pass
    assert (missing.value.code, elsewhere.value.code) == (4001, 4004)

    async def exhausted(**_: Any) -> None:
        raise RateLimitError(message="Rate limit exceeded")

    monkeypatch.setattr(agent_route, "check_rate_limit", exhausted)
    async with chat.connect(instance, organization, access) as socket:
        await socket.send({"type": "message", "message": "hello"})
        assert (await socket.receive())["value"] == {
            "code": "rate_limited",
            "message": "Rate limit exceeded",
        }
        await chat.stage.sql("UPDATE users SET token_epoch = token_epoch + 1 WHERE id = :u", u=user)
        await socket.send({"type": "message", "message": "hello"})
        with pytest.raises(Closed) as ended:
            await socket.receive()
    assert ended.value.code == 4001
    assert await chat.turns() == 0


def test_the_api_contract_publishes_the_values_of_the_keelstone_events() -> None:
    schemas = create_app().openapi()["components"]["schemas"]
    for name, model in turn_channel.EVENT_VALUES.items():
        assert schemas[model.__name__]["x-event-name"] == name
    assert {"code", "message", "turnId", "retryAfter"} <= set(
        schemas["KeelstoneError"]["properties"]
    )
    assert set(schemas["AgentError"]["enum"]) >= {
        "invalid_frame",
        "turn_not_found",
        "subscribers_full",
    }
