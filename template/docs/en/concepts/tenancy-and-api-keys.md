# Tenancy and API keys

Keelstone projects serve several organizations from one deployment. This page explains how
their data is kept apart and how other systems get access.

## Organizations and the active organization

Each user has a personal organization and can belong to others, with a role: owner, admin,
member or viewer. The frontend lets the user choose the active organization; every request
carries it in the `X-Organization-Id` header, and the backend checks the membership before
using it. A request that names none acts in the user's personal organization: every request acts
in exactly one organization.

| Role | In the organization |
| --- | --- |
| Owner | Everything an administrator does, and grants or transfers the owner role. |
| Admin | Manages members and viewers, invitations and API keys, and works as a member. |
| Member | Starts conversations and chats with the agent, creates projects, and changes the organization's knowledge bases. |
| Viewer | Read only everywhere: reads what is shared with them and the organization's knowledge bases, and writes nothing. The agent chat refuses a viewer on the handshake (close code `4003`) and at every turn; creating a conversation, a message, a rating, a share or a link, or uploading a file answers `403` with the code `READ_ONLY`, also in a conversation they wrote before; the database refuses the same writes. A viewer does not rename, archive or delete their own conversations either: the erasure of their personal data goes through the deletion of their account. |

The database separates tenants by membership and by the active organization: a user's
requests read the rows of the active organization, as a member in force, and their personal
resources only while the active organization is their personal one (see below). A transaction
that binds no organization reads neither. The active
organization also decides where new data goes and what the screens list. API keys act for their
one organization only.

## Organization segregation

Organizations are kept apart as companies are in an ERP: nothing is shared across
organizations, a user who belongs to two organizations is a separate member in each, and the
organization always pays for what is done in it. Decision record 0003 of the Keelstone project
names this principle "organization segregation". It has these consequences:

- A conversation of an organization is read and written only by active members of that
  organization, and only while the request acts in it (its active organization). Its author
  included: a member of organizations A and B does not read a conversation of A while acting
  in B, and a suspended or removed member reads none of A's conversations. Row level security
  enforces it, for the conversation and for its messages, tool calls and ratings.
- A conversation is shared only with an active member of its organization. A share with a user
  who is not one grants nothing, and is refused when it is created. Every conversation belongs
  to an organization.
- `GET /api/v1/conversations/shared-with-me` lists the conversations shared with the user in
  the active organization only. The chat WebSocket acts in the organization named when it is
  opened (`organization_id` on the handshake), and creates its conversations there. A handshake
  naming an organization where the user is not a member is closed with code 4004
  (`Organization not available`), one where the user's access is suspended with code 4005
  (`Membership suspended`). A member removed or suspended after the handshake runs no further
  turn in it (`organization_not_available`, `membership_suspended`), and neither does a turn
  paused on a question of the agent or on a pending action, when the client answers or resumes
  it; an ended session closes the connection at that point too.
- Personal resources live in the user's personal organization and are reached only while the
  request acts in it: personal knowledge bases (their documents, sync sources and vectors
  included), personal stored objects and the chat files uploaded there. Acting in another
  organization, the user sees none of them, so they are no bridge between organizations. A
  personal knowledge base is created in the personal organization only (`400` elsewhere).
- An organization's knowledge bases, documents, sync sources and stored objects are reached by
  its members in force while it is the active organization, and by its API keys.
- A chat file (`POST /api/v1/files/upload`) is uploaded in the active organization: its content
  is stored as an object of that organization, or as a personal object in the personal
  organization, and until it is attached to a message it is read there only.
- A file attached to a message belongs where the message is: it is read through the message
  only, so a member suspended or removed from the organization, its uploader included, no longer
  reads it. The uploader of a personal file attached before this rule still reads its content
  with the message.
- A file stays with the message it is attached to. Its uploader links it only while it is
  attached to no message, and only to a message of a conversation they may write; an attached
  file is neither moved, nor detached, nor deleted by them, and goes with its message. To reuse
  it, the user uploads it again.
