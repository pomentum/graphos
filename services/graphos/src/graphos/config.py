"""Settings loaded from environment variables.

All env vars are prefixed `GRAPHOS_`. Secret files are read once at startup
(via the *_FILE convention) and held in memory; SIGHUP triggers a reload
in auth.py (not in this module — config itself is immutable post-construction).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GRAPHOS_",
        env_file=None,                # production: env-only; dev: docker-compose injects
        case_sensitive=False,
        extra="ignore",
    )

    # ── Database (graphos-db) ────────────────────────────────────────────
    db_host: str = "graphos-db"
    db_port: int = 5432
    db_name: str = "graphos"
    db_user: str = "graphos"
    db_password: SecretStr | None = None
    db_password_file: Path | None = None
    # A role that may create extensions and roles (the database image's
    # POSTGRES_USER), used only at start, and only when something graphos's
    # role needs is missing: the extensions, the role itself, its grants
    # (graphos.db_setup, ADR-0012).  Unset: graphos sets nothing up, and the
    # database must be prepared beforehand (deploy/db-init/).
    db_admin_user: str | None = None
    db_admin_password: SecretStr | None = None
    db_admin_password_file: Path | None = None
    db_pool_min_size: int = 2
    # At least 4: the replica listener keeps one for good, and a schema write holds
    # one for its lock and takes more inside (graphos.schema_version).
    db_pool_max_size: int = Field(16, ge=4)
    # Server-side ``statement_timeout`` applied to every pooled connection.
    # A statement that exceeds it is cancelled by Postgres and the request
    # answers 504.  The few deliberately long operations (Louvain stages,
    # rule-based edge resolution, vacuum) raise it for their own statement.
    statement_timeout_s: float = Field(default=60.0, gt=0)
    # The most bytes ``snapshot-import`` reads from one body, after gzip
    # decompression: a compressed body that would expand past it (a zip
    # bomb) stops there with 413.
    import_max_bytes: int = Field(default=16 * 1024**3, gt=0)
    # The most bytes ``nodes:csv`` / ``edges:csv`` read from one file (413
    # past it): the rows are held in memory to merge repeated ids.
    csv_max_bytes: int = Field(default=256 * 1024**2, gt=0)
    # PostgreSQL JIT compilation for graphos's connections.  Off: it showed
    # no gain on the heaviest queries and cost seconds on small ones.
    db_jit: bool = False
    # A btree on ``id`` for every vertex label table (edge tables always get
    # one).  Speeds up resolving edge endpoints (e.g. ``/edges:scan`` pages,
    # ~1 s -> ~60 ms on an 8M-edge type) at a measured 20-30% cost on bulk
    # vertex writes.  Built concurrently at startup for existing tenants.
    vertex_graphid_indexes: bool = False

    # ── Background jobs (``Prefer: respond-async``) ──────────────────────
    # Jobs each process runs at once.  They are the heavy operations, so the
    # default keeps one at a time; queued jobs wait in the database.
    job_concurrency: int = Field(default=1, ge=1)
    # How often an idle process looks for jobs queued by another replica
    # (a job queued on this process starts at once).
    job_poll_s: float = Field(default=5.0, gt=0)
    # A running job refreshes its heartbeat this often; one silent for three
    # heartbeats is marked failed (its process died).
    job_heartbeat_s: float = Field(default=10.0, gt=0)
    # Finished jobs are deleted after this long.
    job_retention_h: float = Field(default=168.0, gt=0)

    # ── HTTP bind ────────────────────────────────────────────────────────
    bind_host: str = "0.0.0.0"
    bind_port: int = 8080
    forwarded_allow_ips: str = "127.0.0.1"
    # Seconds an idle client connection is kept open. A proxy that reuses
    # its connections to graphos (nginx's upstream keepalive, a cloud load
    # balancer) must close an idle one before graphos does, or it may send a
    # request just as graphos closes it and answer 502: so longer than the
    # common proxy idle timeouts (60 s). uvicorn's own default is 5 s.
    keep_alive_s: int = Field(default=75, ge=1)

    # ── Logging ──────────────────────────────────────────────────────────
    log_level: str = "INFO"
    log_json: bool = True   # structured JSON to stdout (set false for dev-tty)
    audit_enabled: bool = True
    audit_endpoints_only_writes: bool = True   # log POST/PUT/DELETE/PATCH only
    # Reads logged besides: "exports" (dataset and graph exports, Cypher console
    # queries) or "data" (also every read of a tenant's data, with its query).
    audit_reads: Literal["exports", "data"] = "exports"

    # ── Graph metrics (``graphos.graph_metrics``) ─────────────────────────
    # Exact betweenness costs O(nodes x edges): above this many nodes taking
    # part, a metrics run skips it (and says so).
    betweenness_max_nodes: int = 20_000
    # A PageRank or betweenness score is rewritten only when it moved by more
    # than this share of its stored value (0 writes every change): small
    # graph changes shift every node's score a little.
    metrics_min_change: float = Field(default=0.01, ge=0, lt=1)
    # Threads a whole-graph computation may use (rustworkx runs betweenness
    # on every core it may): 0 keeps half the CPUs this process may use (at
    # least one), so reads and job heartbeats still get CPU while it runs.
    compute_threads: int = Field(default=0, ge=0)

    # ── Rate limiting ────────────────────────────────────────────────────
    # Per-token sliding window. Off by default for tests / dev; on in
    # production via env. Tune `rps` to the typical concurrent-consumer
    # load + ~30% headroom.
    rate_limit_enabled: bool = False
    rate_limit_rps: int = 100
    rate_limit_window_s: float = 1.0

    # ── Several replicas (``graphos.sync``) ───────────────────────────────
    # Each replica re-reads every tenant registration this often, in case a
    # change notification was missed (they are normally applied at once).
    registry_sync_s: float = Field(default=30.0, gt=0)
    # Longest a K/V cache entry is served from this replica's memory without
    # re-reading the table (bounds staleness if a change was not announced).
    cache_max_age_s: float = Field(default=30.0, gt=0)

    # ── Stopping (``graphos.drain``, ADR-0015) ───────────────────────────
    # The most seconds from SIGTERM to the process's exit.  Requests and jobs
    # still running near the end are cut and jobs go back to the queue.  The
    # platform's own grace (compose stop_grace_period, Kubernetes
    # terminationGracePeriodSeconds) must be at least 5 s longer.
    shutdown_grace_s: float = Field(default=8.0, ge=2)
    # Seconds after SIGTERM during which requests are still served while
    # /readyz already answers 503 "draining", so a load balancer stops
    # sending requests before any is refused.  Behind one: its health-check
    # interval times its failure threshold (Kubernetes: 5).
    drain_delay_s: float = Field(default=0.0, ge=0)

    # ── Change feed ──────────────────────────────────────────────────────
    # Records older than this are pruned; a cursor behind them gets 410.
    changes_retention_h: float = Field(default=168.0, gt=0)
    # Live streams look for new records at least this often, even without a
    # notification (which normally wakes them at once).
    changes_poll_s: float = Field(default=1.0, gt=0)
    # A comment line sent on an idle stream so proxies keep it open.
    changes_heartbeat_s: float = Field(default=15.0, gt=0)

    # ── Revisions ────────────────────────────────────────────────────────
    # When true, every write to one node or edge (PATCH, DELETE, the
    # property merge) must send If-Match with an ETag from a read, or gets
    # 428.  Off by default: If-Match is then honoured when sent.
    require_if_match: bool = False

    # ── Auth (graphos.identity) ──────────────────────────────────────────
    # Explicit opt-out for local development only: every request is an
    # anonymous admin.
    auth_disabled: bool = False
    # The bootstrap admin's first password, read once when no user exists;
    # without it, user "graphos" gets the password "graphos".  Either way it
    # must be changed at the first sign-in.
    admin_password_file: Path | None = None
    # False: the bootstrap admin "graphos" cannot sign in (once other admins exist).
    local_admin: bool = True
    # ``iss`` of the tokens graphos signs; set it per deployment when several
    # graphos instances share users of one identity provider.
    auth_issuer: str = "graphos"
    # A PEM EC P-256 private key to sign with, instead of the key graphos
    # generates and keeps in graphos_meta.signing_keys.
    auth_signing_key_file: Path | None = None
    # The master keys that seal the secrets graphos stores (graphos.vault):
    # signing keys and ID tokens.  Without it they are stored in clear.
    master_key_file: Path | None = None
    # ── Agents (graphos.mcp_server, ADR-0002, ADR-0008) ─────────────────
    # The MCP endpoint at /mcp (read tools only), on unless turned off; it
    # takes the tokens the REST API takes.
    mcp: bool = True
    # Edges an NDJSON ``edges:reconcile`` body may carry: held in memory, about
    # 1 KB each in the worker, so the default stays near 200 MB.
    reconcile_max_edges: int = Field(default=200_000, ge=1)
    # Host names the API answers to (Starlette's TrustedHostMiddleware;
    # ``*.example.com`` wildcards), comma-separated.  Empty: any Host.  Behind
    # a proxy, the names clients use, as the proxy forwards them.
    allowed_hosts: str = ""
    access_token_ttl_s: int = Field(default=900, ge=60, le=86_400)
    # The web UI's session cookie (the refresh token, HttpOnly, SameSite=Strict)
    # is Secure: sent over HTTPS only (browsers also accept it on http://localhost).
    # False only for a plain-HTTP deployment on another host.
    auth_cookie_secure: bool = True
    # Browser sessions (refresh tokens, people only): idle and absolute limits.
    session_idle_s: int = Field(default=3_600, ge=60)
    session_max_s: int = Field(default=43_200, ge=300)
    # Sign-in protection: failures before a lock, its length, and attempts
    # per minute from one client address.
    login_max_failures: int = Field(default=5, ge=1)
    login_lockout_s: int = Field(default=900, ge=1)
    login_attempts_per_min: int = Field(default=20, ge=1)
    password_min_length: int = Field(default=12, ge=8)

    # ── Single sign-on (graphos.oidc) ────────────────────────────────────
    # Any OpenID Connect provider, found through its discovery document
    # (<issuer>/.well-known/openid-configuration).  Unset: no SSO.
    oidc_issuer: str | None = None
    # graphos's one registration at the provider: a public client using PKCE.
    oidc_client_id: str | None = None
    # The ``aud`` access tokens sent straight to the API must carry; defaults
    # to the client id.
    oidc_audience: str | None = None
    oidc_scopes: str = "openid profile email"
    # Shown on the sign-in button: "Sign in with <name>" ("Sign in with SSO";
    # or the provider's name).
    oidc_display_name: str = "SSO"
    # Claims: the user name shown and recorded, group and role lists.
    oidc_consumer_claim: str = "preferred_username"
    oidc_groups_claim: str = "groups"
    oidc_roles_claim: str = "roles"
    # Access for the provider's identities, from the start (ADR-0021), so that single
    # sign-on needs nothing granted by hand: `<kind>:<name>=<level>[@<tenant>]` entries
    # separated by `;`, kind `group`, `role`, `sub` or `client`, tenant `*` by default.
    # "group:ops=admin; group:analysts=read@sales_*; role:builder=create_tenants@team_*"
    oidc_grants: str = ""
    # Redirect URIs the UI may ask for (the provider checks its own list as
    # well); empty: any http(s) URI.
    oidc_redirect_uris: list[str] = Field(default_factory=list)
    oidc_http_timeout_s: float = Field(default=10.0, gt=0)

    # ── Cypher console (graphos.console) ───────────────────────────────
    # Read-only Cypher on one tenant's graph, on unless an operator turns it
    # off (ADR-0006).  It runs on a small pool of its own (as graphos's own user); graphos
    # checks every query before it runs (graphos.console).
    cypher: bool = True
    # The level on a tenant needed to run queries on it.
    cypher_level: Literal["read", "write", "maintain"] = "read"
    cypher_timeout_s: float = Field(default=30.0, gt=0)
    cypher_max_rows: int = Field(default=5000, ge=1, le=100_000)
    # Connections of the console's pool: also how many queries run at once.
    cypher_pool_size: int = Field(default=5, ge=1, le=32)
    # How long a query waits for one of them before it is refused (429).
    cypher_wait_s: float = Field(default=10.0, ge=0, le=300)
    # Temporary files one console query may write (PostgreSQL's
    # temp_file_limit, e.g. "1GB"; "-1" for none): a query with many hops can
    # spill sorts until the disk is full. Applied when graphos's role may set
    # it (a superuser, or GRANT SET ON PARAMETER temp_file_limit).
    cypher_temp_file_limit: str = Field(default="1GB", pattern=r"^(-1|\d+\s*(kB|MB|GB|TB)?)$")
    # Queries one user may run at once.
    cypher_per_user: int = Field(default=1, ge=1)

    # NOTE: graphos has no hardcoded tenants. Consumers register their own
    # schemas at runtime via `POST /v1/tenants`. See bootstrap.py and
    # contracts/tenants.py.

    @field_validator("log_level")
    @classmethod
    def _upper_log_level(cls, v: str) -> str:
        return v.upper()

    @field_validator(
        "admin_password_file", "auth_signing_key_file", "master_key_file",
        "db_admin_user", "db_admin_password_file",
        "oidc_issuer", "oidc_client_id", "oidc_audience", mode="before",
    )
    @classmethod
    def _empty_path_to_none(cls, v: Any) -> Any:
        # Treat an empty / whitespace-only env value as ``None`` so an
        # overlay can unset a file setting ("") without Pydantic coercing it
        # into ``Path(".")``.
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @model_validator(mode="after")
    def _delay_within_grace(self) -> Settings:
        # The delay must leave time to finish requests and hand jobs back.
        limit = self.shutdown_grace_s - drain_reserve_s(self.shutdown_grace_s)
        if self.drain_delay_s >= limit:
            raise ValueError(
                f"GRAPHOS_DRAIN_DELAY_S ({self.drain_delay_s:g}) must be less than "
                f"{limit:g}: GRAPHOS_SHUTDOWN_GRACE_S ({self.shutdown_grace_s:g}) less the "
                f"{drain_reserve_s(self.shutdown_grace_s):g} s kept for handing work back",
            )
        return self

    def resolved_db_password(self) -> str:
        """Resolve db_password from inline secret or *_FILE."""
        return _secret(self.db_password, self.db_password_file, "GRAPHOS_DB_PASSWORD")

    def resolved_db_admin_password(self) -> str:
        """The admin role's password (``GRAPHOS_DB_ADMIN_PASSWORD`` or ``_FILE``),
        read when needed and not kept."""
        return _secret(
            self.db_admin_password, self.db_admin_password_file, "GRAPHOS_DB_ADMIN_PASSWORD",
        )

    def dsn(self) -> str:
        return self._dsn(self.db_user, self.resolved_db_password())

    def admin_dsn(self) -> str:
        """The DSN of the admin role (``GRAPHOS_DB_ADMIN_USER``), same database."""
        if self.db_admin_user is None:
            raise RuntimeError("GRAPHOS_DB_ADMIN_USER is not set")
        return self._dsn(self.db_admin_user, self.resolved_db_admin_password())

    def _dsn(self, user: str, password: str) -> str:
        # Percent-encode user and password so characters like @ : / # in a
        # password cannot change how the URL is parsed.
        user = quote(user, safe="")
        pw = quote(password, safe="")
        return f"postgresql://{user}:{pw}@{self.db_host}:{self.db_port}/{self.db_name}"


def drain_reserve_s(grace_s: float) -> float:
    """The end of a drain kept for handing jobs back and exiting: a quarter of
    the grace, at most 5 s (graphos.drain)."""
    return min(5.0, grace_s / 4)


def _secret(value: SecretStr | None, file: Path | None, name: str) -> str:
    """A secret from its inline setting or its ``*_FILE``.

    Reads via try/open rather than ``Path.exists()`` because some secret
    mounts (notably Docker Desktop secrets on Windows) raise ``OSError``
    on stat instead of returning a sensible boolean.
    """
    if value is not None:
        return value.get_secret_value()
    if file is not None:
        try:
            return file.read_text(encoding="utf-8").strip()
        except (FileNotFoundError, OSError) as exc:
            raise RuntimeError(f"{name}_FILE='{file}' could not be read: {exc}") from exc
    raise RuntimeError(f"{name} or {name}_FILE must be set")


# Always answered as well: the container's own health check and a person on
# the host use them, and a rebinding page cannot send them (its requests carry
# the attacker's host name).
LOOPBACK_HOSTS = ("localhost", "127.0.0.1")


def allowed_hosts(setting: str) -> list[str]:
    """``GRAPHOS_ALLOWED_HOSTS`` as a list, with the loopback names; empty: off."""
    hosts = [h.strip().lower() for h in setting.split(",") if h.strip()]
    if not hosts or "*" in hosts:
        return []
    return [*hosts, *(h for h in LOOPBACK_HOSTS if h not in hosts)]
