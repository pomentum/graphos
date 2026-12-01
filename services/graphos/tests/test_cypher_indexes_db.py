"""DB tests: one declared property index serves REST and Cypher (ADR-0017).

A declared ``equality`` index is built on what AGE compiles a Cypher property access to,
and graphos's own ``where`` filters and sort keys read a property the same way, so the
planner uses the one index for ``POST …/nodes:scan`` and for a Cypher ``WHERE`` /
``ORDER BY`` alike.  Plans are read with ``enable_seqscan = off`` (on a small table the
planner prefers a scan: an index name in the plan says the index *can* serve the query),
and the rows are compared with the indexes off.  An index made before, on the text form,
is rebuilt in place; the console refuses ``>=`` on a tenant whose tables have such an
index while the database's AGE loses the rows equal to a ``>=`` bound.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from http import HTTPStatus
from typing import Any
from urllib.parse import unquote, urlparse

import asyncpg
import httpx
import pytest
import pytest_asyncio

from graphos import bootstrap
from graphos import console as console_mod
from graphos.api.graph import _compile_scan_where, _normalize_order_by
from graphos.app import create_app
from graphos.bootstrap import TenantSpec, forget
from graphos.config import Settings
from graphos.contracts.graph import NodesScanWhere

from .conftest import requires_db

TENANT = "graphos_test_prop_idx"
OTHER = "graphos_test_prop_idx_b"
INDEXES: list[dict[str, Any]] = [
    {"label": "Doc", "properties": ["ref"]},
    {"label": "Doc", "properties": ["id"]},
    {"label": "Doc", "properties": ["ref", "id"]},
]
PLAIN: dict[str, Any] = {"name": TENANT, "vertex_labels": ["Doc"], "edge_labels": ["LINKS"]}
BASE: dict[str, Any] = {**PLAIN, "property_indexes": INDEXES}
NAMES = ("Doc_ref_btree_idx", "Doc_id_btree_idx", "Doc_ref_id_btree_idx")
FORM = "agtype_access_operator(VARIADIC ARRAY[properties, '\"{}\"'::agtype])"


async def _fresh(pool: asyncpg.Pool, tenant: str = TENANT) -> None:
    async with pool.acquire() as conn:
        if await conn.fetchval("SELECT 1 FROM ag_catalog.ag_graph WHERE name = $1;", tenant):
            await conn.execute(f"SELECT drop_graph('{tenant}', true);")
        await conn.execute("DELETE FROM graphos_meta.tenants WHERE name = $1;", tenant)
        await conn.execute(
            "DELETE FROM graphos_meta.unregistered_tenants WHERE name = $1;", tenant,
        )
    forget(tenant)


@pytest_asyncio.fixture
async def api(db_pool: asyncpg.Pool) -> AsyncIterator[httpx.AsyncClient]:
    for name in (TENANT, OTHER):
        await _fresh(db_pool, name)
    app = create_app(Settings(db_password="placeholder", auth_disabled=True))
    app.state.pool = db_pool
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        yield client
    for name in (TENANT, OTHER):
        await _fresh(db_pool, name)


def _console_settings() -> Settings:
    dsn = urlparse(os.environ["GRAPHOS_TEST_DSN"])
    return Settings(
        db_host=dsn.hostname, db_port=dsn.port or 5432, db_name=dsn.path.lstrip("/"),
        db_user=unquote(dsn.username or ""), db_password=unquote(dsn.password or ""),
        cypher=True, auth_disabled=True,
    )


@asynccontextmanager
async def _console_app(
    pool: asyncpg.Pool,
) -> AsyncIterator[tuple[httpx.AsyncClient, Any]]:
    for name in (TENANT, OTHER):
        await _fresh(pool, name)
    settings = _console_settings()
    app = create_app(settings)
    app.state.pool = pool
    app.state.console = await console_mod.start(settings, pool)
    assert app.state.console is not None
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=60,
        ) as client:
            yield client, app
    finally:
        await app.state.console.pool.close()
        for name in (TENANT, OTHER):
            await _fresh(pool, name)


async def _load(client: httpx.AsyncClient, count: int = 300, tenant: str = TENANT) -> None:
    nodes = [
        {"id": f"d{i:04d}", "label": "Doc", "properties": {"ref": f"r{i % 30:02d}"}}
        for i in range(count)
    ]
    resp = await client.post(f"/v1/{tenant}/graph/nodes", json={"nodes": nodes})
    assert resp.status_code == HTTPStatus.OK, resp.text


async def _indexes(pool: asyncpg.Pool, tenant: str = TENANT) -> dict[str, str]:
    rows = await pool.fetch(
        "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = $1 AND tablename = 'Doc';",
        tenant,
    )
    return {r["indexname"]: r["indexdef"] for r in rows}


def _sql(cypher: str) -> str:
    return (
        f"SELECT * FROM ag_catalog.cypher('{TENANT}', $q$ {cypher} $q$, $1::agtype) "
        f"AS (c0 agtype)"
    )


async def _plan(pool: asyncpg.Pool, sql: str, *args: Any, bitmap: bool = True) -> str:
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SET LOCAL enable_seqscan = off;")
        if not bitmap:
            await conn.execute("SET LOCAL enable_bitmapscan = off;")
        return "\n".join(r[0] for r in await conn.fetch("EXPLAIN " + sql, *args))


async def _cypher_rows(pool: asyncpg.Pool, cypher: str, *, indexes: bool) -> list[str]:
    async with pool.acquire() as conn, conn.transaction():
        if indexes:
            await conn.execute("SET LOCAL enable_seqscan = off;")
        else:
            await conn.execute("SET LOCAL enable_indexscan = off;")
            await conn.execute("SET LOCAL enable_bitmapscan = off;")
        return [str(r[0]) for r in await conn.fetch(_sql(cypher), "{}")]


class _Recording:
    """A connection that keeps the statements it ran."""

    def __init__(self, conn: asyncpg.Connection) -> None:
        self._conn = conn
        self.statements: list[str] = []

    async def execute(self, query: str, *args: Any) -> str:
        self.statements.append(query)
        return await self._conn.execute(query, *args)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


async def _ensure(pool: asyncpg.Pool, indexes: list[dict[str, Any]]) -> list[str]:
    full = [{"kind": "equality", "unique": False, "name": None, **x} for x in indexes]
    spec = TenantSpec(
        name=TENANT, vertex_labels=("Doc",), edge_labels=("LINKS",),
        property_indexes=tuple(full),
    )
    async with pool.acquire() as conn:
        recording = _Recording(conn)
        await bootstrap._ensure_property_indexes(recording, spec)  # type: ignore[arg-type]
        return recording.statements


# ── the index ──────────────────────────────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_a_declared_index_is_on_what_cypher_compiles_a_property_to(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    assert (await api.post("/v1/tenants", json=PLAIN)).status_code == HTTPStatus.OK
    await _load(api)
    resp = await api.post("/v1/tenants", json=BASE)
    assert resp.status_code == HTTPStatus.OK, resp.text
    built = await _indexes(db_pool)
    for name in NAMES:
        assert "agtype_access_operator" in built[name] and "->>" not in built[name], built[name]
    assert FORM.format("ref") in built["Doc_ref_btree_idx"]
    assert built["Doc_ref_id_btree_idx"].count("agtype_access_operator") == 2  # noqa: PLR2004
    invalid = await db_pool.fetchval(
        "SELECT count(*) FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = $1 AND NOT i.indisvalid;", TENANT,
    )
    assert invalid == 0
    # The built-in unique id index stays as it is: the writes' ON CONFLICT needs it.
    assert "(properties -> '\"id\"'::agtype)" in built["Doc_id_unique"]
    # Statistics on the expressions exist after the build (an expression index has none before).
    for name in NAMES:
        stats = await db_pool.fetchval(
            "SELECT count(*) FROM pg_stats WHERE schemaname = $1 AND tablename = $2;",
            TENANT, name,
        )
        assert stats >= 1, name
    # Registering again builds nothing and analyzes nothing.
    assert await _ensure(db_pool, INDEXES) == []


@requires_db
@pytest.mark.asyncio
async def test_one_declared_index_serves_a_rest_filter_a_rest_sort_and_cypher(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    assert (await api.post("/v1/tenants", json=PLAIN)).status_code == HTTPStatus.OK
    await _load(api)
    assert (await api.post("/v1/tenants", json=BASE)).status_code == HTTPStatus.OK

    # REST: the filter and the sort key, as the route compiles them.
    clause = NodesScanWhere(property="ref", op="=", value="r07")
    fragments, params, _ = _compile_scan_where([clause], next_param_idx=1)
    plan = await _plan(
        db_pool, f'SELECT v.id FROM "{TENANT}"."Doc" v WHERE {fragments[0]}', *params,
    )
    assert "btree_idx" in plan and "Seq Scan" not in plan, plan
    many = NodesScanWhere(property="ref", op="in", value=["r07", "r08"])
    fragments, params, _ = _compile_scan_where([many], next_param_idx=1)
    plan = await _plan(
        db_pool, f'SELECT v.id FROM "{TENANT}"."Doc" v WHERE {fragments[0]}', *params,
    )
    assert "btree_idx" in plan and "Seq Scan" not in plan, plan
    _, keys = _normalize_order_by("ref")
    plan = await _plan(
        db_pool,
        f'SELECT v.id FROM "{TENANT}"."Doc" v WHERE {keys[0]["not_null"]} '
        f'ORDER BY {keys[0]["order_expr"]} LIMIT 5',
    )
    assert "Doc_ref_btree_idx" in plan and "Sort" not in plan, plan
    # ``id`` sorts by the unique id index every label has.
    _, keys = _normalize_order_by("id")
    plan = await _plan(
        db_pool,
        f'SELECT v.id FROM "{TENANT}"."Doc" v ORDER BY {keys[0]["order_expr"]} LIMIT 5',
    )
    assert "Doc_id_unique" in plan and "Sort" not in plan, plan

    # Cypher: the same indexes.
    for cypher in (
        "MATCH (n:Doc) WHERE n.ref = 'r07' RETURN n.id ORDER BY n.id",
        "MATCH (n:Doc) WHERE n.ref IN ['r07', 'r08'] RETURN n.id ORDER BY n.id",
        "MATCH (n:Doc) WHERE n.id > 'd0290' RETURN n.id ORDER BY n.id",
        "MATCH (n:Doc) WHERE n.id = 'd0123' RETURN n.ref",
    ):
        plan = await _plan(db_pool, _sql(cypher), "{}")
        assert "btree_idx" in plan and "Seq Scan" not in plan, (cypher, plan)
    ordered = "MATCH (n:Doc) WHERE n.id > '' RETURN n.id ORDER BY n.id LIMIT 101"
    plan = await _plan(db_pool, _sql(ordered), "{}")
    assert "Doc_id_btree_idx" in plan and "Sort" not in plan, plan
    keyset = (
        "MATCH (n:Doc) WHERE n.ref = 'r07' AND n.id > 'd0100' "
        "RETURN n.id ORDER BY n.ref, n.id LIMIT 5"
    )
    assert "Doc_ref_id_btree_idx" in await _plan(db_pool, _sql(keyset), "{}")
    plan = await _plan(db_pool, _sql(keyset), "{}", bitmap=False)
    assert "Doc_ref_id_btree_idx" in plan and "Sort" not in plan, plan
    # The same rows with the indexes off.
    for cypher in (ordered, keyset, "MATCH (n:Doc) WHERE n.ref = 'r07' RETURN n.id ORDER BY n.id"):
        with_indexes = await _cypher_rows(db_pool, cypher, indexes=True)
        assert with_indexes == await _cypher_rows(db_pool, cypher, indexes=False)
        assert with_indexes
    assert await _cypher_rows(db_pool, keyset, indexes=True) == [
        f'"d{i:04d}"' for i in (127, 157, 187, 217, 247)
    ]
    # A property map match stays on the GIN index.
    plan = await _plan(db_pool, _sql("MATCH (n:Doc {id: 'd0100'}) RETURN n.ref"), "{}")
    assert "Doc_properties_gin" in plan, plan

    # And the route answers as before.
    resp = await api.post(f"/v1/{TENANT}/graph/nodes:scan", json={
        "labels": ["Doc"], "order_by": "ref", "limit": 500, "project": ["ref"],
        "where": [{"property": "ref", "op": "in", "value": ["r07", "r08"]}],
    })
    assert resp.status_code == HTTPStatus.OK, resp.text
    items = resp.json()["items"]
    assert len(items) == 20  # noqa: PLR2004
    assert [i["properties"].get("ref") for i in items] == ["r07"] * 10 + ["r08"] * 10


@requires_db
@pytest.mark.asyncio
async def test_a_rest_filter_matches_the_type_a_value_was_stored_with(
    api: httpx.AsyncClient,
) -> None:
    assert (await api.post("/v1/tenants", json=PLAIN)).status_code == HTTPStatus.OK
    nodes = [
        {"id": "n", "label": "Doc", "properties": {"year": 2001, "flag": True}},
        {"id": "s", "label": "Doc", "properties": {"year": "2001", "flag": "true"}},
        {"id": "f", "label": "Doc", "properties": {"year": 2001.5}},
        {"id": "x", "label": "Doc", "properties": {}},
    ]
    resp = await api.post(f"/v1/{TENANT}/graph/nodes", json={"nodes": nodes})
    assert resp.status_code == HTTPStatus.OK, resp.text

    async def ids(*where: dict[str, Any]) -> list[str]:
        r = await api.post(f"/v1/{TENANT}/graph/nodes:scan", json={
            "labels": ["Doc"], "order_by": "id", "limit": 50, "where": list(where),
        })
        assert r.status_code == HTTPStatus.OK, r.text
        return [i["id"] for i in r.json()["items"]]

    def clause(prop: str, op: str, value: Any = None) -> dict[str, Any]:
        return {"property": prop, "op": op, "value": value}

    assert await ids(clause("year", "=", 2001)) == ["n"]          # the number, not the string
    assert await ids(clause("year", "=", "2001")) == ["s"]
    assert await ids(clause("year", "in", [2001, "2001"])) == ["n", "s"]
    assert await ids(clause("year", "!=", 2001)) == ["f", "s"]
    assert await ids(clause("year", "exists")) == ["f", "n", "s"]
    assert await ids(clause("year", "not exists")) == ["x"]
    assert await ids(clause("flag", "=", True)) == ["n"]
    assert await ids(clause("flag", "=", "true")) == ["s"]


# ── an index made before ───────────────────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_an_index_on_the_text_form_is_rebuilt_in_place_and_keeps_its_name(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    assert (await api.post("/v1/tenants", json=PLAIN)).status_code == HTTPStatus.OK
    await _load(api)
    # As a server before 0.16.3 built them: on ``->>``, under the default name and a chosen one.
    await db_pool.execute(
        f'CREATE INDEX "Doc_ref_btree_idx" ON "{TENANT}"."Doc" '
        "((((properties)::text)::jsonb ->> 'ref'))"
    )
    await db_pool.execute(
        f'CREATE UNIQUE INDEX "mine" ON "{TENANT}"."Doc" '
        "((((properties)::text)::jsonb ->> 'id'))"
    )
    body = {**PLAIN, "property_indexes": [
        {"label": "Doc", "properties": ["ref"]},
        {"label": "Doc", "properties": ["id"], "unique": True, "name": "mine"},
    ]}
    resp = await api.post("/v1/tenants", json=body)
    assert resp.status_code == HTTPStatus.OK, resp.text
    after = await _indexes(db_pool)
    assert FORM.format("ref") in after["Doc_ref_btree_idx"]
    assert FORM.format("id") in after["mine"] and after["mine"].startswith("CREATE UNIQUE INDEX")
    assert not [name for name in after if name.endswith("_new")]
    # Once is enough.
    assert (await api.post("/v1/tenants", json=body)).status_code == HTTPStatus.OK
    assert await _indexes(db_pool) == after


@requires_db
@pytest.mark.asyncio
async def test_a_rebuild_that_stopped_after_dropping_the_old_index_is_finished(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    assert (await api.post("/v1/tenants", json=PLAIN)).status_code == HTTPStatus.OK
    await _load(api)
    await db_pool.execute(
        f'CREATE INDEX "Doc_ref_btree_idx_new" ON "{TENANT}"."Doc" '
        f"USING btree ({FORM.format('ref')})"
    )
    statements = await _ensure(db_pool, [{"label": "Doc", "properties": ["ref"]}])
    assert not [s for s in statements if s.startswith("CREATE")]  # nothing built twice
    names = set(await _indexes(db_pool))
    assert "Doc_ref_btree_idx" in names and "Doc_ref_btree_idx_new" not in names


@requires_db
@pytest.mark.asyncio
async def test_a_unique_index_that_cannot_be_rebuilt_in_the_new_form_stays_as_it_is(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    # 1 and 1.0 are different as text and equal as agtype: the unique index cannot move.
    assert (await api.post("/v1/tenants", json=PLAIN)).status_code == HTTPStatus.OK
    nodes = [
        {"id": "a", "label": "Doc", "properties": {"code": 1}},
        {"id": "b", "label": "Doc", "properties": {"code": 1.0}},
    ]
    assert (await api.post(
        f"/v1/{TENANT}/graph/nodes", json={"nodes": nodes},
    )).status_code == HTTPStatus.OK
    await db_pool.execute(
        f'CREATE UNIQUE INDEX "Doc_code_unique_idx" ON "{TENANT}"."Doc" '
        "((((properties)::text)::jsonb ->> 'code'))"
    )
    body = {**PLAIN, "property_indexes": [
        {"label": "Doc", "properties": ["code"], "unique": True},
    ]}
    resp = await api.post("/v1/tenants", json=body)
    assert resp.status_code == HTTPStatus.OK, resp.text  # a start or a registration goes on
    after = await _indexes(db_pool)
    assert "->>" in after["Doc_code_unique_idx"]
    assert not [name for name in after if name.endswith("_new")]


@requires_db
@pytest.mark.asyncio
async def test_a_unique_index_still_refuses_a_duplicate_in_the_new_form(
    api: httpx.AsyncClient,
) -> None:
    body = {**PLAIN, "property_indexes": [
        {"label": "Doc", "properties": ["email"], "unique": True},
    ]}
    assert (await api.post("/v1/tenants", json=body)).status_code == HTTPStatus.OK
    one = {"nodes": [{"id": "a", "label": "Doc", "properties": {"email": "x@example.com"}}]}
    assert (await api.post(f"/v1/{TENANT}/graph/nodes", json=one)).status_code == HTTPStatus.OK
    other = {"nodes": [{"id": "b", "label": "Doc", "properties": {"email": "x@example.com"}}]}
    resp = await api.post(f"/v1/{TENANT}/graph/nodes", json=other)
    assert resp.status_code == HTTPStatus.CONFLICT, resp.text
    # A different type is not a duplicate.
    typed = {"nodes": [{"id": "c", "label": "Doc", "properties": {"email": 7}}]}
    assert (await api.post(f"/v1/{TENANT}/graph/nodes", json=typed)).status_code == HTTPStatus.OK


# ── the schema, dropping, moving ───────────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_the_schema_file_builds_the_same_indexes_in_another_tenant(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    assert (await api.post("/v1/tenants", json=BASE)).status_code == HTTPStatus.OK
    spec = (await api.get(f"/v1/tenants/{TENANT}/spec")).json()
    assert spec["_export"]["version"] == 1  # a plain schema: no new file version
    resp = await api.post("/v1/tenants", json={**spec, "name": OTHER})
    assert resp.status_code == HTTPStatus.OK, resp.text
    copied = await _indexes(db_pool, OTHER)
    assert set(NAMES) <= set(copied)
    assert all("agtype_access_operator" in copied[n] for n in NAMES)


@requires_db
@pytest.mark.asyncio
async def test_dropping_an_index_needs_the_schema_to_let_go_of_it_first(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    assert (await api.post("/v1/tenants", json=BASE)).status_code == HTTPStatus.OK
    # Only dropped: its entry is still declared, so the next start builds it again (every
    # stored spec is applied at start).
    await db_pool.execute(f'DROP INDEX "{TENANT}"."Doc_ref_btree_idx";')
    await bootstrap.load_registered_tenants(db_pool)
    await bootstrap.bootstrap_tenant(db_pool, bootstrap.registered_tenants()[TENANT])
    assert "Doc_ref_btree_idx" in await _indexes(db_pool)
    # Replaced without it, then dropped: it stays gone, also after a start.
    smaller = {**PLAIN, "property_indexes": [INDEXES[1], INDEXES[2]]}
    resp = await api.post("/v1/tenants?force_shrink=true", json=smaller)
    assert resp.status_code == HTTPStatus.OK, resp.text
    await db_pool.execute(f'DROP INDEX "{TENANT}"."Doc_ref_btree_idx";')
    await bootstrap.load_registered_tenants(db_pool)
    await bootstrap.bootstrap_tenant(db_pool, bootstrap.registered_tenants()[TENANT])
    assert "Doc_ref_btree_idx" not in await _indexes(db_pool)


@requires_db
@pytest.mark.asyncio
async def test_only_an_index_that_was_built_is_followed_by_an_analyze(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    assert (await api.post("/v1/tenants", json=BASE)).status_code == HTTPStatus.OK
    assert await _ensure(db_pool, INDEXES) == []       # all there: nothing built, no ANALYZE
    await db_pool.execute(f'DROP INDEX "{TENANT}"."Doc_ref_btree_idx";')
    statements = await _ensure(db_pool, INDEXES)
    assert len([s for s in statements if "CREATE" in s and "CONCURRENTLY" in s]) == 1
    assert statements.count(f'ANALYZE "{TENANT}"."Doc";') == 1
    # An interrupted (invalid) build is redone.
    await db_pool.execute(
        "UPDATE pg_index SET indisvalid = false WHERE indexrelid = "
        f"'\"{TENANT}\".\"Doc_id_btree_idx\"'::regclass;"
    )
    statements = await _ensure(db_pool, INDEXES)
    assert any(s.startswith("DROP INDEX CONCURRENTLY") for s in statements)
    assert statements.count(f'ANALYZE "{TENANT}"."Doc";') == 1


# ── the >= bound, decided per Cypher request from the database ─────────────


@requires_db
@pytest.mark.asyncio
async def test_the_ge_bug_check_matches_what_an_index_scan_does(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    # The check the console runs at start is true exactly when this database's AGE loses
    # the rows equal to a >= bound; on an AGE that has the fix both are false, and the guard
    # (and its documentation) can go.
    assert (await api.post("/v1/tenants", json=PLAIN)).status_code == HTTPStatus.OK
    await _load(api)
    assert (await api.post("/v1/tenants", json=BASE)).status_code == HTTPStatus.OK
    ge = "MATCH (n:Doc) WHERE n.ref >= 'r10' RETURN n.id ORDER BY n.id"
    lost = (
        await _cypher_rows(db_pool, ge, indexes=True)
        != await _cypher_rows(db_pool, ge, indexes=False)
    )
    assert lost is await console_mod.age_loses_ge_rows(db_pool)
    # What the console tells a caller to write instead is right through the index.
    for cypher in (
        "MATCH (n:Doc) WHERE n.ref > 'r10' OR n.ref = 'r10' RETURN n.id ORDER BY n.id",
        "MATCH (n:Doc) WHERE n.ref > 'r10' RETURN n.id ORDER BY n.id",
        "MATCH (n:Doc) WHERE n.ref <= 'r10' RETURN n.id ORDER BY n.id",
        "MATCH (n:Doc) WHERE n.ref < 'r10' RETURN n.id ORDER BY n.id",
    ):
        with_indexes = await _cypher_rows(db_pool, cypher, indexes=True)
        assert with_indexes == await _cypher_rows(db_pool, cypher, indexes=False)
        assert with_indexes
    assert len(await _cypher_rows(db_pool, ge, indexes=False)) == 200  # noqa: PLR2004


@requires_db
@pytest.mark.asyncio
async def test_the_console_refuses_ge_on_a_tenant_with_an_index_on_a_property(
    db_pool: asyncpg.Pool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(console_mod, "COMPILED_INDEX_CACHE_S", 0.0)
    async with _console_app(db_pool) as (client, app):
        bug = app.state.console.ge_bug

        async def cypher(tenant: str, where: str) -> httpx.Response:
            return await client.post(f"/v1/{tenant}/cypher", json={
                "query": f"MATCH (n:Doc) WHERE {where} RETURN count(n)",
            })

        for name in (TENANT, OTHER):
            assert (await client.post(
                "/v1/tenants", json={**PLAIN, "name": name},
            )).status_code == HTTPStatus.OK
            await _load(client, tenant=name)

        # No index on a property: no btree to lose rows on, so >= is right and allowed.
        ok = await cypher(TENANT, "n.ref >= 'r10'")
        assert ok.status_code == HTTPStatus.OK, ok.text
        assert ok.json()["rows"] == [[200]]

        # An index is declared: the same query is refused (while AGE has the bug), saying which.
        assert (await client.post("/v1/tenants", json=BASE)).status_code == HTTPStatus.OK
        for where, rows in (
            ("n.ref > 'r10' OR n.ref = 'r10'", 200), ("n.ref > 'r10'", 190),
            ("n.ref <= 'r10'", 110), ("n.ref < 'r10'", 100),
        ):
            resp = await cypher(TENANT, where)
            assert resp.status_code == HTTPStatus.OK, (where, resp.text)
            assert resp.json()["rows"] == [[rows]], where
        for where in ("n.ref >= 'r10'", "'r10' <= n.ref"):
            resp = await cypher(TENANT, where)
            if bug:
                assert resp.status_code == HTTPStatus.BAD_REQUEST, (where, resp.text)
                assert "apache/age#2587" in resp.json()["detail"]
                assert "Doc_ref_btree_idx" in resp.json()["detail"]
            else:
                assert resp.status_code == HTTPStatus.OK, (where, resp.text)

        # It belongs to its tenant: the other one has no index, and answers.
        other = await cypher(OTHER, "n.ref >= 'r10'")
        assert other.status_code == HTTPStatus.OK, other.text
        assert other.json()["rows"] == [[200]]

        # Without the index the query is allowed again; an index made by hand counts like any.
        await db_pool.execute(f'DROP INDEX "{TENANT}"."Doc_ref_btree_idx";')
        await db_pool.execute(f'DROP INDEX "{TENANT}"."Doc_ref_id_btree_idx";')
        await db_pool.execute(f'DROP INDEX "{TENANT}"."Doc_id_btree_idx";')
        assert (await cypher(TENANT, "n.ref >= 'r10'")).status_code == HTTPStatus.OK
        await db_pool.execute(
            f'CREATE INDEX by_hand ON "{OTHER}"."Doc" USING btree ({FORM.format("ref")});'
        )
        by_hand = await cypher(OTHER, "n.ref >= 'r10'")
        assert by_hand.status_code == (HTTPStatus.BAD_REQUEST if bug else HTTPStatus.OK)
        if bug:
            assert "by_hand" in by_hand.json()["detail"]
        assert (await cypher(TENANT, "n.ref >= 'r10'")).status_code == HTTPStatus.OK
