# Sign-in and workload identity

People sign in with a password or through their company's identity provider. CI jobs and other
systems authenticate with an API key or, without any stored secret, with the identity their
platform gives them. Every path ends in the same place: a principal that the database
segregation applies to (see [Tenancy and API keys](tenancy-and-api-keys.md)).

## Passwords

Passwords are hashed with Argon2id. Hashes of earlier versions (bcrypt) are verified and
replaced at the next sign-in. A sign-in with an unknown address does the same hashing work, so
response times do not reveal which addresses are registered.

Registration does not reveal them either: it answers `202 Accepted` with the same message for
a new address and for one that already has an account. Nothing is created for a known address,
and its owner receives an e-mail with links to sign in and to reset the password. Signing in
afterwards with the password just chosen still tells a known address from a new one: closing
that needs e-mail verification before the first sign-in.

## E-mail addresses

An account records whether its user proved control of its address (`email_verified`): by
following a link sent to it (a confirmation, a password reset, a sign-in link) or by signing in
with a provider that verified it. A user changes the address in two steps:
`POST /api/v1/users/me/email` sends a confirmation link to the new address, and the address
changes only when the link is followed (`POST /api/v1/auth/email/confirm`). `PATCH
/api/v1/users/me` does not change it, and refuses (422) any field outside the profile. The link
is valid for one hour and once: it names the address it replaces and the magic-link epoch of
the account, which every confirmed change raises, so it stops working when the address
changes, even if it later changes back. A sign-in link redeemed in the meantime raises the
epoch too and so voids a pending change link: the user asks for a new one. The link is also
void after a password change or a sign-out from every device. An address set by a
platform administrator is not confirmed.

A request answers `202 Accepted` with the same message for every address, so it does not
reveal which addresses have an account in any organization. An address already used by
another account receives nothing, and the change is refused if its link is followed anyway.
The address in force is told by e-mail of every request (without the link, which goes to the
new address only) and of the confirmed change, with what to do if it was not its owner.
Requests are limited per user (3 an hour, category `email_change`), besides the limits of
re-authentication below.

A request also needs the user to prove their identity again, so that a session alone (a stolen
cookie, an unlocked computer) cannot move the account. Deleting the account,
`DELETE /api/v1/users/me`, needs the same proof. An account with a password sends it
(`current_password`; missing or wrong, the answer is `400`). An account without a password,
which signs in only through single sign-on, needs a session started within the last 5 minutes:
tokens carry the time of the sign-in (`auth_time`), which renewing a session does not change,
and an older session is refused with `403` and the reason `recent_sign_in_required` (sign in
again). An impersonation never counts as a recent sign-in. `GET /api/v1/users/me` says whether
the account has a password (`has_password`), so the profile form and the deletion dialog ask
for it or explain that a new sign-in is needed.

Every attempt to prove the identity again, on the address change, the password change
(`PATCH /api/v1/users/me/password`) or the deletion, counts against one budget per user (5
every 15 minutes) and one per client IP (20 every 15 minutes), both in category `reauth`:
guesses on one route use up the others'. The budget of the user is checked first, and the
address counts only the attempts its user was allowed to make. An attempt then refused by the
address still counts against the user's budget: someone holding the session (a stolen cookie)
can use up its 5 attempts and keep its user from making these changes for 15 minutes. That is
accepted, because the session already lets them do as much. These routes do not count
against the limit of the sign-in routes, so behind a shared network address one user's
mistakes do not keep colleagues from signing in.

Password reset links and sign-in links name the address they were sent to as well: once the
address of the account changes, a link sent to the previous one no longer works, and a confirmed
change also voids every sign-in link outstanding. A link is redeemed once even when it is sent
twice at the same moment: the second redemption waits for the first and finds the link void.

The token of a link sent by e-mail travels in the URL fragment (`/reset-password#token=...`),
which the browser never sends to a server, so it stays out of web server logs and Referer
headers. The pages of the frontend remove it from the address bar and the history as soon as
they have read it, and still read the query string of links sent before.

