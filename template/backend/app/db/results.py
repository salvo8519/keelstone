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


# Keelstone (#88): the SQLSTATE of a refusal of row level security or of a privilege, and of a
# character PostgreSQL text cannot hold (NUL).
INSUFFICIENT_PRIVILEGE = "42501"
CHARACTER_NOT_IN_REPERTOIRE = "22021"
# A statement stopped by lock_timeout (lock_not_available) or by statement_timeout (query_canceled).
LOCK_NOT_AVAILABLE = "55P03"
QUERY_CANCELED = "57014"
# A row that references one that no longer exists (deleted by a transaction committed meanwhile).
FOREIGN_KEY_VIOLATION = "23503"


def sqlstate(error: BaseException) -> str | None:
    """The SQLSTATE of a database error, as SQLAlchemy's drivers carry it."""
    original = getattr(error, "orig", None)
    return getattr(original, "sqlstate", None) or getattr(original, "pgcode", None)


def refused_by_database(error: BaseException) -> bool:
    """Whether the database refused the statement (row level security, a privilege), not failed it."""
    return sqlstate(error) == INSUFFICIENT_PRIVILEGE or "row-level security" in str(error)


def unstorable_text(error: BaseException) -> bool:
    """Whether the database refused a text it cannot hold (a NUL character): the client's error."""
    return sqlstate(error) == CHARACTER_NOT_IN_REPERTOIRE


def references_deleted_row(error: BaseException) -> bool:
    """Whether a statement referenced a row that no longer exists (a foreign key violation): a
    conversation deleted while a turn was admitted in it, for instance."""
    return sqlstate(error) == FOREIGN_KEY_VIOLATION
