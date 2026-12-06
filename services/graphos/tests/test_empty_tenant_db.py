"""DB tests: a tenant that has just been created, with no label and no data.

It is what a new user sees first, in the web UI and through the API, so every
read has to answer it with an empty result, not with "not found" or an error.
The graph map used to answer 404 "no graph" until the first label existed.
"""

from __future__ import annotations

from http import HTTPStatus

import asyncpg
import httpx
import pytest

from graphos.app import create_app
from graphos.bootstrap import TenantSpec, register_tenant
from graphos.config import Settings

from .conftest import requires_db

TENANT = "graphos_test_empty_tenant"
NEVER_REGISTERED = "graphos_test_no_such_tenant"


def _client(pool: asyncpg.Pool) -> httpx.AsyncClient:
    app = create_app(Settings(db_password="placeholder", auth_disabled=True))
    app.state.pool = pool
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=f"http://test/v1/{TENANT}",
    )


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("exact", [False, True])
async def test_the_map_of_a_tenant_without_labels_is_empty(
    db_pool: asyncpg.Pool, exact: bool,
) -> None:
    await register_tenant(db_pool, TenantSpec(name=TENANT, vertex_labels=(), edge_labels=()))
    async with _client(db_pool) as api:
        resp = await api.get("/graph/map", params={"exact": exact})
    assert resp.status_code == HTTPStatus.OK, resp.text
    body = resp.json()
    assert (body["tenant"], body["labels"], body["links"], body["estimated"]) == (
        TENANT, [], [], False,
    )


@requires_db
@pytest.mark.asyncio
async def test_what_the_web_ui_reads_first_answers_a_new_tenant(db_pool: asyncpg.Pool) -> None:
    await register_tenant(db_pool, TenantSpec(name=TENANT, vertex_labels=(), edge_labels=()))
    reads = (
        "/schema", "/graph/map", "/graph/export", "/graph/communities/map", "/graph/catalogue",
        "/graph/properties", "/changes/head", "/changes",
    )
    async with _client(db_pool) as api:
        answers = {path: (await api.get(path)).status_code for path in reads}
    assert answers == dict.fromkeys(reads, HTTPStatus.OK)


@requires_db
@pytest.mark.asyncio
async def test_a_tenant_that_is_not_registered_still_has_no_map(db_pool: asyncpg.Pool) -> None:
    async with _client(db_pool) as api:
        resp = await api.get(f"http://test/v1/{NEVER_REGISTERED}/graph/map")
    assert resp.status_code == HTTPStatus.NOT_FOUND, resp.text