- A project of the `pydantic_deep` answer belongs to the organization it is created in. Its
  owner and its project members reach it there only, as members in force of that organization,
  and only members of that organization become project members (`400` otherwise). A project role
  never exceeds the organization role: a viewer of the organization creates no project and is at
  most a viewer of every project, its own included (read only: no chat with the agent, no change,
  no new member; `403`). When a membership ends (a removal, leaving, an account's purge), the
  member leaves the organization's projects, and each project they owned passes, if someone else
  is in it, to the organization's oldest owner in force with an active account (someone who can
  manage it), or without one to the organization's successor if that is at least a member;
  otherwise (nobody else in it, or nobody left who can manage it) it is deleted with its
  conversations, including those of people removed from the project who are still in the
  organization. Being added back
  brings nothing back, a suspension keeps everything, and two exits of one organization decide
  one after the other. A conversation of a project follows the project role (read only for a
  viewer, nothing without a role, the author included): it is continued only in the project
  chat, which acts in the organization named on its handshake, continues only a conversation of
  that project and checks the role at every turn, so a member made viewer or removed while the
  chat is open gets the next turn refused before the agent runs and nothing is charged. The API
  answers `403` to a viewer's change and `404` to someone without a role, an unknown project or
  a project of another organization, also when a conversation is created in a project. A share
  or a public link of a project conversation works only while its creator has a role in the
  project: leaving the project, or handing it over, deletes those they created, and the member
  who takes a project over keeps theirs. A
  project's container and volume are named after its id (`pd-<id>`, `pd-vol-<id>`), never
  chosen by a client.
- A personal organization is created by the system, one per user; nobody makes an organization
  personal, or changes whose it is.
- A public link of a conversation works only while its creator is an active member of the
  conversation's organization: a suspension stops it, a resumption brings it back. Creating and
  revoking a link are audited (`conversation.link.created`, `conversation.link.revoked`), with
  the actor, the organization and the address of the request. Owners and administrators list
  the organization's links, a page at a time (`GET /api/v1/orgs/{org_id}/links`, with the conversation's title
  and the creator, never the messages) and revoke any of them
  (`DELETE /api/v1/orgs/{org_id}/links/{id}`), also from the organizations screen.
- The token of a public link is shown once, to its creator, in the answer that creates it
  (`share_token`). The database keeps only its keyed hash (HMAC-SHA256 under `SECRET_KEY`, the
  scheme of API keys), so a copy of the table, a backup or a replica opens no link; the list of
  shares and the page of a link never return it. Migration `k0027` hashes the tokens of existing
  links in place, so links already shared keep working; its downgrade deletes the public links,
  which must then be created again. Rotating `SECRET_KEY` invalidates every public link.
  Run the upgrade with the `SECRET_KEY` of the deployment: under another key the existing links
  stop working. The migration logs how many tokens it converted.
- When a membership ends, by any path (a removal, leaving, the deletion of an account), the
  shares with that user and the public links they created in the organization are deleted by
  the database in the same transaction; a share being created at that moment holds the
  organization and then the membership it names, in the order a removal and a deletion take
  them, so the end waits for it and deletes it too. Should two changes still wait for each other,
  the database stops one and the API answers `409` with the code `DATABASE_CONFLICT`, to retry. A suspension keeps them:
  they grant again when it is lifted.
- An organization is not deleted, nor left without members, as a side effect: its last member
  cannot leave (`400`, code `ORGANIZATION_LAST_MEMBER`) and transfers ownership or deletes the
  organization explicitly. Its creator sees it and becomes its first owner only while it never
  had a member: a creator removed later can neither read it nor add itself back.

**Upgrading to the rule of personal resources moves no data between organizations.** The
migration that introduced it (`k0023`) assigns each existing personal knowledge base, with its
documents and the sync sources that feed it, to its owner's personal organization, where they
were created or not, and each conversation without an organization to its author's personal
organization: every conversation now belongs to one. Kept conversations of deleted authors
without an organization have no reader and go by the rule below; should another conversation
without an organization remain, the upgrade stops and names their number. Chat files uploaded
before it stay personal.