A sign-in link opens `/auth/magic-link`. The page does not redeem the link when it loads: the
user clicks to sign in, so a mail scanner that opens the link, even one that runs the page,
neither uses it up nor receives the session. `POST /api/v1/auth/magic-link/verify` then sets the
session cookies, as a password sign-in does, and refuses a request that names another site
(login CSRF). A refused link names its reason in `details.reason`: `expired`, `used` (redeemed,
or voided by a later sign-in link or change of address) or `invalid` (also for an account that
no longer exists); the page explains each in the user's language and shows the message of the
API for a refused account. A link forwarded by someone else signs the reader into the sender's
account: the page does not call it the reader's account, and the dashboard names the account
signed in. A sign-in, by link or password, first ends the session the browser already has, so
its refresh token is revoked and not only replaced; a link refused after the click therefore
leaves the browser signed out, and the page offers the sign-in. The frontend has
no form to ask for a sign-in link yet: `POST /api/v1/auth/magic-link/request` sends one.

An invitation to an organization opens `/invitations`, with its token in the fragment as well.
The page accepts the invitation on a click, not when it loads, and only for the account of the
invited address once that address is confirmed: anyone can register an address, so an account
that has not proved control of it is refused (`unverified`, a `403`) and offered a sign-in link,
which confirms the address; the reader then opens the invitation again from its e-mail. The invitee declines an invitation only with a confirmed address as well. A
reader who is not signed in is offered to sign in or to register with that address; the token
waits in the `sessionStorage` of the tab, never in an address, for at most 30 minutes from the
first visit, and the
sign-in brings the reader back to the page. The page forgets the token once the invitation is
settled, and so does the end of a session (a sign-out, a switch of account), so that whoever
uses the browser next does not find it; after a refusal for another account, the reader opens
the link again from the e-mail. `POST /api/v1/invitations/accept` takes the token in the body,
so it reaches neither the access log nor the logs of the API, and refuses a request with the
session cookie that names another site or no site at all. A refusal names its reason in
`details.reason`: `expired`, `used`, `revoked` (withdrawn by the organization), `invalid` (also
when the organization was deleted), `wrong_account` (signed in with another address) or
`unverified`; the last two are `403`, so the browser keeps its session. Accepts are limited per
user (10 every 15 minutes by default, category `invitation`). Links sent before this version
carry the token in the path (`/invitations/<token>`): they still work until they expire, the
page moving the token into the fragment. The web server of the frontend does not log those
requests and their page sends no Referer (`frontend/nginx.conf`), but a proxy in front of it
logs them unless configured the same way.

Only the e-mail to the invited address carries the token. No route takes it in its path and no
response returns it: the list and the creation of invitations for an organization's owners and
admins (`InvitationRead`) show the address, role, status and expiry, not the token. The database
keeps only the HMAC-SHA256 of the token under `SECRET_KEY`, the helper of API key secrets with a
label of its own, so that a hash of one kind never stands for the other, and a copy of the table
or of a backup yields no usable invitation; a link is found by its hash. Rotating `SECRET_KEY`
voids the links already sent, while their invitations stay pending, and a new invitation to the
same address is refused while one is pending: an owner or admin revokes the old invitation by
its id, then invites again. The routes:

| Route | Who | What |
| --- | --- | --- |
| `POST /api/v1/invitations/accept` | The invitee, address confirmed | Joins the organization (token in the body) |
| `POST /api/v1/invitations/decline` | The invitee, address confirmed | Declines: the link stops working (token in the body, the refusals of the accept) |
| `DELETE /api/v1/orgs/{org_id}/invitations/{invitation_id}` | An owner or admin of the organization | Revokes a pending invitation by its id |

The decline counts against the per-user limit of the accept (category `invitation`). Upgrading
to this version hashes the tokens of the existing invitations (migration
`k0014_invitation_token_hash`), so the links already sent keep working. The downgrade cannot
restore a token from its hash: it revokes the pending invitations, which must be sent again.

