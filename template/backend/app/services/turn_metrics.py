"""The metrics of durable agent turns (Keelstone, record 0006, Operations).

Computed by the API from PostgreSQL when Prometheus reads the metrics endpoint, after its token
check: no port and no secret of their own, and no counter kept by a worker process. The gauges
of one read serve the scrapes of the next ``TURN_METRICS_CACHE_SECONDS``, and one read runs at a
time, so several scrapers do not multiply the queries.

- **Now**: queued turns and the age of the oldest; running and waiting turns; running turns whose
  lease expired and that the sweep has not ended yet.
- **Running turns per organization**: no organization id in a label (one series per tenant would
  grow with the tenants and copy their ids to the monitoring system); the most turns one
  organization runs, and how many organizations run their limit.
- **The last ``TURN_METRICS_WINDOW_SECONDS``**: the time from admission to claim (first segments),
  the running time of the turns that ended (``running_seconds``, summed over their segments,
  waits and queues not counted), and the ends by status and error code (expired leases end as
  ``turn_interrupted``). Labels come from closed enums only.

The open turns are read through the index of open turns, the ended ones through the index of
``finished_at`` (k0054): a turn claimed in the window is either still open or ended in it.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from prometheus_client import CollectorRegistry, Gauge
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.turns import (
    TURN_METRICS_CACHE_SECONDS,
    TURN_METRICS_STATEMENT_TIMEOUT_MS,
    TURN_METRICS_WINDOW_SECONDS,
    TurnStatus,
)
from app.db.models.agent_turn import OPEN_TURNS
from app.db.results import QUERY_CANCELED, sqlstate
from app.db.session import system_session

logger = logging.getLogger(__name__)

QUANTILES = (0.5, 0.95)
_QUEUED, _RUNNING, _WAITING = (
    TurnStatus.QUEUED.value,
    TurnStatus.RUNNING.value,
    TurnStatus.WAITING_FOR_USER.value,
)

_OPEN = text(f"""
SELECT count(*) FILTER (WHERE status = '{_QUEUED}') AS queued,
       extract(epoch FROM now() - min(created_at) FILTER (WHERE status = '{_QUEUED}')) AS oldest,
       count(*) FILTER (WHERE status = '{_RUNNING}') AS running,
       count(*) FILTER (WHERE status = '{_WAITING}') AS waiting,
       count(*) FILTER (WHERE status = '{_RUNNING}' AND lease_expires_at < now()) AS lease_expired
  FROM agent_turns WHERE {OPEN_TURNS}
""")  # noqa: S608 - constant names and enum values
_ORGANIZATIONS = text(f"""
SELECT coalesce(max(running), 0) AS busiest, count(*) FILTER (WHERE running >= :limit) AS at_limit
  FROM (SELECT count(*) AS running FROM agent_turns
         WHERE {OPEN_TURNS} AND status = '{_RUNNING}' GROUP BY organization_id) AS organizations
""")  # noqa: S608 - constant names and enum values
_CLAIM_DELAY = text(f"""
SELECT percentile_cont(CAST(:quantiles AS float8[])) WITHIN GROUP (ORDER BY delay) FROM (
  SELECT extract(epoch FROM claimed_at - created_at) AS delay FROM agent_turns
   WHERE {OPEN_TURNS} AND segment = 0 AND claimed_at >= now() - make_interval(secs => :window)
  UNION ALL
  SELECT extract(epoch FROM claimed_at - created_at) FROM agent_turns
   WHERE finished_at >= now() - make_interval(secs => :window) AND segment = 0
     AND claimed_at >= now() - make_interval(secs => :window)
) AS claims
""")  # noqa: S608 - constant names and enum values
_RUNNING_TIME = text("""
SELECT percentile_cont(CAST(:quantiles AS float8[])) WITHIN GROUP (ORDER BY running_seconds)
  FROM agent_turns WHERE finished_at >= now() - make_interval(secs => :window) AND claimed_at IS NOT NULL
""")
_ENDS = text("""
SELECT status, coalesce(error_code, '') AS error_code, count(*) AS turns FROM agent_turns
 WHERE finished_at >= now() - make_interval(secs => :window) GROUP BY status, error_code
