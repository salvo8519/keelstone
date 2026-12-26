"""Calendar months and days in UTC (Keelstone, block B): one source for the partitions of token
usage, the periods its reads cover and the month and day its budgets and quotas count
(app/db/models/usage_event.py, app/repositories/usage_events.py, app/core/usage_limits.py)."""

from datetime import UTC, date, datetime


def month_of(moment: date) -> date:
    """The first day of the month of ``moment``."""
    return date(moment.year, moment.month, 1)


def add_months(month: date, months: int) -> date:
    """The first day of the month ``months`` after (or before) the month of ``month``."""
    index = month.year * 12 + month.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def midnight(day: date) -> datetime:
    """The first instant of ``day`` in UTC."""
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def utc_day(moment: datetime) -> date:
    """The day (UTC) of ``moment``, whatever its time zone."""
    return moment.astimezone(UTC).date()


def utc_text(moment: datetime) -> str:
    """``moment`` as text in UTC to the minute (``2027-01-01 00:00 UTC``): how a message names when
    a limit renews (Keelstone, #69)."""
    return f"{moment.astimezone(UTC):%Y-%m-%d %H:%M} UTC"
