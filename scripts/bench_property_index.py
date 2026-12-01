"""Measure what a declared property index does for the REST reads and for Cypher.

It makes a tenant of its own in a running graphos, loads a synthetic graph through the
REST API, times the same reads without the index and with it, checks that they return
the same rows, and, with ``--dsn``, times the rebuild of an index made before 0.16.3
(on the text form of its properties). One declared ``equality`` index serves both
paths (ADR-0017); this is what that costs and gains on your machine.

    GRAPHOS_USER=<admin> GRAPHOS_PASSWORD=<password> \\
        python scripts/bench_property_index.py http://localhost:8080 --vertices 20000

Needs ``httpx`` (and ``asyncpg`` for ``--dsn``), and a user who may create and delete
tenants. The tenant (``--tenant``, default ``bench_property_index``) must not exist;
it is deleted with its data at the end unless ``--keep``.

What it measures, each ``--runs`` times after ``--warmup`` unrecorded runs, as the
median and the 90th percentile of the wall time of one request (the client's, so it
includes the API's own work):

- **REST ``nodes:scan``:** a filter on a property with the page ordered by ``id``; a
  page ordered by the property; a filter on a list of values.
- **Cypher, through the console:** the first page ordered by ``id``; a keyset page with
  two existence checks per row (the shape of a report that led to ADR-0017); a filter
  on a property ordered by ``id``; collecting ids and matching each by ``{id: x}``; a
  list of ids as a parameter (which no index serves, as AGE plans it).
- **The declaration:** the time of the registration that builds the indexes.
- **The rebuild** (``--dsn``, a connection string for graphos's database, to make the
  old indexes by SQL): the time of the registration that rebuilds them in place.

Reading the numbers: a scan or a sort of the whole label costs time in proportion to
``--vertices``; an index does not. The console adds a fixed cost to every query, so a
small tenant shows little.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import pathlib
import statistics
import sys
import time
from typing import Any

import httpx

INDEXES: list[dict[str, Any]] = [
    {"label": "Doc", "properties": ["ref"]},
    {"label": "Doc", "properties": ["id"]},
    {"label": "Doc", "properties": ["ref", "id"]},
]
SCHEMA: dict[str, Any] = {"vertex_labels": ["Doc"], "edge_labels": ["CITES"]}
CHUNK = 20_000


class Api:
    """The few calls the benchmark makes, signed in as one user."""

    def __init__(self, base_url: str, user: str, password: str) -> None:
        self.http = httpx.AsyncClient(base_url=base_url, timeout=600)
        self.user, self.password = user, password
        self.token = ""

    async def login(self) -> None:
        resp = await self.http.post(
            "/v1/auth/login", json={"user": self.user, "password": self.password},
        )
        resp.raise_for_status()
        self.token = resp.json()["access_token"]

    async def call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        for attempt in range(2):
            headers = {"Authorization": f"Bearer {self.token}"}
            resp = await self.http.request(method, path, headers=headers, **kwargs)
            if resp.status_code != httpx.codes.UNAUTHORIZED or attempt:
                return resp
            await self.login()
        raise AssertionError("unreachable")

    async def ok(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        resp = await self.call(method, path, **kwargs)
        if resp.is_error:
            sys.exit(f"{method} {path} answered {resp.status_code}: {resp.text[:300]}")
        return resp


def _rows(vertices: int, start: int, stop: int) -> str:
    """NDJSON for vertices ``start``..``stop`` and, for each, two ``CITES`` edges."""
    out = []
    for i in range(start, stop):
        out.append({
            "_kind": "node", "id": f"d{i:07d}", "label": "Doc",
            "properties": {"ref": f"r{i % 500:03d}", "year": 1990 + i % 35},
        })
    return "".join(json.dumps(r) + "\n" for r in out)


def _edges(vertices: int, start: int, stop: int) -> str:
    out = []
    for i in range(start, stop):
        for step in (1, 17):
            out.append({
                "_kind": "edge", "src_id": f"d{i:07d}", "src_label": "Doc",
                "dst_id": f"d{(i + step) % vertices:07d}", "dst_label": "Doc",
                "type": "CITES", "properties": {},
            })
    return "".join(json.dumps(r) + "\n" for r in out)


async def load(api: Api, tenant: str, vertices: int) -> float:
    started = time.perf_counter()
    for start in range(0, vertices, CHUNK):
        stop = min(start + CHUNK, vertices)
        await api.ok("POST", f"/v1/{tenant}/graph/snapshot-import",
                     content=_rows(vertices, start, stop))
    for start in range(0, vertices, CHUNK // 2):
        stop = min(start + CHUNK // 2, vertices)
        await api.ok("POST", f"/v1/{tenant}/graph/snapshot-import",
                     content=_edges(vertices, start, stop))
    return time.perf_counter() - started


def shapes(tenant: str, vertices: int) -> dict[str, tuple[str, str, dict[str, Any]]]:
    """name -> (path, kind, body); kind says how the answer's rows are read."""
    cursor = f"d{vertices // 2:07d}"
    ids = [f"d{i:07d}" for i in range(vertices // 3, vertices // 3 + 200)]
    scan = f"/v1/{tenant}/graph/nodes:scan"
    cypher = f"/v1/{tenant}/cypher"

    def query(text: str, **params: Any) -> dict[str, Any]:
        return {"query": text, "params": params, "limit": 5000}

    return {
        "REST scan: where ref = x, order by id, 101": (scan, "scan", {
            "labels": ["Doc"], "order_by": "id", "limit": 101, "project": ["ref"],
            "where": [{"property": "ref", "op": "=", "value": "r007"}]}),
        "REST scan: order by ref, 101": (scan, "scan", {
            "labels": ["Doc"], "order_by": "ref", "limit": 101, "project": ["ref"]}),
        "REST scan: where ref in 3 values, order by id": (scan, "scan", {
            "labels": ["Doc"], "order_by": "id", "limit": 101, "project": ["ref"],
            "where": [{"property": "ref", "op": "in", "value": ["r007", "r008", "r009"]}]}),
        "Cypher: first page, order by id, 101": (cypher, "cypher", query(
            "MATCH (n:Doc) WHERE n.id > '' RETURN n.id ORDER BY n.id LIMIT 101")),
        "Cypher: keyset page, 2 existence checks": (cypher, "cypher", query(
            "MATCH (n:Doc) WHERE n.id > $cursor AND exists((n)-[:CITES]->(:Doc)) "
            "AND exists((:Doc)-[:CITES]->(n)) RETURN n.id ORDER BY n.id LIMIT 101",
            cursor=cursor)),
        "Cypher: ref = x, order by id, 101": (cypher, "cypher", query(
            "MATCH (n:Doc) WHERE n.ref = $c RETURN n.id ORDER BY n.id LIMIT 101", c="r007")),
        "Cypher: collect ids, then {id: x}": (cypher, "cypher", query(
            "MATCH (a:Doc) WHERE a.id > $lo AND a.id < $hi WITH collect(a.id) AS ids "
            "UNWIND ids AS i MATCH (m:Doc {id: i}) RETURN m.id",
            lo=cursor, hi=f"d{vertices // 2 + 400:07d}")),
        "Cypher: id IN $ids (a parameter list)": (cypher, "cypher", query(
            "MATCH (n:Doc) WHERE n.id IN $ids RETURN n.id ORDER BY n.id", ids=ids)),
    }


async def measure(
    api: Api, plan: dict[str, tuple[str, str, dict[str, Any]]], runs: int, warmup: int,
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for name, (path, kind, body) in plan.items():
        times: list[float] = []
        digest = ""
        for run in range(warmup + runs):
            started = time.perf_counter()
            resp = await api.ok("POST", path, json=body)
            took = (time.perf_counter() - started) * 1000
            if run >= warmup:
                times.append(took)
            data = resp.json()
            rows = data["items"] if kind == "scan" else data["rows"]
            digest = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:10]
        times.sort()
        out[name] = {
            "median_ms": statistics.median(times),
            "p90_ms": times[min(len(times) - 1, int(len(times) * 0.9))],
            "rows": digest,
        }
    return out


async def rebuild(api: Api, tenant: str, dsn: str) -> float:
    """Make the indexes as 0.16.2 did, on the text form, and time the registration."""
    import asyncpg

    conn = await asyncpg.connect(dsn)
    try:
        for name in ("Doc_ref_btree_idx", "Doc_id_btree_idx", "Doc_ref_id_btree_idx"):
            await conn.execute(f'DROP INDEX "{tenant}"."{name}";')
        text = "(((properties)::text)::jsonb ->> '{}')"
        for name, props in (
            ("Doc_ref_btree_idx", ["ref"]), ("Doc_id_btree_idx", ["id"]),
            ("Doc_ref_id_btree_idx", ["ref", "id"]),
        ):
            columns = ", ".join(text.format(p) for p in props)
            await conn.execute(f'CREATE INDEX "{name}" ON "{tenant}"."Doc" ({columns});')
        started = time.perf_counter()
        await api.ok("POST", "/v1/tenants", json={
            "name": tenant, **SCHEMA, "property_indexes": INDEXES})
        took = time.perf_counter() - started
        left = await conn.fetchval(
            "SELECT count(*) FROM pg_indexes WHERE schemaname = $1 AND tablename = 'Doc' "
            "AND indexdef LIKE '%->>%' AND indexname LIKE '%btree_idx%';", tenant)
        assert left == 0, "an index is still on the text form"
        return took
    finally:
        await conn.close()


def table(title: str, before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    lines = [f"\n{title}", f"{'':52s} {'without':>10s} {'with':>10s} {'x':>8s}  rows equal",
             f"{'':52s} {'median ms':>10s} {'median ms':>10s}"]
    for name, b in before.items():
        a = after[name]
        ratio = b["median_ms"] / a["median_ms"] if a["median_ms"] else float("inf")
        lines.append(
            f"{name:52s} {b['median_ms']:10.2f} {a['median_ms']:10.2f} {ratio:8.1f}  "
            f"{b['rows'] == a['rows']}")
    return lines


async def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("url", help="graphos-api, e.g. http://localhost:8080")
    parser.add_argument("--tenant", default="bench_property_index")
    parser.add_argument("--vertices", type=int, default=20_000)
    parser.add_argument("--runs", type=int, default=15)
    parser.add_argument("--warmup", type=int, default=3)
    parser.add_argument("--dsn", help="graphos's database, to time the rebuild of old indexes")
    parser.add_argument("--keep", action="store_true", help="do not delete the tenant")
    parser.add_argument("--json", help="write the results to this file")
    args = parser.parse_args(argv)
    user, password = os.environ.get("GRAPHOS_USER"), os.environ.get("GRAPHOS_PASSWORD")
    if not user or not password:
        sys.exit("set GRAPHOS_USER and GRAPHOS_PASSWORD")

    api = Api(args.url, user, password)
    await api.login()
    if (await api.call("GET", f"/v1/tenants/{args.tenant}")).status_code == httpx.codes.OK:
        sys.exit(f"tenant {args.tenant!r} exists: pick another with --tenant")
    report: dict[str, Any] = {"vertices": args.vertices}
    lines = [f"{args.vertices:,} vertices, {2 * args.vertices:,} edges, tenant {args.tenant}"]
    try:
        await api.ok("POST", "/v1/tenants", json={"name": args.tenant, **SCHEMA})
        report["load_s"] = await load(api, args.tenant, args.vertices)
        lines.append(f"loaded through the REST API in {report['load_s']:.1f} s")
        plan = shapes(args.tenant, args.vertices)
        before = await measure(api, plan, args.runs, args.warmup)

        started = time.perf_counter()
        await api.ok("POST", "/v1/tenants", json={
            "name": args.tenant, **SCHEMA, "property_indexes": INDEXES})
        report["declare_s"] = time.perf_counter() - started
        lines.append(f"declared 3 indexes (built and analyzed) in {report['declare_s']:.2f} s")
        after = await measure(api, plan, args.runs, args.warmup)
        lines += table("Without an index, then with the declared ones:", before, after)
        report["before"], report["after"] = before, after

        refused = await api.call("POST", f"/v1/{args.tenant}/cypher", json={
            "query": "MATCH (n:Doc) WHERE n.ref >= 'r400' RETURN count(n)"})
        verdict = (
            "refused: the database loses rows equal to the bound"
            if refused.status_code == httpx.codes.BAD_REQUEST else "allowed"
        )
        lines.append(f"\nCypher with >= on this tenant answers {refused.status_code} ({verdict})")

        if args.dsn:
            report["rebuild_s"] = await rebuild(api, args.tenant, args.dsn)
            lines.append(f"rebuilt 3 indexes from the text form in place in "
                         f"{report['rebuild_s']:.2f} s")
    finally:
        if not args.keep:
            await api.call("DELETE", f"/v1/tenants/{args.tenant}", params={"drop_data": "true"})
        await api.http.aclose()
    print("\n".join(lines))
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
