# graphos usage guide

A practical guide to integrating with graphos, a multi-tenant property-graph service (FastAPI on
PostgreSQL 18 + Apache AGE 1.8). The service code is the reference: routers live in
`services/graphos/src/graphos/api/` and wire contracts in `services/graphos/src/graphos/contracts/`.
The live OpenAPI schema is served at `/openapi.json`, and read as Swagger UI at `/docs` or as
ReDoc at `/redoc`. graphos serves both pages' scripts itself (`/api-docs-assets/`), so they work in
a browser without internet access, and nothing on them calls out: no CDN, no web fonts, and Swagger
UI's online validator is off.

Examples use tenant `acme`, vertex labels `User`, `Document` and `Tag`, and edge labels `AUTHORED`,
`FOLLOWS`, `TAGGED_WITH` and `WRITTEN_BY`.

---

## 1. Quick start

### 1.1 Secrets, stack, signing in

```bash
bash scripts/init-secrets.sh                      # or: pwsh scripts/init-secrets.ps1
docker compose -f docker-compose.graphos.yml up -d
curl -s http://localhost:8080/readyz              # {"status":"ready","registered_tenants":0}

export G=http://localhost:8080
# The first admin is graphos / graphos, and its password must be changed before anything
# else (§2); jq reads the answers.
T=$(curl -s -X POST "$G/v1/auth/login" -H "Content-Type: application/json" \
  -d '{"user": "graphos", "password": "graphos"}' | jq -r .access_token)
export TOKEN=$(curl -s -X POST "$G/v1/me/password" -H "Authorization: Bearer $T" \
  -H "Content-Type: application/json" \
  -d '{"current": "graphos", "new": "choose-your-own-password"}' | jq -r .access_token)
```

`TOKEN` is valid for 15 minutes; sign in again (`POST /v1/auth/login` with the new password) for
another. `init-secrets.sh` is idempotent (it never overwrites a file). In
`services/graphos/deploy/secrets/` it creates two files: `graphos_pw.txt` (the database
superuser's password, used only by the init scripts) and `graphos_app_pw.txt` (the password of
`graphos_app`, the role the API connects as). The compose
file publishes the API on `127.0.0.1:8080` only; put a reverse proxy in front of it for anything
beyond local use, and set `GRAPHOS_FORWARDED_ALLOW_IPS` to the proxy's address (§11).

The bundled database is PostgreSQL 18 with AGE 1.8, on the volume `graphos_data_pg18`. A stack
that ran PostgreSQL 16 (volume `graphos_data`) upgrades through 0.16.0 first, whose compose file
moves the data there by itself: see [Upgrading the database](upgrade-postgresql-18.md).

