"""FastAPI app factory + lifespan hook.

Lifespan responsibilities:
- Set the database up when an admin role is configured (graphos.db_setup).
- Build the asyncpg pool.
- Load the auth token store (idempotent SIGHUP reload registered too).
- Start the background job runner (stopped before the pool closes).
- Give the drain on SIGTERM its hooks into the job runner and the change
  feed (graphos.drain, ADR-0015).
- Mark the service ready.

graphos does **not** bootstrap any tenants on startup — consumers register
their own context via ``POST /v1/tenants`` (see bootstrap.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import asyncpg
import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from graphos import (
    __version__,
    api_docs,
    console,
    identity,
    node_properties,
    oidc,
    openapi,
    properties,
    resources,
    schema_drift,
    schema_rename,
    schema_version,
    vault,
)
from graphos.api import (
    access,
    bulk,
    cache,
    changes,
    communities,
    csv_import,
    db,
    graph,
    graph_map,
    graph_metrics,
    health,
    info,
    jobs,
    louvain,
    me,
    paths,
    property_check,
    reconcile,
    schema_summary,
    snapshot,
    tenants,
)
from graphos.api import auth as auth_api
from graphos.api import cypher as cypher_api
from graphos.auth import LentTokens, TokenAuthenticator
from graphos.bootstrap import (
    bootstrap_tenant,
    load_registered_tenants,
    registered_tenants,
)
from graphos.changes import ChangeFeed
from graphos.config import Settings, allowed_hosts
from graphos.contracts.auth import GrantSpec
from graphos.contracts.db import VacuumRequest
from graphos.contracts.graph_metrics import ComputeMetricsRequest
from graphos.contracts.louvain import RecomputeCommunitiesRequest
from graphos.contracts.property_schema import PropertiesCheckRequest
from graphos.contracts.tenants import ResolveEdgesRequest
from graphos.db import (
    create_pool,
    ensure_internal_schema,
    fetch_db_version,
    repair_age_catalogue,
    unsupported_database,
)
from graphos.db_setup import ensure_database_setup
from graphos.drain import Drain, DrainHooks, DrainMiddleware
from graphos.drain import install as install_drain
from graphos.graph_compute import configure as configure_compute
from graphos.graph_compute import terminate_running
from graphos.graph_metrics import configure as configure_metrics
from graphos.jobs import JOBS_CHANNEL, JobKind, JobRunner
from graphos.observability.audit import AuditMiddleware
from graphos.observability.logging import RequestContextMiddleware, configure_logging
from graphos.observability.metrics import MetricsMiddleware, metrics_handler
from graphos.observability.rate_limit import RateLimitMiddleware
from graphos.sync import CACHE_CHANNEL, Listener, RegistrySync

log = logging.getLogger(__name__)


def _registered(tenant: str | None) -> str:
    """A queued job's tenant may have been unregistered since."""
    if tenant is None or tenant not in registered_tenants():
        raise HTTPException(status_code=404, detail=f"tenant '{tenant}' is not registered")
    return tenant


async def _run_recompute(
    pool: asyncpg.Pool, tenant: str | None, params: dict[str, Any],
) -> BaseModel:
    body = RecomputeCommunitiesRequest.model_validate(params)
    return await louvain.run_recompute(pool, _registered(tenant), body)


async def _run_metrics(pool: asyncpg.Pool, tenant: str | None, params: dict[str, Any]) -> BaseModel:
    body = ComputeMetricsRequest.model_validate(params)
    return await graph_metrics.run_compute(pool, _registered(tenant), body)


async def _run_resolve(pool: asyncpg.Pool, tenant: str | None, params: dict[str, Any]) -> BaseModel:
    body = ResolveEdgesRequest.model_validate(params)
    return await graph.run_resolve(pool, _registered(tenant), body)


async def _run_check(pool: asyncpg.Pool, tenant: str | None, params: dict[str, Any]) -> BaseModel:
    body = PropertiesCheckRequest.model_validate(params)
    return await property_check.run_check(pool, _registered(tenant), body)


