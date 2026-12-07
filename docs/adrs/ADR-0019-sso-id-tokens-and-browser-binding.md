# ADR-0019: An ID token is not an API token, and a sign-in is finished by its own browser

- **Status:** Accepted (2026-12-06); its sign-in cookie superseded by ADR-0021 (2026-12-07)
- **Scope:** single sign-on: the provider tokens `/v1` and `/mcp` take, `/v1/auth/oidc/*`
- **Related:** [`sso.md`](../guide/sso.md), concept.md §3, ADR-0008

## Context

Two properties of single sign-on up to 0.16.4:

- A program, or an application acting for a person, sends the provider's access token as
  the bearer; it must be for `GRAPHOS_OIDC_AUDIENCE`, which defaults to the client id. The
  provider's **ID tokens** have the client id as their audience too, and graphos did not
  tell them apart. graphos itself puts the ID token in the sign-out URL
  (`id_token_hint`), where a browser's history and logs keep it. Whoever had it could call
  the API with the person's rights until it expired.
- The pending sign-in (`state`, nonce, PKCE verifier) was held by graphos alone and bound
  to nothing in the browser. Whoever started a sign-in could have another browser finish it
  (login CSRF), which then worked in the starter's account.

## Decision

- A provider token addressed to the client id (its `aud` holds it) that is an ID token is
  refused as a bearer token. It is one when it says
  so (`typ: ID`, `token_use: id`). Otherwise it is an access token when it says that
  (header `typ: at+jwt`, claim `typ: Bearer`, `token_use: access`) or carries scopes
  (`scope`, `scp`), and an ID token when it carries `nonce`, `at_hash` or `c_hash`. Every
  ID token of graphos's own sign-in carries the `nonce` graphos sent.
- `/v1/auth/oidc/start` sets a cookie with a random value (`graphos_sso_<…>`, one per
  sign-in, five minutes, HttpOnly, SameSite=Strict, Secure as the session cookie is) and
  keeps its SHA-256 with the pending sign-in. `/v1/auth/oidc/callback` exchanges a code
  only when the same browser sends it back.

## Decision options

- **Require an audience other than the client id** — left: it breaks every install that
  uses the default; it stays the stronger setting and the guide recommends it.
- **Accept only `typ: at+jwt`** — left: many providers sign access tokens as plain `JWT`.
- **Remember the ID tokens graphos received** — left: state to keep and expire, and it
  misses ID tokens graphos did not receive itself.
- **Keep the binding in the page (sessionStorage)** — left: the server could not check it.

## Evidence

Both were reproduced on 0.16.4 with the test identity provider: the ID token from the
sign-out URL answered an admin route after sign-out; a second client with no cookie
finished the first one's sign-in. Authentik 2026.8.0 builds its access token from the ID
token, `nonce` included, and adds `azp`, `uid` and `scope`
(`providers/oauth2/id_token.py`, read from its image), hence the rule on scopes. Dex 2.41.1
signs its access token with the same claims as its ID token (`nonce`, `at_hash`, no scope),
seen from a running Dex: the two cannot be told apart.

## Consequences

- A client that drives the sign-in through the API has to keep cookies between the two
  calls. Browsers and the web UI do.
- Single sign-on needs the cookie to arrive: with `GRAPHOS_AUTH_COOKIE_SECURE=true` (the
  default) the UI must be served over HTTPS, or on `localhost`. The session cookie already
  needed this to survive a reload; the sign-in itself now needs it.
- A sign-in under way during an upgrade is refused once; starting again works.
- A provider whose access tokens carry a `nonce` or `at_hash` and neither a type nor scopes
  (Dex) has them refused when the API's audience is the client id. Such an install sets
  `GRAPHOS_OIDC_AUDIENCE` to an audience of the API's own; programs and forwarded tokens
  are then taken as before.
- An ID token without `nonce`, `at_hash`, `c_hash` or a type, got outside graphos's sign-in,
  or one a provider puts a `scope` into, cannot be told from an access token. An audience of
  the API's own closes that.

## Open questions

- A person removed at the provider keeps their graphos session until it ends
  (`GRAPHOS_SESSION_MAX_S`), and there is no call to end it.
- The audit log names a provider's user by a claim only.

## Acceptance

Tests refuse an ID token on the API and a callback from another browser, and accept the
access tokens that were accepted before.
