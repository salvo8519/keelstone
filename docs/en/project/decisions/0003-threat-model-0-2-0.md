# 0003. Threat model of release 0.2.0

Status: Accepted on 2026-12-19 (#76). Issue: #68.

## Scope

The new attack surface of release 0.2.0: API keys on business routes, agent access with API
keys, asynchronous jobs and signed uploads, outbound webhooks, connectors and their credentials,
session registry, usage data, and the chat and document screens. The controls of 0.1.0 (row-level
security, cookie sessions with CSRF checks, API key hashing, redaction of logs) are assumed and
listed in `docs/en/concepts/security-controls.md`.

Method: STRIDE per surface. Each threat has a control and the test that proves it. A control
without a test is not counted.

## Principle: organization segregation

Organizations are segregated as companies are in an ERP. Nothing is shared across organizations:
not a conversation, not a share, not a public link, not a personal resource. A user who belongs
to two organizations is a separate member in each, and acts in one at a time, the active
organization of the request. Personal resources live in the user's personal organization and are
reached only while acting in it, so they are no bridge between organizations (#88). The
organization always pays for what is done in it. Every control below that concerns organizations
applies this principle; a feature that would cross it is refused, not billed to someone.

## Actors

- An anonymous client on the internet.
- A member of organization A who tries to reach data of organization B.
- An API key of organization A with limited scopes.
- A platform administrator, who is trusted to operate the platform but not to read tenant secrets.
- An author of a document or a remote system whose content reaches the agent (indirect prompt
  injection).

## Threats and controls

| Surface | Threat | Control | Test | Block |
| --- | --- | --- | --- | --- |
| API keys on business routes | Elevation: a key uses a route outside its scopes | Scope check on every route, declared once per route; deny by default | A test per route that a key without the scope gets 403 | C |
| Agent with an API key | Elevation through tools: the agent calls a tool the key may not use | Tools filtered by the scopes of the calling principal before the run | A key without `rag:read` gets no retrieval tool | C, F |
| Documents and remote content | Indirect prompt injection: content instructs the agent to exfiltrate data or call tools | Tools with side effects require scopes and, for writes, a confirmation event; retrieved text is marked as data in the prompt; no tool sends data to a URL chosen by content | A test document with injected instructions does not trigger a tool call | E, F |
| Outbound webhooks and connectors | Server-side request forgery, including DNS rebinding and IPv4-mapped IPv6 | Resolve once, refuse private, loopback, link-local and mapped addresses, connect to the validated address with TLS on the host name (port of the upstream pinned transport) | Tests for each address class and for a name that resolves differently on the second lookup | A, C |
| Webhooks | Spoofing of deliveries | HMAC signature with timestamp, per-endpoint secret, documented verification | A receiver test that rejects a replayed or altered delivery | C |
| Signed uploads | Tampering and abuse: oversized files, wrong type, reuse of the URL | Short expiry, size and content type bound in the signature, one object key per job, malware scan hook documented | Tests for expiry, size and type | C |
| Connector credentials | Information disclosure across tenants, including by a platform administrator | Encrypted with rotating keys, readable only through the owning organization; cloning references, never copies; administrator routes never return secrets | Attack test: an administrator cannot copy a credential between organizations | A, C |
| Jobs | Denial of service by one tenant | Concurrency limit per organization, separate queues for interactive and batch work, size limits per job | A test that a second batch of the same organization waits while another organization's job runs | C |
| Session registry | Repudiation and session theft | Revocation stored in PostgreSQL; absolute and idle lifetimes; per-device revocation; sign-in and revocation audited | Revocation survives a Redis restart; a session past its absolute lifetime is refused | B |
| Session registry | Elevation after a revocation: an access token keeps working after its session ended | Every authenticated request reads its user together with the session of its access token from PostgreSQL, in the one statement that reads the user, so the check does not depend on Redis and adds no query. A sign-out everywhere, a password change and a deactivation raise the session version, read with the same user. The WebSocket handshake and each agent turn use the same read. Tokens without a session, or naming a session not in force, are refused. An impersonation names the administrator's session (`act.sid`) and the administrator is read with it in one statement: it ends with that session, the administrator's rights and session version; a token whose `act` names no session is refused, and impersonations are not chained. Streams that outlive their request (server-sent events of ingestion) check the session and the membership again every 30 seconds and close | An access token is refused at once after a sign-out, a device sign-out, a reuse, a sign-out everywhere and a password change; an impersonation is refused at once after its administrator's session signs out or its refresh token is reused, and without `act.sid`; a stream ends when access ends or cannot be checked; requests are served and revocations hold with Redis down or emptied; the user and the session are read in one statement | B |
| Organization memberships | Elevation: an administrator of one organization ends sessions that also reach the member's other organizations, or a removed or suspended member keeps acting in the organization | Owners and administrators suspend a member's access to their own organization, with the roles of removing a member, reading their own membership under a lock; the refusal applies to every request with the organization active, the personal organization included, to the next agent turn and to row-level security (an organization with members is visible to active members only, its creator included); API keys belong to the organization and stay active, and the suspension lists those the member created for revocation; audited with actor, member, organization and address; the last member cannot leave and an organization is deleted only explicitly; a creator joins only an organization that never had a member | A suspended member is refused at once over HTTP and at the next turn, keeps another organization, and is hidden from the organization's rows; role rules; concurrent owners; a requester's membership is held until the change ends; the keys the member created are listed on suspension and removal and still authenticate; audit entries with address; the last member's leaving is refused; a removed creator neither reads nor rejoins an emptied organization | B |
| Conversations, shares and public links | Information disclosure across organizations: a suspended, removed or cross-organization member reads or publishes an organization's conversations; a member of two organizations reads one's conversations while acting in the other | Organization segregation in row-level security: a conversation of an organization is reached only by its active members, in the request's active organization (`conversation_access`, applied to conversations, messages, tool calls and ratings); a share names only an active member of the conversation's organization; a public link is valid only while its creator is an active member, and its creation is audited; shares and links that grant nothing are deleted by a trigger when a membership ends, by any path, and by migration k0021 (irreversible, a backup first); a share or link holds the membership it names until it is committed; files attached to a message are read through the message only; owners and administrators list and revoke the organization's links, audited | A suspended member gets 403 in the organization and 404 elsewhere for a conversation, its messages and a new link; a conversation of A is hidden while acting in B; a share with a non-member is refused by the service and by the database; a link stops with its creator's suspension and returns with the resumption; shares and links end with the membership; the migration deletes shares that cross an organization; a share being created holds the removal of its grantee or creator, and the end of a membership by any path deletes its shares; an attachment is no longer read by a suspended uploader; links listed and revoked by owners and administrators only, revocations audited | B |
| Personal resources and organization content | Information disclosure across organizations: a member of A and B reads, while acting in B, a knowledge base, document, sync source, stored object, chat file or project of A, or a personal one, and the agent searches it | Row level security reaches an organization's knowledge bases, documents, sync sources, stored objects, chat files and projects only in the active organization, as a member in force (`ACTIVE_ORGANIZATION`), and personal knowledge bases, personal objects and chat files of the personal organization only while acting in the user's own personal organization (`ACTING_PERSONALLY`); every request acts in one organization (the one it names, or the personal one), and a transaction that binds none reaches neither; every conversation belongs to an organization (k0023 assigns those without one to their author's personal organization); personal knowledge bases are created there only, and migration k0023 assigns the existing ones there, with their documents and sources; the vector reader includes the user's personal tenant only in the personal organization; a chat upload is stored as an object of the active organization; a project member is a member in force of the project's organization (`project_role`), viewers create no project, and the end of a membership ends its project memberships | Acting in B, a member of A and B sees no knowledge base, file, object or project of A or of their personal organization, and acting in the personal organization sees their own; a personal knowledge base is refused outside the personal organization; a suspended member sees no file, object or knowledge base of the organization; an attached file follows its conversation; a request without an organization reaches no conversation, object, file or knowledge base but the application's; a conversation without an organization is refused; a project is hidden outside its organization, refuses members of another and viewers as creators, and loses a removed member; the vector reader has no personal tenant outside the personal organization | B |
| Usage and logs | Information disclosure of personal data through telemetry | Identifiers only in span attributes; prompts and documents never in logs or spans by default; truncated IP addresses | A test that span attributes and log lines contain no prompt text | B |
| Usage attribution | Tampering and elevation: a turn charged to another organization, or usage forged, lost or estimated low | The active organization is resolved and its membership checked on the server, again at every turn; a conversation of another organization is refused before the model runs (named only to a member who may continue it there); every model the project builds is metered, subagents and summaries included; usage is written in system sessions, read-only for the application login; attachments, instructions and tools count in estimates | `test_usage_postgres.py`: cross-organization refusal without an oracle, subagent and summary calls, stopped calls with an image, read-only usage | B |
| Chat and documents screens | Cross-site scripting through model output or document content | Markdown rendered without raw HTML, links with `rel="noopener noreferrer"`, the existing Content Security Policy | A test that model output with script tags is rendered inert | D, F |
| Error events | Information disclosure through exception text | Stable codes and translated messages only | No error event contains exception text | A |

## Residual risks

- Indirect prompt injection cannot be fully prevented; the controls limit what an injected
  instruction can do, not whether the model follows it.
- A turn already started when a member is removed from its organization, or a conversation share
  is revoked, finishes: the checks run when a turn starts, not during it. The exposure is bounded
  to that one turn, and its usage is counted for the organization it started in.
- A platform administrator can still disable controls by changing the deployment; this is
  outside the application's trust boundary and is covered by the deployment's own access
  control.

## Consequences

Every block issue of 0.2.0 links this record. A slice that touches a surface above adds or
updates its row and its test in the same pull request.