`graphos_app` is created by `services/graphos/deploy/db-init/01-app-role.sh`. Like every script in
`db-init/`, it runs only when the data volume is empty. graphos-api also creates it at start, as
the superuser, when it is missing and `GRAPHOS_DB_ADMIN_USER` is set (the compose sets it; see
[installation §2](installation.md#the-databases-set-up)), so a deployment can do without the
`db-init/` mount. It never changes a role that exists.

### 1.2 Register a tenant (admin, or `create_tenants`)

```bash
curl -s -X POST "$G/v1/tenants" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "acme",
       "vertex_labels": ["User", "Document", "Tag"],
       "edge_labels": ["AUTHORED", "FOLLOWS", "TAGGED_WITH"]}'
# → {"tenant":"acme",...,"n_resolve_rules":0,"n_resolver_indexes":0,"status":"bootstrapped"}
```

### 1.3 Write, then read

```bash
curl -s -X POST "$G/v1/acme/graph/nodes" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"nodes": [
        {"id": "u1", "label": "User",     "properties": {"name": "Ada", "team": "core"}},
        {"id": "u2", "label": "User",     "properties": {"name": "Lin", "team": "core"}},
        {"id": "d1", "label": "Document", "properties": {"name": "Design notes", "lang": "en"}}]}'

curl -s -X POST "$G/v1/acme/graph/edges" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"edges": [
        {"src_id": "u1", "src_label": "User", "dst_id": "d1", "dst_label": "Document",
         "type": "AUTHORED", "properties": {"at": "2025-11-12T10:00:00Z"}},
        {"src_id": "u2", "src_label": "User", "dst_id": "u1", "dst_label": "User", "type": "FOLLOWS"}]}'
# → {"tenant":"acme","edges_upserted":2,"edges_skipped":0,"by_type":{...},"elapsed_ms":…}

curl -s "$G/v1/acme/graph/nodes/u1" -H "Authorization: Bearer $TOKEN"
# → {"tenant":"acme","external_id":"u1","label":"User","properties":{"id":"u1","name":"Ada",...},
#    "rev":1,"etag":"\"844424930131969.1\"","elapsed_ms":…}
curl -s "$G/v1/acme/graph/neighbors?node_id=u1" -H "Authorization: Bearer $TOKEN"
curl -s "$G/v1/acme/graph/search?q=design&label=Document" -H "Authorization: Bearer $TOKEN"
```

### 1.4 Python client

```python
# pip install graphos-client   (import name graphos_client)
import asyncio
from graphos_client import EdgeUpsert, GraphosClient, NodeUpsert, PasswordAuth

async def main(user: str, secret: str) -> None:
    auth = PasswordAuth(user, secret)          # signs in, renews its token by itself
    async with GraphosClient(base_url="http://localhost:8080", tenant="acme", auth=auth) as g:
        await g.register_tenant(vertex_labels=["User", "Document", "Tag"],      # create_tenants
                                edge_labels=["AUTHORED", "FOLLOWS", "TAGGED_WITH"])
        await g.upsert_nodes([NodeUpsert(id="u1", label="User", properties={"name": "Ada"})])
        await g.upsert_edges([EdgeUpsert(src_id="u1", src_label="User", dst_id="d1",
                                         dst_label="Document", type="AUTHORED")])
        node = await g.get_node("u1")                                         # None on 404
        hits = await g.search("ada", label="User", limit=10)
        print(node, hits.nodes)

asyncio.run(main("app", "<the service account's secret>"))
```

The constructor takes keyword arguments only: `base_url`, `tenant`, `auth=None` (a
`PasswordAuth`, or a `BearerAuth`, §2), `token=None` (a bearer token used as is), `timeout_s=30.0`,
`retries=3`, `retry_backoff_s=0.5` and `transport=None` (an `httpx` transport of your own). With
neither `auth` nor `token`, it signs in as `GRAPHOS_USER` / `GRAPHOS_PASSWORD` when both are set,
and sends no token otherwise. `PasswordAuth` signs in before the first request, signs in
again at 80% of the token's lifetime, and once more on a `401` (then sends the request again; safe
for writes, since graphos checks the token before doing anything). Errors raise `GraphosError` (`.status_code`, `.detail`); a
503 raises its subclass `GraphosNotReady`. The client retries network errors and 5xx responses other
than 504 and 507 (a full database disk), but never a read/write timeout, nor the long or one-off calls: `edges:resolve`,
`recompute-communities`, `metrics:compute`, `snapshot-import`, vacuum, Cypher queries, a restore,
a delete with `drop_data`, job submissions and cancels. Every method is listed in the
[client's README](../../clients/python/README.md#what-the-client-covers). Without a wrapper (use
HTTP): users, grants and sign-in (`/v1/users`, `/v1/grants`, `/v1/auth/*`, `/v1/me/password`),
`PATCH /v1/me/preferences`, `GET …/graph/properties` and `properties:check`,
`snapshot-import?properties=report`, `property` and `refresh` on `catalogue`, and `limit` on
`/communities`.

---

## 2. Users, sign-in and access

graphos has **users** and **grants**, not static tokens. A user is a person (who signs in to the web
UI) or a service account (a program); both sign in with a name and a password, a service account's
password being its secret. Only a scrypt hash of it is stored.

**Signing in.** `POST /v1/auth/login {"user", "password"}` answers an access token, valid
`expires_in` seconds (`GRAPHOS_ACCESS_TOKEN_TTL_S`, 900). Send it as `Authorization: Bearer <token>`.
The same token opens the MCP endpoint for agents, `/mcp` ([agents.md](agents.md)).
A person also gets a `refresh_token`: `POST /v1/auth/refresh {"refresh_token"}` answers a new pair
and the old refresh token stops working; one used twice ends the whole session (someone else has
it). Sessions end after `GRAPHOS_SESSION_IDLE_S` (3600) without a refresh and
`GRAPHOS_SESSION_MAX_S` (43200) in all; `POST /v1/auth/logout {"refresh_token"}` ends one. A service
account gets no refresh token: its client signs in again (the Python client does it by itself).
Sign-in failures answer 401 with one message whatever the cause; `GRAPHOS_LOGIN_MAX_FAILURES` (5)
wrong passwords lock the account for `GRAPHOS_LOGIN_LOCKOUT_S` (900), and more than
`GRAPHOS_LOGIN_ATTEMPTS_PER_MIN` (20) attempts a minute from one address answer 429.

**The first admin.** On a first start (no user), graphos creates the admin user **`graphos`**
with the password **`graphos`** (as Neo4j starts with `neo4j` / `neo4j`), or with the password in
`GRAPHOS_ADMIN_PASSWORD_FILE` when that is set. That password must be changed at the first
sign-in, and graphos logs a warning at every start until it is: until then the admin's tokens allow only `POST /v1/me/password`,
`GET /v1/me` and logout (403 otherwise), and there is no setting to skip this. The file is read only
while graphos has no user. A lost admin password: `python -m graphos reset-admin-password` where
graphos runs (`docker compose exec graphos-api python -m graphos reset-admin-password`) prints a new
random one, again to be changed at the next sign-in, and restores a disabled or deleted `graphos`.
`GRAPHOS_LOCAL_ADMIN=false` refuses the `graphos` sign-in once other admins exist. Until the first
password is changed, anyone who can reach the API can sign in with it: keep graphos on a private
address (the compose file publishes it on `127.0.0.1` only) until you have.

**Levels.** A grant gives a subject (`user:<name>`) a level on a tenant, or on a name pattern where
`*` matches anything (`sol_*`, `*`). Levels include the ones before them:

| Level | May |
|---|---|
| `read` | every operation that changes nothing: reads, search, aggregates, the schema, the change feed, jobs |
| `write` | + node and edge writes (single, batch, bulk, snapshot import), `edges:resolve`, the cache |
| `maintain` | + publish schema (re-register: labels, types, declared pairs, hierarchy, indexes, `strict_endpoints`, label styles, property schema; remove a declared pair; inspect the spec), check the stored rows against the property schema, recompute groups, compute metrics, save and delete the console's saved queries |
| `owner` | + give and take access to this tenant (any level, `owner` included), unregister it, restore it, delete it with its data |

Two global rights: `create_tenants` on a pattern (register a new tenant whose name matches, and
become its `owner`, as the creator of a PostgreSQL database owns it; also re-register any existing
tenant that matches) and `admin` (everything: users, every grant, `/v1/db/*`, vacuum). A user's level
on a tenant is the highest of its grants that match; a wrong tenant answers 403 before any SQL.
`/openapi.json` shows the access each operation needs as its bearer scope (`read`, `write`,
`maintain`, `owner` or `admin`); an admin passes every one. `POST /v1/tenants` shows `maintain` and
also accepts `create_tenants` on a pattern the name matches. Reads sent as `POST` (`nodes:scan`, `edges:scan`, `induced_edges`,
`scoped_subgraph`, `sample_subgraph`, `nodes/aggregate`, `edges/aggregate`, `community-ids`) need
only `read`.

**Managing access.**

| Endpoint | Who | Does |
|---|---|---|
| `GET /v1/users` | admin | users and service accounts |
| `POST /v1/users {"name", "kind": "person" \| "service"}` | admin | create; the answer carries its password once (a person changes it at the first sign-in) |
| `PATCH /v1/users/{name} {"disabled"}` | admin | disable or enable; a disabled user's tokens stop at once |
| `POST /v1/users/{name}:reset-secret` | admin | a new password or secret, shown once; every token and session of the user stops |
| `DELETE /v1/users/{name}` | admin | delete it and its grants |
| `GET /v1/grants?subject=&tenant=` | anyone | admins see every grant; others their own and those on the tenants they own |
| `POST /v1/grants {"subject", "tenant", "level"}` | admin, or the tenant's owner | grant; an owner only on its tenant's exact name, never a pattern, `create_tenants` or `admin` |
| `DELETE /v1/grants?subject=&tenant=&level=` | the same | revoke |
| `DELETE /v1/sessions?subject=user:<name>\|oidc-sub:<sub>` | admin | end every session of that person; `{"ended": n}` |
| `POST /v1/me/password {"current", "new"}` | a user | change your password (12 characters at least, not your name); every other session ends and the answer carries new tokens |

Changes apply at once on every replica: tokens carry their user's version, which a password change,
reset or disable bumps, and grants are read from memory on every request and reloaded on every
replica through a Postgres `NOTIFY`. graphos refuses to disable, delete or revoke its last admin.
The web UI's Access page does all of this for graphos users and service accounts. It lists grants
to single sign-on identities (`oidc-group:` and the others below) and removes them; add those with
`POST /v1/grants`.

**For example**, a service that creates one tenant per solution and writes to it:

```bash
curl -s -X POST "$G/v1/users" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "loader", "kind": "service"}'                 # → {"user": {…}, "password": "<secret>"}
curl -s -X POST "$G/v1/grants" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"subject": "user:loader", "tenant": "sol_*", "level": "create_tenants"}'
# The service: GRAPHOS_USER=loader GRAPHOS_PASSWORD=<secret>; its client signs in and renews.
```

These endpoints need no token: `/healthz`, `/readyz`, `/metrics`, `/v1/info`, `/`, `/docs`, `/redoc`,
`/openapi.json`, `/api-docs-assets/`,
`/v1/auth/login`, `/refresh`, `/logout`, `/config`, `/oidc/start`, `/oidc/callback`, and for MCP
clients `/.well-known/oauth-protected-resource[/mcp]` and, without single sign-on, graphos's
sign-in for them: `/.well-known/oauth-authorization-server` and `/oauth/authorize`, `/login`,
`/token`, `/register`, `/revoke` ([agents guide](agents.md)). `/mcp` itself takes the same tokens
as the API.

`GET /v1/me` tells a signed-in user who it is: `{"consumer", "kind", "via", "admin",
"must_change", "tenants", "levels", "create_tenants", "preferences"}` (`via`: `password` or `oidc`), where `tenants` lists the registered tenants it may use
(all of them for an admin) and `levels` its level on each. The web UI uses it to offer the right
tenants and controls.

`preferences` is what the user chose in the web UI, kept by graphos so that it follows them to any
browser and nothing is stored in the browser: `theme` (`auto`, `light`, `dark`) and `last_tenant`
(opened at the next sign-in when the address names none). `PATCH /v1/me/preferences` changes them
(JSON Merge Patch: `{"theme": "dark"}`; `null` removes one) and answers all of them. Only those
names are kept, each with the values it takes (422 otherwise), so the document never holds free
text or personal data; it is stored as one JSON document per user and deleted with the user.

`GRAPHOS_AUTH_DISABLED=true` turns all of this off: every request is an anonymous admin. Use it for
local development only.

### Single sign-on (OpenID Connect)

graphos accepts people signed in at any OpenID Connect provider, found through its discovery
document; the setup is in [sso.md](sso.md). Register graphos at the provider **once**, as a public
client with PKCE (no secret) whose redirect URI is the UI's `/auth/callback`
(`https://graphs.example.com/auth/callback`), then set:

```
GRAPHOS_OIDC_ISSUER=https://idp.example.com/realms/acme   # <issuer>/.well-known/openid-configuration
GRAPHOS_OIDC_CLIENT_ID=graphos
GRAPHOS_OIDC_REDIRECT_URIS=["https://graphs.example.com/auth/callback"]
# Optional:
GRAPHOS_OIDC_AUDIENCE=graphos            # aud of provider tokens sent to the API; default: the client id
GRAPHOS_OIDC_SCOPES=openid profile email
GRAPHOS_OIDC_DISPLAY_NAME=SSO            # the button: "Sign in with SSO" (or the provider's name)
GRAPHOS_OIDC_CONSUMER_CLAIM=preferred_username
GRAPHOS_OIDC_GROUPS_CLAIM=groups         # dotted paths work: realm_access.roles
GRAPHOS_OIDC_ROLES_CLAIM=roles
# Access from the start: <group|role|sub|client>:<name>=<level>[@<tenant>], separated by ';'
GRAPHOS_OIDC_GRANTS="group:graph-admins=admin; group:analysts=read@sales_*"
```

**In the UI.** Every page load first tries a silent sign-in (`prompt=none`): someone already
signed in at the provider, for any application, comes straight back signed in, on the page they
asked for; only someone without a provider session sees the sign-in page, which offers
"Sign in with SSO" and the graphos password form. graphos keeps the PKCE verifier and nonce
(`graphos_meta.oidc_pending`, 5 minutes, single use), exchanges the code itself and validates the
ID token (signature against the provider's published keys, issuer, audience, nonce, expiry). The
browser receives graphos's own access token (in page memory) and session (the HttpOnly
`graphos_session` cookie); of the provider's tokens only the ID token reaches it, in the sign-out
URL, and graphos refuses it as an API token. A program that drives these two calls keeps the
`binding` that `start` answers and sends it with the `callback`. Signing out also ends the provider session (`end_session_endpoint`), with the ID
token as `id_token_hint` (kept server-side with the session) so the provider does not ask to
confirm. The UI needs
no setting of its own: it reads `GET /v1/auth/config`.

| Endpoint | Does |
|---|---|
| `GET /v1/auth/config` | `{"password": true, "oidc": {issuer, client_id, scopes, display_name} \| null}` |
| `POST /v1/auth/oidc/start {"redirect_uri", "return_to", "silent"}` | the provider's authorization URL to open |
| `POST /v1/auth/oidc/callback {"state", "code"}` (or `"error"`) | graphos's tokens and `return_to`; an `error` such as `login_required` answers 401 |
| `POST /v1/auth/logout` | `{"end_session_url"}` for a session signed in at the provider |

**Access.** A first sign-in creates nothing. What someone signed in at the provider may do comes
from grants on `oidc-sub:<sub>`, `oidc-group:<group>`, `oidc-role:<role>` and
`oidc-client:<client id>`, together:

```bash
curl -s -X POST "$G/v1/grants" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"subject": "oidc-group:graph-analysts", "tenant": "*", "level": "read"}'
curl -s -X POST "$G/v1/grants" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"subject": "oidc-role:graph-admin", "tenant": "*", "level": "admin"}'
```

Without a matching grant the person signs in but sees no tenant. Groups and roles are read from the
ID token, and from the provider's access token when it is a JWT for graphos's audience; they are
taken at sign-in, so a change at the provider applies at the next sign-in, while a grant change in
graphos applies at once. A session signed in at the provider renews with its refresh token for up
to `GRAPHOS_SESSION_MAX_S`; a person disabled at the provider keeps it until then (or until the idle
limit when unused).

**Programs** that already hold provider credentials (client-credentials grant) may send the
provider's access token as the bearer instead of a graphos service account: graphos validates it
(issuer, `GRAPHOS_OIDC_AUDIENCE`, signature, expiry) and applies the grants of its subject, groups,
roles and `oidc-client:<azp>`. The Python client takes such tokens through
`BearerAuth(source)`, where `source` is an async callable answering `(token, seconds valid)`.

graphos needs outbound HTTPS to the provider (discovery, keys, token endpoint). If the provider is
unreachable at start, graphos starts anyway and graphos passwords keep working.

---

## 3. Tenant registration

`POST /v1/tenants`: `create_tenants` on a matching pattern for a new tenant (the caller becomes its
owner), `maintain` on it (or a matching `create_tenants`) to re-register one. The body is
`TenantSpecBody`:

| Field | Type | Rule |
|---|---|---|
| `name` | str | `^[A-Za-z][A-Za-z0-9_]{0,62}$`. Becomes the AGE graph and Postgres schema name. |
| `vertex_labels` | list[str] | each must match `^[A-Z][A-Za-z0-9_]{0,62}$` |
| `edge_labels` | list[str \| `{name, resolve_rule}`] | same pattern; `resolve_rule` is covered in §9 |
| `property_indexes` | list of `{label, properties, kind, unique, name}` | indexes on vertex-label properties (see below) |
| `generated_columns` | list of `{label, column, property, type}` | stored columns computed from a property (see below) |
| `label_hierarchy` | dict child→parent | both labels must be in `vertex_labels`, and a label cannot be its own parent; reads on the parent see the child's rows |
| `meta` | dict[str, str \| null] | free-form notes about the tenant; on a merge, `null` removes a key |
| `search_indexes` | dict name → `{labels, properties, analyzer, language}` | named search indexes for ranked search (§5, *search*); name `^[a-z][a-z0-9_]{0,39}$` |
| `edge_endpoints` | dict edge type → list of `{src, dst}` (or `[src, dst]`) | the label pairs each relationship type may join; see *Declared endpoints* below. At most 5000 pairs per request. |
| `strict_endpoints` | bool, optional | refuse edge writes outside the declared pairs; omitted: unchanged (off for a new tenant) |
| `community_algorithm` | `louvain` \| `leiden`, optional | the algorithm a community recompute uses when its request names none (§8, *Communities*); omitted: unchanged (`louvain` for a new tenant, never empty) |
| `display` | `{vertex: {label: {color, caption, size_by, icon} \| null}, edge: {type: {color, caption} \| null}}` | how the web UI draws each label and edge type; see *Label styles* below |
| `property_schema` | `{mode, vertex: {label or *: entry \| null}, edge: {type or *: entry \| null}}` | the properties each label and edge type carries, and how strictly writes are held to them; see *Property schema* below |
| `deprecated` | `{vertex: {label: entry \| null}, edge: {type: entry \| null}}` | labels, edge types and properties on their way out, with what replaces them; see *Changing a schema* below |

**Merge vs replace.** By default, re-registering merges the incoming spec into the stored one.
Labels, indexes, generated columns, the hierarchy and rules are unioned, and `meta` keys are
overwritten; a `meta` key sent as `null` is removed (`{"name": "acme", "meta": {"draft": null}}`). Search indexes are merged by name: declaring a name again replaces its definition. A
bare `{"name": "acme"}` therefore never shrinks a tenant. `?force_shrink=true`
replaces the stored spec instead. Labels removed this way are **not** dropped from AGE; their tables
and data stay in place. In both modes graphos then serves the stored (merged) spec: the response's
`vertex_labels` / `edge_labels` are the merged sets, and a partial re-registration does not hide
labels registered earlier. A `label_hierarchy` that breaks the rule above returns 422.

**Declared endpoints.** A relationship type can declare the label pairs it joins:
`"edge_endpoints": {"CALLS": [["Function", "Function"]], "DEFINES": [{"src": "File", "dst": "Symbol"}]}`.
They are the schema's associations: `GET /v1/{tenant}/schema` serves them and the web UI draws the
schema from them. Each type and label must be registered, already or in the same request (else
422). Pairs are added to the declared ones on every registration and never removed by a merge; a
child label satisfies a pair declared for its parent (`File -[DEFINES]-> Function` is declared when
`Function` inherits `Symbol`). `DELETE /v1/tenants/{name}/edge_endpoints?type=&src=&dst=` removes
one pair (`maintain`; no data is touched). With `?force_shrink=true`, a request that states
`edge_endpoints` replaces the declared pairs; one that leaves the field out keeps them.

With `"strict_endpoints": true`, graphos refuses an edge write of a declared type between labels its
pairs do not cover: `POST …/graph/edges` answers 400 for the whole batch, `edges:bulk` counts the
line in `rows_invalid`, and `edges:resolve` leaves those label pairs out (its result says how many).
The message reads `File-[CALLS]->Class is not declared: CALLS may join Function->Function. …`; it
does not say "not registered", so clients that re-register on schema drift are not set off. A type
that declares no pairs accepts any pair, strict or not, and edges already stored are never touched.
Snapshot imports restore edges as they were saved. Declared pairs and the setting are stored apart
from the spec (`graphos_meta.edge_endpoints`, `graphos_meta.tenant_settings`), so a server that
predates them cannot drop them when it rewrites a spec.

**Label styles.** `display` says how the web UI draws each vertex label and edge type, the same for
everyone on the tenant:

```json
{"name": "acme", "display": {
  "vertex": {"Person": {"color": "#5FA584", "caption": "full_name", "size_by": "graphos_pagerank", "icon": "person"},
             "Document": {"color": "#C9825B", "caption": "title", "icon": "document"}},
  "edge": {"AUTHORED": {"color": "#8D97AE", "caption": "role"}}}}
```

`color` is `#RRGGBB` (stored upper case); `caption` the property drawn as the name (default `name`,
else the id); `size_by` a numeric property the node's size follows (a metric, §8); `icon` one of
`person`, `people`, `building`, `document`, `folder`, `code`, `function`, `database`, `server`,
`cloud`, `package`, `tag`, `link`, `calendar`, `location`, `mail`, `key`, `lock`, `shield`, `bug`,
`star`, `flag`, `chart`, `settings`, `globe`, `book`, `cpu`, `branch`, `message`, `box`. Every key
is optional. Each label or type must be registered, already or in the same request (else 422). On
a merge an entry declared again replaces the stored one and `null` removes one
(`{"display": {"vertex": {"Person": null}}}`); entries left out stay. A label without an entry takes
its parent's colour (`label_hierarchy`), else the UI's own. The dry run warns about a colour too
close to the light or the dark canvas. `GET /v1/{tenant}/schema` serves `display` to every reader;
it is in the schema file and the change feed (`display` entries as `vertex:Person`, `edge:AUTHORED`).
Cosmetic: no effect on data, queries or validation.

**Property schema.** `property_schema` declares the properties each vertex label and edge type
carries, and how strictly writes are held to them:

```json
{"name": "acme", "property_schema": {
  "mode": "warn",
  "vertex": {
    "*": {"properties": {"source": {"type": "string", "required": true}}},
    "Person": {"description": "Someone who writes", "properties": {
      "name": {"type": "string", "required": true},
      "email": {"type": "string", "pattern": "[^@]+@[^@]+", "recommended": true},
      "born": {"type": "string", "format": "date"}}}},
  "edge": {"AUTHORED": {"undeclared": "warn", "properties": {
    "role": {"type": "string", "enum": ["lead", "co", "editor"]},
    "share": {"type": "number", "minimum": 0, "maximum": 1}}}}}}
```

`mode` is `off` (stored, served and exported; nothing checked), `warn` (rows are checked, written
anyway and counted) or `strict` (a row with an error is refused). Omitted, it stays as registered
(`off` for a new tenant). An entry may set its own `mode` and
`undeclared`. Per property: `type` (`string`, `number`, `integer`, `boolean`, `array`, `object`,
`any`; JSON types, so `true` is not a number and `1.0` not an integer), `required` (absent or
`null` is an error), `recommended` (absent is a warning only, in any mode), `enum`, `pattern` (a
full match, Python `re`), `format` (`date`, or `date-time` with an offset or `Z`), `minimum` and
`maximum` (inclusive), `items` (an array's items: `type`, `enum`, `pattern`) and `description`.
`undeclared` says what happens to keys no definition names: `allow` (the default), `warn` or
`reject`. `id` may declare a `pattern` only; `graphos_*` and `community_id` are written by graphos
and cannot be declared.

Definitions combine: `*` first, then the label's ancestors (`label_hierarchy`), then the label's own
entry. A later entry may add rules to a property (`required`, a narrower `enum`) but not change its
type (else 422). Each label or type must be registered, and patterns must compile (else 422). On a
merge an entry declared again replaces the stored one and `null` removes one; entries left out stay.

Every write path checks the row as sent: `POST …/graph/nodes` and `…/edges` answer 422
(`application/problem+json`: `violations`, the first 100, and `total`) and write nothing; the bulk
and snapshot endpoints count the line in `rows_invalid` with the reason in `errors`; `PATCH` and
`POST …/properties` check the row the change leaves, under its lock. Responses count by
`<label or *>.<property>:<rule>`: `property_warnings` (written) and, on the bulk and snapshot
endpoints, `property_violations` (refused). `snapshot-import?properties=report` checks and counts
but refuses nothing, to restore data older than its definitions. Prometheus counts every problem
in `graphos_property_violations_total{kind,outcome,rule}` (no tenant label: `/metrics` needs no
sign-in).

`POST /v1/{tenant}/graph/properties:check` (`maintain`; `Prefer: respond-async` runs it as a
job) reads the stored rows as if every rule applied, whatever the mode, so a schema can be tried in
`off` before it is turned on: per label and type, rows read, rows with errors and warnings, counts
by rule, some example ids (`examples`, default 10) and the undeclared names the rows carry.
`labels` and `types` narrow it. `GET /v1/{tenant}/schema` serves `property_schema` to every reader,
as declared (only the keywords each definition states); it is in the schema file (version 2 when
present) and the change feed (entries as `vertex:Person`, the mode as `property_mode`).
`GET /v1/{tenant}/graph/properties` (`read`) serves what each registered label and type is checked
against: its mode, its rule for undeclared properties, and each property's definition combined from
`*`, the ancestors and its own entry, with the entry it comes from last (`source`).
In the web UI, the Schema page shows each label's and type's definitions and where they come from,
and maintainers edit them there (§11, *Web UI*).

**Indexes created automatically.** Per vertex label: `<Label>_properties_gin` (GIN on
`properties`), `<Label>_id_unique` (unique on the `id` property, so ids are unique within a label),
`<Label>_community_id`, and `<Label>_name_trgm` (trigram GIN on `name`, serves `/graph/search`). Per
edge label: unique and plain `(start_id, end_id)` indexes, an `end_id` btree, and partial indexes on
`end_community_id` and `start_community_id`. Any other property is indexed by declaring it in
`property_indexes`. A declared index serves the REST reads and Cypher alike (below).

**Property indexes.** A registration declares what to index, not how; graphos writes the SQL, as for
search indexes and resolve rules, and no SQL is accepted from a client. Each entry:

| Key | Default | Meaning |
|---|---|---|
| `label` | | a vertex label of the tenant (registered, or in the same request) |
| `properties` | | 1 to 4 property names, in index order |
| `kind` | `equality` | `equality`: a btree serving `where` filters (`=`, `!=`, `in`, `exists`) and sorting on those properties, as in `nodes:scan`, and the Cypher `WHERE` (`=`, `in`, `>`, `<`, `<=`, `is not null`) and `ORDER BY … LIMIT` of the console on them; best for short values (ids, keys, kinds). `trigram`: a trigram GIN serving the substring match of `/graph/search?property=…` on one text property |
| `unique` | `false` | no two nodes of the label may share the values (`equality` only): a write that would gets 409, and declaring it over nodes that already share values gets 422 |
| `name` | `<Label>_<properties>_<kind>_idx` | the Postgres index name; an index of that name that already exists is kept as it is |

graphos builds an `equality` index on what AGE compiles a Cypher property access to
(`agtype_access_operator(…)`), and its own `where` filters and sort keys read a property the same
way, so the planner uses one index for `nodes:scan` and for Cypher
([ADR-0017](../adrs/ADR-0017-cypher-form-property-indexes.md)): declare a property once. It is built
`CONCURRENTLY`, so writes go on while it is built, and the label's table is analyzed once after, because an
expression index has no statistics before. Values are compared as the type they were stored with:
`where year = 2001` matches the number 2001 and not the string `"2001"` (the filter used to compare their
text). `id` sorts by each label's unique id index; declare `{"label": "Document", "properties":
["id"]}` to serve a Cypher `WHERE` or `ORDER BY` on `id` (and a `where` on it). Property indexes are
on vertex labels: an edge's properties have none.

An `equality` index made before 0.16.3 is on the text form of its properties; it is rebuilt in the
new form, under its name, at the first start after the upgrade (or a registration that declares it),
concurrently, one index at a time. A unique one that cannot be rebuilt (values equal as agtype but not as text, such as
`1` and `1.0`) stays as it was, and says so in the log; the filters then no longer use it.

**Dropping one:** graphos never drops a declared index, and a merge never removes an entry from the
stored schema. Register the whole schema without it with `?force_shrink=true`, then
`DROP INDEX CONCURRENTLY "<tenant>"."<name>"` in the database; one that is only dropped is built
again at the next start (every stored schema is applied then), or at a registration that declares it,
because its entry is still declared.

**`>=` and Cypher.** AGE 1.6.0 and 1.8.0 register `>=` under the btree strategy number PostgreSQL
reads as `>` (apache/age#2587, fixed on AGE master and in no release yet), so a btree scan that
starts at a `>=` bound silently skips the rows equal to it: `n.age >= 30` returns fewer rows than a
scan of the table, and a closed range `n.age >= 30 AND n.age <= 40` loses its lower bound. `>`, `<`,
`<=` and `=` are right, and graphos's REST filters have no `>=` and its cursors use strict `>` and `<`.
So, on a database that has the bug (the console checks AGE's catalogue when it starts), the console
answers 400 to a Cypher query that contains `>=`, or `<=` with anything but a property on its left
(`30 <= n.age`), when the tenant's tables have an index on a property, however it was made (found in
the database within 30 s, and named in the answer); write `n.age > 30 OR n.age = 30`, or `n.age <= 30`.
It is decided per request, from the database, and not from the schema. A tenant with no such index is
not affected, and nor is a database with the fix. Cypher you run on the database yourself is not
guarded: the same rule applies to it. A list given as a parameter (`n.p IN $ids`) is not served by an
index as AGE plans it (apache/age#2582): it is tested against every row (about 0.9 s for 200 ids over
100,000 vertices, with or without an index). Match each id with
`UNWIND $ids AS i MATCH (n:Doc {id: i})` (93 ms), or write the list into the query, which an index serves.

**Generated columns.** `{label, column, property, type}` adds a stored column to a vertex label's
table, for reading it with SQL directly (reports, BI tools); graphos's own reads do not use it. `type`
is `text` (the value as text, any JSON type), `numeric` or `boolean` (the value when it is a JSON
number / boolean, otherwise `NULL`) or `jsonb`; a value of another type never fails a write. The
column name is lower case and may not be one graphos uses (`id`, `properties`, `start_id`, `end_id`,
`community_id`, `end_community_id`, `start_community_id`, any `graphos_…`). A column cannot change once registered
(422); adding one to a label that has nodes rewrites its table, so declare it early.

Before 0.6.0 both were SQL statements (`indexes`, and strings in `generated_columns`); a request
that still sends SQL in them gets 422, while the empty lists older clients send are accepted and
ignored. Specs stored by an earlier version are converted when the server
starts: see the [changelog](../../CHANGELOG.md).

```bash
curl -s -X POST "$G/v1/tenants" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  --data-binary @- <<'EOF'
{
  "name": "acme",
  "vertex_labels": ["User", "Document", "Tag"],
  "edge_labels": ["AUTHORED", "FOLLOWS", "TAGGED_WITH"],
  "property_indexes": [
    {"label": "Document", "properties": ["lang"]},
    {"label": "User", "properties": ["email"], "unique": true}
  ]
}
EOF
```

A `where` clause on `lang` in `nodes:scan` then uses the first index; the second refuses a second user
with the same `email`.

| Call | Effect |
|---|---|
| `GET /v1/tenants[?unregistered=true]` | `{"tenants": [TenantInfo…]}`: the tenants the caller may maintain (all for an admin). With `unregistered=true`, also `"unregistered": [{"name", "kind", "vertex_labels", "edge_labels", "created_at", "unregistered_at", "unregistered_by"}…]`: the unregistered tenants the caller owns (every one for an admin, orphans included, see below) |
| `GET /v1/tenants/{name}` | one `TenantInfo` (404 if unknown); `maintain` |
| `GET /v1/tenants/{name}/spec` | the whole schema as a file (see *Export and import a schema*); `maintain` |
| `POST /v1/tenants?dry_run=true` | what a registration would change, writing nothing (same levels as registering) |
| `DELETE /v1/tenants/{name}` | **Unregisters the tenant and keeps its data.** Its registration (schema, declared endpoints, settings) is set aside and the grants on its name stay, so it can be restored as it was. Returns `{"tenant", "status": "unregistered"}` (404 if not registered); `owner`. |
| `DELETE /v1/tenants/{name}?drop_data=true` | **Deletes the tenant for good**, registered or unregistered: its AGE graph and data, its registration, K/V cache, community map, finished jobs, change records (a reader holding a cursor into them gets 410) and the grants on its name. Cannot be undone: download the dataset first. 409 while a job is queued or running on it, or when an export, an import or a long query holds its tables for more than 5 s. Returns `{"tenant", "status": "deleted"}`; `owner` (an orphan: admin). |
| `POST /v1/tenants/{name}/restore` | Registers an unregistered tenant again, as it was. 404 if there is none by that name, 409 if it is registered or an orphan; `owner`. |
| `DELETE /v1/tenants/{name}/edge_endpoints?type=&src=&dst=` | Removes one declared label pair; 404 if it is not declared. |

Any token on a tenant, read-only included, can read its shape with `GET /v1/{tenant}/schema`:
`{"name", "vertex_labels", "edge_labels", "label_hierarchy", "search_indexes", "rule_edge_labels",
"edge_endpoints", "strict_endpoints", "community_algorithm", "display", "property_schema"}`. `display` and
`property_schema` list only what was declared: a key left out of an entry is left out here too.
It leaves out what only maintainers see (property indexes, generated columns, rule bodies, `meta`).

**Schema summary, for a model.** `GET /v1/{tenant}/schema/summary` (`read`) answers what an agent
needs before it writes a query, measured from the data rather than declared: each label with its
node count, parent and properties (the declared type, `required` and enum; the rows that hold the
property, its distinct values and, when there are at most 20, every value with its count and
JSON type: a string as it is, any other value as JSON, a long one cut and ending with `…`), the
label pairs per edge type with their counts, the search indexes, the saved queries with their
parameters, the `graphos_*` names graphos computes itself, the deprecated names with what replaces
them (`deprecated`) and the latest 20 renames (`renames`, newest first). Lists are capped (40 labels, 25
properties a label, 60 label pairs) and say how many there were; labels above 50,000 nodes are read
on a sample (`estimated`). `text` holds the same as compact text, and `?format=text` answers it
alone. Building it reads every label's properties (labels a few at a time), so the first call on a
large tenant takes seconds; it is then kept per tenant: fresh for five minutes, after which the
kept one is answered at once (`cached: true`) while a new one is built in the background. A schema
change drops it.

```text
graphos tenant acme: 2 labels with nodes, 1 label pairs with edges.
Labels (node count; property: type, rows, distinct values or the values):
- Person (5,300): name: string required, 5,300 rows, 5,280 distinct; status: string, 5,300 rows, 'ACT' 4,100, 'OLD' 1,200
- Doc (12,000): title: string, 12,000 rows, 11,950 distinct
Relationships ((source)-[:TYPE]->(target) edge count):
- (Person)-[:AUTHORED]->(Doc) 12,000
Use label, type, property names and values exactly as written here; look a property's values up (get_property_values) before filtering on one.
```

**Export and import a schema.** `GET /v1/tenants/{name}/spec` answers the tenant's whole schema as
a file (`<name>.schema.json`, format `graphos.schema`, version 1, 2 when it carries a
`property_schema`, 3 when it carries `deprecated`, 4 when its community algorithm is not the default;
a server that reads fewer versions refuses it). The file **is a registration
body**: posting it to `POST /v1/tenants` registers that schema, and changing `name` imports it into
another tenant (created when new, with `create_tenants`). It is lossless: labels, edge labels with
their resolve rules (one `{name, resolve_rule}` entry per rule), `label_hierarchy`,
`edge_endpoints`, `strict_endpoints`, search and property indexes, generated columns, `meta`,
`display`, `property_schema` and `deprecated`. It holds no data, grants, computed values or rename
history. Lists are sorted and
keys in a fixed order, so two exports of the same schema differ only in `_export.exported_at`, and
a diff in git shows only what changed.

```json
{
  "_export": {"format": "graphos.schema", "version": 1, "graphos": "0.7.0",
              "tenant": "acme", "exported_at": "2026-10-12T09:30:00Z"},
  "name": "acme",
  "vertex_labels": ["Document", "User"],
  "edge_labels": ["AUTHORED"],
  "…": "…"
}
```

Registration checks the `_export` header and ignores it otherwise: a file of another format, or of
a newer version than the server reads, is refused with 422; a body without one is a plain
registration. Import merges by default and replaces with `?force_shrink=true`, as any registration.

`?dry_run=true` checks the request as a registration would (names, label references, the label
hierarchy, a generated column that would change, a search index's labels and text-search language)
and answers what it would change, writing nothing:

```json
{"tenant": "acme", "exists": true, "mode": "merge", "status": "dry_run",
 "changes": {"added": {"vertex_labels": ["Invoice"], "property_indexes": ["Invoice(number) unique"]}},
 "warnings": ["generated column Document.kind is added to a label with about 120,000 nodes: its table is rewritten, writes to it wait meanwhile"],
 "breaking": [{"part": "vertex", "name": "Person", "change": "property_required",
               "detail": "Person.email: now required", "rows": 5300}]}
```

`changes` is what the change feed records when the registration is applied (`null` if nothing
would change; `registered: true` for a new tenant). `warnings` name what applying would cost or
could still fail on: a generated column on a label that has nodes, a unique property index over
values nodes already share (the dry run checks), a search index over more than 100,000 nodes, and,
when replacing, labels left out (their tables and data stay).

`breaking` lists the changes that make something that worked stop working, each with a stable
`change` code, a `detail` sentence and, for a label or type, `rows` (its row estimate):

| `change` | What stops working |
|---|---|
| `label_removed` | writes to a label or type left out of a replaced schema (its data stays) |
| `search_index_removed` | searches naming the index |
| `hierarchy_removed` | reads of the parent label no longer include the child's nodes |
| `resolve_rule_removed` | `edges:resolve` for the type |
| `strict_endpoints_on`, `endpoint_removed` | writes of a declared type outside its (remaining) declared pairs |
| `mode_strict` | rows breaking a rule, now refused where the label or type has rules |
| `undeclared_rejected` | rows with undeclared properties |
| `property_added_required`, `property_required` | rows without the property |
| `type_changed`, `enum_narrowed`, `pattern_changed`, `format_changed`, `items_changed`, `minimum_raised`, `maximum_lowered` | rows whose value the tighter rule refuses |

Property rules count only where the mode is `strict` (a warning refuses nothing), and a rule
declared on `*` or a parent label is listed once, under the name it is declared on. A registration
never rewrites rows: a tighter rule refuses a row's next write, and
`POST …/graph/properties:check` counts the rows that already break it. Additions and relaxations
(a new optional property, a wider enum, `warn` instead of `strict`) are never listed.

A registration carries at most 5,000 declared label pairs. A schema with more is imported in
several calls: the first with everything else (and `force_shrink` when replacing), the rest adding
pairs; the Python client's `import_schema` and the web UI do this.

While a tenant is unregistered, data-plane calls to it return 404. Its name is not free: registering
it again (`POST /v1/tenants`) restores it first, with the schema it had, for its owner or an admin,
and is refused (409) to anyone else, so a name someone else may create never hands them old data.
A registration that restores the tenant and then fails before its change record commits (a
unique index the data does not allow, say: 422) restores nothing: the tenant stays unregistered
exactly as it was (labels bootstrap created before failing stay as empty tables outside the
schema). To free the name, delete the tenant with its data (`?drop_data=true`). Unregistering,
restoring and deleting take the tenant's schema-write lock, as every schema write does, so none of
them lands half-way through a registration; they wait at most 30 s for another schema write of the
tenant (on any replica), or behind other tenants' schema writes holding this replica's
connections, then answer 409 `code: schema_busy`. Other schema writes wait at most 5 minutes.

A graph unregistered before 0.8.2 kept no registration: it is listed as an `orphan` (admins only).
An admin registers it again with its schema, or deletes it with its data; anyone else is refused
(409) when registering its name.

### Schema versions and `If-Match`

A tenant's schema has a version, served as the `ETag` of `GET /v1/{tenant}/schema`,
`GET /v1/tenants/{name}` and the exported document `GET /v1/tenants/{name}/spec`; any change to the
schema, its declared pairs or `strict_endpoints` changes it. Every schema write takes `If-Match`:
a registration (and its dry run), `schema:rename`, a label drop, a pair removal. When the schema
changed since the version sent, the write answers **412** with the current `ETag` and changes
nothing; read again, then decide. Each write answers the new `ETag`. `If-Match: *` means "if the
tenant is registered". A registration also takes `If-None-Match: *`: only a new tenant (412 when
it is registered, is unregistered and would be restored, or is a graph without a registration
it would adopt), for a program creating a tenant that someone may create at the same time; not
together with `If-Match` (422). Dry runs (of a registration or a rename) check `If-Match`
against the version they judged and answer it as their `ETag`.

This is how two people editing one schema keep each other's work: the web UI sends the version it
loaded, so the second of two saves made from it is refused ("Changed by someone else") and the
schema is read again, instead of silently undoing the first. `If-Match` stays optional on schema
writes (`GRAPHOS_REQUIRE_IF_MATCH` does not apply to them): a program that registers its schema on
every start works as before. Schema writes to one tenant run one at a time.

```bash
ETAG=$(curl -s -D - -o /dev/null "$G/v1/acme/schema" -H "$AUTH" | awk 'tolower($1)=="etag:" {print $2}' | tr -d '\r')
curl -s -X POST "$G/v1/tenants" -H "$AUTH" -H "If-Match: $ETAG" -H "Content-Type: application/json" \
  -d '{"name": "acme", "display": {"vertex": {"Doc": {"color": "#336699"}}}}'
```

The Python client returns it as `schema().etag` (and `get_tenant().etag`) and takes `if_match=` on
`register_tenant`, `import_schema`, the renames, `drop_label` and `remove_edge_endpoint`, and
`if_none_match=True` on `register_tenant`.

### A schema manager, and the drift report

A program that declares a tenant's schema from its code and registers it on every start, while
people edit the same schema in the web UI, would undo their changes, or fail on them, without
knowing ([ADR-0013](../adrs/ADR-0013-schema-manager-and-drift-reports.md), amended by
[ADR-0014](../adrs/ADR-0014-schema-manager-after-review.md)). Two things prevent it:

**A schema manager.** A tenant may name one schema manager, in a registration field like
`strict_endpoints`: `"schema_manager": "user:<name>"` (an existing, enabled graphos user or
service account), `"oidc-sub:<sub>"` (a caller signed in through the identity provider) or
`"self"` (the caller); `null` releases it; leaving it out, or naming the current one, keeps it.
Changing it needs `owner` on the tenant (the creator of a new tenant is its owner), so a program
names itself in its first registration and may do so again at every start without being an
owner. With authentication disabled, naming one is refused (422). `GET /v1/{tenant}/schema` and
`GET /v1/tenants/{name}` show `schema_manager` and `schema_manager_since`; the registration's
answer says which manager it left. Then:

- only the manager's schema writes may change the tenant's structure: labels, edge types, pairs,
  property definitions, deprecations, indexes (search indexes redefined included), rules, `meta`,
  `strict_endpoints` and the property mode. Anyone else's registration, rename, drop or pair
  removal that would change any of it answers **409**
  `{"detail", "code": "schema_managed", "schema_manager"}`, writing nothing. Declaring again what
  is stored is not a change, so it is not refused;
- styles (`display`) and the community algorithm stay everyone's with `maintain`;
- the registration says how its styles merge: `"display_merge": "entries"` (an entry sent
  replaces the stored one, `null` removes it) or `"missing_only"` (only the styles the tenant does
  not have are added; none is replaced or removed, and a replace keeps the stored styles of the
  labels and edge types it keeps). The manager's default is `missing_only`, so people's styles
  survive its starts; it sends `entries` to correct its own;
- being the manager grants nothing: each write still needs its level;
- unregistering and restoring a tenant keeps its manager; a registration that would restore a
  managed tenant is judged as that tenant, and restores nothing when refused;
- the web UI shows the structure read-only, names the manager, and lets an owner release it,
  or name or transfer it: themselves, or an account (picked from the accounts by an admin,
  typed by anyone else) (`GET /v1/me` gives the viewer's own `subject`, which the UI compares
  with the manager);
- the manager stays named when its user is deleted or disabled, and when authentication is turned
  off later (every write is then the anonymous admin's, which manages nothing): the structure
  stays locked until an owner releases it (`"schema_manager": null`);
- during a rolling upgrade from a server without managers, an older replica knows none of this:
  it does not refuse anyone's structural change, merges styles as `entries`, serves a different
  `ETag` for a managed tenant (a write may answer 412: read and send again), and its unregister
  or restore drops the manager. Upgrade every replica before relying on a manager;
- a registration that names its own caller the manager merges its styles as the manager's do,
  from that first call on, so claiming an existing tenant keeps the styles people set.

**The drift report.** A registration's dry run (`?dry_run=true`) answers `drift`: what the tenant
has that the body does not declare (`not_declared`), what a replace would remove (`removes`), the
entries the body would replace with a different value (`overwrites`), the settings it would
change (`settings`, as `[before, after]`), and the labels, edge types and pairs it would create
again after they were dropped or removed, by any route or by a replace (`recreates`, with when and
by whom). Items are named as the change feed names them. Nothing is refused for drift: what a
registration declares wins, and the report says what that will change. The dry run's `ETag` is
the version it was judged on: sent as `If-Match`, the registration applies exactly the preview.
The Python client's `ensure_tenant(..., on_drift="warn")` does both: it logs the report (what is
not declared at INFO, the rest at WARNING) and registers with that version; `"fail"` raises
instead when something would be overwritten, removed, changed or created again. When another
start registered in between (replicas starting together), it judges the new version once more.

```bash
curl -s -X POST "$G/v1/tenants?dry_run=true" -H "$AUTH" -H "Content-Type: application/json" \
  -d '{"name": "acme", "vertex_labels": ["Doc", "Team"], "schema_manager": "self"}' | jq .drift
```

### Changing a schema: deprecate, rename, drop

Registration only adds; these three change or remove names, so consumers can follow.

**Deprecate** (`maintain`, a registration): `deprecated` marks a label, an edge type or some of
their properties as on their way out, with what replaces them and why. An entry given again
replaces the stored one; `null` removes it.

```json
{"name": "acme", "deprecated": {
  "vertex": {"Docu": {"deprecated": true, "replaced_by": "Document", "note": "until 2027"},
             "Person": {"properties": {"mail": {"replaced_by": "email"}}}},
  "edge": {"CITES": {"deprecated": true}}}}
```

Writes naming a deprecated name still succeed, whatever the property schema's mode, and carry a
warning (`property_warnings`, rule `deprecated`, e.g. `"Person.mail:deprecated": 2`). The schema
(`GET /v1/{tenant}/schema`), the schema summary and MCP's `get_schema` show what is deprecated and
what replaces it; the web UI marks it on the Schema page.

**Rename** (`owner`): `POST /v1/tenants/{name}/schema:rename` with `{"kind": "label" |
"edge_type", "from": …, "to": …}`, or `{"kind": "property", "on": <label or type>, "from": …,
"to": …}`. `?dry_run=true` answers what it would change, writing nothing: the parts of the schema
that name it, graphos's indexes renamed with it (`[old, new]`), declared pairs, rows, and the saved
queries whose Cypher names it.

- A **label or edge type** is renamed in place, in one transaction: its rows keep their ids and
  edges, the label hierarchy and everything graphos keeps that names it follow (definitions,
  styles, declared pairs, property, search and resolver indexes, resolve rules, deprecations that
  name it as the replacement, the community map). Afterwards a write naming the old name answers
  409 with where it went (`'Docu' was renamed to 'Document' on 2026-10-19: use the new name`),
  and registering the old name again is refused the same way. Cypher naming the old label
  returns nothing rather than failing, so update the saved queries the answer lists: they are
  not rewritten. It waits at most 5 s for the tables (409 while an export or a long query holds
  them) and is refused while a job runs on the tenant.
- A **property** (on a vertex label, with the labels below it, or on an edge type) is renamed by a
  background job: 202, `Location: /v1/jobs/{id}`, with `progress` (`done`, `total`) on the job.
  Rows are rewritten in batches, each row a new revision, one `patch` change record per batch.
  While it runs, writes naming the old name carry a warning; once it is done they are refused
  (rule `renamed`, in any mode). Its definitions, deprecation, property and search indexes and
  styles follow at the end. Refused when rows carry both names, or a generated column, a resolve
  rule or a search index over other labels uses the property. A failed or cancelled rename resumes
  when asked again; one whose job a stop of graphos-api interrupted stays `running` and goes on by
  itself when the job runs again. Renaming `name` on a vertex label answers a warning: search without an index
  matches `name` by default, so ask it for the new property afterwards, or declare a search index.

Every rename is kept in the tenant's `renames` (oldest first: kind, from, to, on, when, who,
status), served by `GET /v1/{tenant}/schema` and `GET /v1/tenants/{name}`.

```bash
curl -s -X POST "$G/v1/tenants/acme/schema:rename?dry_run=true" -H "$AUTH" \
  -H 'content-type: application/json' -d '{"kind": "label", "from": "Docu", "to": "Document"}'
# → {"kind":"label","from":"Docu","to":"Document","dry_run":true,"spec_parts":["display",…],
#    "indexes":[["Docu_properties_gin","Document_properties_gin"],…],"endpoints":1,"rows":120,
#    "saved_queries":["docs"]}
```

**Drop** (`owner`): `DELETE /v1/tenants/{name}/labels/{label}` drops a deprecated label or edge
type **only when it has no rows**: its table and indexes, and everything graphos keeps that names
it, in one transaction. Refused (400) while a label inherits from it, a resolve rule requires it
as a destination, or a deprecation names it as the replacement. A deprecated property is removed
from the definitions by declaring the entry without it; its values stay on the rows until written
away.

In the Python client: `rename_label`, `rename_edge_type`, `rename_property` (wait with
`wait_for_job(result.job_id)`), `drop_label`, and `register_tenant(deprecated=…)`. In the web UI,
an open label or relationship type on the Schema page has Rename (with the dry run first),
Deprecate and, once deprecated and empty, Drop; a Renames section shows the history and a running
property rename's progress. On the diagram, a deprecated label's box (and a line whose types are
all deprecated) is outlined dashed, and the side panel of a label or a line has the same actions.

---

## 4. Writing data

Nodes merge on `id` within their label and edges on `(src, dst, type)`; re-sending a payload is a
no-op. New property keys are added and omitted keys are kept. Edge endpoints must already exist: an
input edge with a missing endpoint is counted in `edges_skipped`, not raised. `nodes_upserted` and
`edges_upserted` count the **distinct** rows written: rows with the same `id` (or, for edges, the
same src/dst pair) in one batch collapse into one row, and the last one wins. Unregistered labels return
400 on JSON endpoints and count as invalid lines on NDJSON endpoints. Ids (`id`, `src_id`, `dst_id`)
are 1–512 characters; labels and `type` must match `^[A-Z][A-Za-z0-9_]{0,62}$`.

| Path | Endpoint | Body | Use when |
|---|---|---|---|
| Small batch | `POST /v1/{t}/graph/nodes`, `/edges` | JSON `{"nodes": [...]}` / `{"edges": [...]}`, 1–1000 rows | interactive or incremental writes |
| Property merge | `POST /v1/{t}/graph/nodes/{external_id}/properties[?label=]` | `{"properties": {...}}` (at least one key) | adding top-level values to an existing node without knowing its label (404 if the node is absent) |
| Patch a node | `PATCH /v1/{t}/graph/nodes/{external_id}[?label=]` | JSON Merge Patch | changing or removing properties of one node; returns the node as written |
| Patch an edge | `PATCH /v1/{t}/graph/edges/{type}?src=&dst=[&src_label=&dst_label=]` | JSON Merge Patch | changing or removing properties of one edge; returns the edge as written |
| NDJSON bulk | `POST /v1/{t}/graph/nodes:bulk`, `/edges:bulk` | NDJSON, one `NodeUpsert` / `EdgeUpsert` per line | large loads; bad lines are skipped and reported |
| CSV import | `POST /v1/{t}/graph/nodes:csv?label=`, `/edges:csv?type=&src_label=&dst_label=` | the CSV file (`text/csv`); the mapping in the query | a spreadsheet or an export from another system, without a loader |
| Snapshot import | `POST /v1/{t}/graph/snapshot-import` | NDJSON mixing nodes and edges, with `_kind` on each line | one request for a mixed file |

**One node or edge by identity.** A node is named by its `id`, an edge by its type and the ids
of its two ends. Ids are unique within a label but not across labels, so an id can name a node in
two labels; an identity that matches more than one node or edge answers 409 with the candidate
labels, and nothing is written, until `label` (nodes) or `src_label` / `dst_label` (edges) picks
one. The patch is a JSON Merge Patch (RFC 7396), sent as `application/merge-patch+json` or
`application/json`: a key set to `null` is removed, a nested object merges key by key, any other
value (arrays included) replaces the old one, and keys not in the patch are kept. A node's `id`
cannot be patched (422). The row is read, locked, patched and written back in one transaction.
An id may contain `/` (a file path, say): the routes that take an id in the path read the rest of
the path as the id, encoded (`%2F`) or not.

```bash
curl -s -X PATCH "$G/v1/acme/graph/edges/AUTHORED?src=u1&dst=d1" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/merge-patch+json" \
  -d '{"role": "editor", "draft": null}'
# → {"tenant":"acme","type":"AUTHORED","src_id":"u1","src_label":"User","dst_id":"d1",
#    "dst_label":"Document","properties":{"role":"editor"},"rev":2,
#    "etag":"\"1125899906842625.2\"","elapsed_ms":…}
```

**Revisions and `If-Match`.** Every node and edge has a revision: 1 when created, plus one on
every write to it (upserts, merges, patches and the community write-back; a write of the same
values counts too). Reads and writes of one node or edge return it as `rev` and as the `ETag`
header (also `etag` in the body), `"<graphid>.<rev>"`, so a node deleted and created again never
matches an old ETag. Send it back as `If-Match` on `PATCH`, `DELETE` or the property merge to
write only if nobody else has written since your read. On a mismatch the answer is 412 with the
current `ETag`, and nothing is written. `If-Match: *` means "if it still exists". With `If-Match`,
`DELETE /nodes/{id}` must name exactly one node (409 if the id is in several labels).
`GRAPHOS_REQUIRE_IF_MATCH=true` makes `If-Match` mandatory on those writes (428 without it);
batch upserts are not affected.

```bash
ETAG=$(curl -s -D - -o /dev/null "$G/v1/acme/graph/nodes/u1" -H "Authorization: Bearer $TOKEN" \
  | tr -d '\r' | sed -n 's/^etag: //Ip')
curl -s -X PATCH "$G/v1/acme/graph/nodes/u1" -H "Authorization: Bearer $TOKEN" \
  -H "If-Match: $ETAG" -H "Content-Type: application/merge-patch+json" -d '{"name": "Ada L."}'
# → 200 with the new ETag, or 412 if u1 changed after the GET
```

**Atomicity.** A small-batch call runs one transaction per label (nodes) or per
`(src_label, dst_label, type)` group (edges). The NDJSON endpoints commit in batches: 500 rows per label or edge
group for `:bulk`, and 5000 for `snapshot-import`. Each batch is its own transaction, so a stream
that fails partway leaves the earlier batches committed. Every write merges, so retrying the whole
stream is safe.

**How rows are written.** Every write endpoint (`/nodes`, `/edges`, `nodes:bulk`, `edges:bulk` and
`snapshot-import`) goes through the same SQL upsert; graphos writes no rows through Cypher. Each
batch is loaded into a staging table with binary `COPY`, then one `INSERT … ON CONFLICT` per label
or edge group merges it: `ON CONFLICT ((properties->'"id"')) DO UPDATE SET properties = properties
|| EXCLUDED.properties` for nodes, and `ON CONFLICT (start_id, end_id)` with the same property merge
for edges. There is no switch for this; it is the only write path. Node upserts rely on
`<Label>_id_unique` and edge upserts on the unique `(start_id, end_id)` index, both installed by
bootstrap. Registered tenants are re-bootstrapped at startup, so a tenant created before those
indexes existed gets them on the next restart.

### NDJSON bulk

```bash
cat > nodes.ndjson <<'EOF'
{"id": "t1", "label": "Tag", "properties": {"name": "architecture"}}
{"id": "d2", "label": "Document", "properties": {"name": "Runbook", "lang": "en", "tag_names": ["Architecture"]}}
EOF
curl -s -X POST "$G/v1/acme/graph/nodes:bulk" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/x-ndjson" \
  --data-binary @nodes.ndjson
# → {"rows_received":2,"rows_invalid":0,"nodes_upserted":2,"by_label":{"Tag":1,"Document":1},"errors":[],...}
```

Invalid lines are counted in `rows_invalid`; the first 50 are listed in `errors` as
`"line N: …"`. If the stream itself fails, the response is 400 with the generic detail
`"stream error (<ExceptionType>); see server log"` (`snapshot-import`: `"snapshot import failed (<ExceptionType>); see server log"`); database error text stays in the server log. From Python, use `g.bulk_upsert_nodes([...])` and `g.bulk_upsert_edges([...])`.

### CSV import

The body is the CSV file; the query says what its rows are. graphos reads the file (UTF-8; comma,
semicolon or tab, detected, or `delimiter=comma|semicolon|tab`; the first row the header), maps
the columns, merges rows that repeat an id, and writes the records through the `:bulk` path.

| Query | Nodes (`nodes:csv`) | Relationships (`edges:csv`) |
|---|---|---|
| what the rows are | `label` | `type`, `src_label`, `dst_label` |
| id columns (headers) | `id`: default a column named `id` or `key`, else the first | `src`, `dst`: default `src` / `source` / `from`… and `dst` / `target` / `to`… |
| other columns | `columns`: JSON, header → `{"property": name or null, "type": "auto"\|"text"\|"number"\|"boolean"}` | the same |
| check only | `dry_run=true` | the same (missing ends looked up) |

Without `columns`, every other column is a property named after its header (`First name` →
`First_name`; names graphos keeps for itself are left out) and typed after its declared definition,
else `auto`. An empty cell leaves the property out. `auto` reads `true` / `false` and plain numbers
(`42`, `-1.5`; `007`, `1e3` stay text); `number` takes plain decimals; `boolean` also
`yes` / `no` / `1` / `0`. A cell that does not read as its type is left out and reported. Ids are
trimmed. A leading `'` before `= + - @` (graphos's CSV export guards formulas so) is taken off.