**Upgrading to this rule is irreversible for some rows.** The migration that introduced it
(`k0021`) deletes the shares and public links that already crossed an organization, and then the
conversations kept after their author's deletion that are left without any reader
(`drop_unread_kept_conversations`). A downgrade does not restore them: back the database up
before upgrading.

## Suspending a member

A session gives access to every organization of its user, and the client chooses the
organization a session starts in, so an organization's owners and administrators do not end
their members' sessions. They suspend a member's access to their own organization instead:
`POST /api/v1/orgs/{org_id}/members/{user_id}/suspend`, and `.../resume` to give it back. The
members screen offers both to whoever may use them.

- The refusal is immediate: every request with that organization active answers `403` with the
  code `MEMBERSHIP_SUSPENDED`, row level security grants a suspended membership no row of the
  organization, so the next turn of an open chat in a conversation of that organization finds
  no conversation, and a stream of ingestion events of that organization ends within 30 seconds
  (`STREAM_ACCESS_RECHECK_SECONDS`). The frontend keeps the user signed in.
- The member's other organizations, personal one included, and their sessions are untouched.
- The roles are those of removing a member: an owner suspends any member, an administrator
  members and viewers; nobody suspends themselves; a suspended owner does not count as an owner,
  so the last owner in force cannot be suspended or removed, and ownership is not transferred
  to a suspended member.
- Every suspension and resumption is audited (`member.suspended`, `member.resumed`) with its
  actor, the member, the organization and the address of the request. A suspended member may
  still leave the organization.
- API keys belong to the organization, not to the member who created them: they stay active
  when their creator is suspended or removed, so that the systems they serve keep working. The
  answers of a suspension and of a removal list the keys the member created that still
  authenticate (`api_keys`), and the members screen shows them, for owners and administrators,
  with the action that revokes each.

## Isolation in the database

The database enforces the separation itself, so a forgotten filter in the code cannot leak
another tenant's rows.

**Two logins.** `POSTGRES_USER` owns the tables and runs the migrations. Requests use a second
login, `POSTGRES_APP_USER`, created by the migrations: it does not own the tables, cannot bypass
row level security and acts through a restricted role.

**Who acts, in every transaction.** Authentication states the principal of the request, and
every transaction of the application login writes it into transaction-local settings:

| Principal | Set by | Sees |
| --- | --- | --- |
| User | a JWT or a session | their own rows, their organizations' rows, the people they share an organization with |
| Organization | the active organization, after the membership check | where new data is written, and the only organization whose rows the request reaches; personal resources only when it is the user's personal organization |
| Service | an API key | its organization's data, not members' private conversations; it cannot manage keys |
| None | no authentication | nothing: the policies fail closed |

**Policies per table and command.** Highlights:

- a conversation is private to its author unless shared, with active members of its
  organization only, and is reached in its organization only; owners and administrators of an
  organization see aggregates (tool usage, ratings), never members' chats; a viewer writes in
  no conversation, whatever a share grants;
- roles are checked in the database too: only owners and administrators manage API keys,
  members and invitations; an administrator manages members and viewers only, the owner role
  is granted by an owner, and an organization's creator becomes its owner once; a suspended
  membership counts for nothing;
- viewers read an organization's knowledge bases, documents and sync sources; owners,
  administrators and members change them. A document is written only with a knowledge base
  the user may write, in that knowledge base's collection, whatever organization the row
  names;
- the documents and sync sources of a knowledge base are read with the knowledge base, not with
  the organization stored on the row: those of a personal knowledge base stay with its owner,
  even though an upload records the active organization. A sync source feeds only a knowledge
  base its author may write;
- what a row grants cannot be rewritten by the application login: column privileges keep a
  user's role and administrator flag, a conversation's author, organization and public demo
  flag, and the author of a share, as they were created. Nor can a row be created with what
  only the system grants: a conversation is not created as a public demo, a knowledge base as a
  default, a stored object as a storage migration in progress;
