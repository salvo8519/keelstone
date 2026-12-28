"""The metrics of the turns on the metrics endpoint, and the log lines of what PostgreSQL does
not hold (Keelstone, record 0006, Operations)."""

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from prometheus_client import CollectorRegistry, generate_latest

from app.core.config import settings
from app.core.turns import AdmissionRefusal
from app.services.turn_metrics import TurnMeasures, TurnMetrics

pytestmark = pytest.mark.anyio

MEASURES = TurnMeasures(
    queued=2,
    oldest_queued_seconds=12.5,
    running=4,
    waiting=1,
    lease_expired=1,
    busiest_organization=3,
    organizations_at_limit=1,
    claim_delay={0.5: 0.4, 0.95: 1.2},
    running_seconds={0.5: 3.0, 0.95: 9.0},
    ends={("completed", ""): 5, ("failed", "turn_interrupted"): 1},
)


class Reads:
    def __init__(self, measures: TurnMeasures = MEASURES, error: Exception | None = None) -> None:
        self.count, self.measures, self.error = 0, measures, error

    async def __call__(self) -> TurnMeasures:
        self.count += 1
        await asyncio.sleep(0.01)  # concurrent scrapes overlap
        if self.error is not None:
            raise self.error
        return self.measures


async def test_the_gauges_hold_one_read_and_no_organization() -> None:
    registry = CollectorRegistry()
    metrics = TurnMetrics(registry, read=Reads())
    await metrics.refresh()
    body = generate_latest(registry).decode()
    for line in (
        "agent_turn_metrics_up 1.0",
        "agent_turns_queued 2.0",
        "agent_turns_queued_oldest_age_seconds 12.5",
        "agent_turns_running 4.0",
        "agent_turns_waiting 1.0",
        "agent_turns_lease_expired 1.0",
        "agent_turns_running_per_organization_max 3.0",
        "agent_turns_organizations_at_running_limit 1.0",
        'agent_turn_claim_delay_seconds{quantile="0.95"} 1.2',
        'agent_turn_running_seconds{quantile="0.5"} 3.0',
        'agent_turns_ended{error_code="turn_interrupted",status="failed"} 1.0',
    ):
        assert line in body, line
    assert "organization_id" not in body


async def test_concurrent_and_close_scrapes_read_once() -> None:
    reads, now = Reads(), [100.0]
    metrics = TurnMetrics(CollectorRegistry(), read=reads, cache_seconds=60, clock=lambda: now[0])
    await asyncio.gather(*(metrics.refresh() for _ in range(5)))
    now[0] += 59
    await metrics.refresh()
    assert reads.count == 1
    now[0] += 2
    await metrics.refresh()
    assert reads.count == 2


async def test_a_failed_read_never_fails_the_scrape(caplog: pytest.LogCaptureFixture) -> None:
    registry = CollectorRegistry()
    metrics = TurnMetrics(registry, read=Reads(error=OSError("refused")))
    with caplog.at_level(logging.WARNING):
        await metrics.refresh()
    assert "agent_turn_metrics_up 0.0" in generate_latest(registry).decode()
    assert [record.getMessage() for record in caplog.records] == ["turn_metrics_unavailable"]


async def test_the_endpoint_reads_the_turns_after_its_token_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The token check stays as it was, and comes first: a scrape without it reads nothing."""
    from app.main import create_app

    calls: list[int] = []

    async def refresh(self: TurnMetrics) -> None:
        calls.append(1)

    monkeypatch.setattr(TurnMetrics, "refresh", refresh)
    monkeypatch.setattr(settings, "PROMETHEUS_AUTH_TOKEN", "scrape-token-for-the-test")
    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url="http://test"
    ) as client:
        refused = await client.get(settings.PROMETHEUS_METRICS_PATH)
        assert refused.status_code == 401 and calls == []
        served = await client.get(
            settings.PROMETHEUS_METRICS_PATH,
            headers={"Authorization": "Bearer scrape-token-for-the-test"},
        )
    assert served.status_code == 200 and calls == [1]
    assert "agent_turn_metrics_up" in served.text


@pytest.mark.parametrize(
    "refusal", [AdmissionRefusal.ORGANIZATION_QUEUE_FULL, AdmissionRefusal.PLATFORM_QUEUE_FULL]
)
async def test_a_refused_admission_is_one_log_line(
    refusal: AdmissionRefusal, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A refusal leaves no row, so the queue pressure is counted from these lines."""
    from datetime import UTC, datetime

    from app.services import usage_limits

    async def refused(*_: Any, **__: Any) -> Any:
        return SimpleNamespace(
            refusal=refusal.value, turn=None, replayed=False, decided_at=datetime.now(UTC)
        )

    monkeypatch.setattr(usage_limits.agent_turn_repo, "admit", refused)
    with caplog.at_level(logging.INFO, logger="app.services.usage_limits"):
        admission = await usage_limits.admit_turn(None)  # type: ignore[arg-type]
    assert admission.refusal is refusal
    lines = [record for record in caplog.records if record.getMessage() == "turn_admission_refused"]
    assert [line.reason for line in lines] == [refusal.value]


async def test_an_admitted_turn_is_one_log_line(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Into queued; a replayed admission and a turn bound to its connection write none."""
    import uuid
    from datetime import UTC, datetime

    from app.services import usage_limits

    turn = uuid.uuid4()
    rows = iter(
        [
            SimpleNamespace(refusal=None, turn=turn, replayed=False, decided_at=datetime.now(UTC)),
            SimpleNamespace(refusal=None, turn=turn, replayed=True, decided_at=datetime.now(UTC)),
            SimpleNamespace(refusal=None, turn=None, replayed=False, decided_at=datetime.now(UTC)),
        ]
    )

    async def admitted(*_: Any, **__: Any) -> Any:
        return next(rows)

    monkeypatch.setattr(usage_limits.agent_turn_repo, "admit", admitted)
    with caplog.at_level(logging.INFO, logger="app.services.usage_limits"):
        for _ in range(3):
            await usage_limits.admit_turn(None)  # type: ignore[arg-type]
    lines = [record for record in caplog.records if record.getMessage() == "turn_admitted"]
    assert [line.turn_id for line in lines] == [str(turn)]


@pytest.mark.parametrize(
    ("source", "target", "code"),
    [("running", "completed", None), ("waiting_for_user", "cancelled", "superseded"), ("queued", "failed", "turn_not_started")],
)
async def test_an_ended_turn_names_its_transition(
    source: str, target: str, code: str | None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import uuid

    from app.core.turns import TurnErrorCode, TurnStatus
    from app.services import turns

    class Writer:
        async def finish(self, _event: Any) -> int:
            return 7

    async def transition(*_: Any, **__: Any) -> bool:
        return True

    async def nothing(*_: Any, **__: Any) -> None:
        return None

    monkeypatch.setattr(turns.agent_turn_repo, "transition", transition)
    monkeypatch.setattr(turns.usage_event_repo, "withdraw_turn_start", nothing)
    row = SimpleNamespace(
        id=uuid.uuid4(), conversation_id=uuid.uuid4(), status=source, attempt=1, segment=0, last_seq=3
    )
    with caplog.at_level(logging.INFO, logger="app.services.turns"):
        ended = await turns.end_turn(
            None,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            row,  # type: ignore[arg-type]
            TurnStatus(target),
            TurnErrorCode(code) if code else None,
            writer=Writer(),  # type: ignore[arg-type]
        )
    assert ended
    (line,) = [record for record in caplog.records if record.getMessage() == "turn_ended"]
    assert (line.__dict__["from"], line.to, line.code) == (source, target, code or target)
