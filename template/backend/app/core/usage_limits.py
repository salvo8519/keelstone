"""Budgets and quotas of agent turns (Keelstone, block B, #69).

The one source of their bounds, defaults and warning thresholds: the settings, the schemas of the
API, the checks of the database (app/db/models/organization.py) and the interface read them here.

Maintainer decisions (#69): an organization has a monthly token budget and a number of agent
turns each person may start per day; its owners and admins set both, the platform has a default
for each (``USAGE_MONTHLY_BUDGET``, ``USAGE_DAILY_TURNS_PER_USER``). At 100% of the budget
new turns are refused until the next month or until the budget is raised; a turn already
running finishes. Warnings at 80% and 100%. Months and days are calendar months and days in UTC,
those of the usage tables.
"""

from datetime import UTC, datetime, timedelta

# The largest monthly budget, in tokens (input and output), and the most turns per person per
# day: beyond any real use, within the integer columns that store them.
MAX_MONTHLY_BUDGET = 1_000_000_000_000
MAX_DAILY_TURNS_PER_USER = 100_000
# The platform defaults, for an organization that has not set its own.
DEFAULT_MONTHLY_BUDGET = 10_000_000
DEFAULT_DAILY_TURNS_PER_USER = 200
# The shares of the budget, in percent, at which owners and admins are warned; the last one
# refuses new turns.
WARNING_THRESHOLDS = (80, 100)
EXHAUSTED = WARNING_THRESHOLDS[-1]


def threshold_reached(tokens_used: int, budget: int) -> int | None:
    """The highest of ``WARNING_THRESHOLDS`` that ``tokens_used`` reaches, None below the first."""
    reached = [threshold for threshold in WARNING_THRESHOLDS if tokens_used * 100 >= threshold * budget]
    return reached[-1] if reached else None


def percent_used(tokens_used: int, budget: int) -> int:
    """The share of ``budget`` used, in whole percent, rounded down (above 100 once exceeded)."""
    return tokens_used * 100 // budget


def month_start(now: datetime) -> datetime:
    """The first moment of the month of ``now``, in UTC: the start of the budget in force."""
    now = now.astimezone(UTC)
    return datetime(now.year, now.month, 1, tzinfo=UTC)


def budget_resets_at(now: datetime) -> datetime:
    """When the budget of the month of ``now`` renews: the first moment of the next month (UTC)."""
    start = month_start(now)
    return datetime(start.year + start.month // 12, start.month % 12 + 1, 1, tzinfo=UTC)


def day_start(now: datetime) -> datetime:
    """The first moment of the day of ``now``, in UTC: the start of the turn quota in force."""
    now = now.astimezone(UTC)
    return datetime(now.year, now.month, now.day, tzinfo=UTC)


def quota_resets_at(now: datetime) -> datetime:
    """When the turn quota of the day of ``now`` renews: the next midnight (UTC)."""
    return day_start(now) + timedelta(days=1)
