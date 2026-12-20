"""Results of data-changing statements (Keelstone)."""

from typing import Any, cast

from sqlalchemy.engine import CursorResult, Result


def affected_rows(result: Result[*tuple[Any, ...]]) -> int:
    """Rows matched by an UPDATE or DELETE without RETURNING.

    ``AsyncSession.execute`` is typed to return ``Result``, but a data-changing statement
    returns a ``CursorResult``, the class that carries ``rowcount``. Under row level security
    a statement the policies refuse matches no row and raises nothing, so the count is how a
    caller tells a refused or missing row from a change.
    """
    return cast(CursorResult[Any], result).rowcount
