# ADR-0021: Single sign-on access from configuration, host-bound cookies, ending sessions

- **Status:** Accepted (2026-12-07)
- **Scope:** single sign-on, the session cookie, the audit log, `/v1/sessions`
- **Related:** ADR-0019, [`sso.md`](../guide/sso.md)

## Context

- A new install with single sign-on gave its people nothing until someone signed in as the
  local `graphos` admin, whose first password is public, and granted access.
- A sibling subdomain can set a cookie for the parent domain, so it could plant the sign-in
  cookie of ADR-0019, or a session cookie, in another person's browser.
- A person removed at the provider kept their session until it ended, with no way to end it.
- The audit log named an identity only by a claim a provider user may share with a local one.

## Decision

- `GRAPHOS_OIDC_GRANTS` gives provider groups, roles, people and clients any level or right
  (`group:analysts=read@sales_*; group:ops=admin`). Applied like stored grants and listed
  with them as granted by configuration; never stored, so removing an entry removes the
  access at the next start. A wrong entry stops the start.
- When it names an admin, the local admin's default password is refused.
- Secure cookies are named with the `__Host-` prefix.
- `DELETE /v1/sessions?subject=` (admin) ends a person's sessions.
- Audit lines carry `subject` and `via`.

## Decision options

- **No cookies**: a secret in the page's session storage, checked by graphos, could bind the
  sign-in; staying signed in would then need the refresh token where scripts can read it.
  Left: an HttpOnly cookie is the safer holder.
- **Store the configured grants** — left: removing an entry would leave the access behind.
- **Ask the provider on every renewal** — left: needs the provider's refresh tokens.

## Consequences

- Everyone signs in again once after the upgrade: the session cookie's name changes.
- An access token already issued works until it expires (15 minutes by default) after its
  sessions are ended.
- A person removed at the provider is still not noticed by itself.

## Acceptance

Tests cover the parsing, the levels, the refused default password, the cookie names,
ending sessions and the audit fields; a browser keeps a session over the local setup.
