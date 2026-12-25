"""The calendar and the thresholds of budgets and quotas (Keelstone, block B, #69): months and
days in UTC, whatever the time zone of the moment given."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.core import usage_limits
from app.core.utc_calendar import add_months, midnight, month_of

ROME = timezone(timedelta(hours=1))
NEW_YORK = timezone(timedelta(hours=-5))


def test_the_budget_of_december_renews_on_the_first_of_january() -> None:
    now = datetime(2026, 12, 31, 23, 59, tzinfo=UTC)
    assert usage_limits.month_start(now) == datetime(2026, 12, 1, tzinfo=UTC)
    assert usage_limits.budget_resets_at(now) == datetime(2027, 1, 1, tzinfo=UTC)
    assert usage_limits.quota_resets_at(now) == datetime(2027, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("moment", "day", "month"),
    [
        # Already the 1st of January in Rome, still December in UTC.
        (datetime(2027, 1, 1, 0, 30, tzinfo=ROME), datetime(2026, 12, 31, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC)),
        # Still the 31st in New York, already the 1st of January in UTC.
        (datetime(2026, 12, 31, 20, 0, tzinfo=NEW_YORK), datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)),
    ],
)
def test_days_and_months_are_those_of_utc_whatever_the_time_zone(moment: datetime, day: datetime, month: datetime) -> None:
    assert usage_limits.day_start(moment) == day
    assert usage_limits.quota_resets_at(moment) == day + timedelta(days=1)
    assert usage_limits.month_start(moment) == month
    assert usage_limits.budget_resets_at(moment) == midnight(add_months(month.date(), 1))


def test_the_calendar_helpers_roll_over_years() -> None:
    assert add_months(datetime(2026, 12, 15).date(), 1) == datetime(2027, 1, 1).date()
    assert add_months(datetime(2027, 1, 15).date(), -1) == datetime(2026, 12, 1).date()
    assert month_of(datetime(2027, 2, 28).date()) == datetime(2027, 2, 1).date()


@pytest.mark.parametrize(
    ("used", "threshold", "percent"),
    [(0, None, 0), (799, None, 79), (800, 80, 80), (999, 80, 99), (1000, 100, 100), (2500, 100, 250)],
)
def test_the_thresholds_reached_and_the_share_used(used: int, threshold: int | None, percent: int) -> None:
    assert usage_limits.threshold_reached(used, 1000) == threshold
    assert usage_limits.percent_used(used, 1000) == percent


def test_the_bounds_start_at_one_and_the_last_threshold_refuses() -> None:
    assert usage_limits.MIN_MONTHLY_BUDGET == usage_limits.MIN_DAILY_TURNS_PER_USER == 1
    assert usage_limits.DEFAULT_MONTHLY_BUDGET <= usage_limits.MAX_MONTHLY_BUDGET
    assert usage_limits.EXHAUSTED == max(usage_limits.WARNING_THRESHOLDS) == 100


@pytest.mark.parametrize(
    ("own", "cap", "in_force"),
    [(None, 1_000, 200), (500, 1_000, 500), (5_000, 1_000, 1_000), (None, 100, 100)],
    ids=["default", "own", "own above a cap lowered later", "default above the cap"],
)
def test_an_organization_is_held_to_its_own_limit_or_the_default_never_above_the_cap(
    own: int | None, cap: int, in_force: int
) -> None:
    assert usage_limits.limit_in_force(own, 200, cap) == in_force
