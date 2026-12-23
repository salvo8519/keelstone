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
  later, by a migration or by the pgvector store at run time, stays closed until a migration
  segregates it;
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

The vector store has no row level security of its own, so it gets two barriers:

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
| Scopes | Each key holds a set of scopes; routes require them with `require_api_scopes` |
| Expiry | Optional date after which the key stops working |
| Rotation | A replacement key with the same scopes; the old one works for a grace period |
| Revocation | Immediate |
| Limits | Requests are limited per key and per organization |
| Audit | Creation, rotation, revocation and refused uses are recorded in the audit log |

A request authenticated by a key acts as a service principal of the key's organization (see
the table above), under row level security like a user request. To protect a route with a key:

```python
from fastapi import Depends

from app.api.deps import CurrentApiKey, require_api_scopes


@router.post("/agent/run", dependencies=[Depends(require_api_scopes("agent:run"))])
async def run(principal: CurrentApiKey) -> ...:
    ...
```

New scopes are added to `SCOPES` in `app/core/api_keys.py`, with a description shown in the
interface.