```bash
cat > people.csv <<'EOF'
id;Full name;age;notes
p1;"Kim, J.";34;first
p1;;35;
p2;Lee;n/a;
EOF
curl -s -X POST "$G/v1/acme/graph/nodes:csv" \
  --url-query label=Person --url-query dry_run=true \
  --url-query 'columns={"notes": {"property": null}, "age": {"type": "number"}}' \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: text/csv" \
  --data-binary @people.csv
# → {"dry_run":true,"delimiter":"semicolon","rows":3,"records":2,"written":2,...}
```

`--url-query` (curl 7.87 or later) URL-encodes the mapping; with an older curl, encode the query
string yourself.

From Python:

```python
answer = await g.import_csv_nodes(
    Path("people.csv"), label="Person", dry_run=True,
    columns={"notes": {"property": None}, "age": {"type": "number"}},
)
# answer.rows == 3, answer.records == 2 (p1's rows merged: age 35, Full_name "Kim, J."),
# answer.issues: duplicate_id (row 2), bad_value (row 3, age "n/a", left out)
```

Mapping errors (a header the file lacks, a name graphos refuses, two columns for one property, an
undeclared label pair under `strict_endpoints`) answer 422, an unreadable file (not UTF-8, empty, a
quoted cell never closed) 400, a file larger than `GRAPHOS_CSV_MAX_BYTES` (256 MiB) 413; nothing is
written. Otherwise the answer counts `rows`, `records` (after merging), `written` (or, in a dry
run, what would be), `rows_invalid`, `edges_skipped`, lists `issues` (`empty_id`, `long_id`
refused; `ragged`, `bad_value`, `duplicate_id` / `duplicate_pair`, `undeclared_pair` written
anyway; each with a count and up to 3 examples), the property violations and warnings as `:bulk`
reports them, and `errors` as `"row N: …"`, rows counted from the first under the header (blank
lines aside). As with `:bulk`, each 500-row batch commits on its own and sending the file again is
safe.