Account e-mails (welcome, notice of a registration with a known address, confirmation links,
notices, reset and sign-in links) are events of the [transactional outbox](outbox.md), written
in the transaction of the change. A request that fails sends nothing, and a committed change
is announced even if the process stops right after its commit. The worker sends them: the
request asks it to once its answer is sent, so no row stays locked while a provider answers and
the time of the answer does not depend on how many e-mails the request sends. The links are
made when the e-mail is sent: the outbox stores no token.

Single sign-on relies on this: an account is never left on an address its user does not
control, waiting for the owner of that address to use it. For accounts whose address was
never confirmed, a password reset or a sign-in link to the address also removes the external
identity of the account, so its holder cannot sign in to it again. Accounts created before
this check start unconfirmed: a user who signs in through a provider and resets the password
signs in with the password afterwards.

## The browser session

In the browser, the access and refresh tokens are HttpOnly cookies set by the API: no script
in the page can read them, so a script injected into the page cannot steal the session.

| Cookie | Sent to | Lifetime |
| --- | --- | --- |
| `access_token` | every API request | the access token's (`ACCESS_TOKEN_EXPIRE_MINUTES`) |
| `refresh_token` | `/api/v1/auth/session` only | the refresh token's (`REFRESH_TOKEN_EXPIRE_MINUTES`) |

Both are `SameSite=Lax`, and `Secure` outside local development. When the access token
expires, the frontend renews the session once from the refresh cookie and repeats the request;
the new tokens are set as cookies, never returned to the page. Signing out removes the cookies
and ends the session (see below).

A browser receives its session only as these cookies, never in a response body. A sign-in
(`POST /api/v1/auth/login`, `POST /api/v1/auth/magic-link/verify`) and a refresh
(`POST /api/v1/auth/refresh`) requested from an origin listed in `CORS_ORIGINS`, named by the
`Origin` header or, when it is missing, by the `Referer`, set the cookies and return
`access_token` and `refresh_token` as `null`: a script in the page cannot read the refresh token
even when it starts a sign-in itself. The renewal from the refresh cookie and the exchange of a
single sign-on code return no body at all. Programs send neither header and read the tokens
from the body, as OAuth2 password clients expect. To try the API from the interactive reference
(`/docs`), authorize with a bearer token obtained from the command line
(`POST /api/v1/auth/login` with `curl`) or with an API key: a sign-in made from a browser receives
cookies only.

Because a browser attaches cookies by itself, a request authenticated by a cookie that changes
something (any method but GET, HEAD and OPTIONS), and a WebSocket opened with a cookie, must
come from an origin listed in `CORS_ORIGINS`; otherwise it is refused (cross-site request
forgery). Programs (scripts, services, CI) send `Authorization: Bearer` or an API key, which a
browser never attaches by itself, and are not affected.

Signing in, a refresh and signing out set or remove cookies before anyone is authenticated, so
they are refused when the browser names another site in `Origin` or `Referer`: a page elsewhere cannot
sign the browser into an account of its choice (login CSRF). Programs send neither header.

## Ending sessions

Every access and refresh token carries the session version of its user (`ver`, the
`token_epoch` column). A request, a refresh and a WebSocket handshake are refused when the
version of their token is not the user's current one. The version is raised, ending every
session issued before, by:

- a password change (the browser that made it receives new cookies and stays signed in);
- a password reset, and a password set by a platform administrator;
- a deactivation (a reactivated account does not get its old sessions back);
- `POST /api/v1/auth/logout-all`, signing out of every device.

Raising the version also ends the user's rows in the session registry (a trigger on `users`),
so the list of sessions shows none of them.

A sign-in starts a session: a row of `user_sessions` in PostgreSQL, whose id (`sid`) every
access and refresh token of the session carries. The row keeps the start of the session, its
last use, its absolute expiry, its idle expiry, its end and who ended it, the user agent and the
network of the address it started from (a /24 for IPv4, a /48 for IPv6, never the full address).
Each refresh is refused when the session was ended, is older than its absolute lifetime
(`SESSION_ABSOLUTE_LIFETIME_MINUTES`, 30 days by default) however often it was renewed, or was
not used for its idle lifetime (`REFRESH_TOKEN_EXPIRE_MINUTES`, 7 days by default); otherwise it
moves the idle expiry forward, never past the absolute one, and the new refresh token expires
no later than the session. Sessions started before the registry existed have no row: their
users sign in again once.

