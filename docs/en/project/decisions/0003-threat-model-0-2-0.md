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
| Session registry | Elevation after a revocation: an access token keeps working after its session ended | Every authenticated request checks the session of its access token against the Redis cache of ended sessions in one round trip; a cache that lost its keys is refilled from the table, which decides meanwhile; when Redis does not answer the request is refused with 503, not 401, so the browser keeps its session. A sign-out everywhere, a password change and a deactivation raise the session version, read with the user on every request. Tokens without a session are refused, except impersonations, which end with their administrator's rights | An access token is refused at once after a sign-out, a device sign-out, a reuse, a sign-out everywhere and a password change; 503 with Redis down; still refused after Redis lost its keys | B |
| Organization memberships | Elevation: an administrator of one organization ends sessions that also reach the member's other organizations, or a removed or suspended member keeps acting in the organization | Owners and administrators suspend a member's access to their own organization, with the roles of removing a member; the refusal applies to every request with the organization active, to the next agent turn and to row-level security; audited with actor, member and organization | A suspended member is refused at once over HTTP and at the next turn, keeps another organization, and is hidden from the organization's rows; role rules; concurrent owners; audit entries | B |
| Usage and logs | Information disclosure of personal data through telemetry | Identifiers only in span attributes; prompts and documents never in logs or spans by default; truncated IP addresses | A test that span attributes and log lines contain no prompt text | B |
| Chat and documents screens | Cross-site scripting through model output or document content | Markdown rendered without raw HTML, links with `rel="noopener noreferrer"`, the existing Content Security Policy | A test that model output with script tags is rendered inert | D, F |
| Error events | Information disclosure through exception text | Stable codes and translated messages only | No error event contains exception text | A |

## Residual risks

- Indirect prompt injection cannot be fully prevented; the controls limit what an injected
  instruction can do, not whether the model follows it.
- A platform administrator can still disable controls by changing the deployment; this is
  outside the application's trust boundary and is covered by the deployment's own access
  control.
- An access token of a session ended while Redis did not answer, or ended after the snapshot a
  restored Redis was loaded from, works until it expires (at most `ACCESS_TOKEN_EXPIRE_MINUTES`):
  the end is in PostgreSQL but not in the cache. Append-only persistence of Redis narrows the
  second case to about one second of writes.

## Consequences

Every block issue of 0.2.0 links this record. A slice that touches a surface above adds or
updates its row and its test in the same pull request.
