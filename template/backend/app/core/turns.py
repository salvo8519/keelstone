"""Statuses, transitions and error codes of a durable agent turn (Keelstone, decision record 0006).

The one definition: the model and its checks (app/db/models/agent_turn.py), the trigger that
refuses any other change of status and the function that admits a turn (app/db/tenancy.py), the
fenced writes (app/repositories/agent_turn.py), the turn worker (app/worker/turn_worker.py) and
the events of the agent read them here.
"""

import hashlib
import json
import math
import uuid
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.config import ThinkingEffort, settings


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


class AdmissionRefusal(StrEnum):
    """Why ``admit_turn`` (app/db/tenancy.py) refuses a new turn, in the order of its rules."""

    IDEMPOTENCY_KEY_REUSED = "idempotency_key_reused"  # the key was used with another request
    TURN_IN_PROGRESS = "turn_in_progress"  # the conversation has a turn that is not the caller's question
    BUDGET_EXHAUSTED = "budget_exhausted"  # the organization's tokens of the month
    TURN_QUOTA_EXHAUSTED = "turn_quota_exhausted"  # the turns of the day of the person or the key lineage
    ORGANIZATION_QUEUE_FULL = "organization_queue_full"  # 429
    PLATFORM_QUEUE_FULL = "platform_queue_full"  # 503


# An idempotency key is kept this long, for its principal and organization.
IDEMPOTENCY_KEY_HOURS = 24
IDEMPOTENCY_KEY_LENGTH = 255
# The knowledge bases a turn may name (``TurnOptions.knowledge_base_ids``): a bound on what a
# request stores and what its run searches.
TURN_KNOWLEDGE_BASES_MAX = 100
# The files a prompt may attach (``TurnOptions.file_ids``), on the same ground: a bound on what a
# request stores, links and the run reads.
TURN_ATTACHMENTS_MAX = 100
# The bytes the files of one prompt hold together (``chat_files.size``): a bound on what one turn
# reads into the memory of the process that serves every client. Checked at admission on both
# paths (``attachment_bytes_refusal`` in app/services/agent.py). Its own value, not the size
# limit of a document (``MAX_UPLOAD_SIZE_MB``) nor that of one chat file (``MAX_UPLOAD_SIZE``
# in app/services/file_storage.py, which it holds at least once).
TURN_ATTACHMENTS_MAX_MB = 50
TURN_ATTACHMENTS_MAX_BYTES = TURN_ATTACHMENTS_MAX_MB * 1024 * 1024
# One client frame of the agent WebSocket (app/services/turn_channel.py), at most: a prompt of
# about a million characters with its options. A larger frame is refused before it is parsed.
TURN_FRAME_MAX_BYTES = 1024 * 1024
# The channel of the notification of an admitted turn; its payload is the turn id and nothing else.
TURN_NOTIFY_CHANNEL = "keelstone_turns"
# The advisory lock that serialises the admissions of one organization (prefix, then its id), and
# how long an admission waits for it before it fails, which refuses the turn.
ADMISSION_LOCK = "keelstone.turn_admission:"
ADMISSION_LOCK_TIMEOUT = "3s"


class WaitKind(StrEnum):
    """What a turn that is ``waiting_for_user`` waits for."""

    QUESTION = "question"
    APPROVAL = "approval"


class MessageStatus(StrEnum):
    """Whether a message is the whole answer. An incomplete message is the text of a turn that
    failed or was stopped: it is shown to the reader and is never sent to a model as history."""

    COMPLETE = "complete"
    INCOMPLETE = "incomplete"