- tables are opened to the application login one by one, with their policies: a table created
  later by a migration stays closed until a migration segregates it. The pgvector store creates
  the table of each collection with its policy (see Knowledge bases and vectors). Only the owner
  login creates objects in the schema: CREATE on it is revoked from every other role, without
  relying on the default of PostgreSQL 15;
- the audit log is append-only for the application: an entry names its own actor and cannot
  be read, changed or deleted by it.

**System sessions.** Work that has no user yet or spans tenants uses the owner login through
`system_session(reason)`, and every use is logged with its reason on the `app.db.system`
logger: sign-in, registration and token lookups, the platform administration (after the admin
check, naming the admin), the command line and background workers. Workers act across
organizations by design, so their code filters explicitly.

**Tests.** The policies are listed in `app/db/tenancy.py`. A test fails when a table is neither
covered by a policy nor closed with a reason, so a new table cannot be forgotten. Attack tests
run against a real PostgreSQL with the application login: no principal, another user, another
organization, a member against an owner's data, forged writes and an API key.

**Limits.** The principal is set by the application on its own connection. SQL injected into
the application login could change those settings and act as someone else; the defence is the
one the code already follows (SQLAlchemy with bound parameters, no SQL built from input). A
context signed by the application and verified in the database would remove this limit and is
a possible future step.

## Knowledge bases and vectors

A knowledge base is personal (its owner only, in their personal organization), of an
organization (its members, in that organization) or of the application (every user). Who reads a knowledge base is not who changes it: a personal one is
changed by its owner, an organization's by its owners, administrators and members, and the
application's by platform administrators only, through the system session, because every
tenant reads it. A collection belongs to one knowledge base (a unique index), and the columns
that decide its tenant (scope, organization, owner, collection) cannot be changed by the
application login.

A search passes two barriers:

1. **Which collections.** A search reaches only the collections of the knowledge bases the user
   can see in the active organization; any other name is answered as not found. The agent
   resolves its collections on the server from the conversation, never from the model or the
   client, and drops an organization the user no longer belongs to.
