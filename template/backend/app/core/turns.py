"""Statuses, transitions and error codes of a durable agent turn (Keelstone, decision record 0006).

The one definition: the model and its checks (app/db/models/agent_turn.py), the trigger that
refuses any other change of status (app/db/tenancy.py), the fenced writes
(app/repositories/agent_turn.py) and the events of the agent read them here.
"""

from enum import StrEnum


class TurnStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_FOR_USER = "waiting_for_user"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_STATUSES = frozenset({TurnStatus.COMPLETED, TurnStatus.FAILED, TurnStatus.CANCELLED})

# The state machine of the record: every pair (from, to) a turn may go through, and no other.
TRANSITIONS = frozenset(
    {
        (TurnStatus.QUEUED, TurnStatus.RUNNING),
        (TurnStatus.QUEUED, TurnStatus.FAILED),
        (TurnStatus.QUEUED, TurnStatus.CANCELLED),
        (TurnStatus.RUNNING, TurnStatus.COMPLETED),
        (TurnStatus.RUNNING, TurnStatus.WAITING_FOR_USER),
        (TurnStatus.RUNNING, TurnStatus.FAILED),
        (TurnStatus.RUNNING, TurnStatus.CANCELLED),
        (TurnStatus.WAITING_FOR_USER, TurnStatus.QUEUED),
        (TurnStatus.WAITING_FOR_USER, TurnStatus.CANCELLED),
    }
)


class TurnErrorCode(StrEnum):
    """Why a turn failed or was cancelled. A turn cancelled by the stop control has no code: its
    ``cancel_requested_at`` says so."""

    TURN_NOT_STARTED = "turn_not_started"  # not claimed within the queue timeout
    TURN_FAILED = "turn_failed"  # an error of the run
    TURN_TIMEOUT = "turn_timeout"  # the time budget
    TURN_INTERRUPTED = "turn_interrupted"  # the lease expired: the worker died
    SUPERSEDED = "superseded"  # a new prompt of the same principal replaced a waiting turn
    ASK_USER_TIMEOUT = "ask_user_timeout"  # the wait expired
    PRINCIPAL_REVOKED = "principal_revoked"  # the principal is no longer in force


class WaitKind(StrEnum):
    """What a turn that is ``waiting_for_user`` waits for."""

    QUESTION = "question"
    APPROVAL = "approval"


class MessageStatus(StrEnum):
    """``incomplete`` is the text of a failed or stopped turn: shown to the user, never sent to
    the model as history, so no cut text reaches a prompt."""

    COMPLETE = "complete"
    INCOMPLETE = "incomplete"


def sql_list(values: type[StrEnum] | frozenset[StrEnum]) -> str:
    """``values`` as the list of an SQL ``IN``, in a stable order."""
    return "(" + ", ".join(f"'{value}'" for value in sorted(values)) + ")"