A refresh also rotates the token: the client receives a new refresh token, and the one it
presented is recorded in Redis as exchanged. A token exchanged once and presented again means
that someone else holds a copy, so the whole session ends (reuse detection, RFC 9700, section
4.14.2) and every token of it is refused, the latest one included. Tabs of one browser share the
refresh cookie and may renew together: a token presented again within 10 seconds of its
exchange (`REUSE_GRACE`) is renewed once more, in the same session. The first exchange is
recorded atomically in Redis and the window is measured with the clock of Redis, so replicas of
the API with clocks set apart agree, and two exchanges at the same moment cannot both count as
the first. The expiry of a token is set by the clock of the replica that issued it: a token
whose expiry is past by the clock of Redis is refused, and the keys of a token outlive it by 5
minutes (`MAX_CLOCK_SKEW`). Refresh tokens issued before sessions had an id are refused: their
users sign in again once.

The session's row checks the rotation too, so reuse detection does not depend on Redis keeping
its records. Every refresh token carries the generation of its session's tokens (`gen`, signed
with the token), and the row holds the current generation and when it began, by the clock of the
database. A renewal with the current generation starts the next one. A renewal with the previous
generation within `REUSE_GRACE` of that start receives a token of the current generation and
does not move the start, so every tab that renews at once keeps the session, whatever order the
browser stores their answers in. Any older token is a reuse: the session ends, also after a
restart of Redis. The frontend also lets its tabs renew one at a time (`src/lib/renewal.ts`). The
renewal, and the end of a reused session, happen in one transaction, so concurrent renewals
never wait for each other in a cycle.

Signing out (`POST /api/v1/auth/session/logout` in the browser, `POST /api/v1/auth/logout`
with the refresh token for programs) ends that session only, with every refresh token it
rotated through: the end is written to the session's row, and a refresh in that session is
refused. A token copied before a rotation therefore ends with the session. Redis keeps the
ended sessions as a cache, refilled from the table whenever the table refuses a session the
cache had forgotten: a session ended before a restart of Redis stays ended.

Every authenticated request checks the session of its access token too, so a sign-out, a device
signed out and a reused refresh token stop the session's access tokens at once, not when they
expire. The check is one round trip to Redis (`MGET` of the session's key and of a mark that the
cache is complete). When Redis has lost its keys (a flush, a restart without persistence) the
mark is missing: the table decides for the request, and one request copies the sessions ended
within an access token's lifetime back into the cache. When Redis does not answer the request is
refused with `503` and the code `SESSION_STORE_UNAVAILABLE`, not `401`, so the browser keeps its
session and retries. A sign-out everywhere, a password change and a deactivation raise the
session version, which every request reads with its user from PostgreSQL. An access token
without a session id is refused, except an impersonation, which has no session and ends with
its administrator's rights and session version; API keys and workload credentials are checked
by their own rules.

Two limits remain, each bounded by `ACCESS_TOKEN_EXPIRE_MINUTES` (at most 60 in staging and
production): a session ended while Redis did not answer is recorded in PostgreSQL but not in the
cache, and a Redis restored from a snapshot older than an ending forgets it. Run Redis with
append-only persistence to keep the second one to a second of writes.

`GET /api/v1/sessions` lists the sessions of the signed-in user still in force, the most
recently used first, with the one of the request marked `is_current`. `DELETE
/api/v1/sessions/{id}` signs one device out (`404` for a session that is not the user's or is
already ended). Row level security lets a user read and end only their own sessions; an
organization's owners and administrators do not see the sessions of its members, and suspend a
member's access to their organization instead ([Tenancy and API keys](tenancy-and-api-keys.md#suspending-a-member)). An
administrator acting as the user (impersonation) may list the sessions but not sign a device
out (`403`): the end would be recorded as the user's.

