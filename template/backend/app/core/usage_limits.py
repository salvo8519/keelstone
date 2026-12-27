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

from datetime import datetime, timedelta

from app.core.utc_calendar import add_months, midnight, month_of, utc_day

# The bounds of a monthly budget, in tokens (input and output), and of the turns per person per
# day: from one, up to beyond any real use, within the integer columns that store them.
MIN_MONTHLY_BUDGET = 1
MAX_MONTHLY_BUDGET = 1_000_000_000_000
MIN_DAILY_TURNS_PER_USER = 1
MAX_DAILY_TURNS_PER_USER = 100_000
# The platform defaults, for an organization that has not set its own.
DEFAULT_MONTHLY_BUDGET = 10_000_000
DEFAULT_DAILY_TURNS_PER_USER = 200
# Keelstone (0006, #127, maintainer decisions): the turns the lineage of an API key may start per
# day (``USAGE_DAILY_TURNS_PER_LINEAGE``), and the queued turns of one organization and of the
# platform at which a new turn is refused (``AGENT_TURN_QUEUE_PER_ORGANIZATION``, 429;
# ``AGENT_TURN_QUEUE_PLATFORM``, 503). Estimates, to be tuned on real use.
DEFAULT_DAILY_TURNS_PER_LINEAGE = 200
DEFAULT_TURN_QUEUE_PER_ORGANIZATION = 20
DEFAULT_TURN_QUEUE_PLATFORM = 200
# The shares of the budget, in percent, at which owners and admins are warned; the last one
# refuses new turns.
WARNING_THRESHOLDS = (80, 100)
EXHAUSTED = WARNING_THRESHOLDS[-1]
# Recorded for a month when the budget in force changes to one under which no threshold is
# reached yet: the first threshold crossed under it is told (``budget_warnings``).
NO_THRESHOLD = 0
# The outbox kind of the e-mail that tells the owners and admins of an organization that its
# budget of the month reached a threshold: each threshold once per organization, month and
# budget in force (``budget_warnings``, app/services/usage_limits.py, ``warn_on_budget``).
BUDGET_WARNING_KIND = "usage.budget_warning"
# Keelstone (#88, maintainer decision): the organizations a person creates in a rolling window.
# Limits of turns are kept per person in each organization: more organizations would otherwise
# mean more turns. Counted from ``organization_creations``, kept ``ORGANIZATION_CREATIONS_KEPT``.
ORGANIZATIONS_PER_DAY = 10
ORGANIZATIONS_WINDOW = timedelta(days=1)
ORGANIZATION_CREATIONS_KEPT = 2 * ORGANIZATIONS_WINDOW


# The platform operator may cap what owners and admins set (``USAGE_MONTHLY_BUDGET_CAP``,
# ``USAGE_DAILY_TURNS_PER_USER_CAP``): from the default to the technical maximum, which is the cap
# when none is set.
def limit_in_force(own: int | None, default: int, cap: int) -> int:
    """The limit an organization is held to: its own value, or the platform default, never above
    the platform cap (a value stored before the cap was lowered is held to the cap)."""
    return min(own or default, cap)


def cap_problem(default: int, cap: int) -> str | None:
    """Why a platform cap is refused, or None: it may not be below the platform default."""
    return f"the cap ({cap}) is below the default ({default})" if cap < default else None


def threshold_reached(tokens_used: int, budget: int) -> int | None:
    """The highest of ``WARNING_THRESHOLDS`` that ``tokens_used`` reaches, None below the first."""
    reached = [threshold for threshold in WARNING_THRESHOLDS if tokens_used * 100 >= threshold * budget]
    return reached[-1] if reached else None


def percent_used(tokens_used: int, budget: int) -> int:
    """The share of ``budget`` used, in whole percent, rounded down (above 100 once exceeded)."""
    return tokens_used * 100 // budget


def window_start_sql(unit: str, instant: str = "now()") -> str:
    """``month_start`` (``unit`` month) or ``day_start`` (day) of ``instant`` as PostgreSQL computes
    it, a timestamp without zone in UTC: what ``admit_turn`` (app/db/tenancy.py) counts from, on
    the database clock. The functions below say the same in Python, for when a limit renews;
    tests/test_turn_admission_postgres.py compares the two at a month and a day boundary."""
    return f"date_trunc('{unit}', {instant} AT TIME ZONE 'UTC')"


def month_start(now: datetime) -> datetime:
    """The first instant (UTC) of the month of ``now``: the start of the budget in force."""
    return midnight(month_of(utc_day(now)))


def budget_resets_at(now: datetime) -> datetime:
    """When the budget of the month of ``now`` renews: the first instant (UTC) of the next month."""
    return midnight(add_months(utc_day(now), 1))


def day_start(now: datetime) -> datetime:
    """The first instant (UTC) of the day of ``now``: the start of the turn quota in force."""
    return midnight(utc_day(now))


def quota_resets_at(now: datetime) -> datetime:
    """When the turn quota of the day of ``now`` renews: the next midnight (UTC)."""
    return midnight(utc_day(now) + timedelta(days=1))