async def _run_vacuum(pool: asyncpg.Pool, _tenant: str | None, params: dict[str, Any]) -> BaseModel:
    return await db.run_vacuum(pool, VacuumRequest.model_validate(params))


# Operations that accept ``Prefer: respond-async``.  Every kind may run again
# from the start after a stop cut it (``resumable``, ADR-0015): the community
# and metrics write-backs are one transaction each and nothing is written
# before them; edge resolution inserts with ON CONFLICT DO NOTHING; the
# property check writes nothing; a property rename continues where it
# stopped; a vacuum changes no data.
JOB_KINDS: dict[str, JobKind] = {
    "recompute_communities": JobKind(run=_run_recompute, needs="maintain", resumable=True),
    "compute_metrics": JobKind(run=_run_metrics, needs="maintain", resumable=True),
    "resolve_edges": JobKind(run=_run_resolve, resumable=True),
    "check_properties": JobKind(run=_run_check, needs="maintain", resumable=True),
    "rename_property": JobKind(
        run=schema_rename.run_property_job, needs="owner", resumable=True,
    ),
    "vacuum": JobKind(run=_run_vacuum, needs="admin", resumable=True),
}


def configured_grants(store: identity.AccessStore, text: str) -> tuple[identity.Grant, ...]:
    """GRAPHOS_OIDC_GRANTS, each checked as a grant made through the API is; a wrong
    one stops the start rather than leaving someone without, or with, access."""
    out = []
    now = datetime.now(UTC)
    for subject, tenant, level in identity.parse_configured_grants(text):
        try:
            spec = GrantSpec(subject=subject, tenant=tenant, level=level)
            access.validate_grant(store, spec)
        except (ValueError, HTTPException) as exc:
            reason = getattr(exc, "detail", exc)
            entry = f"{subject}={level}@{tenant}"
            raise RuntimeError(f"GRAPHOS_OIDC_GRANTS: {entry}: {reason}") from None
        out.append(identity.Grant(subject, tenant, level, identity.CONFIGURED, now))
    return tuple(out)


async def setup_identity(
    app: FastAPI, pool: asyncpg.Pool, settings: Settings,
    oidc_transport: httpx.AsyncBaseTransport | None = None,
) -> identity.AccessStore | None:
    """Users and grants in memory, the signing key, the authenticator, and
    the bootstrap admin on a first start.  None when auth is disabled."""
    app.state.authenticator = None
    app.state.access_store = None
    app.state.oidc = None
    if settings.auth_disabled:
        return None
    provider = oidc.provider_from(settings, transport=oidc_transport)
    if provider is not None:
        try:
            await provider.metadata()
        except oidc.OidcError as exc:
            # Not fatal: graphos users still sign in; SSO works once it answers.
            log.warning("single sign-on: %s", exc)
    app.state.oidc = provider
    store = identity.AccessStore(pool)
    if settings.oidc_issuer:
        store.configured = configured_grants(store, settings.oidc_grants)
    for g in store.configured:
        log.info("access by configuration: %s %s on %s", g.subject, g.level, g.tenant_pattern)
    created = await store.bootstrap(settings.admin_password_file)
    await store.load()
    if created is not None:
        log.warning(
            "FIRST START: created the admin user '%s' with %s; it must be changed at the "
            "first sign-in", identity.ADMIN_USER,
            f"the password '{identity.DEFAULT_ADMIN_PASSWORD}'" if created == "default"
            else "the password from GRAPHOS_ADMIN_PASSWORD_FILE",
        )
    if store.first_password_unchanged() and any(g.level == "admin" for g in store.configured):
        log.warning(
            "the local admin '%s' was never taken into use, and its default password is refused: "
            "single sign-on has its admins. GRAPHOS_LOCAL_ADMIN=false turns the account off; "
            "'python -m graphos reset-admin-password' gives it a password", identity.ADMIN_USER,
        )
    elif store.first_password_unchanged():
        log.warning(
            "the admin user '%s' still has its first password: sign in and change it",
            identity.ADMIN_USER,
        )
    vault.configure(settings.master_key_file)
    signer = identity.Signer(issuer=settings.auth_issuer, ttl_s=settings.access_token_ttl_s)
    await signer.load(pool, settings.auth_signing_key_file)
    app.state.access_store = store
    app.state.signer = signer
    app.state.authenticator = TokenAuthenticator(signer, store, provider)
    app.state.login_throttle = identity.Throttle(settings.login_attempts_per_min)
    return store