""")


@dataclass
class TurnMeasures:
    """What one read of PostgreSQL gives the gauges."""

    queued: int = 0
    oldest_queued_seconds: float = 0.0
    running: int = 0
    waiting: int = 0
    lease_expired: int = 0
    busiest_organization: int = 0
    organizations_at_limit: int = 0
    claim_delay: dict[float, float] = field(default_factory=dict)  # quantile -> seconds
    running_seconds: dict[float, float] = field(default_factory=dict)
    ends: dict[tuple[str, str], int] = field(default_factory=dict)  # (status, error code) -> turns


def _quantiles(values: list[Any] | None) -> dict[float, float]:
    """The quantiles of a ``percentile_cont`` array; none when the window held no turn."""
    if not values or values[0] is None:
        return {}
    return dict(zip(QUANTILES, (float(value) for value in values), strict=True))


async def read_turn_measures(db: AsyncSession, *, organization_limit: int) -> TurnMeasures | None:
    """Every measure, read with the owner login (``db``): the turns of all organizations. A
    statement that waits for a lock or runs slow ends at ``TURN_METRICS_STATEMENT_TIMEOUT_MS``,
    below the usual scrape timeout: an expected outcome, so it is rolled back here and None is
    returned, and the session wrapper logs no error; the scrape gets ``agent_turn_metrics_up 0``."""
    try:
        return await _read(db, organization_limit)
    except DBAPIError as error:
        if sqlstate(error) != QUERY_CANCELED:
            raise
        await db.rollback()
        return None


async def _read(db: AsyncSession, organization_limit: int) -> TurnMeasures:
    await db.execute(text(f"SET LOCAL statement_timeout = {TURN_METRICS_STATEMENT_TIMEOUT_MS}"))
    window = {"window": TURN_METRICS_WINDOW_SECONDS, "quantiles": list(QUANTILES)}
    now = (await db.execute(_OPEN)).one()
    organizations = (await db.execute(_ORGANIZATIONS, {"limit": organization_limit})).one()
    claims = (await db.execute(_CLAIM_DELAY, window)).scalar()
    running = (await db.execute(_RUNNING_TIME, window)).scalar()
    ends = {(row.status, row.error_code): row.turns for row in await db.execute(_ENDS, window)}
    return TurnMeasures(
        queued=now.queued,
        oldest_queued_seconds=float(now.oldest or 0.0),
        running=now.running,
        waiting=now.waiting,
        lease_expired=now.lease_expired,
        busiest_organization=organizations.busiest,
        organizations_at_limit=organizations.at_limit,
        claim_delay=_quantiles(claims),
        running_seconds=_quantiles(running),
        ends=ends,
    )


async def _read_with_the_owner_login() -> TurnMeasures | None:
    async with system_session("metrics: the turns of every organization") as db:
        return await read_turn_measures(
            db, organization_limit=settings.AGENT_TURN_ORGANIZATION_CONCURRENCY
        )


class TurnMetrics:
    """The gauges of the turns in ``registry``, refreshed by ``refresh`` (a dependency of the
    metrics endpoint, after its token check)."""

    def __init__(
        self,
        registry: CollectorRegistry,
        read: Callable[[], Awaitable[TurnMeasures | None]] = _read_with_the_owner_login,
        cache_seconds: float = TURN_METRICS_CACHE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._read, self._cache_seconds, self._clock = read, cache_seconds, clock
        self._read_at: float | None = None
        self._lock = asyncio.Lock()

        def gauge(name: str, documentation: str, labels: tuple[str, ...] = ()) -> Gauge:
            return Gauge(name, documentation, labels, registry=registry)

        self.up = gauge(
            "agent_turn_metrics_up", "1 when the last read of the turn metrics succeeded"
        )
        self.queued = gauge("agent_turns_queued", "Turns waiting for a turn worker")
        self.oldest = gauge(
            "agent_turns_queued_oldest_age_seconds", "Age of the oldest queued turn"
        )
        self.running = gauge("agent_turns_running", "Turns a worker runs")
        self.waiting = gauge("agent_turns_waiting", "Turns waiting for the user")
        self.lease_expired = gauge(
            "agent_turns_lease_expired", "Running turns whose lease expired, not yet swept"
        )
        self.busiest = gauge(
            "agent_turns_running_per_organization_max", "Most turns one organization runs"
        )
        self.at_limit = gauge(
            "agent_turns_organizations_at_running_limit",
            "Organizations that run their limit of turns",
        )
        window = f"over the last {TURN_METRICS_WINDOW_SECONDS} seconds"
        self.claim_delay = gauge(
            "agent_turn_claim_delay_seconds",
            f"Time from admission to claim of first segments, {window}",
            ("quantile",),
        )
        self.running_time = gauge(
            "agent_turn_running_seconds",
            f"Running time of the turns that ended, summed over their segments, {window}",
            ("quantile",),
        )
        self.ends = gauge(
            "agent_turns_ended", f"Turns that ended, {window}", ("status", "error_code")
        )

    async def refresh(self) -> None:
        """Read PostgreSQL unless a read of the last ``cache_seconds`` serves; one read at a time.
        A failed read sets ``agent_turn_metrics_up`` to 0 and never fails the endpoint."""
        if self._fresh():
            return
        async with self._lock:
            if self._fresh():
                return
            try:
                measures = await self._read()
            except Exception as error:
                measures, reason = None, type(error).__name__
            else:
                reason = "statement_timeout"
            if measures is None:
                logger.warning("turn_metrics_unavailable", extra={"error_type": reason})
                self.up.set(0)
            else:
                self._set(measures)
                self.up.set(1)
            self._read_at = self._clock()

    def _fresh(self) -> bool:
        return self._read_at is not None and self._clock() - self._read_at < self._cache_seconds

    def _set(self, measures: TurnMeasures) -> None:
        self.queued.set(measures.queued)
        self.oldest.set(measures.oldest_queued_seconds)
        self.running.set(measures.running)
        self.waiting.set(measures.waiting)
        self.lease_expired.set(measures.lease_expired)
        self.busiest.set(measures.busiest_organization)
        self.at_limit.set(measures.organizations_at_limit)
        for gauge, values in (
            (self.claim_delay, measures.claim_delay),
            (self.running_time, measures.running_seconds),
        ):
            gauge.clear()
            for quantile, seconds in values.items():
                gauge.labels(quantile=str(quantile)).set(seconds)
        self.ends.clear()
        for (status, error_code), turns in measures.ends.items():
            self.ends.labels(status=status, error_code=error_code).set(turns)
