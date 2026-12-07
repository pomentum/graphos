# ADR-0021: Single sign-on access from configuration, one cookie, ending sessions

- **Status:** Accepted (2026-12-07)
- **Scope:** single sign-on, browser sessions, the audit log, `/v1/sessions`
- **Related:** ADR-0019, [`sso.md`](../guide/sso.md), concept.md §3 and §8

## Context

- A new install with single sign-on gave its people nothing until someone signed in as the
  local `graphos` admin, whose first password is public, and granted access.
- ADR-0019 bound a sign-in with a second cookie. A sibling subdomain can plant a cookie for
  the parent domain, so such a cookie can be put in another person's browser.
- A person removed at the provider kept their session until it ended, with no way to end it.
- The audit log named a caller only by a claim a provider user may share with a local one.

## Decision

- `GRAPHOS_OIDC_GRANTS` gives provider groups, roles, people and clients any level or right.
  Applied like stored grants and listed with them as granted by configuration; never stored.
  A wrong entry stops the start. When it names an admin, the local admin's default password
  is refused.
- The one cookie graphos sets is the session cookie (HttpOnly, SameSite=Strict, Secure by
  default), unchanged.
- The sign-in is bound to its tab instead: `start` answers a one-time `binding`, the UI keeps
  it in session storage while the browser is at the provider, and the callback must send it.
- `DELETE /v1/sessions?subject=` (admin) ends a person's sessions.
- Audit lines carry `subject` and `via`.

## Decision options

- **No cookies at all** — left: staying signed in would need the refresh token where page
  scripts can reach it, or a sign-in at every reload. An HttpOnly cookie is the common and
  safer holder.
- **Keep the sign-in cookie** — left: the tab's value cannot be planted by another host.
- **Store the configured grants** — left: removing an entry would leave the access behind.

## Consequences

- The UI's rule becomes: no token in browser storage; session storage holds only a sign-in's
  one-time value.
- A program that drives the two sign-in calls sends `binding` back.
- Planting a session cookie from a sibling subdomain is not prevented: serve graphos on a
  domain whose subdomains you trust.
- A person removed at the provider is still not noticed by itself, and an access token
  already issued works until it expires.

## Acceptance

Tests cover the entries and every level, the refused default password, a callback without
the binding, ending sessions and the audit fields.