@asynccontextmanager
async def mcp_running(endpoint: Any) -> AsyncIterator[None]:
    """Runs the MCP SDK's session manager while the app runs, when ``/mcp`` is on."""
    if endpoint is None:
        yield
        return
    async with endpoint.manager.run():
        yield


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings

    # 1. Say it loudly when nothing is checked.
    if settings.auth_disabled:
        log.error(
            "AUTHENTICATION DISABLED (GRAPHOS_AUTH_DISABLED=true): every request "
            "is an anonymous admin. Never expose this instance to a network."
        )

    # 2. The database set-up deploy/db-init/ does, when an admin role is
    #    configured (graphos.db_setup, ADR-0012), then the asyncpg pool.
    await ensure_database_setup(settings)
    try:
        pool = await create_pool(settings)
    except (asyncpg.InvalidPasswordError, asyncpg.InvalidAuthorizationSpecificationError):
        if settings.db_admin_user is None:
            log.error(
                "graphos could not sign in as its database role. A new database needs the "
                "role and the extensions: mount deploy/db-init/ into the database container, "
                "or set GRAPHOS_DB_ADMIN_USER and GRAPHOS_DB_ADMIN_PASSWORD_FILE so "
                "graphos-api creates them (docs/guide/installation.md)",
                extra={"role": settings.db_user},
            )
        raise
    app.state.pool = pool
    versions = await fetch_db_version(pool)
    refused = unsupported_database(versions["postgres_version"], versions["age_version"])
    if refused:
        log.error("database not supported", extra={"reason": refused})
        await pool.close()
        raise RuntimeError(refused)

    # 3. AGE's catalogue after a restore (graphos.db.repair_age_catalogue),
    #    graphos-internal schema (idempotent) + restore registered tenants
    #    from the previous boot.
    await repair_age_catalogue(pool)
    await ensure_internal_schema(pool)
    restored = await load_registered_tenants(pool)

    # 3a. Identity: users and grants in memory, the signing key, and the
    #     bootstrap admin on a first start (graphos.identity).
    access_store = await setup_identity(app, pool, settings)

    # Re-bootstrap each restored tenant in case AGE was wiped underneath
    # graphos-api (e.g. the operator dropped a graph). Each call is idempotent.
    # A tenant whose bootstrap fails (e.g. existing rows violate a unique
    # index) is logged and skipped: one bad tenant must not keep the
    # service, and every other tenant, from starting.
    for spec in list(registered_tenants().values()):
        try:
            await bootstrap_tenant(
                pool, spec, vertex_graphid_indexes=settings.vertex_graphid_indexes,
            )
        except Exception:  # noqa: BLE001
            log.exception("tenant bootstrap failed at startup", extra={"tenant": spec.name})

    # 3b. Tenants whose graph predates graphos_meta.node_properties: record
    #     their property names once, in the background (reads every node).
    property_backfill = asyncio.create_task(
        node_properties.backfill_incomplete(pool, list(registered_tenants())),
        name="graphos-node-properties-backfill",
    )

    # 3c. The Cypher console, when turned on (graphos.console): a small pool
    #     of its own, so console queries never take the API's connections.
    app.state.console = await console.start(settings, pool)

    # 4. Background jobs.
    runner = JobRunner(
        pool, JOB_KINDS,
        concurrency=settings.job_concurrency,
        poll_s=settings.job_poll_s,
        heartbeat_s=settings.job_heartbeat_s,
        retention_h=settings.job_retention_h,
    )
    runner.start()
    app.state.job_runner = runner

    # 5. One LISTEN connection for this process: change-feed wake-ups, and
    #    keeping the tenant registry and the cache LRU in step with the other
    #    replicas (graphos.sync).
    listener = Listener(pool)
    feed = ChangeFeed(
        pool, listener,
        retention_h=settings.changes_retention_h, poll_s=settings.changes_poll_s,
    )
    registry_sync = RegistrySync(pool, listener, interval_s=settings.registry_sync_s)
    cache.LRU.max_age_s = settings.cache_max_age_s
    listener.subscribe(CACHE_CHANNEL, cache.on_notification)
    listener.on_connect(cache.LRU.clear)
    # A job another replica put back on its way out: claim it now, not at the next poll.
    listener.subscribe(JOBS_CHANNEL, lambda _kind: runner.notify())
    if access_store is not None:
        listener.subscribe(identity.ACCESS_CHANNEL, access_store.on_notify)
        listener.on_connect(access_store.on_notify)
        access_store.start()
    listener.start()
    feed.start()
    registry_sync.start()
    app.state.change_feed = feed
    app.state.registry_sync = registry_sync
    app.state.listener = listener

    # 6. What a drain on SIGTERM asks of the jobs and the streams (graphos.drain).
    app.state.drain.hooks = DrainHooks(
        begin=runner.begin_drain,
        refuse=feed.wake_all,
        cut=runner.hand_back_all,
        running_jobs=runner.running,
    )

    log.info(
        "graphos ready",
        extra={
            "version": __version__, "tenants_restored": restored,
            "shutdown_grace_s": settings.shutdown_grace_s,
            "drain_delay_s": settings.drain_delay_s,
        },
    )

    try:
        async with mcp_running(getattr(app.state, "mcp", None)):
            yield
    finally:
        property_backfill.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await property_backfill
        await registry_sync.stop()
        await feed.stop()
        await listener.stop()
        if access_store is not None:
            await access_store.stop()
        await runner.stop()
        terminate_running()
        if app.state.console is not None:
            await app.state.console.pool.close()
        await pool.close()
        log.info("graphos shutdown complete")