# The lock order of every writer of a turn and its conversation: the turn first, then the
# conversation. The worker and the sweep lock the turn row, then store the answer, which updates
# the conversation; a request therefore calls ``admit_turn``, which locks the open turn of the
# conversation, before it stores the prompt, in the same transaction (``admit_prompt`` in
# app/services/turns.py). The other order deadlocks a request with the end of a turn. An
# admission waits for a turn that is ending for ``ADMISSION_LOCK_TIMEOUT`` at most: the row is
# held while the final event is written to Redis, so a Redis that stalls fails the admission
# with an error the client may retry.
#
# Deletions follow the same order (#137). A deleted conversation takes its turns with it
# (``ON DELETE CASCADE``), and the purge of an account changes the conversations it keeps, then
# takes the person from their turns: the conversation first, the turn second, which deadlocked
# with the end of a turn. Whatever deletes or changes conversations therefore locks their turns
# first, terminal ones included and in the order of their ids, through one statement
# (``TURN_LOCK_FUNCTION`` in app/db/tenancy.py): a conversation deleted by a request, by the
# deletion of an organization, by the purge of an account, with the last key of its lineage, as
# one nobody reads any more, and by the retention task; and a conversation that names an API key,
# before that key is deleted by anything, since it loses the name with the key
# (``KEY_TURN_LOCK_TRIGGER``). Terminal turns too, because their retention deletes a turn and
# then takes it from its messages, while a deleted conversation deletes its messages and then
# its turns. A deletion waits for a turn that is ending and holds nothing meanwhile. Not
# covered: a turn admitted and ended while a deletion is between the two locks, and the
# conversations deleted with their project, which have no durable turn. The deletion of an
# organization excludes that window, since it holds the organization's row, which a new turn
# references. The purge of an account excludes it only in the organizations the account still
# belongs to, whose rows it holds: not for its conversations and keys in an organization it left.

# The keys of a turn's event log (app/services/turn_events.py) expire as a whole this long after
# a wait or a terminal state (0006, Retention).
EVENTS_RETENTION_SECONDS = 15 * 60
# Added to the time budget in the safety expiry of a running segment (lease and sweep delays).
KEYS_EXPIRY_MARGIN_SECONDS = 120


def keys_lifetime_seconds(budget_seconds: float) -> int:
    """How long the keys of a running segment that may run ``budget_seconds`` live after a write:
    the expiry every write of the segment sets, until its final write sets
    ``EVENTS_RETENTION_SECONDS``. The one rule of the event log (``TurnEventWriter``) and of the
    turns whose keys may still exist (``turn_keys_alive_sql`` in app/db/tenancy.py), which with
    the whole time budget covers a turn whose final write failed."""
    return math.ceil(budget_seconds) + KEYS_EXPIRY_MARGIN_SECONDS + EVENTS_RETENTION_SECONDS
# The outbox event that removes the keys of turns from Redis once a deletion is committed
# (app/services/turn_deletion.py): written by the deletion of an organization and the purge of an
# account, and by the trigger of deleted turns (``TURN_KEYS_TRIGGER`` in app/db/tenancy.py).
TURN_KEYS_REMOVAL = "turns.remove_keys"
# The retention task deletes terminal turns this many at a time, each batch in a short
# transaction of its own: a backlog of any size never holds its locks for long.
TURN_RETENTION_BATCH = 1000

# The lease of a running turn, and how often its worker renews it (maintainer decision, 0006).
TURN_LEASE_SECONDS = 30
TURN_LEASE_RENEW_SECONDS = 10
# The poll of a turn worker, its fallback when no notification arrives (``LISTEN`` does not work
# behind PgBouncer in transaction mode), and how often it sweeps the expired turns.
TURN_POLL_SECONDS = 1.0
TURN_SWEEP_SECONDS = 5.0
# How often the turn worker tries again to listen, when the connection cannot be opened.
TURN_LISTEN_RETRY_SECONDS = 30.0
# How long a run that was cancelled (the time budget, a stop) may take to end before the worker
# ends the turn without it; an agent that ignores its cancellation is left behind, refused.
TURN_CANCEL_GRACE_SECONDS = 5.0
# The metrics of the turns (app/services/turn_metrics.py): the window of the recent ones (claims,
# segments, ends), and how long the gauges computed for one scrape serve the next ones.
TURN_METRICS_WINDOW_SECONDS = 300
TURN_METRICS_CACHE_SECONDS = 5.0
# The statement timeout of that read: a slow database or a lock ends it as unavailable before a
# usual scrape timeout (10 seconds).
TURN_METRICS_STATEMENT_TIMEOUT_MS = 2000
# How long the turn worker waits for Redis: beyond it a write is refused as unavailable, so a
# Redis that does not answer never holds the lock of a turn row.
TURN_REDIS_TIMEOUT_SECONDS = 5.0


