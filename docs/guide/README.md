# graphos — docs

Start with **[`concept.md`](concept.md)** — the standing reference. It describes graphos as a service: architecture and deployment (including the unprivileged database role the API runs as), the two-layer schema setup, the REST surface (auth, timeouts, observability), the Cypher / SQL boundary, write paths, community detection (Louvain, Leiden), export, sizing, and known limitations.

- **[`installation.md`](installation.md)** — installing, the first sign-in, users, single sign-on, production settings, upgrading.
- **[`without-graphos.md`](without-graphos.md)** — reading graphos's tables with plain SQL or Cypher, what an export carries, loading it into a plain AGE graph.
- **[`upgrade-postgresql-18.md`](upgrade-postgresql-18.md)** — moving a PostgreSQL 16 / AGE 1.6 stack (no longer supported) to PostgreSQL 18 / AGE 1.8 with `docker compose up`, checking it, going back.
- **[`features.md`](features.md)** — capabilities at a glance.
- **[`algorithms.md`](algorithms.md)** — the graph algorithms (communities with Louvain or Leiden, PageRank, betweenness, components, degree): what each finds, what it is for, and how Louvain and Leiden differ.
- **[`usage.md`](usage.md)** — worked requests for every endpoint group, limits and errors.
- **[`agents.md`](agents.md)** — connecting an AI agent over MCP: where `/mcp` is, the tokens it takes, how MCP clients sign people in (graphos's own sign-in, or single sign-on, with Keycloak's settings), the tools and their security.
- **[`sso.md`](sso.md)** — single sign-on with any OpenID Connect provider: what to register, settings, troubleshooting.
- **[`services/graphos-ui/README.md`](../../services/graphos-ui/README.md)** — the web UI: running it, its views, how its code and text are organised.
- **[`apache-age.md`](apache-age.md)** and **[`graph_age_practices.md`](graph_age_practices.md)** — Apache AGE lessons and the write-path templates (including why graphos writes every row through COPY-staged SQL rather than Cypher).
- **[`provenance.md`](provenance.md)** — where the history comes from and what can be checked: the signed `first-commit` tag, the Software Heritage archive and the timestamp proofs, and what none of them shows.
- **[`development.md`](development.md)** — working on graphos: the rules for the whole repository (docs, pictures and docs tools, test stacks, git, privacy), with a `DEVELOPMENT.md` in each package for the [service](../../services/graphos/DEVELOPMENT.md), the [client](../../clients/python/DEVELOPMENT.md) and the [web UI](../../services/graphos-ui/DEVELOPMENT.md).
- **[`docs/adrs/`](../adrs/README.md)** — architecture decision records, in the folder beside this one: when a decision needs one, and its template.

**Quickstart for new consumers (any schema):** read concept.md **§2.5.8 — Generic analytics — examples** for `top`, `community-ids`, and `nodes/{id}/properties` (counts per property value come from `nodes/aggregate`), and **§2.5.9 — K/V cache — example** for the `cache/{key}` surface when an aggregate has no natural graph-node anchor. Both sections include curl examples that work for any registered schema — substitute your own labels and properties.

The live API contract is **`GET /openapi.json`** off the running service. The reference Python client lives in [`clients/python/`](../../clients/python/).