def create_app(settings: Settings | None = None) -> FastAPI:
    """FastAPI app factory used by uvicorn (``--factory``)."""
    settings = settings or Settings()
    configure_logging(level=settings.log_level, json_output=settings.log_json)

    app = FastAPI(
        title="graphos",
        version=__version__,
        description=(
            "Multi-tenant graph service backed by PostgreSQL + Apache AGE. "
            "Consumers speak typed HTTP; graphos owns the SQL."
        ),
        lifespan=_lifespan,
        # Served from graphos's own files, not a CDN (graphos.api_docs).
        docs_url=None,
        redoc_url=None,
    )
    api_docs.install(app)
    openapi.install(app)
    app.state.settings = settings
    app.state.lent_tokens = LentTokens()
    # The drain on SIGTERM (ADR-0015); the server finds it through install().
    app.state.drain = Drain(grace_s=settings.shutdown_grace_s, delay_s=settings.drain_delay_s)
    install_drain(app.state.drain)
    configure_metrics(
        betweenness_max_nodes=settings.betweenness_max_nodes,
        min_change=settings.metrics_min_change,
    )
    configure_compute(threads=settings.compute_threads)

    async def _invalid_request(request: Request, exc: Exception) -> Response:
        # FastAPI's own 422, with the same body, written ASCII-escaped: its handler
        # echoes the input, and an input holding a lone surrogate (valid JSON, e.g.
        # "\ud800") cannot be encoded as UTF-8, which turned the 422 into a 500.
        assert isinstance(exc, RequestValidationError)
        body = json.dumps({"detail": jsonable_encoder(exc.errors())}, ensure_ascii=True)
        return Response(body, status_code=422, media_type="application/json")

    app.add_exception_handler(RequestValidationError, _invalid_request)

    async def _statement_timeout(request: Request, exc: Exception) -> JSONResponse:
        # Postgres cancelled the statement at ``statement_timeout`` (or the
        # client-side backstop fired).  RFC 7807 body so callers can tell a
        # slow query apart from a bad request.
        log.warning("statement timeout path=%s err=%s", request.url.path, type(exc).__name__)
        return JSONResponse(
            status_code=504,
            media_type="application/problem+json",
            content={
                "type": "about:blank",
                "title": "Query timed out",
                "status": 504,
                "detail": (
                    "The database statement exceeded the server's statement timeout "
                    f"({settings.statement_timeout_s:g}s). Narrow the request "
                    "(lower limit, fewer hops, a label or property filter) and retry."
                ),
            },
        )

    app.add_exception_handler(asyncpg.exceptions.QueryCanceledError, _statement_timeout)
    app.add_exception_handler(TimeoutError, _statement_timeout)

    async def _unique_violation(request: Request, exc: Exception) -> JSONResponse:
        # A write that would give two nodes the values of a unique property
        # index (graphos.declared).  The constraint name is the index name.
        index = getattr(exc, "constraint_name", None) or "a unique index"
        log.info("unique violation path=%s index=%s", request.url.path, index)
        return JSONResponse(
            status_code=409,
            media_type="application/problem+json",
            content={
                "type": "about:blank",
                "title": "Unique property values taken",
                "status": 409,
                "detail": (
                    f"The write would give two nodes the same values of the unique index "
                    f"{index}. Rows of the request flushed before it stay written."
                ),
            },
        )

    app.add_exception_handler(asyncpg.exceptions.UniqueViolationError, _unique_violation)

    async def _schema_managed(request: Request, exc: Exception) -> JSONResponse:
        # A managed tenant's structure, changed by someone else (ADR-0013):
        # ``detail`` stays a string, as every client reads it.
        assert isinstance(exc, schema_drift.SchemaManaged)
        log.info("schema managed refusal path=%s tenant=%s", request.url.path, exc.tenant)
        return JSONResponse(
            status_code=409,
            content={"detail": str(exc), "code": "schema_managed", "schema_manager": exc.manager},
        )

    app.add_exception_handler(schema_drift.SchemaManaged, _schema_managed)

    async def _schema_busy(request: Request, exc: Exception) -> JSONResponse:
        # Another schema write of the tenant held its lock longer than this one waits.
        assert isinstance(exc, schema_version.SchemaBusyError)
        log.info("schema busy path=%s tenant=%s", request.url.path, exc.tenant)
        return JSONResponse(
            status_code=409, content={"detail": str(exc), "code": "schema_busy"},
        )

    app.add_exception_handler(schema_version.SchemaBusyError, _schema_busy)

    async def _property_refusal(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, properties.Refused)
        log.info("property schema refusal path=%s total=%d", request.url.path, exc.total)
        return JSONResponse(
            status_code=422,
            media_type="application/problem+json",
            content={
                "type": "about:blank",
                "title": "Property schema violations",
                "status": 422,
                "detail": (
                    f"{exc.total} property violations (property_schema, mode strict); "
                    "nothing was written"
                ),
                "total": exc.total,
                "violations": exc.listed,
            },
        )

    app.add_exception_handler(properties.Refused, _property_refusal)

    def _short_of(request: Request, found: resources.Shortage) -> JSONResponse:
        log.error("database short of a resource path=%s sqlstate=%s", request.url.path,
                  found.sqlstate)
        return JSONResponse(
            status_code=found.status,
            media_type="application/problem+json",
            content={"type": "about:blank", "title": found.title, "status": found.status,
                     "detail": found.detail},
        )

    async def _shortage(request: Request, exc: Exception) -> JSONResponse:
        # A route that answers its own database errors found a shortage.
        assert isinstance(exc, resources.ShortageError)
        return _short_of(request, exc.shortage)

    app.add_exception_handler(resources.ShortageError, _shortage)

    async def _unhandled(request: Request, exc: Exception) -> Response:
        # Runs for every exception no other handler took, and Starlette raises
        # it again afterwards, so the server log keeps the traceback. A
        # database short of disk, memory or connections answers as such
        # (resources); everything else stays a plain 500.
        found = resources.shortage(exc)
        if found is None:
            return PlainTextResponse("Internal Server Error", status_code=500)
        return _short_of(request, found)

    app.add_exception_handler(Exception, _unhandled)

    # Observability middleware stack. Outermost runs first on the
    # request path, last on response — FastAPI applies them in
    # reverse-registration order. Registration order here gives the
    # actual on-the-wire execution:
    #
    #     TrustedHost     ← when GRAPHOS_ALLOWED_HOSTS is set
    #     Drain           ← refuses while stopping; its cut answers 503 (graphos.drain)
    #     RequestContext  ← binds trace_id first so audit log etc. can use it
    #     RateLimit       ← rejects before any work happens
    #     Metrics         ← times only requests that aren't rate-limited
    #     Audit           ← innermost: sees the final status code
    app.add_middleware(
        AuditMiddleware,
        enabled=settings.audit_enabled,
        writes_only=settings.audit_endpoints_only_writes,
        data_reads=settings.audit_reads == "data",
    )
    app.add_middleware(MetricsMiddleware)
    app.add_middleware(
        RateLimitMiddleware,
        enabled=settings.rate_limit_enabled,
        rps=settings.rate_limit_rps,
        window_s=settings.rate_limit_window_s,
    )
    app.add_middleware(RequestContextMiddleware)
    # Outside every BaseHTTPMiddleware, so a request it cancels is still its
    # own when the CancelledError comes back (graphos.drain).
    app.add_middleware(DrainMiddleware, drain=app.state.drain)
    hosts = allowed_hosts(settings.allowed_hosts)
    if hosts:
        # Outermost: a request for a Host graphos is not is refused (400)
        # before anything else runs, against DNS rebinding.
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    app.add_route("/metrics", metrics_handler, methods=["GET"])

    # Routers (no prefix on health; /v1 prefix on every other surface)
    app.include_router(health.router)
    app.include_router(info.router, prefix="/v1")
    app.include_router(auth_api.router, prefix="/v1")
    app.include_router(access.router, prefix="/v1")
    app.include_router(tenants.router, prefix="/v1")
    app.include_router(me.router, prefix="/v1")
    app.include_router(graph.router, prefix="/v1")
    app.include_router(paths.router, prefix="/v1")
    app.include_router(graph_map.router, prefix="/v1")
    app.include_router(bulk.router, prefix="/v1")
    app.include_router(csv_import.router, prefix="/v1")
    app.include_router(reconcile.router, prefix="/v1")
    app.include_router(schema_summary.router, prefix="/v1")
    if settings.mcp:
        # Imported only when on: the MCP SDK is not needed otherwise.
        from graphos import mcp_server  # noqa: PLC0415

        mcp_server.install(app, settings)
    app.include_router(db.router, prefix="/v1")
    app.include_router(louvain.router, prefix="/v1")
    app.include_router(graph_metrics.router, prefix="/v1")
    app.include_router(property_check.router, prefix="/v1")
    app.include_router(communities.router, prefix="/v1")
    app.include_router(cache.router, prefix="/v1")
    app.include_router(snapshot.router, prefix="/v1")
    app.include_router(jobs.router, prefix="/v1")
    app.include_router(changes.router, prefix="/v1")
    app.include_router(cypher_api.router, prefix="/v1")

    @app.get("/", include_in_schema=False)
    async def _root() -> dict[str, Any]:
        return {
            "service": "graphos",
            "version": __version__,
            "docs": "/docs",
            "redoc": "/redoc",
            "openapi": "/openapi.json",
        }

    return app
