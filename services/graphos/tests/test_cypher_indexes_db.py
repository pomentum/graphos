"""DB tests: declared ``cypher`` property indexes (ADR-0017), end to end.

A registration declares a btree on the expression a Cypher property access
compiles to; graphos builds it without blocking writes, analyzes the label
table once afterwards (a new expression index has no statistics before), and
Cypher ``WHERE`` / ``ORDER BY`` on the property use it.  Plans are read with
``enable_seqscan = off``, as ``test_declared_db.py`` does: on a small table
the planner prefers a scan, so an index name in the plan says the index
*can* serve the query, and the rows are compared with the indexes off.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any
from urllib.parse import unquote, urlparse

import asyncpg
import httpx
import pytest
import pytest_asyncio

from graphos import bootstrap
from graphos import console as console_mod
from graphos.app import create_app
from graphos.bootstrap import TenantSpec, forget
from graphos.config import Settings

from .conftest import requires_db

TENANT = "graphos_test_cypher_idx"
OTHER = "graphos_test_cypher_idx_b"
EQUALITY = {"label": "Doc", "properties": ["ref"]}
CYPHER: list[dict[str, Any]] = [
    {"label": "Doc", "properties": ["ref"], "kind": "cypher"},
    {"label": "Doc", "properties": ["id"], "kind": "cypher"},
    {"label": "Doc", "properties": ["ref", "id"], "kind": "cypher"},
]
BASE: dict[str, Any] = {
    "name": TENANT, "vertex_labels": ["Doc"], "edge_labels": ["LINKS"],
    "property_indexes": [EQUALITY],
}
WITH_CYPHER: dict[str, Any] = {**BASE, "property_indexes": [EQUALITY, *CYPHER]}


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
    await _fresh(db_pool)
    app = create_app(Settings(db_password="placeholder", auth_disabled=True))
    app.state.pool = db_pool
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        yield client
    await _fresh(db_pool)


async def _load(api: httpx.AsyncClient, count: int = 300, tenant: str = TENANT) -> None:
    nodes = [
        {"id": f"d{i:04d}", "label": "Doc", "properties": {"ref": f"r{i % 30:02d}"}}
        for i in range(count)
    ]
    resp = await api.post(f"/v1/{tenant}/graph/nodes", json={"nodes": nodes})
    assert resp.status_code == HTTPStatus.OK, resp.text


async def _indexes(pool: asyncpg.Pool) -> dict[str, str]:
    rows = await pool.fetch(
        "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = $1 AND tablename = 'Doc';",
        TENANT,
    )
    return {r["indexname"]: r["indexdef"] for r in rows}


def _sql(cypher: str) -> str:
    return (
        f"SELECT * FROM ag_catalog.cypher('{TENANT}', $q$ {cypher} $q$, $1::agtype) "
        f"AS (c0 agtype)"
    )


async def _plan(pool: asyncpg.Pool, cypher: str, *, bitmap: bool = True) -> str:
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SET LOCAL enable_seqscan = off;")
        if not bitmap:
            # On a few hundred rows a bitmap scan and a small sort cost less than an
            # ordered scan; without it the plan says whether the index can give the order.
            await conn.execute("SET LOCAL enable_bitmapscan = off;")
        return "\n".join(r[0] for r in await conn.fetch("EXPLAIN " + _sql(cypher), "{}"))


async def _rows(pool: asyncpg.Pool, cypher: str, *, indexes: bool) -> list[str]:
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


def _spec(indexes: list[dict[str, Any]]) -> TenantSpec:
    full = [{"kind": "equality", "unique": False, "name": None, **x} for x in indexes]
    return TenantSpec(
        name=TENANT, vertex_labels=("Doc",), edge_labels=("LINKS",), property_indexes=tuple(full),
    )


async def _ensure(pool: asyncpg.Pool, indexes: list[dict[str, Any]]) -> list[str]:
    async with pool.acquire() as conn:
        recording = _Recording(conn)
        await bootstrap._ensure_property_indexes(recording, _spec(indexes))  # type: ignore[arg-type]
        return recording.statements


# ── building ───────────────────────────────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_a_registration_builds_the_indexes_and_analyzes_the_table(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    assert (await api.post("/v1/tenants", json=BASE)).status_code == HTTPStatus.OK
    await _load(api)
    resp = await api.post("/v1/tenants", json=WITH_CYPHER)
    assert resp.status_code == HTTPStatus.OK, resp.text
    assert resp.json()["n_property_indexes"] == 4  # noqa: PLR2004

    built = await _indexes(db_pool)
    cypher_names = ("Doc_ref_cypher_idx", "Doc_id_cypher_idx", "Doc_ref_id_cypher_idx")
    for name in cypher_names:
        assert "agtype_access_operator" in built[name], built[name]
    assert "agtype_access_operator" not in built["Doc_ref_btree_idx"]
    assert built["Doc_ref_id_cypher_idx"].count("agtype_access_operator") == 2  # noqa: PLR2004
    invalid = await db_pool.fetchval(
        "SELECT count(*) FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = $1 AND NOT i.indisvalid;", TENANT,
    )
    assert invalid == 0

    # ANALYZE ran after the build: the planner has statistics on each expression.
    for name in cypher_names:
        stats = await db_pool.fetchval(
            "SELECT count(*) FROM pg_stats WHERE schemaname = $1 AND tablename = $2;",
            TENANT, name,
        )
        assert stats >= 1, name

    # The schema file says it is version 5, and registering it back changes nothing.
    doc = (await api.get(f"/v1/tenants/{TENANT}/spec")).json()
    assert doc["_export"]["version"] == 5  # noqa: PLR2004
    assert (await api.post("/v1/tenants", json=doc)).status_code == HTTPStatus.OK
    assert await _indexes(db_pool) == built


@requires_db
@pytest.mark.asyncio
async def test_only_a_built_cypher_index_is_followed_by_an_analyze(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    assert (await api.post("/v1/tenants", json=WITH_CYPHER)).status_code == HTTPStatus.OK
    declared = [EQUALITY, *CYPHER]

    # Everything is there: nothing is built and nothing is analyzed.
    assert await _ensure(db_pool, declared) == []

    # A missing cypher index is built concurrently, and its table analyzed once.
    await db_pool.execute(f'DROP INDEX "{TENANT}"."Doc_ref_cypher_idx";')
    await db_pool.execute(f'DROP INDEX "{TENANT}"."Doc_id_cypher_idx";')
    statements = await _ensure(db_pool, declared)
    created = [s for s in statements if "CREATE" in s and "CONCURRENTLY" in s]
    assert len(created) == 2  # noqa: PLR2004
    assert statements.count(f'ANALYZE "{TENANT}"."Doc";') == 1

    # A missing equality index is built and not followed by an analyze.
    await db_pool.execute(f'DROP INDEX "{TENANT}"."Doc_ref_btree_idx";')
    statements = await _ensure(db_pool, declared)
    assert any("Doc_ref_btree_idx" in s for s in statements)
    assert not any(s.startswith("ANALYZE") for s in statements)


@requires_db
@pytest.mark.asyncio
async def test_an_interrupted_build_is_redone(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    assert (await api.post("/v1/tenants", json=WITH_CYPHER)).status_code == HTTPStatus.OK
    await db_pool.execute(
        "UPDATE pg_index SET indisvalid = false WHERE indexrelid = "
        f"'\"{TENANT}\".\"Doc_ref_cypher_idx\"'::regclass;"
    )
    statements = await _ensure(db_pool, [EQUALITY, *CYPHER])
    assert any(s.startswith("DROP INDEX CONCURRENTLY") for s in statements)
    valid = await db_pool.fetchval(
        "SELECT indisvalid FROM pg_index WHERE indexrelid = "
        f"'\"{TENANT}\".\"Doc_ref_cypher_idx\"'::regclass;"
    )
    assert valid is True
    assert statements.count(f'ANALYZE "{TENANT}"."Doc";') == 1


@requires_db
@pytest.mark.asyncio
async def test_a_value_too_long_for_a_btree_is_refused_without_a_trigram_hint(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    assert (await api.post("/v1/tenants", json=BASE)).status_code == HTTPStatus.OK
    node = {"id": "big", "label": "Doc", "properties": {"blob": secrets.token_hex(10_000)}}
    written = await api.post(f"/v1/{TENANT}/graph/nodes", json={"nodes": [node]})
    assert written.status_code == HTTPStatus.OK, written.text
    resp = await api.post("/v1/tenants", json={
        "name": TENANT,
        "property_indexes": [{"label": "Doc", "properties": ["blob"], "kind": "cypher"}],
    })
    assert resp.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, resp.text
    assert "too long for a btree index" in resp.text
    assert "cannot cover it" in resp.text and "trigram" not in resp.text
    assert "Doc_blob_cypher_idx" not in await _indexes(db_pool)
    info = (await api.get(f"/v1/tenants/{TENANT}")).json()
    assert len(info["property_indexes"]) == 1


@requires_db
@pytest.mark.asyncio
async def test_a_dry_run_names_the_cypher_index_it_would_build(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    assert (await api.post("/v1/tenants", json=BASE)).status_code == HTTPStatus.OK
    resp = await api.post("/v1/tenants?dry_run=true", json=WITH_CYPHER)
    assert resp.status_code == HTTPStatus.OK, resp.text
    added = resp.json()["changes"]["added"]["property_indexes"]
    assert sorted(added) == ["Doc(id) cypher", "Doc(ref) cypher", "Doc(ref, id) cypher"]
    assert "Doc_ref_cypher_idx" not in await _indexes(db_pool)


# ── what Cypher does with them ─────────────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_cypher_where_and_order_by_use_the_indexes_and_return_the_same_rows(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    assert (await api.post("/v1/tenants", json=BASE)).status_code == HTTPStatus.OK
    await _load(api)
    assert (await api.post("/v1/tenants", json=WITH_CYPHER)).status_code == HTTPStatus.OK

    served = {
        "equality": "MATCH (n:Doc) WHERE n.ref = 'r07' RETURN n.id ORDER BY n.id",
        "in": "MATCH (n:Doc) WHERE n.ref IN ['r07', 'r08'] RETURN n.id ORDER BY n.id",
        "id range": "MATCH (n:Doc) WHERE n.id > 'd0290' RETURN n.id ORDER BY n.id",
        "id": "MATCH (n:Doc) WHERE n.id = 'd0123' RETURN n.ref",
    }
    for what, cypher in served.items():
        plan = await _plan(db_pool, cypher)
        assert "cypher_idx" in plan and "Seq Scan" not in plan, (what, plan)

    ordered = "MATCH (n:Doc) WHERE n.id > '' RETURN n.id ORDER BY n.id LIMIT 101"
    plan = await _plan(db_pool, ordered)
    assert "cypher_idx" in plan and "Sort" not in plan, plan

    keyset = (
        "MATCH (n:Doc) WHERE n.ref = 'r07' AND n.id > 'd0100' "
        "RETURN n.id ORDER BY n.ref, n.id LIMIT 5"
    )
    assert "Doc_ref_id_cypher_idx" in await _plan(db_pool, keyset)
    plan = await _plan(db_pool, keyset, bitmap=False)
    assert "Doc_ref_id_cypher_idx" in plan and "Sort" not in plan, plan

    for cypher in (*served.values(), ordered, keyset):
        with_indexes = await _rows(db_pool, cypher, indexes=True)
        without = await _rows(db_pool, cypher, indexes=False)
        assert with_indexes == without and with_indexes, cypher
    assert await _rows(db_pool, keyset, indexes=True) == [
        f'"d{i:04d}"' for i in (127, 157, 187, 217, 247)
    ]


@requires_db
@pytest.mark.asyncio
async def test_a_property_map_match_stays_on_the_gin_index(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    assert (await api.post("/v1/tenants", json=BASE)).status_code == HTTPStatus.OK
    await _load(api)
    assert (await api.post("/v1/tenants", json=WITH_CYPHER)).status_code == HTTPStatus.OK
    plan = await _plan(db_pool, "MATCH (n:Doc {id: 'd0100'}) RETURN n.ref")
    assert "Doc_properties_gin" in plan and "cypher_idx" not in plan, plan
    assert await _rows(db_pool, "MATCH (n:Doc {id: 'd0100'}) RETURN n.ref", indexes=True) == [
        '"r10"',
    ]


@requires_db
@pytest.mark.asyncio
async def test_an_equality_index_does_not_serve_cypher(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    # The sentence the guides now say: the REST reads use the equality index, Cypher does not.
    assert (await api.post("/v1/tenants", json=BASE)).status_code == HTTPStatus.OK
    await _load(api)
    plan = await _plan(db_pool, "MATCH (n:Doc) WHERE n.ref = 'r07' RETURN n.id")
    assert "Doc_ref_btree_idx" not in plan and "Seq Scan" in plan, plan


# ── ">=" where AGE's btree loses rows (apache/age#2587) ────────────────────


@requires_db
@pytest.mark.asyncio
async def test_the_ge_bug_check_matches_what_an_index_scan_does(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    # The check the console runs at start is true exactly when this database's
    # AGE loses the rows equal to a >= bound; on an AGE that has the fix both
    # are false, and the guard (and its documentation) can go.
    assert (await api.post("/v1/tenants", json=BASE)).status_code == HTTPStatus.OK
    await _load(api)
    assert (await api.post("/v1/tenants", json=WITH_CYPHER)).status_code == HTTPStatus.OK
    ge = "MATCH (n:Doc) WHERE n.ref >= 'r10' RETURN n.id ORDER BY n.id"
    lost = await _rows(db_pool, ge, indexes=True) != await _rows(db_pool, ge, indexes=False)
    assert lost is await console_mod.age_loses_ge_rows(db_pool)

    # What the console tells a caller to write instead is right through the index.
    for cypher in (
        "MATCH (n:Doc) WHERE n.ref > 'r10' OR n.ref = 'r10' RETURN n.id ORDER BY n.id",
        "MATCH (n:Doc) WHERE n.ref > 'r10' RETURN n.id ORDER BY n.id",
        "MATCH (n:Doc) WHERE n.ref <= 'r10' RETURN n.id ORDER BY n.id",
        "MATCH (n:Doc) WHERE n.ref < 'r10' RETURN n.id ORDER BY n.id",
    ):
        with_indexes = await _rows(db_pool, cypher, indexes=True)
        assert with_indexes == await _rows(db_pool, cypher, indexes=False) and with_indexes
    assert len(await _rows(db_pool, ge, indexes=False)) == 200  # noqa: PLR2004


def _console_settings() -> Settings:
    dsn = urlparse(os.environ["GRAPHOS_TEST_DSN"])
    return Settings(
        db_host=dsn.hostname, db_port=dsn.port or 5432, db_name=dsn.path.lstrip("/"),
        db_user=unquote(dsn.username or ""), db_password=unquote(dsn.password or ""),
        cypher=True, auth_disabled=True,
    )


@requires_db
@pytest.mark.asyncio
async def test_the_console_refuses_ge_on_a_tenant_with_a_cypher_index_while_age_has_the_bug(
    db_pool: asyncpg.Pool,
) -> None:
    await _fresh(db_pool)
    settings = _console_settings()
    app = create_app(settings)
    app.state.pool = db_pool
    app.state.console = await console_mod.start(settings, db_pool)
    assert app.state.console is not None
    bug = app.state.console.ge_bug
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            async def count(where: str) -> httpx.Response:
                return await client.post(
                    f"/v1/{TENANT}/cypher",
                    json={"query": f"MATCH (n:Doc) WHERE {where} RETURN count(n)"},
                )

            assert (await client.post("/v1/tenants", json=BASE)).status_code == HTTPStatus.OK
            await _load(client)
            # No cypher index: no index can serve it, so >= is right and allowed.
            ok = await count("n.ref >= 'r10'")
            assert ok.status_code == HTTPStatus.OK, ok.text
            assert ok.json()["rows"] == [[200]]

            assert (await client.post("/v1/tenants", json=WITH_CYPHER)).status_code == HTTPStatus.OK
            for where, rows in (
                ("n.ref > 'r10' OR n.ref = 'r10'", 200), ("n.ref > 'r10'", 190),
                ("n.ref <= 'r10'", 110), ("n.ref < 'r10'", 100),
            ):
                resp = await count(where)
                assert resp.status_code == HTTPStatus.OK, (where, resp.text)
                assert resp.json()["rows"] == [[rows]], where
            for where in ("n.ref >= 'r10'", "'r10' <= n.ref"):
                resp = await count(where)
                if bug:
                    assert resp.status_code == HTTPStatus.BAD_REQUEST, (where, resp.text)
                    assert "apache/age#2587" in resp.json()["detail"]
                else:
                    assert resp.status_code == HTTPStatus.OK, (where, resp.text)
                    assert resp.json()["rows"] == [[200]]
    finally:
        await app.state.console.pool.close()
        await _fresh(db_pool)


@requires_db
@pytest.mark.asyncio
async def test_the_console_also_refuses_ge_on_an_index_made_by_hand(
    db_pool: asyncpg.Pool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The report this feature answers made its index by hand; the guard looks
    # at the catalogue, not only at what a registration declared.
    monkeypatch.setattr(console_mod, "COMPILED_INDEX_CACHE_S", 0.0)
    await _fresh(db_pool)
    settings = _console_settings()
    app = create_app(settings)
    app.state.pool = db_pool
    app.state.console = await console_mod.start(settings, db_pool)
    assert app.state.console is not None
    bug = app.state.console.ge_bug
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            ge = {"query": "MATCH (n:Doc) WHERE n.ref >= 'r10' RETURN count(n)"}
            assert (await client.post("/v1/tenants", json=BASE)).status_code == HTTPStatus.OK
            await _load(client)
            before = await client.post(f"/v1/{TENANT}/cypher", json=ge)
            assert before.status_code == HTTPStatus.OK, before.text
            assert before.json()["rows"] == [[200]]

            await db_pool.execute(
                f'CREATE INDEX by_hand ON "{TENANT}"."Doc" USING btree '
                "(agtype_access_operator(VARIADIC ARRAY[properties, '\"ref\"'::agtype]));"
            )
            after = await client.post(f"/v1/{TENANT}/cypher", json=ge)
            if bug:
                assert after.status_code == HTTPStatus.BAD_REQUEST, after.text
                assert "made by hand" in after.json()["detail"]
                assert "(by_hand)" in after.json()["detail"]  # it names the index
            else:
                assert after.status_code == HTTPStatus.OK, after.text
    finally:
        await app.state.console.pool.close()
        await _fresh(db_pool)


@requires_db
@pytest.mark.asyncio
async def test_a_dry_run_warns_about_the_ge_bug_when_it_declares_a_cypher_index(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    bug = await console_mod.age_loses_ge_rows(db_pool)

    def mentions_the_bug(warnings: list[str]) -> bool:
        return any("apache/age#2587" in w for w in warnings)

    # A new tenant, and one that already exists: both are told.
    new = await api.post("/v1/tenants?dry_run=true", json=WITH_CYPHER)
    assert new.status_code == HTTPStatus.OK, new.text
    assert mentions_the_bug(new.json()["warnings"]) is bug
    assert (await api.post("/v1/tenants", json=BASE)).status_code == HTTPStatus.OK
    adding = await api.post("/v1/tenants?dry_run=true", json=WITH_CYPHER)
    assert mentions_the_bug(adding.json()["warnings"]) is bug
    if bug:
        text = next(w for w in adding.json()["warnings"] if "apache/age#2587" in w)
        assert "Doc(ref) cypher" in text and "write > and =" in text

    # Nothing declared, nothing to warn about; and once it is there, a second
    # registration that adds nothing new is not told again.
    plain = await api.post("/v1/tenants?dry_run=true", json=BASE)
    assert not mentions_the_bug(plain.json()["warnings"])
    assert (await api.post("/v1/tenants", json=WITH_CYPHER)).status_code == HTTPStatus.OK
    again = await api.post("/v1/tenants?dry_run=true", json=WITH_CYPHER)
    assert not mentions_the_bug(again.json()["warnings"])


@requires_db
@pytest.mark.asyncio
async def test_an_index_made_by_hand_belongs_to_its_tenant_and_can_be_adopted(
    db_pool: asyncpg.Pool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # What a tenant's tables hold decides what its queries meet: an index made by
    # hand on one tenant says nothing about another, and declaring it (with its own
    # name) brings it into that tenant's schema without a second index.
    monkeypatch.setattr(console_mod, "COMPILED_INDEX_CACHE_S", 0.0)
    for name in (TENANT, OTHER):
        await _fresh(db_pool, name)
    settings = _console_settings()
    app = create_app(settings)
    app.state.pool = db_pool
    app.state.console = await console_mod.start(settings, db_pool)
    assert app.state.console is not None
    bug = app.state.console.ge_bug
    by_hand = "agtype_access_operator(VARIADIC ARRAY[properties, '\"ref\"'::agtype])"
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            async def ge(tenant: str) -> httpx.Response:
                return await client.post(f"/v1/{tenant}/cypher", json={
                    "query": "MATCH (n:Doc) WHERE n.ref >= 'r10' RETURN count(n)",
                })

            for name in (TENANT, OTHER):
                body = {**BASE, "name": name}
                assert (await client.post("/v1/tenants", json=body)).status_code == HTTPStatus.OK
                await _load(client, tenant=name)
            await db_pool.execute(
                f'CREATE INDEX by_hand ON "{TENANT}"."Doc" USING btree ({by_hand});'
            )

            first, second = await ge(TENANT), await ge(OTHER)
            assert second.status_code == HTTPStatus.OK, second.text
            assert second.json()["rows"] == [[200]]
            assert first.status_code == (HTTPStatus.BAD_REQUEST if bug else HTTPStatus.OK)

            # The other way round: the index moves to the other tenant, so does the refusal.
            await db_pool.execute(f'DROP INDEX "{TENANT}".by_hand;')
            await db_pool.execute(
                f'CREATE INDEX by_hand ON "{OTHER}"."Doc" USING btree ({by_hand});'
            )
            first, second = await ge(TENANT), await ge(OTHER)
            assert first.status_code == HTTPStatus.OK, first.text
            assert second.status_code == (HTTPStatus.BAD_REQUEST if bug else HTTPStatus.OK)

            # Adopt it: declare it in the other tenant under its own name. Nothing is built twice.
            before = await db_pool.fetch(
                "SELECT indexname FROM pg_indexes WHERE schemaname = $1 ORDER BY 1;", OTHER,
            )
            adopted = {"label": "Doc", "properties": ["ref"], "kind": "cypher", "name": "by_hand"}
            resp = await client.post(
                "/v1/tenants", json={"name": OTHER, "property_indexes": [adopted]},
            )
            assert resp.status_code == HTTPStatus.OK, resp.text
            after = await db_pool.fetch(
                "SELECT indexname FROM pg_indexes WHERE schemaname = $1 ORDER BY 1;", OTHER,
            )
            assert after == before
            info = (await client.get(f"/v1/tenants/{OTHER}")).json()
            assert any(x.get("name") == "by_hand" and x["kind"] == "cypher"
                       for x in info["property_indexes"])
            # And the other tenant's schema still knows nothing of it.
            other_info = (await client.get(f"/v1/tenants/{TENANT}")).json()
            assert not any(x["kind"] == "cypher" for x in other_info["property_indexes"])
    finally:
        await app.state.console.pool.close()
        for name in (TENANT, OTHER):
            await _fresh(db_pool, name)


@requires_db
@pytest.mark.asyncio
async def test_a_dry_run_reports_an_index_made_by_hand_until_it_is_declared(
    api: httpx.AsyncClient, db_pool: asyncpg.Pool,
) -> None:
    other = {**BASE, "name": OTHER}
    await _fresh(db_pool, OTHER)
    try:
        assert (await api.post("/v1/tenants", json=BASE)).status_code == HTTPStatus.OK
        assert (await api.post("/v1/tenants", json=other)).status_code == HTTPStatus.OK
        await db_pool.execute(
            f'CREATE INDEX by_hand ON "{TENANT}"."Doc" USING btree '
            "(agtype_access_operator(VARIADIC ARRAY[properties, '\"ref\"'::agtype]));"
        )

        dry = (await api.post("/v1/tenants?dry_run=true", json=BASE)).json()
        assert dry["drift"]["not_declared"] == {
            "property_indexes": ["Doc(ref) cypher (made by hand: index by_hand)"],
        }
        (warning,) = [w for w in dry["warnings"] if "by_hand" in w]
        assert '"kind": "cypher"' in warning and '"name": "by_hand"' in warning
        assert "not in the schema file" in warning

        # Its tenant only: the other one has nothing to report.
        elsewhere = (await api.post("/v1/tenants?dry_run=true", json=other)).json()
        assert "by_hand" not in str(elsewhere["drift"])
        assert not [w for w in elsewhere["warnings"] if "by_hand" in w]

        # A replace removes nothing from the database, so it reports no such item.
        replaced = (await api.post("/v1/tenants?dry_run=true&force_shrink=true", json=BASE)).json()
        assert "by_hand" not in str(replaced["drift"])

        # A body that declares it, under its own name, adopts it: nothing to report.
        adopt = {"label": "Doc", "properties": ["ref"], "kind": "cypher", "name": "by_hand"}
        body = {**BASE, "property_indexes": [EQUALITY, adopt]}
        adopted = (await api.post("/v1/tenants?dry_run=true", json=body)).json()
        assert "by_hand" not in str(adopted["drift"]) and not [
            w for w in adopted["warnings"] if "by_hand" in w
        ]
        assert (await api.post("/v1/tenants", json=body)).status_code == HTTPStatus.OK
        # Once stored, it is the schema's own: a body that leaves it out is told so as for any
        # declared index, not as made by hand, and the warning is gone.
        later = (await api.post("/v1/tenants?dry_run=true", json=BASE)).json()
        assert later["drift"]["not_declared"] == {"property_indexes": ["Doc(ref) cypher"]}
        assert not [w for w in later["warnings"] if "by_hand" in w]
    finally:
        await _fresh(db_pool, OTHER)


@requires_db
@pytest.mark.asyncio
async def test_an_index_made_by_hand_that_a_schema_cannot_declare_is_still_reported_and_guarded(
    db_pool: asyncpg.Pool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A schema declares indexes on vertex labels only: one on an edge type (a relationship
    # property), or a nested path, has no declaration to adopt it with. It is said so, and
    # the console still refuses >= because of it.
    monkeypatch.setattr(console_mod, "COMPILED_INDEX_CACHE_S", 0.0)
    await _fresh(db_pool)
    settings = _console_settings()
    app = create_app(settings)
    app.state.pool = db_pool
    app.state.console = await console_mod.start(settings, db_pool)
    assert app.state.console is not None
    bug = app.state.console.ge_bug
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            assert (await client.post("/v1/tenants", json=BASE)).status_code == HTTPStatus.OK
            await _load(client)
            await db_pool.execute(
                f'CREATE INDEX on_an_edge ON "{TENANT}"."LINKS" USING btree '
                "(agtype_access_operator(VARIADIC ARRAY[properties, '\"weight\"'::agtype]));"
            )
            await db_pool.execute(
                f'CREATE INDEX nested ON "{TENANT}"."Doc" USING btree '
                "(agtype_access_operator(VARIADIC ARRAY[properties, "
                "'\"a\"'::agtype, '\"b\"'::agtype]));"
            )

            dry = (await client.post("/v1/tenants?dry_run=true", json=BASE)).json()
            lines = dry["drift"]["not_declared"]["property_indexes"]
            assert len(lines) == 2  # noqa: PLR2004
            assert any(
                x.startswith("LINKS: index on_an_edge") and "cannot declare it" in x
                and "edge type" in x for x in lines
            ), lines
            assert any(x.startswith("Doc: index nested") and "plain btree" in x for x in lines)
            warnings = [w for w in dry["warnings"] if "which a schema cannot declare" in w]
            assert len(warnings) == 2  # noqa: PLR2004
            assert not [w for w in dry["warnings"] if "Adopt it by declaring" in w]

            resp = await client.post(f"/v1/{TENANT}/cypher", json={
                "query": "MATCH (n:Doc) WHERE n.ref >= 'r10' RETURN count(n)",
            })
            if bug:
                assert resp.status_code == HTTPStatus.BAD_REQUEST, resp.text
                assert "nested" in resp.json()["detail"] or "on_an_edge" in resp.json()["detail"]
            else:
                assert resp.status_code == HTTPStatus.OK, resp.text
    finally:
        await app.state.console.pool.close()
        await _fresh(db_pool)