2. **Which vectors.** Every vector carries the tenant of its knowledge base (`user:<id>`,
   `org:<id>` or `app`), and every search states the tenants of its reader (`user:<id>` only in
   the reader's personal organization): a filter in
   Qdrant (a tenant index, Qdrant's multitenancy pattern), a `WHERE` clause in pgvector. A
   search without a reader returns nothing. Only the command line, for administration, may
   search every tenant.

Qdrant has no row level security, so these two barriers are all it has. With pgvector the
database is the boundary, as it is for every other read of tenant data:

- every collection is a table (`vectors_<collection>`) that the owner login creates with row
  level security and one policy: the application login reads a vector only if its tenant is one
  the acting principal may read, by the rule of the knowledge bases (a personal one in its
  owner's personal organization, an organization's to its members in force and to its keys with
  `knowledge:read`, the application's to every authenticated principal). It writes no vector.
  The store checks the policy of the table in every creation, so a collection deleted and
  created again by another process gets it again; a table named like a collection that the
  owner login does not own is refused, never opened;
- a search by a request or by an agent turn reads through the application login, with the
  principal of the request or of the turn's segment. A filter forged or forgotten by the
  application does not widen it, and an agent whose segment has ended reads nothing;
- ingestion and deletion run in workers and system work with the owner login, after the
  application has checked the right to write the knowledge base;
- three reads stay on the owner login by design, and are not searches of a tenant: the command
  line (every tenant, nobody acting), the platform administration's routes under `/rag`
  (collection statistics and document lists, after the administrator check), and the list of
  collections (the names of the tables only, no vector), which the agent reads in every turn
  that searches all its collections;
- a migration puts the collections created before this rule under the same policy.

Deleting a document removes its vectors, and deleting a knowledge base removes its documents
and its collection: deleted content is no longer retrievable. A document deleted while it is
being ingested has no vectors yet; the worker removes the vectors it wrote when it finds the
document gone. Local sync
(`POST /rag/sync/local`) reads only inside `RAG_LOCAL_SYNC_ROOT` and feeds only the
application's knowledge bases; without that setting it is refused in staging and production.

## API keys

An organization can create keys for other systems. Owners and administrators manage them on
the API keys page or at `/api/v1/api-keys`.

| Property | How it works |
| --- | --- |
| Format | `key_` and 12 characters (the prefix, shown in the interface) followed by a secret |
| Storage | Only an HMAC of the secret with the server's `SECRET_KEY`; the token is shown once |
| Scopes | Each key holds a set of scopes (below); a route open to keys requires one, in the database too |
| Expiry | 7, 30, 60 or 90 days, a custom date within 3650 days, or none where the organization sets no maximum age |
| Maximum age | Optional, per organization (90, 180 or 365 days, or a custom number from 1 to 3650); caps the expiry of the keys created and rotated from then on |
| Rotation | A replacement key with the same scopes and lineage, with the same duration as before or a new expiry; the old one works for the overlap chosen (none, 1 hour, 24 hours, 7 days, or a custom number of hours up to 7 days) |
| Reminders | With e-mail, the owners and administrators in force with a verified address are told 7 days and 1 day before a key expires, in one e-mail a day listing the keys; notices about an organization go only to an address its holder proved, since anyone may register an address |
| Revocation | Immediate |
| Limits | Requests are limited per key and per organization |
| Audit | Creation, rotation and revocation are recorded with the member who acted; a refused use with the key as its actor |
| Usage | Model calls of a key are counted for its organization, with the key on every row |

A request authenticated by a key acts as a service principal of the key's organization, under
row level security like a user request, with the key's scopes in the transaction. A key
belongs to its organization, not to the member who created it: it keeps working when that
member is suspended, removed or becomes a viewer, or leaves. A suspension, a removal and a change
of role list the keys the member created, and the list of keys says for each whether its creator
is still a member in force (`creator_in_force`), so that an owner or administrator decides on
it. When the creator of keys that still work leaves the organization by themselves, or is
demoted below administrator, the active owners and administrators in force, except the member who
made the change, get an e-mail that names the keys (with e-mail enabled, through the
transactional outbox, within a minute), at most one a day per creator and kind of change; it says
whether the creator is still a member when it is sent, and it is not sent if the keys were
revoked or expired meanwhile, if the creator manages the organization again, or if the recipient
no longer does. A notice not sent for one of these reasons is due again if the same change
happens again the same day. Its rights are its scopes, never more. One exception: while its creator's account deletion is
scheduled, a key is suspended; a cancellation brings it back, the purge deletes it.

The keys of one organization are isolated from each other: a key reads, lists and writes only
the conversations of its integration, so the key of an HR integration does not see those of the
accounting one. The integration is the key's lineage (`api_keys.lineage_id`): a new key begins
its own, and a rotation passes it to the replacement, so every key of the lineage, before and
after a rotation and whoever made it, shares the same conversations (`conversations.api_key_lineage_id`;
`conversations.api_key_id` keeps the key that created each one). A key continues a lineage of
its own organization only. The organization's people, owners and administrators included, read
no conversation of a key, as members read no private conversation of each other. Rotating a key
gives the new secret the whole history of that integration: rotation, audited as `rotated` with
the member who made it, is how an owner or administrator reaches a key's conversations. When the
last key of a lineage is deleted (the purge of its creator), its conversations are deleted with
it ([data lifecycle](data-lifecycle.md)). A workload credential is no key and is refused the
conversation routes (403).
`GET /api/v1/api-keys/introspect` returns the scopes a key was granted (`granted_scopes`) and
those it acts with (`scopes`, with the ones they imply).

### Rotation, maximum age and reminders

A rotation renews a key: the replacement has the lifetime of the key it replaces, counted from
the rotation (a 90-day key rotated is a new 90-day key; a key without expiry stays without), so
an integration that rotates in time never stops. The owner or administrator can instead give the
replacement a new expiry, as for a new key: the rotation route renews when its body has no
`expires_at`, and applies the one given otherwise (null for none). The old key keeps working for
the overlap chosen, a preset of `ROTATION_GRACE_CHOICES` in `app/core/api_keys.py` or any whole
number of minutes up to `MAX_ROTATION_GRACE` (the interface asks for hours): none for a key that
leaked, otherwise long enough for the systems that use it to switch. The rotation route refuses
a value outside these bounds (`422`). The rotation dialog states the expiry the replacement will
get (`renewed_expires_at` in the list of keys for the same duration) and warns that without an
overlap the systems that use the key stop at once.

The interface offers the periods as GitHub and GitLab do: presets and a custom value, with the
resulting date and the limit in force under the field. Every preset and bound is defined once in
`app/core/api_keys.py` and returned by `GET /api/v1/api-keys/policy`; the interface holds no
duration. A requested expiry, at creation or rotation, must lie in the future and within
`MAX_KEY_LIFETIME_DAYS` (3650 days); otherwise the API answers `422` (`400` from the service for
another caller). An expiry later than the organization's maximum age is not refused: it is
capped to the maximum, the one rule of creation and rotation. The answer of a creation or a
rotation states the expiry given (`expires_at`), the one asked for (`requested_expires_at`; for a
rotation that keeps the duration, the renewed one) and whether the maximum capped it
(`expires_at_capped`), so a client knows its request was shortened; the audit entries
`api_key.created` and `api_key.rotated` record the same three values (`expires_at`,
`requested_expires_at`, `capped`). The interface does not offer a later date. A custom date
means valid through that day: the key expires at the end of the local day chosen, and the field
says so ("valid through"). The overlap and the maximum age are whole numbers: a string, a decimal
or a boolean is refused (`422`).

The database applies the same rules to a write that does not go through the API, made with the
application login (an owner or administrator in SQL), in migration `k0026`:

- the check of `organizations.api_key_max_age_days` accepts `MIN_MAX_AGE_DAYS` to
  `MAX_KEY_LIFETIME_DAYS`, rendered from the constants, and no key expires at infinity;
- the expiry and the creation time of a key are frozen once it is issued (`FROZEN_COLUMNS` in
  `app/db/tenancy.py`), and the application login deletes no key (no `DELETE` privilege or
  policy on `api_keys`), so a key cannot be extended, have its expiry removed, or be deleted and
  inserted again without it;
- a key a person inserts is created now (`created_at` set by the database) and must expire in
  the future, within `MAX_KEY_LIFETIME_DAYS` and within the maximum age of its organization, one
  minute of clock difference allowed (`ISSUE_CLOCK_TOLERANCE`; `KEY_ISSUE_TRIGGER`);
- once set, `revoked_at` only stays or comes earlier, for every login (`KEY_REVOCATION_TRIGGER`):
  nobody un-revokes a key.

A key ends by revocation, an update; keys are deleted only with their organization or their
creator's purge, in system sessions. The system login, which owns the tables and runs the
migrations, is not bound by the frozen columns or by the issue check (it seeds and restores
keys); a rotation issues a new key. The audit entry `api_key.rotated`
records the expiry of the replacement (`expires_at`) and of the key it replaces
(`previous_expires_at`).

An owner or administrator can set a maximum age for the organization's keys, a preset of
`MAX_AGE_CHOICES_DAYS` or any whole number of days from `MIN_MAX_AGE_DAYS` (1) to
`MAX_KEY_LIFETIME_DAYS` (`PUT /api/v1/api-keys/policy`, audited as `api_key.policy_changed`, confirmed in the interface
before it is saved). As for member management, an administrator may only tighten it (set one
where there is none, or lower it); only an owner raises or removes it, and an administrator gets
`403` otherwise. The database applies the same rule (`KEY_MAX_AGE_TRIGGER` in
`app/db/tenancy.py`), and the update rule of `organizations` admits owners and administrators
acting in that organization only. A key created or rotated from then
on expires no later than its creation plus the maximum: a key asked without expiry, or with a
later one, gets the maximum. A key issued before keeps its expiry, so setting a maximum never
stops a working integration; it is capped at its next rotation. `GET /api/v1/api-keys/policy`
returns the maximum, the presets and bounds of every period (`grace_minutes_choices`,
`max_grace_minutes`, `expiry_days_choices`, `default_expiry_days`, `max_age_days_choices`,
`min_max_age_days`, `max_key_lifetime_days`) and `expiry_warning_days`: the interface reads its
choices there and labels the keys that expire within it.

With e-mail, the daily retention task (`retention_task`, 04:15 on the scheduler of the task
backend) writes the reminders of the keys that reach a threshold of `EXPIRY_REMINDER_DAYS` (7
and 1 day) to the transactional outbox: one e-mail per active owner or administrator in force,
listing the keys of every organization they manage, with the organization and the expiry of
each. A key is reminded once per threshold: the key records the last threshold its managers were
told of (`api_keys.expiry_reminder_days`), so the reminders do not depend on how long the outbox
keeps its events (`OUTBOX_RETENTION_DAYS`). A key found within both thresholds gets the nearer
one only. A revoked or rotated key gets none, and neither does a key whose creator's account
deletion is scheduled, since it does not authenticate. When the e-mail is sent, a key is left
out if it was revoked, rotated or has expired meanwhile, if its creator's deletion was
scheduled, or if the recipient no longer manages its organization; an e-mail with no key left
is discarded. The list of keys shows the age of each key and
when it expires.

### Scopes

`Scope` in `app/core/api_keys.py` is the one list. Routes, row level security, the tools of the
agent, the key creation API (`GET /api/v1/api-keys/scopes`) and the tests read it.

| Scope | Routes | Database |
| --- | --- | --- |
| `conversations:read` | `GET /conversations`, `GET /conversations/{id}`, `GET /conversations/{id}/messages` | Reads the conversations of the key's lineage: those it created and those of the keys it replaced or that replaced it |
| `conversations:write` | `POST /conversations`, `POST /conversations/{id}/messages`; implies `conversations:read` | Creates and writes them |
| `knowledge:read` | `GET /kb`, `GET /kb/{id}`, `GET /kb/{id}/documents`, `POST /rag/search` | Reads the organization's and the application's knowledge bases, their documents and the stored objects of the organization's documents |
| `knowledge:write` | `POST /kb/{id}/documents`; implies `knowledge:read` | Uploads documents into the organization's knowledge bases and writes their stored objects; never changes or deletes a document once uploaded, never replaces one (`replace` is ignored for a key), never changes a knowledge base, never reaches a chat attachment |
| `agent:run` | Reserved for the agent endpoint of API keys | None |

Deny by default: a route without a scope dependency refuses every key (401), a key without the
scope gets 403 with the missing scopes in `details`, and a key that names another organization in
`X-Organization-Id` gets 404. A request sends a key or a session, not both. No key reads the sync
sources of its organization, which hold the credentials of its integrations, its organization's
row or its memberships. A client, person or key, adds user messages only: assistant and system
messages, the model, the token count and the reasoning trace are written by the server.

A turn of the agent run with a key is offered only the tools its scopes allow (`TOOL_SCOPES`):
`search_documents` needs `knowledge:read`, and a tool no scope names (web search, page fetch,
code execution, the files of Pydantic Deep) is not offered. A person's turn is not filtered.
Every agent factory takes the principal of its turns (`PERSON` or `KeyScopes`) as a required
argument; LangChain, LangGraph and Deep Agents refuse a turn of a key (403) until they filter
their tools.

To open a route to keys, declare its scope once with one of the caller dependencies; the route
then serves people and keys alike, and reads the caller's organization from the caller:

```python
from app.api.deps import ReadsKnowledge


@router.get("/things")
async def list_things(caller: ReadsKnowledge) -> Any:
    return await service.list(user_id=caller.user_id, organization_id=caller.organization_id)
```

A route for keys only uses `require_api_scopes`. A new scope is added to `Scope` and `SCOPES`
together, with a description shown in the interface, and to the rules of `app/db/tenancy.py`
that it opens (`key_holds`), in a migration.