Starting a session and ending one are audited (`session.started`, `session.ended` with the
reason: `sign_out`, `device_sign_out` or `refresh_token_reused`). The end of a reused session is
recorded with no actor, as an action of the system, and names the user in its details. A session
that lapses at its absolute or idle end is not an action and is not audited.

A WebSocket checks its session again before every turn of a chat: a connection whose session
version changed since the handshake, whose user was deactivated, whose session was ended or
lapsed, or whose access token has expired is closed (code 4001), and one whose session cannot be
checked (the database does not answer) is closed with code 1011; the client opens a new one with
a renewed access token.

The session version only grows: the database refuses an update that lowers `token_epoch` (a
trigger, `app/db/tenancy.py`), so no write can bring back the sessions it ended. The same holds
for `magic_link_epoch`, which voids sign-in and address change links.

Refreshing a session is limited per user (20 every 15 minutes by default, category `refresh`),
not per address: users behind one network address do not share a limit with each other or with
failed sign-ins. An invalid refresh token counts against the per-address limit of the sign-in
routes.

Rate limits are counted in Redis. When Redis does not answer, the routes that check a password
or a credential fail closed: the sign-in routes (category `auth`: sign-in, registration, reset
and sign-in link requests, address confirmation, workload tokens, invalid refresh tokens) and
the routes that ask for the current password (category `reauth`) answer `503` with the code
`RATE_LIMIT_UNAVAILABLE` and a `Retry-After` header, and check no password, so that passwords
cannot be guessed without limit during the outage. The other categories fail open: their
requests are served without a limit. Both cases are logged as `rate_limit_storage_unavailable`.
Refusals of an API key are still audited at most once a minute per key, counted in each
replica of the API while Redis is down.

The records of exchanged refresh tokens and the one-time codes of single sign-on are in Redis
too, so during the outage sessions are not renewed and single sign-on does not complete: a
refresh and the exchange of a sign-on code answer `503` with the code
`SESSION_STORE_UNAVAILABLE` and a `Retry-After` header. Sign-outs are still recorded, in
PostgreSQL. Access tokens keep working until they expire (60 minutes at most in staging and
production), after which their users sign in again once Redis answers.

An access token issued by a platform administrator to act as a user (impersonation) names the
administrator and their session version in the `act` claim. While it is used, every log record
carries `acting_admin_id`, and every audit entry records it in its details. Every request, every
WebSocket handshake and every turn of a chat checks the administrator as well: the token stops
working when the administrator loses the platform role, is deactivated or signs out of every
device.

Requests authenticated by a cookie are accepted from the origins in `CORS_ORIGINS` only. When
the browser sends an `Origin` header, it decides alone: `Origin: null` (a sandboxed frame, a
redirect across sites) and an empty value are refused, whatever the `Referer` says. The
`Referer` is read only when no `Origin` was sent.

## Single sign-on

Any OpenID Connect provider can be offered on the sign-in page: Google, Microsoft Entra ID,
Keycloak, Okta, Auth0 or a company's own issuer. Providers are configured at run time, as a
JSON list in `OIDC_PROVIDERS`; an empty list turns single sign-on off. Projects generated
without a frontend do not include it.

| Field | Meaning |
| --- | --- |
| `name` | Identifier in URLs and on the user's identity; do not rename a provider in use |
| `label` | Text of the button on the sign-in page |
| `issuer` | The provider's issuer URL; its metadata is read from `/.well-known/openid-configuration` |
| `client_id`, `client_secret` | The application registered with the provider |
| `scopes` | Default `openid email profile` |
| `trust_email` | `true` for a company directory (Entra ID, Keycloak) that vouches for its addresses; requires `email_domains` |
| `email_domains` | Optional: only these domains may sign in with this provider |

Register `<PUBLIC_API_URL>/api/v1/oauth/<name>/callback` as the redirect URI with the provider.