### Snapshot import

`snapshot-import` buffers NDJSON lines and groups them by label or edge key, then writes each group
with the same COPY-staged SQL upsert as the `:bulk` endpoints. A line without `_kind` is treated as a
node; a line that is not valid JSON, or not a JSON object, is skipped and listed in `errors`.

```bash
cat > snapshot.ndjson <<'EOF'
{"_kind": "node", "id": "u3", "label": "User", "properties": {"name": "Kim"}}
{"_kind": "edge", "src_id": "u3", "src_label": "User", "dst_id": "u1", "dst_label": "User", "type": "FOLLOWS", "properties": {}}
EOF
curl -s -X POST "$G/v1/acme/graph/snapshot-import" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/x-ndjson" \
  --data-binary @snapshot.ndjson
# → {"nodes_received":1,"edges_received":1,"nodes_upserted":1,"edges_upserted":1,"edges_skipped":0,...,"errors":[]}
```

Buffered nodes are flushed before every edge flush, mid-stream and at the end, so an edge never
misses an endpoint that appeared earlier in the same stream. Each 5000-row batch commits on its own:
the stream is not atomic, and a failure partway leaves the earlier batches written (re-sending the
stream is safe). A stream of more than 50,000,000 rows returns 413.

**Memory.** Bodies are streamed: `:bulk` and `snapshot-import` read the body line by line, and the
audit middleware hashes it chunk by chunk as they read.

### Dataset export and import

`GET /v1/{tenant}/graph/snapshot` exports the tenant as one file that `snapshot-import` reads back
(`graphos.snapshot`, version 1):

```text
{"_kind":"header","format":"graphos.snapshot","version":1,"graphos":"0.8.0","tenant":"acme",
 "exported_at":"…","computed":true,"counts":{"nodes":3,"edges":2},"schema":{…}}
{"_kind":"node","id":"u1","label":"User","properties":{"id":"u1","name":"Ada"}}
…
{"_kind":"edge","src_id":"u1","src_label":"User","dst_id":"d1","dst_label":"Document","type":"AUTHORED","properties":{}}
…
{"_kind":"end","counts":{"nodes":3,"edges":2}}
```

- The header carries the tenant's schema (the document of *Export and import a schema*, without its
  `_export` header) and counts; the end line, what was written. A file without its end line was cut
  off.
- Nodes come first, label by label in id order, each **once, with its own label** (a child label's
  nodes are not repeated under its parent); edges follow, type by type, in no set order within a
  type. An import therefore never meets an edge before its ends. Two exports of the same data hold
  the same lines; compare their edges as sets.
- Read in one consistent snapshot (`REPEATABLE READ`), with flat memory: each table through a
  server-side cursor, each edge's ends through a temporary table of every vertex built once per
  export. A dev copy of about 570,000 nodes and 10 million edges exported in 6 to 8 minutes with
  gzip (276 MB) and 13 minutes without (2.8 GB); the exporting process went from 45 MB to a peak of
  144 MB. The transaction stays open for the whole export,
  which holds back vacuum on the tenant's tables meanwhile; export large tenants off-peak.
- `labels` / `types` narrow it (an edge is exported only when both its ends are); `computed=false`
  leaves out `graphos_*` and `community_id`; `gzip=true` compresses it (`<tenant>.ndjson.gz`).
- Not in the file: graphids (reassigned on import; ids are the key), revisions, the community map
  (recompute after a restore), grants. `read`; each export is recorded in the audit log (message
  `read`) with who made it.

```bash
curl -s "$G/v1/acme/graph/snapshot?gzip=true" -H "Authorization: Bearer $TOKEN" -o acme.ndjson.gz
```

`snapshot-import` reads such a file:

- the header is checked (another format, or a newer version: 422) and reported back without its
  schema (`header`), with `complete` saying whether the end line arrived;
- a gzip body (it starts with the gzip magic bytes) is decompressed; a body that grows past
  `GRAPHOS_IMPORT_MAX_BYTES` (default 16 GiB, after decompression) stops with 413;
- `?mode=empty` imports only into a tenant without nodes (409 otherwise), for an exact restore;
  `mode=merge`, the default, adds to what is there;
- when the file's nodes carry `community_id`, each edge's copy of its ends' communities is restored
  from them (`edge_communities_set`), so community-scoped walks work without a recompute.

