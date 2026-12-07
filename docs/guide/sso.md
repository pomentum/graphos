# Single sign-on with OpenID Connect

graphos signs people in through any OpenID Connect (OIDC) provider that publishes a discovery
document. This page says what to register at the provider and what to set in graphos. How sign-in
works and what it allows is in [usage §2](usage.md#single-sign-on-openid-connect).

---

## 1. How graphos uses OIDC

- **Authorization Code flow with PKCE (S256)**, as a **public client**: graphos holds no client
  secret.
- **graphos's API exchanges the code**, server to server. The browser only navigates to the
  provider and back; it never calls the provider's endpoints from script, so no CORS setting is
  needed, and nothing is stored in the browser.
- graphos keeps the PKCE verifier, `state` and `nonce` itself, validates the **ID token**
  (signature against the provider's published keys, issuer, audience = client id, nonce, expiry),
  and issues its own short-lived tokens. While a sign-in is under way the tab keeps a one-time
  value, and only that tab can finish it. The one cookie graphos sets keeps you signed in.
- **Silent sign-in** (`prompt=none`) on every page load gives single sign-on to anyone with a live
  session at the provider.
- **Sign-out** uses the provider's `end_session_endpoint`, with the ID token as `id_token_hint`.
- Optionally, **programs** may send the provider's access tokens (client-credentials grant) straight
  to the API.

## 2. What to register at the provider

One application (client) for graphos:

| Setting | Value |
|---|---|
| Client type | **public** (no client secret) |
| Grant | **Authorization Code** only; PKCE required, method **S256**; no implicit grant, no password grant |
| Redirect URI | the UI's address + `/auth/callback`, e.g. `https://graphs.example.com/auth/callback` |
| Post-logout redirect URI | the UI's address, e.g. `https://graphs.example.com/` |
| Scopes | `openid profile email` |
| Code exchange | must be accepted from a server (graphos's API) without a secret, as for a public client |
| ID token claims | `sub`; a user name (`preferred_username` by default); groups and/or roles if you grant by them |

The provider must publish `<issuer>/.well-known/openid-configuration` with `issuer`,
`authorization_endpoint`, `token_endpoint`, `jwks_uri` and, for sign-out, `end_session_endpoint`,
and sign ID tokens with an asymmetric algorithm (RS256, PS256, ES256 or a stronger variant).

**Network:** graphos's API needs outbound HTTPS to the provider (discovery, keys, token endpoint);
people's browsers need to reach the provider. The provider never calls graphos.

## 3. What to set in graphos

```bash
GRAPHOS_OIDC_ISSUER=<the issuer URL>
GRAPHOS_OIDC_CLIENT_ID=<the client id>
GRAPHOS_OIDC_REDIRECT_URIS=["https://graphs.example.com/auth/callback"]
# Optional
GRAPHOS_OIDC_DISPLAY_NAME=SSO                 # the button reads "Sign in with SSO"
GRAPHOS_OIDC_SCOPES=openid profile email
GRAPHOS_OIDC_CONSUMER_CLAIM=preferred_username
GRAPHOS_OIDC_GROUPS_CLAIM=groups              # a dotted path works: realm_access.roles
GRAPHOS_OIDC_ROLES_CLAIM=roles
GRAPHOS_OIDC_AUDIENCE=<aud of access tokens programs send; default: the client id>
GRAPHOS_OIDC_HTTP_TIMEOUT_S=10
```

`GRAPHOS_OIDC_ISSUER` must be **exactly** the `issuer` value of the discovery document (scheme, host,
path, trailing slash or not):

```bash
curl -s <issuer>/.well-known/openid-configuration | jq -r .issuer
```

## 4. Giving access

A first sign-in creates nothing: without a grant a person signs in and sees no tenant. graphos never
reads the provider's directory. Give access **from the start** with `GRAPHOS_OIDC_GRANTS`, so nothing
has to be granted by hand and the local `graphos` admin is not needed
([ADR-0021](../adrs/ADR-0021-sso-access-from-configuration.md)):

```bash
GRAPHOS_OIDC_GRANTS="group:graph-admins=admin; group:analysts=read@sales_*; role:builder=create_tenants@team_*"
```

Each entry is `<group|role|sub|client>:<name>=<level>[@<tenant or pattern>]`, any level or right,
separated by `;`; a wrong entry stops the start. They are listed on the Access page as granted by
configuration, and removing an entry removes the access at the next start. When one names an admin,
the local admin's default password is refused; `GRAPHOS_LOCAL_ADMIN=false` turns that account off.
The change-your-password step at first sign-in is for graphos's own accounts only: people signing in
through the provider never see it.

An admin can also grant (and remove) access for the provider's identities on the Access page or with
the API:

| Subject | Matches |
|---|---|
| `oidc-group:<group>` | everyone whose groups claim contains it |
| `oidc-role:<role>` | everyone whose roles claim contains it |
| `oidc-sub:<sub>` | one person (the provider's stable subject id) |
| `oidc-client:<client id>` | a program sending the provider's access tokens (`azp` / `client_id`) |

```bash
curl -s -X POST "$G/v1/grants" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"subject": "oidc-group:graph-analysts", "tenant": "*", "level": "read"}'
curl -s -X POST "$G/v1/grants" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"subject": "oidc-role:graph-admin", "tenant": "*", "level": "admin"}'
```

Groups and roles are read from the ID token, and from the provider's access token when it is a JWT
for graphos's audience. They are taken at sign-in: a change at the provider applies at the next
sign-in, a grant change in graphos applies at once. For someone removed at the provider, an admin
ends their sessions: `DELETE /v1/sessions?subject=oidc-sub:<sub>` (an access token already issued
lasts until it expires).

**An ID token is not an API token** ([ADR-0019](../adrs/ADR-0019-sso-id-tokens-and-browser-binding.md)):
graphos refuses one sent as a bearer. Setting `GRAPHOS_OIDC_AUDIENCE` to an audience of the API's
own, not the client id, is the stronger arrangement, and a provider that signs its access tokens like
its ID tokens (Dex) needs it for programs and forwarded tokens to work.

**Programs.** A program holding provider credentials sends the provider's access token as the
bearer. Its `aud` must be `GRAPHOS_OIDC_AUDIENCE` (default: the client id), and its grants come
from `oidc-client:<its client id>` (and its subject, groups and roles). The Python client takes
such tokens with `BearerAuth(source)`.

## 4a. An application that calls graphos for its users

When people use graphos through another application (a portal or an API in front of graphos),
the audit log and the access checks can still be per person: the application **forwards the
person's own access token** from the identity provider, instead of calling graphos with its own
service account.

- **What the application sends:** `Authorization: Bearer <the person's access token>` on every
  call to graphos. graphos validates it at the provider (signature, issuer, expiry) and takes the
  person's grants from their subject, groups and roles, as for a sign-in. No graphos session is
  created and nothing else is needed.
- **Audience:** the token must be issued for graphos's API: its `aud` must be
  `GRAPHOS_OIDC_AUDIENCE` (by default graphos's client id). At most providers this means
  requesting a token for graphos's API scope, or an on-behalf-of exchange of the application's
  own user token for one with graphos's audience. A token for another audience is refused (401).
- **Name in the audit log:** the claim `GRAPHOS_OIDC_CONSUMER_CLAIM` (default
  `preferred_username`). A token carrying a name (`preferred_username`, `email` or `name`) is a
  person; one without is a program and is recorded by its client (`azp`).
- **Groups:** read from `GRAPHOS_OIDC_GROUPS_CLAIM` (default `groups`) in the access token; grant
  access to `oidc-group:<group>` (§4).
- **Lifetime and revocation:** graphos checks each token as it comes, so it is valid until it
  expires at the provider (often 5–60 minutes); revoking it at the provider takes effect at its
  expiry. Removing a grant in graphos takes effect at once (graphos keeps no user of its own for
  such a person: access is what the grants to their subject, groups and roles allow).

An audit line for such a call (`graphos.audit`, one JSON line on stdout):

```json
{"event": "write", "logger": "graphos.audit", "method": "POST", "path": "/v1/tenants",
 "consumer": "a.nalyst", "subject": "oidc-sub:u-7", "via": "oidc", "args_hash": "…", "status": 200, "elapsed_ms": 12}
```

With a service account instead, every line carries that account's name, and the application
must keep its own record of who asked. Tested in `tests/test_oidc_db.py`
(`test_an_analysts_token_passed_on_is_audited_as_the_analyst`).

## 5. Checking it works

1. `curl -s $G/v1/auth/config` shows the issuer and client id.
2. Open the UI in a private window: it goes to the provider and back without a prompt, then shows
   the sign-in page with **Sign in with SSO**.
3. Sign in at the provider: back in graphos, on a tenant your grants allow.
4. Reload: signed in again without a prompt (single sign-on).
5. Sign out: back to the sign-in page, and a reload does not sign you in again.

## 6. When it does not work

| Symptom | Likely cause |
|---|---|
| graphos logs `single sign-on: … names issuer …` at start | `GRAPHOS_OIDC_ISSUER` differs from the discovery document's `issuer`. |
| The provider reports an invalid redirect URI | The UI's `/auth/callback` is not registered exactly, or not in `GRAPHOS_OIDC_REDIRECT_URIS`. |
| graphos logs *the identity provider refused the code* | The client is confidential (wants a secret), PKCE is not enabled, or the provider only accepts code exchanges from a browser. |
| Signed in, but no tenant | No grant matches: compare the ID token's groups/roles claims with `GET /v1/grants`. |
| Groups or roles missing | They are not added to the **ID token**, or the claim name differs from `GRAPHOS_OIDC_GROUPS_CLAIM` / `GRAPHOS_OIDC_ROLES_CLAIM`. |
| The provider asks to confirm sign-out | It received no `id_token_hint`: sessions started before graphos kept the ID token; a new sign-in fixes it. |
| *the identity provider could not be reached* | No outbound access from graphos's API to the provider, or the timeout is too short. Passwords keep working meanwhile. |
| Programs' provider tokens get 401 | Their `aud` is not `GRAPHOS_OIDC_AUDIENCE`, they come from another issuer, or they are ID tokens (the log says so): send the access token. |
| *This sign-in was not started here* | The callback came without the starting tab's value: another tab or browser, or the sign-in was started again meanwhile. Start again. |

---

## Example: Keycloak

The setup used to test graphos's single sign-on (Keycloak 26).

- **Issuer:** `https://<keycloak host>/realms/<realm>`
- **Client:** *Client authentication* off, *Standard flow* on, *Direct access grants* off; *Valid
  redirect URIs* `https://graphs.example.com/auth/callback`; *Valid post logout redirect URIs*
  `https://graphs.example.com/*`; *Web origins* empty; *Advanced → PKCE method* `S256`.
- **Groups:** a *Group Membership* mapper on the client's dedicated scope, claim `groups`, *Full
  group path* off, *Add to ID token* on.
- **Roles:** realm roles arrive as `realm_access.roles`: set
  `GRAPHOS_OIDC_ROLES_CLAIM=realm_access.roles`.

As an importable client:

```json
{
  "clientId": "graphos", "publicClient": true, "standardFlowEnabled": true,
  "implicitFlowEnabled": false, "directAccessGrantsEnabled": false,
  "redirectUris": ["https://graphs.example.com/auth/callback"], "webOrigins": [],
  "attributes": {"pkce.code.challenge.method": "S256",
                 "post.logout.redirect.uris": "https://graphs.example.com/*"},
  "protocolMappers": [{
    "name": "groups", "protocol": "openid-connect",
    "protocolMapper": "oidc-group-membership-mapper",
    "config": {"full.path": "false", "id.token.claim": "true",
               "access.token.claim": "true", "claim.name": "groups"}
  }]
}
```