# The metadata of every event of a turn, beside its sequence number (app/services/turn_events.py).
TURN_ID_METADATA_KEY = "turnId"
SEGMENT_METADATA_KEY = "segment"


def turn_metadata(turn_id: uuid.UUID, segment: int) -> dict[str, Any]:
    """What every event of a segment says of its turn (0006, Events)."""
    return {TURN_ID_METADATA_KEY: str(turn_id), SEGMENT_METADATA_KEY: segment}


def segment_run_id(turn_id: uuid.UUID, segment: int) -> str:
    """The AG-UI run of a segment of a turn: one run per segment, derived from the turn and the
    segment, so the run of the previous segment (``parentRunId``) needs no storage. A run id is
    an identifier, not a secret: whoever reads a turn may know it."""
    return str(uuid.uuid5(turn_id, f"segment:{segment}"))


def model_offered(model: str | None) -> bool:
    """Whether a turn may run ``model``: none named (``AI_MODEL``), or one the deployment offers
    (``AI_AVAILABLE_MODELS``, read at each call). The one rule of the options of a turn, for the
    WebSocket route (``turn_options_problem``), admission and the turn worker (``TurnOptions``):
    a client must not run, and make the deployment pay for, a model it does not offer."""
    return model is None or model in settings.AI_AVAILABLE_MODELS


class TurnOptions(BaseModel):
    """What a turn runs with, as ``agent_turn_data.options`` holds it. The one definition of its
    keys, for both sides: admission stores it (``usage_limits.admit_turn``) and the turn worker
    reads it; a key it does not name is ignored. ``model`` and ``thinking_effort`` are the names
    of the client's contract. ``knowledge_base_ids`` and ``language`` are the contract of the
    frameworks that move to the worker: nothing reads them until the first one does.
    ``file_ids`` are the chat files of the prompt (#156), sorted and without repeats: admission
    links them to the prompt (``admit_prompt``) and the agent reads them as the WebSocket path
    does (``multimodal_input`` in app/services/agent.py)."""

    model_config = ConfigDict(extra="ignore")

    model: str | None = None
    thinking_effort: ThinkingEffort | None = None
    # None: those of the conversation.
    knowledge_base_ids: list[uuid.UUID] | None = Field(default=None, max_length=TURN_KNOWLEDGE_BASES_MAX)
    language: str | None = None
    file_ids: list[uuid.UUID] = Field(default_factory=list, max_length=TURN_ATTACHMENTS_MAX)
    # The W3C trace context of the request that admitted the turn: its span continues that trace.
    trace_context: dict[str, str] = Field(default_factory=dict)

    @field_validator("model")
    @classmethod
    def _offered(cls, model: str | None) -> str | None:
        # Admission refuses such options, and the worker fails a turn stored with them.
        if not model_offered(model):
            raise ValueError("the deployment does not offer this model")
        return model

    @field_validator("file_ids")
    @classmethod
    def _as_set(cls, file_ids: list[uuid.UUID]) -> list[uuid.UUID]:
        # One order and no repeats: the same files are the same request (``request_hash``).
        return sorted(set(file_ids))


def request_hash(conversation_id: uuid.UUID, content: str, options: TurnOptions) -> str:
    """What an idempotency key is compared with (``agent_turns.request_hash``): the SHA-256 of
    what a request asks, the conversation, the prompt, the model, the thinking effort, the set
    of knowledge bases (sorted, without repeats) and the set of attached files (``file_ids``,
    sorted and without repeats by ``TurnOptions``). Not covered: the language and the trace context,
    which a resend of the same prompt may change (the interface switched to another language, a
    new trace with every request) and which do not change what is asked; the replay returns the
    turn already admitted, with the options it was admitted with. The same key with another
    request is ``idempotency_key_reused``."""
    asked = options.model_dump(mode="json", exclude={"language", "trace_context"})
    if options.knowledge_base_ids is not None:
        asked["knowledge_base_ids"] = sorted({str(base) for base in options.knowledge_base_ids})
    body = {"conversation_id": str(conversation_id), "content": content, "options": asked}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def sql_list(values: type[StrEnum] | frozenset[StrEnum]) -> str:
    """``values`` as the list of an SQL ``IN``, in a stable order."""
    return "(" + ", ".join(f"'{value}'" for value in sorted(values)) + ")"
