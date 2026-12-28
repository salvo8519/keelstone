# Data lifecycle: deleting an account or an organization

An account is deleted in two phases: a request, which takes effect at once, and a purge, which
removes the data after a grace period. The user and a platform administrator use the same path
(`app/services/account_deletion.py`), so the outcome does not depend on who asked.

An organization is deleted at once by its owner, with everything that belongs to it
([below](#deleting-an-organization)). The purge of an account deletes the organizations the user
is the last member of on the same path, so an organization's data goes with it whichever way it
goes.

## The request

`DELETE /api/v1/users/me` (the user) and `DELETE /api/v1/admin/users/{id}` or
`DELETE /api/v1/users/{id}` (a platform administrator) answer `202 Accepted` with the time of
the request and the time from which the purge runs. Whoever asks proves their own identity
again, with the rules of a change to their own account: the current password when the account
has one, otherwise a sign-in within the last 5 minutes; the attempts count against the same
limit per user. In one transaction:

- the account is deactivated and its session version is raised, so every session ends, on
  every device; the browser that asked is signed out;
- `deletion_requested_at` records the request;
- the pending invitations the user sent are deleted;
- a notice is written to the [transactional outbox](outbox.md) and sent to the address of the
  account: it states the date of the deletion and that an administrator can cancel it;
- an audit entry records who asked.

Either all of it is committed or none of it: the route never answers success unless the
deletion is scheduled. A second request returns the schedule in force.

The request is refused with `409 Conflict`, and the reason in `details.reason`:

| Reason | When | What to do |
| --- | --- | --- |
| `administrator` | The account is a platform administrator's | Remove the role first |
| `account_inactive` | The account is deactivated | Reactivate it first: a cancellation reactivates the account, and must not undo an administrator's deactivation |
| `ownership_transfer_required` | The user is the only owner of organizations with other members (`details.organizations`) | Transfer their ownership first |

During the grace period every way of signing in is refused with the reason
`deletion_scheduled`: password, sign-in link, single sign-on (the login page shows the reason),
and the renewal of a session. The API keys the user created are refused too. A deactivated
account that is not scheduled for deletion keeps the reason `account_disabled`.

A platform administrator cancels the request with `DELETE /api/v1/admin/users/{id}/deletion`
(the user list shows the scheduled state and offers the action): the account is active again,
its API keys work again and the user signs in as before. The cancellation is audited, and it is
the only way back: editing the account to make it active is refused (409, with the address of
the cancellation in `details.cancel`), and an account made active by other means is neither
signed in nor purged while the request stands. A cancellation is possible until the purge of
the account starts (`users.purge_started_at`, recorded and committed before the purge rewrites
anything): from then on it is refused (409, `purge_started`), so the account never comes back
with part of its audit history pseudonymised. The cancellation asks for no re-authentication:
it is the safe direction, and it is audited. Nobody can impersonate an account scheduled for
deletion (409).

## The purge

A scheduled job of the worker (every hour, on Taskiq, Celery and ARQ alike) purges the accounts
whose grace period has passed, in batches, each account in a transaction of its own. The audit
entries of the account are pseudonymised first, a page per transaction, so that a long history
never makes one transaction outlast the job: a run that runs out of time stops there, and the
next one continues where it stopped. The search of the entries about the account reads indexes
only (the actor, the target, and a GIN index on the strings of the details up to 256 bytes; a
longer value is matched over the details themselves), so its time follows the entries about the
account, not the size of the audit log. Migration `k0015_audit_subject_search` builds the indexes
without blocking the writing of audit entries. The search and the pseudonymisation compare
without case through the database's `lower()`, so they agree on every address; like any index on
`lower()`, the GIN index needs a `REINDEX` after an upgrade of the operating system's collation
library. A failure leaves the account whole (its audit entries
already pseudonymised stay so) and the next run tries again; an interrupted run (a crash, a
deploy) loses only the transaction in progress. The organizations of the account are locked at
the start of its transaction, so the purges of two members of one organization decide one after
the other who else owns it and whether anyone is left in it. The vectors of the deleted knowledge bases and documents
are deleted by the worker after the commit, through outbox events written in the purge's
transaction, and retried while the vector store does not answer: a rollback deletes no vector,
and a collection or document that a knowledge base or a document uses again by then is left
alone.
Avatar files are removed before the commit; removing them again is harmless.

An organization of which the user is still the only owner while it has other members (it
gained them during the grace period) passes to another member: one in force, active and not
scheduled for deletion first, then the oldest admin, member and viewer, in this order. The transfer is audited, with the user's pseudonym as actor.

The account's memberships then end on the path of every membership's end (a removal, leaving):
each project of the `pydantic_deep` answer the user owns in an organization that stays passes,
when someone else is in it, to that organization's oldest owner in force with an active account
(after the hand-over of the organization above), or without one to its successor (a member in
force and available first, then the oldest owner, admin, member, viewer) if that is at least a
member, audited under the user's pseudonym; the other
members' conversations in it stay. A project nobody else is in, or that nobody left can manage,
is deleted with its conversations, those of people removed from the project who are still in the organization
included, and its workspace removed by the worker. Clearing the accounts (`seed --clear`) ends
their memberships on the same path. The deletion of an account never deletes
a project by itself (`projects.owner_id` is `RESTRICT`).

| Data | What the purge does |
| --- | --- |
| The account, its memberships, preferences, slash commands, ratings | Deleted |
| Personal organization, and any organization of which the user is the only member | Deleted with all its data, as by its owner ([below](#deleting-an-organization)) |
| Private conversations | Deleted |
| Conversations shared with other members of an organization that stays | Kept without their author, shown as a deleted user (`author_deleted`); links the user made to them are removed |
| Files attached in the chat | Deleted; the messages stay without the attachment |
| Personal knowledge bases | Deleted with their documents and vectors |
| Knowledge bases and documents of organizations that stay | Kept |
| API keys created by the user | Deleted; the conversations of a key's integration (its lineage) stay with the keys of that lineage that remain, and are deleted with the last one |
| Invitations sent by the user | Pending ones deleted (at the request); the others kept without their inviter |
| Invitations received by the user | Pending ones deleted; the others kept, the address replaced by the user's pseudonym (also those accepted under an earlier address) |
| Organizations created by the user that stay | Kept without their creator |
| Projects the user owns in organizations that stay | Passed to the organization's successor when someone else is in them; deleted with their conversations otherwise |
| Audit log | Kept and pseudonymised (below) |
| Outbox events of the user | Deleted, finished and abandoned ones included, except the pending notice of the deletion, which is still sent |
| Avatar | Deleted |
| Bytes of deleted files and documents | Removed by the daily storage cleanup |
| Refresh tokens and counters in Redis | Expire by themselves; the raised session version already refuses them |

A conversation kept without its author has no user, like a conversation of an API key. It never
becomes one: the database rule that gives an API key the conversations of its lineage
(`conversation_access` in `app/db/tenancy.py`) excludes those whose author was deleted, and no
API key can create such a conversation. Only the members it was shared with
keep reading it. When the last of them is gone (purged in turn, left the organization, removed
from it, or gave the share up), the conversation is deleted in the same transaction.

The conversations of an API key belong to its lineage: the key that created them and every key
that replaced it by rotation. When the last key of a lineage is deleted, by the purge of its
creator or with its organization, its conversations would be reached by nobody: they are deleted
in the same transaction, with their messages (`KEY_LINEAGE_END_TRIGGER`). Keeping data no one can
read would only lengthen its retention. A revoked or expired key is not deleted: once no key of a
lineage can be used (every one revoked or expired), its conversations are kept for
`INTEGRATION_CONVERSATION_RETENTION_DAYS` from the end of its last key, then the daily retention task
deletes them ([below](#retention)).

## Deleting an organization {#deleting-an-organization}

`DELETE /api/v1/orgs/{id}` deletes a team organization at once and for good, and answers
`204 No Content` only once its row is gone. Only an owner may delete it, and the owner proves
their identity again, with the rules of the deletion of an account: the current password in the
body (`{"current_password": ...}`) when the account has one, otherwise a sign-in within the last
5 minutes. A session alone (a stolen cookie, an unlocked computer) is not enough, and neither is
an administrator's impersonation of the owner: it carries no sign-in time of the owner. The
attempts count against the same limit per user as every re-authentication (`reauth`). The
request is refused, and nothing is deleted:

| Answer | When |
| --- | --- |
| `400 Bad Request` | The current password is missing or wrong; or the organization is a personal one, which goes with its account |
| `401 Unauthorized` | The owner's account was deactivated or scheduled for deletion meanwhile (`details.reason`) |
| `403 Forbidden` | The user is a member, but not an owner; or an account without a password signed in more than 5 minutes ago (`recent_sign_in_required`: sign in again) |
| `404 Not Found` | The organization does not exist, or the user is not a member of it |
| `429 Too Many Requests` | Too many re-authentication attempts |

The deletion runs in one declared system session (`app/services/organization_deletion.py`), in
a fixed order, and is committed whole or not at all. Row level security cannot do this in the
request's session: once the memberships are gone it hides the organization from the request.
A user who is not a member is refused before any lock, so they cannot make the organization
wait. The locks follow the order of the purge of an account: the owner's account first (a purge or a
deactivation in progress is waited for, and refuses the deletion), then the organization (a
purge of one of its members waits; a conversation being created in it is either deleted with it
or refused), then the owner's membership (a change of role in progress is waited for and seen).
Every change of membership (leaving, removing a member, changing a role, transferring the
ownership) locks the organization before the membership rows too, so it and the deletion never
wait for each other in a cycle.

| Data | What the deletion does |
| --- | --- |
| Conversations of the organization | Deleted, with their messages, shares and attachments: those of every member, private or shared, those of former members, those of its API keys and those kept after a member's deletion |
| Knowledge bases of the organization, and its documents outside a knowledge base | Deleted; their vectors are deleted by the worker after the commit, through the [outbox](outbox.md): each document's vectors, and the collection of each knowledge base unless a document outside any knowledge base still uses it |
| Personal knowledge bases of members | Kept: they belong to the member, whatever organization was active when they were created |
| Memberships, invitations, API keys, integrations | Deleted |
| Files of the organization (stored objects) | Deleted; the bytes are removed by the daily storage cleanup |
| Avatar | Deleted by the worker after the commit, through the outbox, and retried while the storage fails; a deletion that fails keeps it |
| Projects of the organization (`pydantic_deep` answer) | Deleted with their conversations; their workspaces (container and volume) are removed by the worker after the commit, through the outbox |
| Audit log | Kept; one more entry (`organization.deleted`) records who deleted the organization and its name |

The rule is the one of the purge of an account: what belongs to an organization goes with it.
A member's conversation lives in an organization (the conversation list is the active
organization's), so it goes with the organization even when its author stays: the private
conversations of the members inside the organization are deleted with it. Conversations,
knowledge bases and documents reference their organization with `ON DELETE SET NULL`; deleting
the row alone would leave them without an organization, readable by nobody and kept with no
limit. The deletion is checked: if the row is not deleted, the transaction fails and nothing is
committed.

## Pseudonyms

The audit log is kept, so that the trail of what happened stays verifiable. The user is
replaced with one pseudonym per person: a UUID derived with HMAC-SHA256 from the account id under
`AUDIT_PSEUDONYM_KEY`. The same person always gets the same pseudonym, so their entries stay
linked to each other; without the key the pseudonym cannot be traced back to the account.

- In every entry, the user as actor or as target, and every value of the details that is the
  user's id or address, become the pseudonym. Values are compared whole, the address without
  case: another person's address that contains the user's is left as it is.
- In the entries about the user (as actor or target), the values of the personal keys of the
  details (`full_name`, `email`, `target_email`, `new_email`, `previous_email`) become the
  pseudonym whatever they are: no history of the addresses of an account is kept, so an
  earlier address is found by its key.
- The IP address of the user's own actions is removed. The address of an administrator acting
  on the user, or acting as the user through an impersonation, is kept.

Free text that quotes an address is not rewritten; the application does not write any.

`AUDIT_PSEUDONYM_KEY` is a deployed secret like `SECRET_KEY`: required in staging and
production, at least 32 characters. Do not rotate it: a new key gives the same person a new
pseudonym, and the entries before and after the change no longer link.

## Settings and operations

| Setting | Default | Meaning |
| --- | --- | --- |
| `ACCOUNT_DELETION_GRACE_DAYS` | `30` | Days between the request and the purge (0 to 365) |
| `AUDIT_PSEUDONYM_KEY` | stand-in, refused when deployed | Key of the pseudonyms |

With `ACCOUNT_DELETION_GRACE_DAYS=0` the request asks the worker for the purge as soon as it is
committed (best effort); when the broker cannot take the job, the hourly schedule purges the
account. The notice is still sent: the purge keeps the pending notice of the deletion.

The purge needs a running worker and its scheduler (`make dev` starts them). The log names a
purged account by its pseudonym only (`account_purged`).

## Retention of token usage and sessions {#retention}

Every table that grows with use has a retention setting and a daily task that enforces it
(`retention_task`, 04:15 on the scheduler of the task backend).

Token usage records one row per model call of an agent turn in `usage_events`: the organization,
the user (or API key), the conversation, the turn, the provider, the model and the input,
output and cached tokens the provider reported. No prompt, answer or document is stored. The
table is partitioned by month (UTC); the task creates the partition of the next month ahead of
time and drops a partition once its whole month is older than `USAGE_RETENTION_MONTHS`, so an
event is kept at least that long and less than a month longer. `usage_daily` holds the totals
per organization, day, provider and model; the task deletes the days older than the retention.
Usage is counted for the company: the organization the chat connection acts in (named with
`?organization_id=` on the agent WebSocket, the user's personal organization otherwise), with
the user on every row, and the administrator in `actor_user_id` when an administrator
impersonates the user. Organizations are kept apart like the companies of an ERP: a
conversation belongs to one organization and is continued only from it. A new conversation is
created in the active organization, and a conversation from before organizations is pinned to it
by its first turn. A conversation of another organization is refused before the model runs: when
the user may continue it there, the error (`conversation_in_other_organization`) names that
organization so that the client can switch; otherwise it is the error of a conversation that does
not exist (`conversation_not_available`). A conversation shared for editing with a member of
another organization cannot be continued from that other organization.
A call is written as soon as it ends. A call the provider reported no counts for, or that the
user stopped while it streamed, is recorded with tokens estimated from what was sent and
received (four characters per token, a constant per attachment by kind, the instructions and the
definitions of the tools) and marked `estimated`; `usage_daily` counts these calls in
`estimated_calls`. A turn whose conversation could not be saved does not run the model, so no
usage goes unrecorded. Measured are the model calls of the agent's chat turns, with their
subagents and the summaries of their history, and every embedding call. An embedding inside a
turn (a search by the agent) is the turn's usage. Outside a turn it is the usage of the
organization the work is done for, with no turn: the ingestion and the sync of a knowledge base
are paid by the organization of the knowledge base (a personal one by the personal
organization), whoever starts them, the command line and the local sync included, and a search
request by the organization the request acts in. Embedding tokens count toward the monthly
budget and its warnings; they start no turn, so the daily turns are not affected. Once the
budget in force is used up, a search request and a new upload, retry or sync of a knowledge base
of that organization are refused with `429` and the code `BUDGET_EXHAUSTED`, with when the
budget renews (`resets_at`), and the scheduler starts none of its syncs; an ingestion queued
before finishes, a sync already running stops before its next file (`sync_budget_exhausted` on
its sync log) and the next sync takes the remaining files (a file already indexed with the same
content is not embedded again, as in every sync in the `new_only` mode), and a search by the
agent follows the rules of its turn. Searches of a person are
limited per organization (`rag_search`). OpenAI, OpenRouter and Voyage AI report the tokens of
each call; the Gemini API, a compatible server that sends no usage and a count of zero for a
text are estimated from the characters sent and marked `estimated`. An embedding with no
organization to charge is refused before the provider is called and logged
(`usage_unattributed_call`, `usage_unattributed_work`). Only the knowledge bases of the
application (scope `app`) and commands without an organization's knowledge base as target (a
search or an evaluation over every tenant) are the platform's own work: their embeddings run
and are no organization's usage. A usage write that fails is logged as `usage_record_failed`
and the usage is lost: alert on it. A default partition keeps the rows of a month whose partition is missing (the
scheduler was down); the task moves them to their month and logs `usage_default_partition_rows`,
and the readiness probe reports the months of partitions ready ahead (`usage_partitions`). Each
statement of the task waits at most two seconds for a lock and is retried at the next run, so it
never holds up the recording of usage. One run at a time holds a lease row (`retention_runs`),
which works behind a connection pooler in transaction mode; the lease of a run that died ends
after an hour. The readiness probe reports the retention (`retention`, not critical): the months
of usage past the retention still present and the steps of the last run that failed, each also
logged as `retention_step_failed`.
Usage is written by the platform only and read by the owners and admins of its organization.
When a user, an API key or a conversation is deleted, its usage stays without that identifier;
when an organization is deleted, its usage goes with it.

Owners and admins read the usage of the active organization on the Usage screen and at
`GET /api/v1/usage/summary`, `/usage/days`, `/usage/users` and `/usage/conversations`: the totals
of a period of days (UTC, both included; the last 30 days by default, a year at most, ending no
later than tomorrow and starting no earlier than the oldest day the retention keeps) and, one
page of at most 50 rows at a time, their breakdown per day and model, per person or API key and
per conversation, the largest first. Every row shows apart the calls whose tokens were estimated
(`estimated_calls`). A person is named, with their e-mail address, only while a member of the
organization: a former member is shown by identifier. A conversation is named only when the
reader may open it; otherwise its usage is shown without its title (the platform administration
sees every title). Members, viewers, suspended
members, other organizations and API keys read nothing. The platform administration reads any
organization at `/api/v1/admin/usage/{organization_id}/...`.

The session registry keeps an ended session (signed out, revoked, expired or idle past its
lifetime) for `SESSION_RETENTION_DAYS` after its end, then the task deletes it. The same task
deletes the conversations of an API key lineage none of whose keys could be used for
`INTEGRATION_CONVERSATION_RETENTION_DAYS`.

An agent turn holds no content once it has ended: its options, questions and stored state are
deleted when it completes, fails or is cancelled, and its answer is a message of the
conversation. The row that is left (status, error code, times) is kept for
`AGENT_TURN_RETENTION_DAYS` after the end of the turn, then the task deletes it; the messages
stay. A turn is deleted earlier with its conversation. Deleting an organization or purging an
account cancels its turns that have not ended, in the same transaction: the turns of a purged
account on a conversation that is kept stay without the person, as its messages do. The events
of a turn that clients read live are in Redis and expire 15 minutes after the turn ends or waits
for the user; after a deletion the worker removes them at once, through the outbox
(`turns.remove_keys`). The keys of an organization are found with `SCAN` by its prefix: on a
Redis Cluster a scan reads one node, so the client of the worker must be a cluster client;
until then the keys of a deleted organization on the other nodes go when they expire.

| Setting | Default | Meaning |
| --- | --- | --- |
| `USAGE_RETENTION_MONTHS` | `13` | Months token usage is kept (1 to 120) |
| `SESSION_RETENTION_DAYS` | `30` | Days an ended session is kept (1 to 3650) |
| `INTEGRATION_CONVERSATION_RETENTION_DAYS` | `30` | Days the conversations of an API key lineage are kept once none of its keys can be used (1 to 3650) |
| `AGENT_TURN_RETENTION_DAYS` | `30` | Days an ended agent turn is kept; its messages stay (1 to 3650) |

## Budgets and quotas {#budgets}

Each organization has a monthly token budget for its agent turns (input and output tokens, cached
tokens included in the input) and a number of turns each person may start per day in it, so that
one person cannot spend the budget of everyone. Its owners and admins set both on the Usage
screen and at `GET` and `PUT /api/v1/usage/limits` (audited as `usage.limits_changed`); an empty
value is the platform default (`USAGE_MONTHLY_BUDGET`, `USAGE_DAILY_TURNS_PER_USER`). They may
raise either above the default up to the cap the platform operator sets
(`USAGE_MONTHLY_BUDGET_CAP`, `USAGE_DAILY_TURNS_PER_USER_CAP`; without one, the technical maximum):
a higher value is refused with 422, the answer of `GET /usage/limits` gives the cap as the largest
value accepted, and a value stored before the cap was lowered is held to the cap. The technical
bounds are checked by the API and by the database. Months and days are calendar months and days in UTC.

The answer of `GET /usage/limits` gives the tokens the month has used, the share of the budget,
the highest warning threshold reached and when the budget renews (`budget_resets_at`): the Usage
screen warns from 80% and at 100%, and shows that moment in the reader's time zone. At 100%, a
new turn is refused before the model runs, with the code `budget_exhausted`, and leaves no
conversation, prompt or turn start; it starts again as soon as an owner or admin raises the budget. A person who
has started the turns allowed today gets `turn_quota_exhausted`, and so does an API key whose
lineage (the key and those that replace it by rotation) has started `USAGE_DAILY_TURNS_PER_LINEAGE`
turns today. Both refusals carry `resets_at`,
the moment the limit renews in ISO 8601 (UTC), for the client to show in local time, and their
message names that moment in UTC. A turn already running when the budget is reached finishes,
and its answers to the agent's questions and its resumes after an approval are not refused.

The quota counts turns as they start. The admission is the last step before the turn's
conversation and prompt are committed, and it is one rule in one place: the database function
`app_security.admit_turn` (decision record 0006), called in the transaction of the request, which
records each admitted turn in `turn_starts`. The prompt and the turn start are therefore committed
together or not at all. The function takes no principal: it reads the person or the API key
lineage and the organization from the transaction, and it holds a lock per organization, so
turns started at once are counted one after the other and the quota is never exceeded. A turn
that waits more than three seconds for that lock, or whose check cannot run, is refused with
`turn_failed`. A turn resumed after an approval is the same turn and is not counted again. The
budget can still be exceeded by the model calls in flight: it counts the tokens of calls already
recorded, each written when its call ends, so a turn started while the calls of earlier turns
are still running is admitted on the tokens recorded so far.

A durable turn (one queued for the turn worker, decision record 0006) is admitted by the same
function with three more rules: an idempotency key returns the turn it created for 24 hours and
is refused with another request (`idempotency_key_reused`); a conversation runs one turn at a
time (`turn_in_progress`), except that a new prompt replaces the same principal's own unanswered
question; and more queued turns than `AGENT_TURN_QUEUE_PER_ORGANIZATION` refuse the turn with
429, more than `AGENT_TURN_QUEUE_PLATFORM` with 503, both with `Retry-After` of 10 seconds
(`QUEUE_RETRY_AFTER_SECONDS` in `app/services/usage_limits.py`). The platform threshold is
approximate: organizations that admit at the same instant may exceed it by their number. The turns of the agent WebSocket
are bound to their connection until they move to the turn worker: they pass the budget and the
quota and have no queue. A turn is admitted for a person or for an API key that holds `agent:run`;
a lineage counts only while one of its keys is usable (not revoked, not expired, with
`agent:run`), and a workload credential has no lineage to count and is refused; none runs a
turn today. The month and the day of the limits are those of the database clock, in UTC. Turn starts are written by the platform only, read by the owners
and admins of the organization, and deleted with token usage after `USAGE_RETENTION_MONTHS`.

### Budget warnings

`organization_creations` records that a person created an organization, and when, for the daily
limit of new organizations; it is kept when the organization is deleted, written in the
transaction that creates it, never read by the application login, and deleted by the daily
retention task two days after the creation.

When the tokens of the month reach 80% and 100% of the budget in force, the active owners and
admins in force of the organization whose address is verified receive an e-mail. After each model call is written, the
platform compares the month's tokens with the budget in force and records the highest threshold
reached, with that budget, in `budget_warnings` (one row per organization and month) in the
transaction that queues the e-mails in the outbox. For the same budget the record is raised only
to a higher threshold, so each threshold is told once per organization and month: calls that end
at once in several workers queue each warning once, and a warning is not queued again once the
outbox has removed it. A call that takes the month from below 80% to 100% sends the 100% warning
only.

When the budget in force changes (an owner or admin changed it, or the platform operator changed
the default or the cap), the platform computes the threshold reached under the new budget. If it is
higher than the threshold already told for the month, it is told; otherwise the new budget and
that threshold are recorded silently, and only a threshold crossed upward under the new budget is
told later. A budget raised and used up again in the same month therefore sends a new 80% warning
and then a new 100% one, a budget lowered below the month's usage tells what is newly reached, and
changing the budget without crossing a threshold sends nothing. A change made on the Usage screen
or at `PUT /usage/limits` is checked once the request is over; a change of the platform settings
is checked at the next model call, or at the first turn the budget refuses. A check that changes
nothing costs one statement. A check that fails is logged as `budget_warning_failed` and does not
fail the call, the turn or the request; the next check tries again.

Each e-mail is checked again when it is sent: it goes only to an owner or admin who is still
in force with an active account and a verified address (not suspended, removed or demoted; anyone
may register an address, so a notice about an organization goes only to one its holder proved), only within the month it is
about, and only while the budget in force is the one it states and the threshold is still
reached; otherwise it is discarded, and a changed budget is evaluated afresh as above. It states
the organization, the threshold, the budget and when it renews in UTC, with a link to the Usage
screen, and no other usage figure. It is written in the recipient's language, or the
organization's default language when the recipient has not chosen one. Warnings are written by
the platform only, read by the owners and admins of the organization, and deleted with token
usage after `USAGE_RETENTION_MONTHS`.

Members, viewers and API keys are not warned before the budget is used up: they read no usage,
and the generated frontend has no chat screen yet to show it. They learn of the limit from the
refusal `budget_exhausted`, which names when the budget renews.

| Setting | Default | Meaning |
| --- | --- | --- |
| `USAGE_MONTHLY_BUDGET` | `10000000` | Monthly token budget of an organization that has not set its own (1 to 1000000000000) |
| `USAGE_DAILY_TURNS_PER_USER` | `200` | Agent turns per person per day in an organization that has not set its own quota (1 to 100000) |
| `USAGE_MONTHLY_BUDGET_CAP` | `1000000000000` | Largest monthly budget an organization may set (from the default to 1000000000000) |
| `USAGE_DAILY_TURNS_PER_USER_CAP` | `100000` | Largest daily turns per person an organization may set (from the default to 100000) |
| `USAGE_DAILY_TURNS_PER_LINEAGE` | `200` | Agent turns the lineage of an API key may start per day in its organization (1 to 100000) |
| `AGENT_TURN_QUEUE_PER_ORGANIZATION` | `20` | Queued turns of one organization at which a new durable turn is refused with 429 |
| `AGENT_TURN_QUEUE_PLATFORM` | `200` | Queued turns of the platform at which a new durable turn is refused with 503 |