```bash
OIDC_PROVIDERS='[
  {"name": "entra", "label": "Microsoft",
   "issuer": "https://login.microsoftonline.com/<tenant-id>/v2.0",
   "client_id": "...", "client_secret": "...", "trust_email": true,
   "email_domains": ["example.com"]},
  {"name": "keycloak", "label": "Company account",
   "issuer": "https://sso.example.com/realms/<realm>",
   "client_id": "...", "client_secret": "...", "trust_email": true,
   "email_domains": ["example.com"]}
]'
```

`GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` remain as a shortcut for a Google provider.

How a sign-in works:

1. The button sends the user to the provider (authorization code flow with PKCE).
2. The provider sends the user back. The ID token is verified: signature with the provider's
   published keys, issuer, audience, expiry and nonce.
3. The user is found by the provider's identity. The first time, an address must be verified
   by the provider (or come from a trusted directory, for its own domains). If no account has
   that address, one is created with a personal organization. An existing account is linked
   only when it has no password, no other identity and no platform role, and the token says
   the address is verified; otherwise the sign-in is refused and the user signs in with their
   password. Accounts are never taken over through an address someone else registered.
4. The browser returns to the frontend with a code valid once, for one minute, and stored only
   as a hash. The frontend exchanges it for the session tokens. Tokens never appear in a URL,
   where browser history, proxies and server logs would keep them. The code works only in the
   browser that came back from the provider, which also received a short HttpOnly cookie: a
   code sent to someone else signs nobody in (login CSRF).

The user signs in once, at the provider. Multi-factor authentication, password policies and
account locking are those of the provider.

## Workload identity for CI

GitHub Actions and GitLab CI give every job a short-lived token, signed by their issuer, that
names the repository, the branch and the workflow. A trust in `WORKLOAD_IDENTITIES` says which
of those tokens may act for which organization, with which API key scopes. The job exchanges
its token for a credential of this API, valid for a few minutes, and sends it like an API key.
No secret is stored in the CI.

| Field | Meaning |
| --- | --- |
| `name` | Identifier of the trust, in logs |
| `issuer` | `https://token.actions.githubusercontent.com` or `https://gitlab.com` (or your GitLab) |
| `audience` | The audience the job requests; use the URL of this API |
| `claims` | Claims that must match exactly; at least one, such as the repository. Prefer immutable ids (`repository_id`, `project_id`): a repository name can be taken by another account after a rename, a transfer or a deletion |
| `organization_id` | The organization the job acts for |
| `scopes` | API key scopes of the credential |
| `ttl_seconds` | Lifetime of the credential, 60 to 3600 (default 900) |

```bash
WORKLOAD_IDENTITIES='[
  {"name": "deploy-main", "issuer": "https://token.actions.githubusercontent.com",
   "audience": "https://api.example.com",
   "claims": {"repository_id": "123456789", "ref": "refs/heads/main"},
   "organization_id": "<uuid>", "scopes": ["agent:run"]}
]'
```

GitHub Actions:

```yaml
permissions:
  id-token: write
steps:
  - name: Call the API as this workflow
    run: |
      oidc=$(curl -sSf -H "Authorization: bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" \
        "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=https://api.example.com" | jq -r .value)
      credential=$(curl -sSf -X POST https://api.example.com/api/v1/auth/workload-token \
        -H "Content-Type: application/json" -d "{\"token\": \"$oidc\"}" | jq -r .credential)
      curl -sSf -H "X-API-Key: $credential" https://api.example.com/api/v1/api-keys/introspect
```

GitLab CI:

```yaml
call-api:
  id_tokens:
    API_TOKEN:
      aud: https://api.example.com
  script:
    - credential=$(curl -sSf -X POST https://api.example.com/api/v1/auth/workload-token
        -H "Content-Type: application/json" -d "{\"token\": \"$API_TOKEN\"}" | jq -r .credential)
```

For GitLab, useful claims are `project_id`, `ref`, `ref_protected` and `environment`.

A refused token gets the same answer whatever the reason; the reason is in the server log.
Every request checks its credential against the trusts configured at that moment: removing a
trust, moving it to another organization, changing its issuer, audience or claims, shortening
its `ttl_seconds` or removing scopes applies at once to credentials already issued.