To restore into a new tenant, register the header's schema first (rename `name`), then import with
`mode=empty`; the Python client's `import_dataset(path, schema="apply", mode="empty", name=…)` and
the web UI's Overview page do both. To load an export into a plain Apache AGE graph, without
graphos, see [Reading graphos's data without graphos](without-graphos.md).

```bash
curl -s -X POST "$G/v1/acme_copy/graph/snapshot-import?mode=empty" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/x-ndjson" \
  --data-binary @acme.ndjson.gz
# → {"nodes_upserted":3,"edges_upserted":2,"complete":true,"header":{…},"mode":"empty",…}
```

### Reconcile: make the stored edges equal to a set

`POST /v1/{t}/graph/edges:reconcile` (`write`) takes the complete set of edges wanted in a scope
and makes the stored set equal to it in one transaction: missing edges are added, kept edges whose
properties change are rewritten, and the edges of the scope not in the set are deleted. A kept edge
that does not change is not written, so its revision stays. It replaces "delete the run, then
reload" (a full rebuild, with readers seeing missing data meanwhile) by the difference. It manages
your own edges: an edge a resolve rule derived (`graphos_derived`) that the set does not name is
left to the rules, and one it names becomes yours (its mark is cleared), as it does when you
upsert or patch it. An edge sent without `props` that turns out to be new is checked against the
property schema as `{}`.

| Scope | What the set replaces | Body |
|---|---|---|
| `node` | the edges of `type` at one `node`, in `direction` (`out`, the default, or `in`), whose other end has `other_label` | JSON; each edge names the other end by `id` |
| `type` | every edge of `type` from `src_label` to `dst_label` | JSON up to 10,000 edges, or NDJSON: a header line `{"scope": "type", "type", "src_label", "dst_label", "props"}`, then one `{"src_id", "dst_id", "props"}` per line (up to `GRAPHOS_RECONCILE_MAX_EDGES`, 200,000) |

Labels take in their child labels. Edges of the same type to other labels, and other types, are not
touched. `props`: `merge` (the default) merges an edge's given properties into the stored ones,
`replace` makes them all of them (`graphos_*` keys stay); an edge sent without `props` keeps its
properties. A wanted edge whose end does not exist is skipped (counted, the first 100 listed),
never created. The checks are an upsert's: registered type and labels, declared pairs under
`strict_endpoints`, reserved names, the property schema. `?dry_run=true` answers the counts and
writes nothing. Reconciliations of one type queue; other types run in parallel. The change feed
gets one `upsert` (added and changed) and one `delete` (removed) record, each with
`detail.reconcile` (`node` or `type`), ids listed up to 10,000.

```bash
curl -s -X POST "$G/v1/acme/graph/edges:reconcile" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"scope": "node", "type": "DEPENDS_ON", "node": {"label": "Service", "id": "billing"},
       "other_label": "Service", "edges": [{"id": "ledger", "props": {"weight": 3}}, {"id": "auth"}]}'
# → {"scope":"node","type":"DEPENDS_ON","added":1,"changed":1,"kept":0,"removed":2,"skipped":0,…}
```

Python: `g.reconcile_node_edges(label=, node_id=, edge_type=, other_label=, targets=[...])` and
`g.reconcile_type_edges(edge_type=, src_label=, dst_label=, edges=[ReconcileEdge(...)])`.

### Deletes

| Call | Effect |
|---|---|
| `DELETE /v1/{t}/graph/nodes/{external_id}[?label=]` | Delete the node(s) with that external id (in any label, or only in `label`) and their edges, in one transaction; idempotent (`nodes_deleted: 0` if absent) |
| `DELETE /v1/{t}/graph/edges/{type}?src=&dst=[&src_label=&dst_label=]` | Delete one edge; its end nodes stay; idempotent (`edges_deleted: 0` if absent); 409 when several edges match |
| `DELETE /v1/{t}/graph/nodes?property_key=team&property_value=core` | Delete every node whose property equals that string, and their edges, in one transaction; returns node and edge counts (each edge once) |
| `POST /v1/{t}/graph/nodes:delete` | Delete up to 1,000 nodes, each by `label` and `id`, and their edges, in one transaction; a label takes in its child labels' nodes; a node that does not exist is skipped; 400 (nothing deleted) when a label is not registered; 503 with `Retry-After` (nothing deleted) when concurrent writes on the same edges keep winning |
| `POST /v1/{t}/graph/edges:delete` | Delete up to 1,000 edges, each by `type`, `src_id` and `dst_id` (with `src_label` / `dst_label` when an id is in several labels), as `edges:check` names them, in one transaction; their end nodes stay; an edge that does not exist is skipped; 400 (nothing deleted) when a type or label is not registered; 409 (nothing deleted) when several edges match one entry; 503 with `Retry-After` (nothing deleted) when concurrent writes on the same edges keep winning |

```bash
curl -s -X POST "$G/v1/acme/graph/nodes:delete" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"nodes": [{"label": "Document", "id": "d1"}, {"label": "User", "id": "u2"}]}'
# → {"tenant":"acme","nodes_requested":2,"nodes_deleted":2,"edges_deleted":2,"elapsed_ms":3}
```

```bash
curl -s -X POST "$G/v1/acme/graph/edges:delete" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"edges": [{"type": "AUTHORED", "src_id": "u1", "dst_id": "d1"},
                 {"type": "CITES", "src_id": "d1", "dst_id": "d9"}]}'
# → {"tenant":"acme","edges_requested":2,"edges_deleted":2,"elapsed_ms":2}
```

---

## 5. Reads that compose

Reads identify nodes by external `id`. Bootstrap enforces id uniqueness only *within* a label, so
keep ids unique across the whole tenant, for example `user:42` and `doc:42`. Where an id is in
several labels anyway, `GET /graph/nodes/{external_id}` answers 409 until `label` picks one; the
other reads return every match.

| Endpoint (`/v1/{t}` prefix) | Method | Key inputs (default / max) | Returns |
|---|---|---|---|
| `/graph/search` | GET | `q` (1–200 chars), `label`, `limit` (20 / 200); `index`, `fuzzy` (false), `min_score` (0); without `index`: `property` (`name`) | `nodes[{id, label, properties, score, matched}]`, `truncated`; `id` is the AGE graphid (integer), the external id is `properties.id` |
| `/graph/nodes/{external_id}` | GET | `label` | `label`, `properties` (404 if absent) |
| `/graph/edges/{type}` | GET | `src`, `dst`, `src_label`, `dst_label` | one edge: `src_label`, `dst_label`, `properties` (404 if absent) |
| `/graph/edges:check` | POST | `edges[{type, src_id, dst_id, src_label, dst_label}]` (1–1000), `include_properties` (false) | one result per edge, in order: `status` `present` (with `src_label`, `dst_label`, `rev`, `etag`, `properties`), `absent` or `ambiguous` (`candidates`: the label pairs that match); `present`, `absent`, `ambiguous` counts; one snapshot; 400 for an unregistered type or label |
| `/graph/paths` | POST | `src`, `dst` (+ labels), `rel_types`, `direction` (`both`), `max_hops` (4 / 8), `limit` (1 / 100), `include_properties` | the shortest paths: `hops`, `paths[{hops, nodes[], edges[]}]`, `truncated` |
| `/graph/neighbors` | GET | `node_id`, `rel_types` (repeatable), `limit` (50 / 500) | 1-hop `neighbors[{neighbor_id, neighbor_label, direction, edge_type, …}]`, `truncated` |
| `/graph/expand` | GET | `node_id` (always required), `seeds` (repeatable), `rel_types`, `max_hops` (2 / 5), `direction` `in\|out\|both` (`both`), `limit` (100 / 1000), `communities` | `paths[{end_id, end_label, hops, rel_path}]` by hops, then `end_id`; `truncated` |
| `/graph/induced_edges` | POST | `node_ids` (1–1000), `rel_types`, `limit` (500 / 5000) | edges within the set |
| `/graph/nodes:scan` | POST | `labels`, `where`, `project`, `order_by`, `limit` (500 / 2000), `cursor` | `items`, `next_cursor` |
| `/graph/edges:scan` | POST | `types`, `where`, `project`, `limit` (500 / 2000), `cursor` | `items[{src_id, src_label, dst_id, dst_label, type, properties}]` |
| `/graph/sample_subgraph` | POST | `label` (required), `filter_property`/`filter_value`, `rel_types`, `per_rel` (50 / 500), `include_properties`, `edge_properties` | stratified `nodes`, `edges` |
| `/graph/scoped_subgraph` | POST | see below | `nodes[{id (external id), label, properties}]`, `edges`, `truncated` |
| `/graph/export` | GET | `node_ids`, `rel_types`, `limit_nodes` (5000 / 50000) | graphology JSON |
| `/graph/catalogue` | GET | `property` (repeatable), `refresh` | `by_property`: property → labels |

- **search** without `index` matches the `name` property with a case-insensitive `ILIKE '%q%'`,
  served by the trigram index `<Label>_name_trgm`, unranked. `q` is matched literally: `%` and `_`
  are escaped, not wildcards. With `index`, it ranks through a search index (below). Each hit's
  `id` is the AGE internal graphid, an integer; read the caller's external id from `properties.id`.
- **neighbors** and **expand** report the other node by external id (`neighbor_id`, `end_id`),
  with its full property bag alongside. They return an empty result, not 404, when the seed is missing. With
  `seeds`, one BFS runs from every seed; `node_id` is then ignored, but you must still send it.
  `communities` restricts end vertices to those `community_id` values. A tenant with no edge
  labels gives an empty result. When `limit` cuts the result, the rows kept are the first in
  graph-id order (the order the nodes were loaded in; for neighbors, outgoing edges before
  incoming ones), not the first the table happens to hold, so the same data gives the same answer
  after a dump and restore or a move to another PostgreSQL. Below the cap nothing changes.
- When the database refuses a read, `neighbors`, `expand` and `sample_subgraph` answer 500 and log
  the error, rather than return a smaller result.
- **export** supports one format only, graphology JSON: `{attributes, options, nodes[{key,
  attributes}], edges[{key, source, target, undirected, attributes}]}`. A node's `key` is its
  external id. Its attributes add `label` (the `name` value, falling back to the id) and `_kind`
  (the vertex label). Each export is recorded in the audit log (message `read`).
- **sample_subgraph** takes up to `per_rel` edges of every edge type (or of `rel_types`), whatever
  the endpoint labels. `label` does not filter the sample: it names the vertex table that
  `include_properties` are read from, and endpoints outside it come back as id-only nodes. With
  `filter_property`/`filter_value`, only edges whose two endpoints are rows of `label` with that
  value are kept; the filter applies even when `include_properties` is empty (the default).

```bash
curl -s "$G/v1/acme/graph/expand?node_id=u1&seeds=u1&seeds=u2&rel_types=FOLLOWS&max_hops=2&direction=out" \
  -H "Authorization: Bearer $TOKEN"
curl -s -X POST "$G/v1/acme/graph/induced_edges" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"node_ids": ["u1", "u2", "d1"], "rel_types": ["AUTHORED", "FOLLOWS"], "limit": 1000}'
```

### search without an index

Without `index`, search is a case-insensitive substring match on `name`, unranked, served by the
trigram index registration creates on `name`. `property=<name>` matches another property
instead (`property=path`, `property=qualified_name`); those are read row by row until `limit`
hits are found, which is quick when many nodes match and slow on a large tenant when few do.
For properties searched often, declare a search index.

```bash
curl -s "$G/v1/acme/graph/search?q=src/billing&property=path&limit=10" -H "Authorization: Bearer $TOKEN"
```

### search indexes

A search index is declared at registration, like a full-text index in Neo4j or an ArangoSearch
view: a name, the vertex labels it covers, the string properties it searches, and an analyzer.

```json
"search_indexes": {
  "names": {"labels": ["*"], "properties": ["name", "qualified_name"]},
  "docs":  {"labels": ["Document"], "properties": ["summary"], "analyzer": "text", "language": "english"}
}
```

| Field | Default | Rule |
|---|---|---|
| `labels` | `["*"]` | vertex labels, or `["*"]` for every label, including labels registered later |
| `properties` | `["name"]` | 1–8 string properties; a node scores by its best-matching one, reported as `matched` |
| `analyzer` | `identifier` | `identifier` or `text` |
| `language` | `simple` | `text` only: a Postgres text-search configuration (`english`, `german`, …; `simple` = no stemming) |

graphos builds the Postgres GIN indexes behind each (label, property) without blocking writes:
`<Label>_<property>_words_search` and `<Label>_<property>_joined_search` for `identifier`,
`<Label>_<property>_text_<language>_search` for `text`. An unknown label or language returns 422.

`GET …/graph/search?q=…&index=names` then returns hits ordered by `score` in [0, 1]:

- **`identifier`**, for names, identifiers, codes and paths. A value is read as lower-case words:
  camelCase and acronyms are split and every other character is a word break, so
  `parseHTTPResponse`, `parse_http_response` and `parse-http-response` are all
  `parse http response`, and so is the query `Parse HTTP response`. Exact, prefix and contained
  matches compare the words run together, so a query typed without separators matches too:
  `parsehttpresponse` and `getuserbyid` are exact, `parsehttp` a prefix. An exact match scores 1, a
  prefix [0.9, 1), a contained match [0.8, 0.9), a match on similar words (trigrams) below 0.8;
  within a tier, whole words and shorter values score higher. Similar words already catch most
  typos (`getUsrById`). `fuzzy=true` asks for misspellings too when nothing matches literally
  (`UserSerivce`), as `term~` does in Lucene; it reads much more of the index, so it is off by
  default. Queries under three characters match exact and prefix only. Letters outside ASCII are split and lower-cased by the database's
  `LC_CTYPE` (the stock image uses `en_US.UTF-8`).
- **`text`**, for prose: Postgres full-text search with stemming and stop words for `language`.
  `q` takes web-search syntax: `"exact phrase"`, `or`, `-excluded`. The score is `ts_rank_cd`
  normalised to rank / (rank + 1).

`label` narrows to one label the index covers (400 otherwise), `min_score` drops weaker hits, and
an unknown `index` is 404. Ranking is computed over a bounded set of candidates per label,
property and kind of match (200), so with very common words the best hit can be missed; add words
or a `label` to narrow it.

```bash
curl -s "$G/v1/acme/graph/search?q=parse%20http&index=names&limit=5" -H "Authorization: Bearer $TOKEN"
```

### paths

`POST /graph/paths` finds the shortest paths between two nodes. It searches from both ends at
once, one SQL statement per level over the edge indexes, always growing the smaller side, so a
path of n hops costs n statements. It returns every path of the shortest length it finds, up to
`limit`; `hops` is null when there is no path within `max_hops`. `direction` is relative to the
path: `out` follows edges the way they point from `src` to `dst`, `in` against it, `both` either
way (the default). Each edge on a path keeps its stored direction in `src_id` / `dst_id`, which
can run against the path with `in` or `both`. A level that would touch more than 100,000 edges
stops that end of the search, and the other end goes on alone, so a highly connected node at one
end no longer stops it and the answer stays exact. Only when both ends are stopped does the search
end with `truncated: true` (a path may exist); narrow `rel_types` or `direction` and retry.

```bash
curl -s -X POST "$G/v1/acme/graph/paths" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"src": "u1", "dst": "u7", "direction": "both", "max_hops": 4, "limit": 5}'
# → {"hops":2,"paths":[{"hops":2,"nodes":[{"id":"u1","label":"User"},{"id":"d1","label":"Document"},
#    {"id":"u7","label":"User"}],"edges":[{"type":"AUTHORED","src_id":"u1","dst_id":"d1"},
#    {"type":"AUTHORED","src_id":"u7","dst_id":"d1"}]}],"truncated":false,"visited":…,...}
```

The vertices on the paths are read back by graphid. AGE does not index vertex graphids, so that
is one scan per label on the paths unless `GRAPHOS_VERTEX_GRAPHID_INDEXES=true`.

### nodes:scan

- `where`: `{"property", "op", "value"}` clauses combined with AND. `op` is `=`, `!=`, `in`,
  `not in`, `exists` or `not exists`. Values are compared **as text** (pass booleans as
  `"true"`/`"false"`); `in` / `not in` need a non-empty list.
- `project`: defaults to `["id"]`; `["*"]` returns the full property bag.
- `order_by`: `"id"` (default) or another property name, `"_node"` (graphid order, always indexed),
  a list of `{"property", "desc"}` clauses, or `null` for no ordering (422 if combined with `cursor`).
  Rows equal on every key are ordered by graphid, so paging never skips or repeats one.
- Each item's `label` is the label the node was written under. Scanning a parent label in
  `label_hierarchy` also returns its children's nodes, each under its child label; scanning both
  a parent and its child returns the child's nodes twice under the same `(id, label)`, so
  de-duplicate on that pair.

```bash
curl -s -X POST "$G/v1/acme/graph/nodes:scan" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"labels": ["Document"],
       "where": [{"property": "lang", "op": "=", "value": "en"},
                 {"property": "archived", "op": "not exists"}],
       "project": ["name", "lang"], "limit": 500}'
# → {"items":[{"id":"d1","label":"Document","properties":{...}}],"next_cursor":"…"|null,"scanned":…,...}
```

To page, send `next_cursor` back unchanged with the same body until it is `null`. A page also ends
early at 10 MiB of payload, and then `truncated_by_payload_cap` is true. In Python, `async for item
in g.scan_nodes_iter(labels=["Document"], project=["name"])` handles paging, and
`scan_edges_iter(types=[...])` does the same for edges.

### scoped_subgraph

Returns the vertices whose `scope_property` equals the string `scope_value`, plus the edges among
them. graphos gives no meaning to the property names. Each node is `{id, label, properties}`, where
`id` is the external id and `properties` holds only the `include_properties` keys.

| Field | Default / limit |
|---|---|
| `scope_property`, `scope_value` | required; the value must be at least 1 character |
| `group_property` + `group_values` | keep only these values (up to 64), with `node_cap` split evenly across them |
| `include_properties` | `["name"]`, up to 32 |
| `exclude_property` + `exclude_substrings` | drop vertices whose property contains any of the substrings (case-insensitive, up to 64) |
| `node_cap` / `edge_limit` | 1200 (1–4000) / 8000 (1–12000) |
| `rel_types` | optional edge-type filter |

`group_values` requires `group_property`, and `exclude_substrings` requires `exclude_property`.

```bash
curl -s -X POST "$G/v1/acme/graph/scoped_subgraph" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"scope_property": "team", "scope_value": "core",
       "group_property": "role", "group_values": ["lead", "member"],
       "include_properties": ["name", "role"],
       "exclude_property": "name", "exclude_substrings": ["bot"],
       "node_cap": 600, "rel_types": ["FOLLOWS"], "edge_limit": 4000}'
```

The scope filter is one scan over `_ag_label_vertex`. On large tenants, declare an index on the
scope property.

---

### Cypher console

For people who know Cypher, graphos can run **read-only** Cypher on one tenant's graph. It is on
unless an operator sets `GRAPHOS_CYPHER=false`; while it is on, `GET /v1/info` says `"cypher": true`
and the web UI shows a Query page: an editor that colours Cypher and suggests the tenant's labels, edge
types and property names as you type (Ctrl+Space asks), the result as a table and on the canvas,
and the tenant's saved queries.

```bash
curl -s -X POST "$G/v1/acme/cypher" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"query": "MATCH (a:Person)-[w:WROTE]->(d:Doc {kind: $kind}) RETURN a, w, d LIMIT 50",
       "params": {"kind": "guide"}}'
# → {"columns": ["a", "w", "d"], "rows": [[{"node": {...}}, {"edge": {...}}, {"node": {...}}], ...],
#    "graph": {"nodes": [...], "edges": [...]}, "truncated": false, "elapsed_ms": 12}
```

- **Cells:** a vertex is `{"node": {id, label, properties}}` (`id` is the graphos id), an edge
  `{"edge": {type, properties, src_id, src_label, dst_id, dst_label}}` (ends `null` when they are
  not returned), a path a list of them. `graph` holds the returned nodes and the edges between
  them: return the nodes with their edges (`RETURN a, w, d`, or a path) to see them as a graph.
- **Columns** are named after the `RETURN` items (`AS` aliases, else the expression); `RETURN *`
  works, its columns named `c1`, `c2`, … .
- **Parameters** are used as `$name`. A query is at most 20,000 characters.
- **Read-only:** a query with `CREATE`, `MERGE`, `SET`, `DELETE`, `DETACH` or `REMOVE` answers 400
  before it reaches the database (AGE 1.6 carries out `SET`, `REMOVE` and `DELETE` where
  PostgreSQL's read-only transaction does not see them), and every query runs read-only; write through the API, which keeps
  revisions, the change feed and the audit log right.
- **No `>=` where an index would lose rows:** on a tenant whose tables have an index on a property,
  and a database whose AGE has the btree bug (§3, *Property indexes*), `>=` (and a `<=` without a
  property on its left) answers 400 with what to write instead.
- **Only Cypher's own functions:** a call of a database function by its schema-qualified name
  (`pg_catalog.version()`), or of any function that is not one of Cypher's (as AGE documents them:
  `toUpper`, `count`, `collect`, `coalesce`, …; `version()`, `similarity()` are not), is refused
  (400) before the query reaches the database. AGE would otherwise resolve such a name to another
  extension's function (on 1.6) or to any function on the search path (from 1.7).
- **Limits:** `GRAPHOS_CYPHER_MAX_ROWS` rows (5,000; `truncated` says when more matched, and
  `"limit"` asks for fewer); `GRAPHOS_CYPHER_TIMEOUT_S` (30 s), after which the query is stopped
  (504; graphos also terminates a query AGE is slow to stop, and if even that is not seen, closes
  the connection so the caller is answered; a query the caller cancels answers 499);
  `GRAPHOS_CYPHER_PER_USER` (1) queries per user at a time and `GRAPHOS_CYPHER_POOL_SIZE` (5) in
  all, a query waiting up to `GRAPHOS_CYPHER_WAIT_S` (10 s) in all for its turn and a free
  connection (429 after that); and `GRAPHOS_CYPHER_TEMP_FILE_LIMIT` (1 GB) of temporary
  files per query, so a query with many hops cannot fill the disk with spilled sorts (PostgreSQL's
  `temp_file_limit`: applied when graphos's role may set it, which the bundled database grants;
  otherwise graphos logs a warning at start with the `GRANT` to run). Cancelling the request stops
  the query.
- **No variable-length patterns** (`-[:R*1..3]->`) **nor `vertex_stats()`**, `shortest_path()` or
  `all_shortest_paths()` (AGE 1.8) (400): AGE serves them
  from an in-memory copy of the whole graph, which it refuses to build from tables carrying more than
  its own columns, as graphos's do (revisions, communities). Worse, the failed attempt leaves a lock
  of AGE's taken in that database process, and the next such query there waits on it forever,
  beyond any cancel or timeout. Write the hops out (`-[:R]->()-[:R]->()`, with `OPTIONAL MATCH` for
  the further ones) or use `POST …/graph/paths`. And after any failed query the console closes its
  connection rather than reuse it.
- **Analysis results** are properties like any other: a node's `community_id` and its metrics
  (`graphos_degree`, `graphos_pagerank`, `graphos_component`, `graphos_betweenness`, §8), read-only.
  An edge's communities are its ends' `community_id`: `MATCH (a)-[r]->(b) RETURN r,
  a.community_id, b.community_id`, with `WHERE a.community_id <> b.community_id` for the edges
  between communities. (The copies on each edge, `start_community_id` and `end_community_id`, are
  table columns for `expand`'s community scope, not properties, so Cypher does not see them; an
  edge added since the last recompute has them empty, while its ends already have their
  `community_id`.)
- **Who:** `GRAPHOS_CYPHER_LEVEL` on the tenant (`read` by default). Each run is in the audit log.
- **AGE's dialect:** AGE implements openCypher with gaps; for example, on AGE 1.6, `ORDER BY`
  cannot name a `RETURN` alias (order by the expression). `MATCH (n:Person)` includes the nodes of child labels
  (`label_hierarchy`); `label(n)` is a node's own label.

**Saved queries** are named, parameterised queries a tenant's maintainers keep for its readers:
`PUT /v1/{tenant}/cypher/saved/{name}` with `{"description", "query", "params": {"kind":
{"type": "string", "label": "Kind"}}, "show": "table" | "graph"}` (`maintain`);
`GET /v1/{tenant}/cypher/saved` (or one: `GET /v1/{tenant}/cypher/saved/{name}`); `POST /v1/{tenant}/cypher/saved/{name}:run` with `{"params": …}`
(every declared parameter, each of its type: `string`, `number`, `boolean` or `list`, and no
other; 422 otherwise); `DELETE …/saved/{name}` (`maintain`). A name is a letter or digit, then up
to 62 of those, `_` or `-`. While the console is off, all of them answer 404. They go with the
tenant's data. Python: `cypher(query, params)`, `saved_queries()`, `save_query(...)`,
`run_saved_query(name, params)`, `delete_saved_query(name)`.

## 6. Aggregates

| Endpoint (`/v1/{t}` prefix) | Inputs (default / max) | Result |
|---|---|---|
| `POST /graph/nodes/aggregate` | `label`, `group_by`, `values`, `limit` (200 / 5000), `missing` | `groups[{value, count}]`, highest count first; `total` (nodes counted in every group) and `distinct` (distinct values), both before `limit` cuts the groups (`truncated`); a parent label includes its children; `missing: true` counts nodes without the property under `""`; a value that is not a string comes as JSON |
| `POST /graph/edges/aggregate` | `group_by_src`, `group_by_dst`, `rel_types`, `src_values`, `dst_values`, `require_different`, `limit` (200 / 5000) | `groups[{src_value, dst_value, rel_type, count}]` |
| `GET /graph/labels/{label}/top` | `by_edge` (required), `direction` `out\|in\|both` (`out`), `k` (20 / 200) | `rows[{node_id, edge_count}]` |
| `GET /graph/stats` | – | exact per-label counts (a parent label includes its children), `n_vertices` and `n_edges` (each node and edge once), `total_bytes`; `analyses` (§8): for `metrics` and `communities`, `computed_at`, `scope`, `rows_written_since`, `at_least`, `stale` |
| `GET /graph/map` | `exact` (false) | `labels[{label, count}]` (each label's own nodes), `links[{src_label, type, dst_label, count, estimated}]`, `estimated` |
| `GET /graph/map/hubs` | `label` (required), `limit` (40 / 200) | `nodes[{id, label, properties, degree, estimated}]`, most connected first |

```bash
curl -s -X POST "$G/v1/acme/graph/edges/aggregate" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"group_by_src": "team", "group_by_dst": "team",
       "rel_types": ["FOLLOWS"], "require_different": true, "limit": 1000}'
curl -s "$G/v1/acme/graph/labels/User/top?by_edge=FOLLOWS&direction=in&k=10" \
  -H "Authorization: Bearer $TOKEN"
```

`top` returns 400 when `{label}` or `by_edge` is not registered. The Python methods
are `aggregate_nodes(label=…, group_by=…, missing=True)`, `aggregate_edges`,
`label_top_by_edge(label, by_edge=…)`, `tenant_stats()`, `graph_map(exact=…)` and
`map_hubs(label, limit=…)`.

### graph map

`GET /graph/map` is a tenant at a glance: every vertex label with its node count, and every
(source label, relationship type, target label) with its edge count. It reads AGE's storage
directly (an edge carries its ends' labels in their graph ids), so no vertex table is joined.
Edge tables the planner estimates above 300,000 rows are read through `TABLESAMPLE SYSTEM`
(about 200,000 rows) and their counts scaled and flagged `estimated`: about a second on a tenant
of ten million edges, with counts within a few percent; a pair with only a handful of edges in a
very large table can be missed. `exact=true` counts every edge (seconds on such a tenant).
A tenant that has no label yet, as one just created, answers `200` with both lists empty.
`GET /graph/map/hubs?label=` returns that label's best-connected nodes (edges in and out, every
type, sampled the same way), a place to start exploring a label; 404 for an unknown label.

```bash
curl -s "$G/v1/acme/graph/map" -H "Authorization: Bearer $TOKEN"
# → {"labels":[{"label":"User","count":1200},…],"links":[{"src_label":"User","type":"AUTHORED",
#    "dst_label":"Document","count":5400,"estimated":false},…],"estimated":false,…}
curl -s "$G/v1/acme/graph/map/hubs?label=User&limit=10" -H "Authorization: Bearer $TOKEN"
```

---

## 7. K/V cache

A per-tenant store for opaque JSON values, such as expensive aggregates. Reads check an in-process
LRU first (256 entries per replica), then `graphos_meta.cache` in Postgres. With several replicas,
a `PUT` or `DELETE` through one evicts the key on the others at once; an entry is never served from
memory for longer than `GRAPHOS_CACHE_MAX_AGE_S` (30 s).

| Call | Body / result |
|---|---|
| `PUT /v1/{t}/graph/cache/{key}` | `{"value": <any JSON>, "ttl_seconds": 1…2592000 \| null}` → `{key, expires_at, bytes_written, …}` |
| `GET /v1/{t}/graph/cache/{key}` | `{value, expires_at, cached_at, source: "lru"\|"pg"}`; 404 if missing or expired |
| `DELETE /v1/{t}/graph/cache/{key}` | 204, idempotent |

Keys are 1–256 characters; any other length returns 400. A `null` TTL means the entry never expires.

```bash
curl -s -X PUT "$G/v1/acme/graph/cache/team-matrix" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"value": {"core": {"core": 12}}, "ttl_seconds": 600}'
```

The Python methods are `cache_put(key, value, ttl_seconds=…)`, `cache_get(key)` (returns `None` on
404) and `cache_delete(key)`. To store a value on a node instead, use
`upsert_node_properties(external_id, {...})`.

---

## 8. Communities (Louvain, Leiden)

Louvain is an optional extra because python-igraph is GPL-2.0-or-later: `pip install
"graphos[louvain]"`, or build the image with `--build-arg GRAPHOS_EXTRAS=louvain`. The bundled compose
file's build (`-f docker-compose.build.yml`) includes it unless `GRAPHOS_EXTRAS=` is set. On an
image without it (the published one, which the compose file runs), set
`GRAPHOS_IGRAPH=true` on graphos-api instead of rebuilding (the overlay `docker compose -f
docker-compose.graphos.yml -f docker-compose.igraph.yml up -d` sets it): the image's entrypoint
downloads python-igraph into the container on its first start (PyPI must be reachable then) and
starts graphos as usual; restarts reuse it, and an image that has it installs nothing
([installation §6](installation.md#louvain-with-the-published-images)). Without it,
`recompute-communities` returns **501**;
`GET /v1/info` reports availability in `features.louvain`.

What each algorithm finds and what it is for, with the demo tenant as an example, is in
[Graph algorithms](algorithms.md); this section is the reference.

`POST /v1/{tenant}/recompute-communities` requires `maintain` on the tenant. It answers when the recompute is done,
or at once as a background job with `Prefer: respond-async` (§11). The graph computation runs in a
child process, so the API keeps serving other requests meanwhile; cancelling the job terminates it.
The result depends only on the edges, not on the order rows are stored in.

| Field | Default | Rule |
|---|---|---|
| `rel_types` | all | edge types to include |
| `rel_weights` | 1.0 each | `{type: weight}` |
| `node_filter` | none | `{property: scalar \| [scalars]}`, where a scalar means `=` and a list means `IN`; both endpoints of an edge must match |
| `resolution` | 1.0 | greater than 0, at most 10 |
| `min_community_size` | 3 | at least 1; smaller communities get no id |
| `dry_run` | false | compute without writing `community_id` |
| `algorithm` | the tenant's `community_algorithm` (`louvain` unless set) | `louvain`: from scratch; `leiden`: from the stored partition when the last run was Leiden over the same scope, weights and resolution, else from scratch |
| `from_scratch` | false | Leiden only: start from scratch even when the stored partition could be used |

**Louvain or Leiden.** Louvain from scratch lands on another of many near-equal partitions after
any small change of the graph, so most community ids change and are rewritten; Leiden from the
stored partition moves only the nodes a change gives a reason to move, so ids stay put (after 1 %
more edges on 250,000 nodes it rewrote 2 % of the nodes and kept every community id; Louvain
rewrote 76 % and kept 1 of 62). On an unchanged graph Leiden still moves a few percent of the
nodes while its partition settles; Louvain moves none.
Choose Leiden where something keys on `community_id` (saved filters, colours, a cache, a ranking
boost per community): per request, or once per tenant with `"community_algorithm": "leiden"` in
its registration. The response's `algorithm` and `from_scratch` say what ran.

```bash
curl -s -X POST "$G/v1/acme/recompute-communities" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"rel_types": ["FOLLOWS", "AUTHORED"], "rel_weights": {"AUTHORED": 0.5},
       "node_filter": {"team": ["core", "infra"]}, "min_community_size": 3}'
# → {"n_nodes":…,"n_communities":…,"n_assigned":…,"n_singletons":…,"modularity":…,"elapsed_ms":…,...}
```

Each assigned vertex gets an integer `community_id` property, which only graphos writes (writes
that set or remove it are refused, as `graphos_*`, §8). Ids carry over between runs: a new
cluster keeps the id of the previous cluster it overlaps with at Jaccard ≥ 0.5. An advisory lock
allows one recompute per tenant at a time; a concurrent call returns **409**.

Reading communities needs `read` on the tenant.

| Call | Notes |
|---|---|
| `GET /graph/communities?min_size=1&include_members=false&limit=50` | `limit` 0–500, where 0 means no cap; members are capped at 500 per community |
| `GET /graph/community-summary?top=10` | `top` up to 100 |
| `POST /graph/community-ids` `{"ids": [...]}` | returns `community_by_id`. Only the first 500 ids are looked up, and `truncated` is set when there were more. Unknown or unassigned ids are left out. |
| `GET /graph/expand?...&communities=4&communities=9` | BFS limited to those communities |
| `GET /graph/communities/map?limit=150` | the community map, below |

Each recompute also stores a **community map**, summarised from the edges it clustered: for each
community its size, members per label, best-connected member (`hub`) and internal edge count,
and the edges between communities per relationship type. `GET /graph/communities/map` reads it
back, largest communities first with the links among them: exact, and instant on any tenant
size, as current as the last recompute (`computed_at`, `modularity`). Until a recompute has run
since this was added, it answers `available: false`.

### Graph metrics

`POST /v1/{tenant}/graph/metrics:compute` (`maintain` on the tenant) computes metrics over the tenant's edges with
rustworkx (a default dependency, Apache-2.0) and stores them on each node:

| `metrics` entry | Properties written |
|---|---|
| `degree` | `graphos_degree`, `graphos_in_degree`, `graphos_out_degree` (parallel edges and self-loops count) |
| `pagerank` | `graphos_pagerank` (damping `damping`, default 0.85) |
| `components` | `graphos_component`: weakly connected, 0 = the largest; ids carried over between runs like community ids |
| `betweenness` | `graphos_betweenness`: exact, normalised. Skipped (with a warning) when more nodes take part than `GRAPHOS_BETWEENNESS_MAX_NODES` (20 000) |

Default `metrics`: `degree`, `pagerank`, `components`. `rel_types` and `node_filter` limit the
edges, as for a community recompute; only nodes with an edge of those types take part, and a node
that no longer does loses its values. Scores are rounded to 6 significant digits and **only values
that changed are written**: a re-run on an unchanged graph writes nothing, bumps no revision and
records no change; otherwise one change record summarises the run. A PageRank or betweenness
score is rewritten only when it moved by more than `GRAPHOS_METRICS_MIN_CHANGE` of its stored
value (1 %; `0` writes every change): a few new edges move every node's PageRank a little, and
the stored scores stay within that share of the computed ones. Degrees and component ids are
exact. `dry_run` computes and reports
without writing. The response reports nodes, edges, `n_changed`, `n_cleared`, components and timings;
`Prefer: respond-async` runs it as a job (`compute_metrics`).

**Are the stored values current?** `GET /graph/stats` answers `analyses.metrics` and
`analyses.communities` once a run has written (a metrics run that changed nothing counts):
`computed_at`, `scope` (the run's `rel_types` / `node_filter`, null for the whole graph),
`rows_written_since` (nodes and edges written, patched or deleted since the run read the graph,
summed from the change feed over at most 10,000 records, `at_least` when it stopped there; null when
those records are past the feed's retention) and `stale` (`rows_written_since > 0`, null when
unknown). The count is for the whole tenant, whatever the run's scope; a write racing the run counts
as since, so a run is never called current by mistake.

```json
"analyses": {"metrics": {"computed_at": "2026-10-16T09:12:03Z", "scope": null,
                         "rows_written_since": 1240, "at_least": false, "stale": true}}
```

Runs happen only when called: writes never trigger one, so values lag the graph until the next run
(call it after a bulk load, or on a schedule). The first run writes every node taking part, in
statements of 25 000 nodes within one transaction (all or nothing); on a graph of about 500 000
nodes and 10 million edges it takes minutes, most of it updating the nodes' indexes. A later run
on an unchanged graph reads the edges, computes and compares, and writes nothing.

A tenant runs **one whole-graph job at a time**: a metrics run and a community recompute exclude
each other (`409` while one runs, and as queued jobs). Read the values with the nodes, or the top
ones with `nodes:scan`: `"order_by": [{"property": "graphos_pagerank", "desc": true}]` (nodes
without the value are left out).

**`graphos_*` and `community_id` are reserved.** graphos writes these properties itself (the
metrics, and the community recompute's groups, §8), so writes that use one (node or edge, single,
batch or bulk, a merge-patch removing one included) are refused with `400`. Snapshot and dataset
import are the exception: they write them as the file has them, so an export restores with its
computed values.

---

## 9. Rule-based edges (`resolve_rule`)

An edge-label entry can carry a `resolve_rule`. graphos compiles it to SQL and creates src→dst edges
by matching property values that are already stored on nodes. These are the **only** accepted keys
(`contracts/tenants.py`); any other key returns 422.

| Key | Type | Meaning |
|---|---|---|
| `src_has_array` | property | source array of scalars; set exactly one of this and `src_array_of_objects` |
| `src_array_of_objects` | property | source array of objects; requires `src_match_field` |
| `src_match_field` | property | field inside each object; only valid with `src_array_of_objects` |
| `dst_value_from` | str (required) | a property name, or `concat(arg, …)` where each arg is a property name or a `'literal'` |
| `match_op` | `eq` (default), `eq_ci` or `eq_norm` | `eq_ci` lowercases both sides; `eq_norm` lowercases, trims and collapses whitespace on both sides |
| `require_different` | list[property] | `src.p <> dst.p` for each property |
| `require_same` | list[property] | `src.p = dst.p` for each property |
| `require_dst_label` | non-empty list[label] | allowed destination labels |
| `require_dst_property` | non-empty `{property: [str, …]}` | allowed destination values |

Property names must match `^[A-Za-z_][A-Za-z0-9_]*$`. Several entries can share one edge `name`, and
all of their rules run.

```bash
curl -s -X POST "$G/v1/tenants" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  --data-binary @- <<'EOF'
{
  "name": "acme",
  "vertex_labels": ["User", "Document", "Tag"],
  "edge_labels": [
    "AUTHORED", "FOLLOWS",
    {"name": "TAGGED_WITH",
     "resolve_rule": {"src_has_array": "tag_names", "dst_value_from": "name",
                      "match_op": "eq_ci", "require_dst_label": ["Tag"]}},
    {"name": "WRITTEN_BY",
     "resolve_rule": {"src_array_of_objects": "authors", "src_match_field": "email",
                      "dst_value_from": "email", "require_dst_label": ["User"]}}
  ]
}
EOF

curl -s -X POST "$G/v1/acme/graph/edges:resolve" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"edge_types": ["TAGGED_WITH"]}'           # {} runs every registered rule
# → {"results":[{"edge_type":"TAGGED_WITH","edges_written":…,"duration_ms":…,"warning":null}],"total_edges_written":…,...}
```

`edges:resolve` needs `write` on the tenant; an edge type without a rule returns 400, except in
reconcile mode. Inserts use
`ON CONFLICT (start_id, end_id) DO NOTHING`, so re-runs only add missing edges. The edges a rule
writes carry `graphos_derived: true`. With `"mode": "reconcile"` the run also deletes the marked
edges no rule derives any more (a document dropped a tag): an edge a consumer wrote itself, or
wrote to since, is never removed. Reconcile mode visits every edge type of the tenant, so a type
whose last rule was removed, or whose rules no label matches any more, loses its marked edges. Edges derived before the mark existed are unmarked: `"adopt_unmarked": true` takes the
unmarked edges of the type between the rules' label pairs as the rules' own, marking those the
rules derive and deleting the others; try it with `"dry_run": true` first, which answers
`edges_removed` and `edges_marked` and writes nothing. `insert` stays the default for this release. Candidate labels and
supporting indexes come from the property catalogue (`GET /graph/catalogue`). graphos records which
labels carry which properties as nodes are written, so the catalogue is current after every commit;
indexes are derived at registration, so re-register after loading data to get them. A property no
node carries any more may still be listed until `?refresh=true`, which re-reads every node. Python:
`g.resolve_edges(edge_types=[...])`; `register_tenant(edge_labels=[...])` takes the
`{"name", "resolve_rule"}` entries as dicts.

---

## 10. Change feed

Every write to a tenant is recorded in an ordered feed, in the same transaction as the write, so a
record exists exactly when the data committed and a write that fails or rolls back leaves none. A
consumer keeps a cursor and reads what changed after it, or follows the feed live. Records say what
changed, not the new values: re-read what you need.

| Endpoint (`/v1/{t}` prefix) | Returns |
|---|---|
| `GET /changes?after=&limit=` (100 / 1000) | `changes[]` after the cursor (from the oldest kept without one), `next` (pass it as `after`), `more` (the page was full) |
| `GET /changes/head` | `cursor`: where to start following after reading the data afresh |
| `GET /changes/stream?after=` | Server-Sent Events: a `change` event per record with the cursor as its `id`; resumes after `Last-Event-ID` |
| `GET /changes/history?before=&op=&limit=` | the past, **newest first**: the records before `before` (the newest without one), only the `op`s given (repeatable); `older` (pass it as `before`), `more`. For showing what happened (the UI's Activity page); to follow the feed use `after` or the stream |

Read access is enough for all four. A record:

```json
{"cursor": "48211.903", "at": "2026-10-06T09:14:03Z", "op": "patch", "kind": "node",
 "label": "User", "ids": ["u1"], "edges": null, "rev": 4, "count": 1, "detail": null,
 "consumer": "editor", "trace_id": "0af7651916cd43dd8448eb211c80319c"}
```

| Write | Records |
|---|---|
| node upsert (small batch, `nodes:bulk`, `nodes:csv`, snapshot) | one per committed batch and label: `op: upsert`, `ids` of the nodes written |
| edge upsert | one per committed batch and edge group: `edges` as `[src_id, dst_id]` pairs written (skipped rows are not listed), `src_label` / `dst_label` |
| property merge, node or edge patch | `merge` / `patch` with the one id or pair and the new `rev` |
| node delete (by id or by property) | `delete`, one per label, with the ids; `detail.edges_removed` counts the edges deleted with them (for the whole statement), `detail.where` the property for a delete by property |
| batch node delete (`nodes:delete`) | `delete`, one per label, with the ids deleted; `detail.edges_removed` counts the edges deleted by that label's statement |
| edge delete | `delete` with the pair |
| batch edge delete (`edges:delete`) | `delete`, one per edge type and label pair, with the pairs deleted |
| `edges:resolve` | one `resolve` summary per edge type, `count` edges, no ids: re-read the type; with `mode: reconcile`, a `delete` record of the removed edges and an `upsert` one of the adopted, each with `detail.reconcile: "resolve"` |
| `edges:reconcile` | one `upsert` (added and changed) and one `delete` (removed) record, `detail.reconcile` `node` or `type`; ids up to 10,000 |
| Community write-back | one `communities` summary, `count` nodes, no ids |
| graph metrics write-back | one `metrics` summary, `count` nodes whose values changed, no ids |
| schema change (registration that changes something, declared pair removed, unregister, restore) | `op: schema`, `kind: tenant`: `detail.added` / `detail.removed` per part (`vertex_labels`, `edge_labels`, `edge_endpoints`, `label_hierarchy`, `search_indexes`, `resolve_rules` by edge type, `property_indexes` as `Document(lang)` / `User(email) unique` / `Document(ref) cypher`, `generated_columns` as `Document.lang (text, from lang)`, `meta` by key, `display` and `property_schema` by entry as `vertex:Person` / `edge:AUTHORED`; records from before 0.6.0 hold `indexes` and `generated_columns` by count), `detail.changed` (`meta` keys whose text changed, `display` and `property_schema` entries declared again differently), `detail.strict_endpoints` and `detail.property_mode` as `[before, after]`, `detail.registered` / `detail.unregistered` / `detail.restored`. A re-registration that changes nothing records nothing |

New ops may be added; a consumer should treat an op it does not know as informational.

`consumer` is the signed-in user (a job's records name who submitted it, with `trace_id` set to
`job:<id>`); `trace_id` is the request's W3C trace id when it sent `traceparent`.

**Order and delivery.** The feed never skips a committed change: a record becomes visible once
every write transaction that started before it has finished, so a slow write delays the records
after it rather than being overtaken. The delay is the length of the longest write transaction
running anywhere on the database server at that moment, usually milliseconds; a long write-back
(a community recompute on a large graph) holds the feed of every tenant until it ends, and loses nothing.
Delivery is at least once: a client that resumes from an older cursor sees records again. Feed
order is transaction *start* order, so two records of the same node can show the later revision
first; re-read the item, or compare `rev`.

**Syncing from scratch.** Take `GET /changes/head`, then read the data (`nodes:scan`,
`edges:scan`), then follow the feed from the head. A change the read already saw may be delivered
again; none is missed.

**Live.**

```bash
curl -N "$G/v1/acme/changes/stream" -H "Authorization: Bearer $TOKEN" -H "Last-Event-ID: 48211.903"
# retry: 2000
#
# id: 48212.17
# event: change
# data: {"cursor":"48212.17","op":"upsert","kind":"node","label":"User","ids":["u9"],...}
```

A commit wakes the stream at once (Postgres `LISTEN` / `NOTIFY`); streams also look every
`GRAPHOS_CHANGES_POLL_S` seconds, so a lost notification only delays an event. An idle stream sends
a `: keep-alive` comment every `GRAPHOS_CHANGES_HEARTBEAT_S` seconds (15) for proxies (graphos also
sends `X-Accel-Buffering: no`). When graphos stops, open streams end with
`event: draining` (`data: {"reason": "draining"}`) as soon as it refuses new requests; clients
reconnect with `Last-Event-ID`, to another replica or after the restart, and continue
([installation §8](installation.md#stopping-graphos-api)).

**Retention.** Records older than `GRAPHOS_CHANGES_RETENTION_H` hours (168) are pruned in batches of
5,000, a short transaction each. A cursor whose records were pruned gets **410**, on a page request
or when a stream starts; a stream that falls that far behind ends with an `event: gone`. Either way,
resync from the head.

Python: `changes(after)`, `changes_head()`, `iter_changes(after)` (pages until caught up) and
`stream_changes(after)`, which follows the stream forever, reconnecting with back-off and
`Last-Event-ID` (at once after `event: draining`), and raises `GraphosError` 410 when it is time
to resync.

```python
async with GraphosClient(base_url=G, token=TOKEN, tenant="acme") as g:
    cursor = await g.changes_head()
    ...                                   # read the data
    async for change in g.stream_changes(cursor):
        refresh(change.kind, change.label, change.ids or change.edges)
```

---

## 11. Operations

| Endpoint | Auth | Purpose |
|---|---|---|
| `GET /healthz` | none | process alive: `{"status": "ok"}`, no database access |
| `GET /readyz` | none | database round-trip: `{"status": "ready", "registered_tenants": <count>}`, or 503 with `{"status": "not_ready", "reason"}` only (`lifespan_not_complete` while starting, `db_unreachable` on a database failure, the error going to the server log; `draining` once graphos is stopping) |
| `GET /v1/info` | none | `version`, `postgres_version`, `age_version`, `tenants` (a count), `features` (`louvain`, `community_algorithms`, `metrics`, `cypher`) |
| `GET /metrics` | none | Prometheus exposition; restrict it at the proxy if you expose it |
| `GET /v1/db/stats` | admin | PostgreSQL and AGE versions, database size, plus per-table live/dead tuples, sizes and vacuum times (top 200 tables) |
| `GET /v1/db/slow-queries?limit=25` | admin | `pg_stat_statements` top list (`limit` up to 200); `available: false` when the extension is missing |
| `POST /v1/db/vacuum` | admin | `{"tables": ["acme.User"], "full": false, "analyze": true}`. Leaving out `tables` vacuums the **whole database**. `full: true` takes exclusive locks. |

The endpoints without auth report tenant counts, never names; admins list tenants with
`GET /v1/tenants`.

**Database versions.** graphos runs on PostgreSQL 18 with AGE 1.8, the bundled database. On an
older one (PostgreSQL 16 with AGE 1.6, bundled up to 0.9) graphos-api refuses to start and says
why ([ADR-0007](../adrs/ADR-0007-drop-postgresql-16.md)): AGE has no release after 1.6 for
PostgreSQL 16, and 1.6 carries out some Cypher writes in a read-only transaction and can wedge a
database process on a variable-length pattern. To move, see
[Upgrading the database](upgrade-postgresql-18.md).

### Web UI

`services/graphos-ui` is a web UI for exploring, editing and following a tenant. Explore opens a
large tenant on its graph map (or its communities, under Groups) and a small one on its whole
graph; the canvas adds neighbours a page at a time with undo, is laid out by force, on a circle or
in layers, and saves as PNG, SVG or JSON; so do the map, the groups and the metric views, and an SVG
keeps the label icons and embeds the labels' font. It also has shortest paths, counts per label, live
activity, a table view of a label (and CSV), a Query page where the Cypher console is on, and the
schema, which admins can extend and whose label styles and property definitions maintainers set:
each label and relationship type (and *every label*, *every relationship type*) opens to the
definitions in effect, where each comes from and the properties its rows carry undeclared, in the
list and in the diagram's side panel; *Add → Property* declares one anywhere, *Property checks* sets
the mode and checks the stored rows as a background job, with its report.
It is an nginx image with no backend of its own: it serves the app and forwards `/api/` to
graphos on the same origin, so graphos needs no CORS setup. Each person signs in as themselves,
with a graphos password or through single sign-on, so the UI shows only what their level allows (a `read` user gets a
read-only UI; schema editing needs `maintain`; the Access page is for owners and admins) and edits
are attributed to the person who made them. The access token lives in page memory; the session that
renews it is one cookie, `graphos_session` (HttpOnly, so no page script can read it; Secure;
SameSite=Strict), and nothing is kept in local or session storage. A reload or a new tab stays signed
in until the session ends (an hour unused, twelve hours at most) or the person signs out, which clears
the cookie. Start it with the rest of the stack:

```bash
docker compose -f docker-compose.graphos.yml --profile ui up -d    # http://127.0.0.1:8081
```

or run `ghcr.io/pomentum/graphos-ui` with `GRAPHOS_API_UPSTREAM` pointing at graphos. See
[services/graphos-ui/README.md](../../services/graphos-ui/README.md).

![Explore's Map: one bubble per label of the demo tenant, a line per linked pair](../images/ui-explore-map-dark.png)

![Explore's Graph: the demo tenant coloured by community, a library selected](../images/ui-explore-graph-dark.png)

![The Query page: a saved query's Cypher, coloured, and its result with label icons](../images/ui-query-dark.png)

### Several replicas

Any number of `graphos-api` replicas can share one database behind a load balancer. A tenant
registered, extended or unregistered through one replica is picked up by the others at once (they
`LISTEN` for it), and a replica that missed the announcement looks an unknown tenant up before
answering 404 and re-reads every registration each `GRAPHOS_REGISTRY_SYNC_S` (30 s). Background
jobs run once across replicas, and change-feed streams can reconnect to any replica. Two things
stay per replica: the rate limit (each allows the configured rate) and the sign-in throttle. Users
and grants are kept in step through `NOTIFY` (and re-read every minute), so a change made on one
replica applies on all.

- **The load balancer's idle timeout** must be shorter than graphos's keep-alive,
  `GRAPHOS_KEEP_ALIVE_S` (75 s): a balancer that keeps idle connections to graphos open longer may
  send a request on one just as graphos closes it, and answer 502. With nginx's 60 s default and
  graphos's keep-alive at uvicorn's 5 s, 12 of 1,310 reads got a 502 behind nginx, against none
  with the balancer closing first.
- **A replica that stops** loses the requests it was answering (a load on it fails and can be sent
  again: loads are idempotent), and the jobs it was running are marked failed after three missed
  heartbeats (`GRAPHOS_JOB_HEARTBEAT_S`, 10 s each), not taken over: send them again.

### Background jobs

Community recompute, graph metrics, `edges:resolve`, `properties:check` and vacuum can take minutes on a large graph. Send them with
`Prefer: respond-async` to run them as a background job: graphos validates the request exactly as
it would synchronously (so a bad body, missing access or unknown tenant still fails at once), queues it and answers
**202** with the job, `Location: /v1/jobs/{id}`, `Retry-After: 2` and
`Preference-Applied: respond-async`. Without the header the endpoints behave as before.

```bash
curl -s -X POST "$G/v1/acme/recompute-communities" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -H "Prefer: respond-async" -d '{"rel_types": ["FOLLOWS"]}'
# → 202 {"id": "…", "kind": "recompute_communities", "tenant": "acme", "status": "queued", …}
curl -s "$G/v1/jobs/<id>" -H "Authorization: Bearer $TOKEN"
# → {"status": "succeeded", "result": {<the body the synchronous call returns>}, …}
```

| Endpoint | Purpose |
|---|---|
| `GET /v1/jobs/{id}` | `status` (`queued`, `running`, `succeeded`, `failed`, `cancelled`); on success `result` is the synchronous response body, on failure `error` is `{"status", "detail"}`: what the synchronous call would have answered |
| `GET /v1/jobs?tenant=&status=&limit=50` | newest first; `status` is repeatable (`status=queued&status=running`: what runs now) |
| `POST /v1/jobs/{id}:cancel` | a queued job is cancelled at once; a running one is stopped: its database statement is cancelled and a community computation's process is terminated; 409 once finished |

**Direct calls are listed too.** The same five operations called *without* the header are recorded
as jobs with `"sync": true` while they run: the caller still waits for the response as before, but
anyone with access to the tenant sees the call in `GET /v1/jobs` (who started it, since when), and
it can be cancelled like a background job, in which case the waiting caller gets **409**
(`cancelled: job … was cancelled while running`). Its outcome is kept like a job's. A direct
whole-graph call (recompute or metrics) is refused with 409 while a job of either kind is queued or
running for the tenant.

A job id is a UUID. Jobs are visible to admins and to users with `read` on their tenant; vacuum
jobs, which have no tenant, to admins only; anything else answers 404. Cancelling a job needs what
starting it needs: `maintain` on the tenant for a recompute, metrics run or property check, `write`
for `edges:resolve`, admin for vacuum. One whole-graph job (recompute or metrics) per
tenant can be queued or running at a time; another is refused with **409**.

Every API replica runs queued jobs, `GRAPHOS_JOB_CONCURRENCY` at a time (default 1), and the
database hands each job to exactly one replica. A job whose replica is stopped (SIGTERM) goes back
to the queue under the same id, with `attempts` counting it, and runs again from the start on
another replica or after the restart: its status goes `running`, `queued`, `running`, and
`wait_for_job` keeps waiting. The third time it is interrupted it is failed (503). A job whose
replica crashed is recorded as failed, and a failed job is never re-run automatically. Finished
jobs are kept for `GRAPHOS_JOB_RETENTION_H` hours (default 168).

**Metrics.** graphos exports `graphos_requests_total{method,route,status}`,
`graphos_request_duration_seconds{method,route}`, `graphos_db_pool_size{state=total|idle|active}`,
`graphos_registered_tenants`, `graphos_rate_limited_total{token_id}`,
`graphos_property_violations_total{kind,outcome,rule}` (§3), and for a stop
`graphos_draining` (1 once draining), `graphos_requests_in_flight`, `graphos_drain_refused_total`
and `graphos_jobs_handed_back_total{kind,outcome=queued|failed|cancelled|gone|error}`. `route` is the path
template, not the concrete URL; `token_id` is the first 12 hex characters of the SHA-256 of the
user name (of the bearer token when auth is disabled), never the token itself. The default
`prometheus_client` process and runtime collectors are also exported.

**Audit log.** Each audited request emits one JSON log line with `subject` and `via` (the identity and
how it signed in), `method`, `path`, `tenant`,
`consumer` (the user name, `anonymous` without auth), `args_hash` (the first 16 hex characters of
the body's SHA-256), `status` and `elapsed_ms`. By default these are the writes (message `write`):
requests to an operation that needs more than `read`, so a read sent as `POST` (`nodes:scan`) is
not one. Reads that hand out a lot at once are logged too (message `read`, with the `query`
string): the dataset export, the graph export and every Cypher console query.
`GRAPHOS_AUDIT_READS=data` (default `exports`) also logs every read of a tenant's data, so the log
says who looked at what. `GRAPHOS_AUDIT_ENABLED=false` turns the log off;
`GRAPHOS_AUDIT_ENDPOINTS_ONLY_WRITES=false` logs every request.

**JIT and plans.** JIT is off for graphos's connections (`GRAPHOS_DB_JIT=true` turns it on). On
graphos's heaviest queries it gained nothing measurable; on tenants without
statistics it spent seconds compiling queries that run in milliseconds. graphos's connections also
always plan with the values (`plan_cache_mode = force_custom_plan`): a generic plan PostgreSQL 18
kept after five runs of a filtered `nodes:scan` turned 40–55 ms into 0.7–1.2 s.

**Statement timeout.** Every pooled connection runs with `statement_timeout =
GRAPHOS_STATEMENT_TIMEOUT_S` (default 60). This Postgres setting is the only per-statement limit;
the pool sets no client-side command timeout. When it fires, the response is **504** with an
`application/problem+json` body: `{"type", "title": "Query timed out", "status": 504, "detail"}`.
Writes behave the same way: `/nodes`, `/edges`, `:bulk` and `snapshot-import` also answer 504.
Narrow the request and retry. Long operations raise the limit for their own statements: tenant
registration, internal schema setup and the startup reload of stored tenants (1800 s),
`edges:resolve` (1800 s), community recompute stages (600 s, and 300 s per edge label), vacuum (3600 s) and
the dataset export (900 s per statement; it reads through cursors, each fetch a short statement).

**Rate limiting.** Off by default. Set `GRAPHOS_RATE_LIMIT_ENABLED=true` to allow each signed-in
user `GRAPHOS_RATE_LIMIT_RPS` requests per sliding window of `GRAPHOS_RATE_LIMIT_WINDOW_S` seconds
(defaults 100 and 1.0). The limiter keeps its state in memory, per replica, keyed by a SHA-256 hash
of the user name (first 12 hex characters), so renewing a token does not reset it. Only valid tokens
are limited; an unknown or expired bearer string goes straight to auth (401) and creates no bucket
and no metric series. Over
the limit, requests get **429** with a `Retry-After` header and a `{"detail", "retry_after_s"}`
body. `/healthz`, `/readyz`, `/metrics` and requests without a bearer token are never limited.

**Configuration.** Variables come from `config.py` and take the `GRAPHOS_` prefix; every one is
listed here.

| Variable | Default |
|---|---|
| `DB_HOST` / `DB_PORT` / `DB_NAME` / `DB_USER` | `graphos-db` / 5432 / `graphos` / `graphos` (the compose file sets `graphos_app`) |
| `DB_PASSWORD` or `DB_PASSWORD_FILE` | one of the two is required |
| `DB_ADMIN_USER`, `DB_ADMIN_PASSWORD` or `DB_ADMIN_PASSWORD_FILE` | unset (the compose file sets the superuser `graphos`): a role that may create extensions and roles; at start, graphos-api creates what its own role needs when something is missing ([installation §2](installation.md#the-databases-set-up)) |
| `DB_POOL_MIN_SIZE` / `DB_POOL_MAX_SIZE` | 2 / 16 (the maximum at least 4: the replica listener keeps one, schema writes hold at most half of the rest) |
| `STATEMENT_TIMEOUT_S` | 60 (greater than 0) |
| `DB_JIT` | false (see *JIT and plans*) |
| `VERTEX_GRAPHID_INDEXES` | false: `true` adds a btree on `id` to every vertex label table, built at startup for existing tenants; faster path reads and `edges:scan` pages, slower vertex writes (§5, *paths*) |
| `IMPORT_MAX_BYTES` | 17179869184 (16 GiB): the most `snapshot-import` reads from one body, after decompression (§4) |
| `BIND_HOST` / `BIND_PORT` | `0.0.0.0` / 8080 |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1`: comma-separated addresses whose `X-Forwarded-*` headers are trusted; set it to your reverse proxy |
| `KEEP_ALIVE_S` | 75: seconds an idle client connection stays open; keep it longer than your proxy's or load balancer's idle timeout (*Several replicas*) |
| `LOG_LEVEL` / `LOG_JSON` | `INFO` / true |
| `AUDIT_ENABLED` / `AUDIT_ENDPOINTS_ONLY_WRITES` / `AUDIT_READS` | true / true / `exports` (or `data`; see *Audit log*) |
| `RATE_LIMIT_ENABLED` / `RATE_LIMIT_RPS` / `RATE_LIMIT_WINDOW_S` | false / 100 / 1.0 |
| `JOB_CONCURRENCY`, `JOB_POLL_S`, `JOB_HEARTBEAT_S`, `JOB_RETENTION_H` | 1, 5, 10, 168: jobs run at once per replica; how often an idle replica looks for jobs queued elsewhere; a running job's heartbeat (one silent for three heartbeats is marked failed); how long finished jobs are kept |
| `BETWEENNESS_MAX_NODES` | 20000 (§8, *Graph metrics*) |
| `METRICS_MIN_CHANGE` | 0.01: a PageRank or betweenness score is rewritten only when it moved by more than this share of the stored value; 0 writes every change (§8, *Graph metrics*) |
| `COMPUTE_THREADS` | 0: half the CPUs the process may use, at least one; the threads a metrics or community computation may use (betweenness is the one that uses many) |
| `REGISTRY_SYNC_S`, `CACHE_MAX_AGE_S` | 30, 30 (*Several replicas*, §7) |
| `SHUTDOWN_GRACE_S`, `DRAIN_DELAY_S` | 8, 0: the most seconds from SIGTERM to exit, and how long requests are still served while `/readyz` already answers 503 ([installation §8](installation.md#stopping-graphos-api)) |
| `CHANGES_RETENTION_H`, `CHANGES_POLL_S`, `CHANGES_HEARTBEAT_S` | 168, 1, 15 (§10) |
| `REQUIRE_IF_MATCH` | false (§4) |
| `AUTH_DISABLED` | false; `true` makes every request an anonymous admin |
| `ADMIN_PASSWORD_FILE` | unset: the first admin is `graphos` / `graphos` (§2) |
| `ACCESS_TOKEN_TTL_S`, `SESSION_IDLE_S`, `SESSION_MAX_S` | 900 (60–86400), 3600 (at least 60), 43200 (at least 300) |
| `AUTH_COOKIE_SECURE` | true: the web UI's session cookie is sent over HTTPS only (browsers also accept it on `http://localhost`); `false` only for plain HTTP on another host |
| `LOGIN_MAX_FAILURES`, `LOGIN_LOCKOUT_S`, `LOGIN_ATTEMPTS_PER_MIN`, `PASSWORD_MIN_LENGTH` | 5, 900, 20, 12 (at least 8) |
| `AUTH_ISSUER`, `AUTH_SIGNING_KEY_FILE`, `LOCAL_ADMIN` | `graphos`, unset (a key is generated and kept in `graphos_meta.signing_keys`), true |
| `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_AUDIENCE`, `OIDC_REDIRECT_URIS` | unset (no single sign-on); audience defaults to the client id; any http(s) redirect URI when empty |
| `OIDC_SCOPES`, `OIDC_DISPLAY_NAME`, `OIDC_CONSUMER_CLAIM`, `OIDC_GROUPS_CLAIM`, `OIDC_ROLES_CLAIM`, `OIDC_HTTP_TIMEOUT_S` | `openid profile email`, `SSO`, `preferred_username`, `groups`, `roles`, 10 |
| `OIDC_GRANTS` | none: access for provider identities from the start, `group:ops=admin; role:x=read@team_*` |
| `CYPHER`, `CYPHER_LEVEL` | false, `read` (or `write`, `maintain`) (§5, *Cypher console*) |
| `CYPHER_TIMEOUT_S`, `CYPHER_MAX_ROWS`, `CYPHER_POOL_SIZE`, `CYPHER_WAIT_S`, `CYPHER_PER_USER`, `CYPHER_TEMP_FILE_LIMIT` | 30, 5000 (1–100000), 5 (1–32), 10 (0–300), 1, `1GB` (`-1` for none) |

As a non-superuser, the API role cannot run `LOAD 'age'` (graphos tries once per connection and
ignores the refusal), so AGE must be in the server's `shared_preload_libraries`; the compose file
sets it. At startup each stored tenant is re-bootstrapped; a tenant whose bootstrap fails is logged
and skipped, and the service starts anyway.

---

## 12. Limits and errors

Error bodies are FastAPI's `{"detail": ...}`. For 422 validation errors, `detail` is a list. Three
answers are `application/problem+json` instead: the 504 timeout, the 409 of a unique property index
and the 422 of a `strict` property schema (with `violations` and `total`).

| Limit | Value |
|---|---|
| writes | small batch 1–1000 rows; ids 1–512 chars; `snapshot-import` ≤ 50,000,000 rows |
| point reads | `search` `q` 1–200 chars, `limit` ≤ 200; `neighbors` ≤ 500; `expand` hops ≤ 5, `limit` ≤ 1000; `paths` hops ≤ 8, ≤ 100 paths, ≤ 100,000 edges per search level |
| set reads | `induced_edges` ≤ 1000 ids / 5000 edges; `*:scan` ≤ 2000 rows and 10 MiB per page; `scoped_subgraph` ≤ 4000 nodes / 12000 edges; `sample_subgraph` `per_rel` ≤ 500; `export` ≤ 50000 nodes |
| aggregates | `limit` ≤ 5000; top `k` ≤ 200; `community-ids` first 500 (`truncated`) |
| cache | key 1–256 chars; TTL ≤ 30 days |

| Status | When |
|---|---|
| 400 | unregistered label or edge type on a write, an edge outside its type's declared label pairs with `strict_endpoints`, a write that sets or removes `graphos_*` or `community_id`, a console query the console refuses (a write clause, a function that is not Cypher's, a variable-length pattern, `>=` on a tenant with an index on a property while AGE's btree loses rows) or AGE rejects, a database error on a write (one short of disk, memory or connections is 507 or 503), bad `where` value or `cursor`, edge type without a rule, bad cache key |
| 401 | missing or malformed `Authorization` header, unknown or expired token, or a failed sign-in |
| 403 | no access to the tenant, a level below what the operation needs (`read` / `write` / `maintain` / `owner`), the endpoint needs admin, or a password that must be changed first |
| 404 | tenant not registered; single sign-on not configured (`/v1/auth/oidc/*`); node (`GET`, `PATCH`, `POST …/properties`), edge (`GET`, `PATCH`), unregistered edge type in the path, or cache key not found; unknown tenant on `GET`/`DELETE /v1/tenants/{name}`; unknown search `index`, unknown label on `map/hubs`; a job the caller may not see; the Cypher console off, or an unknown saved query |
| 409 | removing the last admin; a recompute or metrics run while one of either is running or queued for the tenant; cancelling a finished job, or a direct call whose job was cancelled; an id or edge that matches in several labels (pass `label` / `src_label` / `dst_label`); a write that would give two nodes the values of a unique property index (`application/problem+json`); `snapshot-import?mode=empty` into a tenant with nodes; registering or restoring a name that is kept unregistered for someone else, or is an orphan; `drop_data` while a job or a long query holds the tenant; a schema write that would change the structure of a tenant whose schema manager is someone else (`code: schema_managed`); a schema write waiting longer than it may behind another schema write of the tenant: 30 s to unregister, restore or delete it, 5 minutes for the others (`code: schema_busy`) |
| 410 | a change-feed cursor whose records were pruned (§10) |
| 412 | `If-Match` did not match: the node or edge changed (or is gone) since it was read; or, on a schema write, the tenant's schema changed since it was read (*Schema versions and `If-Match`*); `If-None-Match: *` on a registration of a tenant that is registered, would be restored, or is a graph without a registration it would adopt |
| 413 | `snapshot-import` over 50M rows, or a body past `GRAPHOS_IMPORT_MAX_BYTES`; a CSV file past `GRAPHOS_CSV_MAX_BYTES` |
| 422 | body or query validation (patterns, ranges, `resolve_rule`, `label_hierarchy`), or `order_by: null` sent with a `cursor`; a registration that sends SQL (`indexes`, or a string in `generated_columns`), declares a property index or generated column on a label that is not a vertex label, changes a registered generated column, or declares a unique index over values nodes already share; a property-schema entry for an unregistered label, a pattern that does not compile, or a narrowing that changes a type; a write a `strict` property schema refuses (`application/problem+json` with `violations`) |
| 428 | `If-Match` missing with `GRAPHOS_REQUIRE_IF_MATCH=true` |
| 429 | rate limited (when enabled); too many sign-in attempts from one address; a console query over the per-user or pool limit |
| 499 | a console query cancelled by its caller |
| 501 | Louvain extra not installed |
| 502 | single sign-on: the identity provider could not be reached |
| 503 | graphos is stopping: `"code": "draining"` and `Retry-After: 2`, send the request again (to another replica, or after the restart); `/readyz` not ready; the database out of memory or connections, or at a configured limit (SQLSTATE class 53); the connection to the database lost or refused, or the database shutting down or restarting ("Database unavailable", SQLSTATE class 08 and 57P01 to 57P03): the statement did not complete, retry when `/readyz` answers again. `application/problem+json`; a job records it the same way |
| 504 | statement timeout on a read or a write (`application/problem+json`); a console query stopped at `GRAPHOS_CYPHER_TIMEOUT_S` |
| 507 | the database server is out of disk space (SQLSTATE 53100, `application/problem+json`), on a read, a write (bulk and CSV loads, snapshot import included) or a job; the statement that needed more was rolled back (rows of a bulk load flushed before it stay written); a job records it the same way, so the web UI says so. Freeing the space: [installation §8](installation.md#a-full-database-disk) |
