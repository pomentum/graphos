# ADR-0017: One declared property index for REST and Cypher

- **Status:** Accepted (2026-12-01), revised (2026-12-01): one index serving both paths, instead of a
  `cypher` kind beside `equality` (built first, never released)
- **Scope:** declared `equality` property indexes (`declared.py`, `bootstrap.py`), how the REST node
  scan reads a property (`api/graph.py`, `search.py`), and one console guard (`console.py`). Not the
  writes, not `trigram` indexes, not the schema file.
- **Related:** [ADR-0006](ADR-0006-console-on-by-default.md) (the Cypher console),
  [concept.md §2.3](../guide/concept.md#23-indexes-created-at-registration) (indexes created at
  registration), [apache-age.md](../guide/apache-age.md) (§4, Index strategy), [usage.md, property
  indexes](../guide/usage.md); upstream: apache/age#2587 and #2577 (`>=` on a btree), #2582
  (`IN $param`), #2348 and #1000 (indexes not used by Cypher property filters)

## Context

A tenant declares the properties it wants indexed in `property_indexes`. Until now graphos built an
`equality` index on the text form of the property, `((properties::text)::jsonb ->> 'k')`, and read
properties in three ways:

- the `where` filters of `POST …/graph/nodes:scan` on that text form, so the declared index served
  them;
- the sort keys of the same scan (`order_by`) on `properties -> '"k"'`, which no index served except
  `<Label>_id_unique` for `id`;
- Cypher's way, which is AGE's: `n.k` in a `WHERE` or `ORDER BY` compiles to
  `agtype_access_operator(VARIADIC ARRAY[properties, '"k"'::agtype])`, and no index graphos builds is on
  that expression.

PostgreSQL uses an expression index only for the identical expression. So a Cypher `WHERE n.k = …` or
`ORDER BY n.k LIMIT n` was a scan of the label table and a sort of all of it, whatever was declared. A
consumer that queries a tenant through the console, or reads the database with Cypher, reported it: a
keyset page ordered by a property, with a row limit, and a btree on the Cypher expression made it six to
ten times faster in their test. The documentation did not say that a declared index is not used by
Cypher, so the declaration read as a promise it did not keep for that path.

The expression that Cypher and the REST filters use can be one. What is known, and measured (see
Evidence):

- A btree on the Cypher expression is used by Cypher for `=`, `IN` with a list written in the query,
  `>`, `<`, `<=`, `IS NOT NULL` and `ORDER BY … LIMIT`, alone or over several properties, and the row
  limit stops early. Not for `STARTS WITH`. A `{id: x}` map match stays on the GIN index.
- **`>=` is wrong through it.** AGE 1.6.0 and 1.8.0 register `>=` under the btree strategy number
  PostgreSQL reads as `>` (apache/age#2587, fixed on AGE master by #2577, in no release), so a scan that
  starts at a `>=` bound skips the rows equal to it: silently fewer rows, not a slow query. The database
  graphos pins has the bug. graphos's own notes already say never to send `>=` to an agtype btree, and
  its keyset cursors do not; its REST `where` has no `>=` either.
- A new expression index has no statistics until its table is analyzed, and graphos only analyzed
  tables it never analyzed.
- Fixing the bug from graphos is not possible without a cost: AGE's own operators belong to its
  operator class, which PostgreSQL will not alter in place without dropping it and every index on it
  (the unique id indexes among them); and an operator class of graphos's own makes `>=` right but
  loses the ordered scans (the planner sorts), which is the gain.
- A registration accepts no SQL (since 0.6.0): graphos writes the DDL from a declaration.

## Decision

**A declared `equality` index is built on the expression Cypher compiles a property to, and graphos's
own filters and sort keys read a property the same way.** One declaration, one index, REST and Cypher.
No new kind, no new setting, no new schema file version.

- **The index.** `{"label": "Doc", "properties": ["ref"]}` is a btree on
  `agtype_access_operator(VARIADIC ARRAY[properties, '"ref"'::agtype])`, one such column per property,
  in order, named `<Label>_<properties>_<kind>_idx` as before and built `CONCURRENTLY`. A `trigram`
  index stays on the text form (`gin_trgm_ops` needs text), as do generated columns and search indexes.
  `unique` stays a property of `equality`.
- **The REST reads.** `nodes:scan` compiles `where` to the same expression and binds each value as its
  JSON text cast to agtype (`$n::text::agtype`; a list as `$n::text[]::agtype[]`, `= ANY` / `<> ALL`),
  so a value matches the type it was stored with: the number `2001` is not the string `"2001"`, `true`
  is not `"true"`, and `1` equals `1.0` (agtype's numeric equality). `exists` / `not exists` are
  `IS NOT NULL` / `IS NULL` on it. A sort key other than `id` is the same expression, so the declared
  index serves `order_by` and its cursors; `id` keeps `properties -> '"id"'`, the unique id index of
  each label, which the writes' `ON CONFLICT` and the by-id reads need in that form.
- **The id.** `<Label>_id_unique` is not touched or replaced. A Cypher `WHERE` or `ORDER BY` on `id` is
  served by declaring `{"label": "Doc", "properties": ["id"]}` like any property.
- **Existing indexes.** An `equality` index made before, on the text form (its definition has no
  `agtype_access_operator`), is rebuilt in place at the next start, or at a registration that
  declares it: the new index is built beside it under `<name>_new` (at most 63 characters),
  concurrently; the old one is dropped; the
  new one is renamed to the old name. Safe to run again after an interruption at any step: a finished
  `_new` is used, an invalid one rebuilt, and a `_new` left after the old one was dropped is renamed. A
  unique index that cannot be rebuilt (two values that are distinct text and equal agtype, such as `1`
  and `1.0`) or a value too long for a btree keeps the old index and logs a warning; a start is not
  stopped for it, and the filters then no longer use it. Registering an `equality` index of a name
  that exists in the new form builds nothing, as before.
- **Statistics.** After a registration or start built or rebuilt any property index, graphos runs
  `ANALYZE` once on each such label table. A registration that builds nothing runs none.
- **The `>=` guard is decided per Cypher request, from the database, not from the schema.** When
  the database's AGE has the bug, the console refuses a query that contains `>=`, or `<=` with
  anything but a property access on its left (`30 <= n.age` is `n.age >= 30` to the planner;
  `n.age <= 30` is fine), when the tenant has an index on a property: 400, naming the indexes and
  saying to write `>` and `=` (`n.age > 30 OR n.age = 30`) or the property on the left. Outside strings,
  comments and quoted names (`ge_bound_operators`, the console's own tokens). "Has an index" is read
  from the catalogue: any index of the tenant's tables, however it was made, whose definition holds
  `agtype_access_operator`, through the API's pool and only when a query has a bound to judge, and
  remembered per tenant for 30 s (`COMPILED_INDEX_CACHE_S`); when the catalogue cannot be read the
  answer is yes. Whether the database has the bug is read once, at the console's start, from
  `pg_amop`: the strategy of `>=` in `agtype_ops_btree` is not 4 (`age_loses_ge_rows`), and "cannot
  tell" counts as having it. On an AGE with the fix the guard is off by itself. It is per tenant (the
  catalogue is read for the tenant's own schema) and touches no registration. What graphos cannot
  guard is Cypher run directly on the database, which the documentation warns about.
- **Dropping.** graphos never drops a declared index, and a merge never removes an entry from the
  stored schema. To drop one: register the whole schema without it with `?force_shrink=true`, then
  `DROP INDEX CONCURRENTLY "<tenant>"."<name>"`. One that is only dropped is built again, because its
  entry is still declared, at the next start (every stored spec is applied then) and at a
  registration that declares it. There is no endpoint that drops an index; one would be a new
  public surface and gets its own ADR if wanted.
- **Documentation, in the same change:** usage.md (the kind's row, the type-exact filters, the id, the
  rebuild, dropping, `>=` and `IN $param`), features.md, concept.md (§2.3 and the console's section),
  apache-age.md (the compiled expression, the `>=` bug, the upstream status), the client README,
  CHANGELOG. The client's models need no change: a property index is a mapping there.

## Decision options

- **A. One index in the form both paths read (chosen).** A declaration says what to index, not for
  which path. It adds no field, no kind and no setting, costs no index that was not already declared,
  and answers the report by making the declared index do what it reads as promising.
- **B. A second kind `cypher` beside `equality` (built first, never released).** Rejected: an index that
  only Cypher uses is an artefact of two expressions for one property, and an owner should not have to
  know it. It also doubled the index for a property used by both paths.
- **C. A setting that makes every declared index also build the Cypher form.** Rejected: a setting for
  what a declaration should say, and a second index for every tenant that sets it.
- **D. Build both forms for every declared index, automatically.** Rejected: a second index per
  declaration, measured at +35% to +62% insert time with two of them on 1.1 million vertices, for
  readers that do not need it.
- **E. An operator class of graphos's own on the Cypher expression.** Rejected: `>=` is right, but a plan
  that sorts the whole table above the index scan loses the early stop of `ORDER BY … LIMIT`, and
  creating an operator class needs a superuser.
- **F. Alter AGE's operator class in place.** Not possible: PostgreSQL refuses to drop its operators
  from the class, and dropping the class drops every index on it. Editing the system catalogue
  directly is not something graphos does.
- **G. Wait for AGE to use the existing index (apache/age#2348).** Not in sight; the report would go
  unanswered.
- **H. Keep the text form for REST and document that Cypher is not served.** Rejected: it leaves the
  consumer with a hand-made index the schema does not know and a restore does not rebuild.
- **I. Rewrite `>=` into `> OR =` in the console.** Rejected: the console runs the caller's text as
  written (ADR-0006), and rewriting an expression it only tokenizes would be a parser.
- **J. Refuse to build while AGE has the bug.** Rejected: no AGE release has the fix, so the feature
  would not exist for anyone; the bug is in `>=` only.
- **K. Decide the guard from the schema.** Rejected: an index made by hand loses rows as well, a restore
  or an import must not change what the console answers, and the catalogue says what is there.

## Evidence

On the pinned database image (PostgreSQL 18, AGE 1.8.0), synthetic data, labels built the way a
registration builds them. Plans from `EXPLAIN (ANALYZE)` of `cypher(...)` calls.

| Query | Without an index on the Cypher expression | With one |
|---|---|---|
| `ORDER BY n.id LIMIT 101`, 30,000 vertices | sequential scan and sort, 20 ms, 371 buffers | ordered index scan, no sort, 0.06 ms, 4 buffers |
| the same, as the console runs it (outer `LIMIT 101`, prepared, custom plan) | scan and sort, 14 ms | index scan, 0.05 ms |
| `WHERE n.id = 'x'`, 30,000 | sequential scan, 7.9 ms | index scan, 0.05 ms |
| `WHERE n.ref = 'r42'` (10 rows of 30,000) | sequential scan, 7.8 ms | index scan, 0.13 ms |
| `n.ref IN […]`; `n.ref IS NOT NULL ORDER BY n.ref LIMIT 101` | not measured | index scan, 0.12 and 0.13 ms |
| `n.ref STARTS WITH 'r4'` | not measured | sequential scan, 8.8 ms: not served |
| `n.n > 99000` over a number property, 100,000 | not measured | index scan; 1,000 rows, in numeric order |
| keyset page `n.ref = 'r0042' AND n.id > cursor ORDER BY n.ref, n.id LIMIT 101`, 100,000, two-property index | not measured | index scan, no sort, 0.17 ms |
| `MATCH (n:Doc {id: 'x'})` | GIN, 0.3 ms | GIN, 0.2 ms: unchanged |

- **At volume** (1,100,000 vertices in one label, 1 GB of shared buffers, a warm cache, rows written
  by SQL as graphos writes them, idle): `ORDER BY n.id LIMIT 101` 211 ms (parallel scan and sort)
  against 0.05 ms; `n.ref = 'r42'` (55 rows) 124 ms against 0.16 ms; `n.id = 'x'` 134 ms against
  0.02 ms; a keyset page 0.15 ms. Four `CREATE INDEX CONCURRENTLY` took 0.8 to 1.8 s each and the
  `ANALYZE` after them 0.4 s; the indexes are 33 to 52 MB each. `n.n >= 500` returned 550,000 rows by
  sequential scan and 548,900 by index scan: the 1,100 rows equal to the bound were lost; `>` returned
  548,900 both ways.
- **The report's two query shapes** (a keyset page ordered by id with two existence checks per row,
  and collecting ids then matching each by `{id: x}`), in the database: 3.5 ms to 0.7 ms at 1,300
  vertices and 226 ms to 0.7 ms at 100,000 for the first; the second did not get slower. With 40 other
  vertex labels and unlabeled endpoints, 49 ms to 1.2 ms at 20,000 against 0.36 ms for the equivalent
  SQL; with the endpoints labeled, 0.57 ms.
- **Through the console** the per-query time is a floor of about 1 ms in the console and about 3.5 ms
  to the answer, in process, of which the HTTP layer is most; the REST `nodes:scan` of the same page is
  3.9 ms. Parse and plan were 0.4 ms of a 1 ms query until the console's text, and so its prepared
  statement, was the same every time.
- **`>=` through the index, on the pinned release image** (5,000 vertices, 100 values, 50 rows each;
  sequential scan against index scan): `n.n >= 50` 2,500 rows against 2,450, and `n.s >= 's050'`
  2,500 against 2,450; `>`, `<`, `<=` and `=` return the same rows both ways. A closed range
  `>= a AND <= b` loses its lower bound. `agtype_ops_btree` has `>=` at strategy 5.
- **An operator class of graphos's own**, with strategy 4 for `>=`: ten predicate forms returned the
  same rows as a scan, and the plan of `ORDER BY n.id LIMIT 101` had a `Sort` above the index scan.
  Altering AGE's class in place: `cannot drop operator 4 … because operator class agtype_ops_btree
  depends`.
- **The final design, through the REST API and the console** (`scripts/bench_property_index.py`, on a
  graphos built from this branch in a test stack, in process, the client's wall time of one request,
  median of 12 after 3 warm-up runs, 3 indexes declared: `ref`, `id`, `(ref, id)`). At 100,000
  vertices and 200,000 edges, without and with the indexes: REST `order by ref`, 101 rows 126 ms and
  6.9 ms (18x); REST `where ref = x` ordered by `id` 25 ms and 7.9 ms (3.2x); REST `where ref in`
  3 values 17 ms and 7.7 ms; Cypher first page by `id` 46 ms and 6.2 ms (7.4x); Cypher keyset page
  with two existence checks 183 ms and 10 ms (18x); Cypher `ref = x` ordered by `id` 33 ms and
  7.6 ms; collect ids then `{id: x}` 51 ms and 17 ms. At 1,260 vertices the same reads are 1.0x to
  1.6x, because a request costs about 6 ms whatever it reads. Declaring the three indexes took
  0.53 s at 100,000 vertices (0.09 s at 1,260), and rebuilding them from the text form in place
  0.54 s (0.12 s). Every read returned the same rows with and without the indexes.
- **A slow list parameter, found by that benchmark:** Cypher `WHERE n.id IN $ids` (a parameter list) with
  `ORDER BY n.id`, 200 ids, over 100,000 vertices took 505 ms without an index on `id` and 969 ms
  with one. AGE cannot serve a list parameter with an index (apache/age#2582): the list is tested
  against every row (`agtype_in_operator`, about 9 microseconds a row for 200 ids). A probe on a
  bare AGE 1.8.0 container, same data, measured 949 ms without the index and 945 ms with it, both
  plans a scan of all 100,000 rows (a sort in one, the index walked in order in the other), so the
  index does not cause the cost and cannot remove it; the benchmark's 505 ms was a different plan
  and I did not reproduce the gap. Beside it: the same list written into the query 22 ms without
  an index and 0.3 ms with one; `UNWIND $ids AS i MATCH (n:Doc {id: i})` 93 ms, with or without.
  graphos could only turn the parameter into a literal list, which writes values into Cypher text
  (rejected: values are bound, never interpolated). The documentation says to use `UNWIND`.
- **Statistics.** An index on the expression built on an analyzed table has 0 rows in `pg_stats` until
  the table is analyzed, 3 for three indexes after. Before it, the planner used the indexes for
  selective filters and ordered limits with its default estimates, but had no distribution to tell a
  selective filter from an unselective one.
- **Not reproduced:** the consumer's report of one query, collecting a list of ids and then matching
  each by `{id: …}`, that went from 7 ms to 66 to 89 ms after their index existed. It is why the
  documentation tells a consumer to measure both kinds of query.
- **Not measured:** the size of an index on the agtype form against the text form of the same property.
  REST filters on a property no index serves are as before.

## Consequences

- **Better:** a Cypher `WHERE` or `ORDER BY` on a declared property, and the same property's REST
  filter and sort, use one index; declare it once. A page of 101 over 1.1 million vertices goes from
  211 ms to 0.05 ms in the database. No index is added by this change.
- **A REST filter is type-exact.** `where year = 2001` no longer matches the string `"2001"`, `where
  flag = true` no longer matches `"true"`, a number matches as agtype does (`1` and `1.0` are equal).
  A consumer that stored one type and filtered by the other, which worked by accident of the text form,
  must filter by the stored type. Numbers sort numerically in `order_by` on a property that is not `id`,
  and a mix of types sorts by agtype's order, not by text.
- **A unique `equality` index** is as strict as agtype's equality: `1` and `1.0` are one value. One
  that cannot move for that reason stays as it was, as above.
- **An upgrade rebuilds** every `equality` index once, concurrently, under its name, one at a time: as
  long as an index build of that size, with the old and the new index both present meanwhile; writes go
  on.
- **`>=` is refused in Cypher on a tenant that has an index on a property, today.** Before this change
  it was answered, by a scan, and now it is refused with what to write instead; it is never answered
  with fewer rows. The guard goes with the bug: it turns itself off on an AGE with the fix, and the
  code and its notes can be removed when the AGE graphos supports has it. Direct Cypher on the database
  is outside it.
- **Compatibility.** The schema, its file and the client are unchanged. A server before this change
  reading a tenant of this one builds its indexes on the text form where they are missing.
- **Documentation and client:** as listed in the decision. The UI does not show declared indexes and
  changes nothing.

## Open questions

None. The questions the report left open are decided above: whether a declared index serves Cypher
(yes), whether the unique id index is replaced (no), a second kind or a setting (neither), what a
row limit does (an outer `LIMIT n + 1` on the `cypher()` call, which stops early when an ordered index
serves the query), statistics (analyzed once after a build), the `>=` bug (a console guard decided per
request from the catalogue, off on a fixed AGE), and how an index is dropped (the schema lets go, then
`DROP INDEX`).

## Acceptance

- **Unit tests** (`tests/test_declared.py`, `tests/test_scan_nodes_where.py`, `tests/test_console.py`):
  an `equality` index definition is the Cypher expression per property, a `trigram` one the text
  form; a filter fragment reads a property as Cypher does and its values are JSON text cast to agtype
  (a string in quotes), lists as `text[]` cast to `agtype[]`; the scanner finds `>=` and a `<=` without a
  property on its left, and nothing in strings, comments or quoted names, nor for `>`, `<`, `<>` or
  `n.p <= v`; the catalogue check answers yes for strategy 5, no for 4, and yes when it cannot be
  read; the console refuses a bound only while the bug is present and the catalogue lists an index of
  the tenant, naming it, reads the catalogue only when a query has a bound, remembers the answer per
  tenant until it expires, and reads "cannot tell" as yes; the dollar tag is the same for the same text
  and never one the text holds.
- **Database tests** (`tests/test_cypher_indexes_db.py`, `@requires_db`, neutral names): a registration
  builds each index valid on the Cypher expression, leaves `<Label>_id_unique` as it is, analyzes the
  table, and a second registration builds nothing and runs no `ANALYZE`; `EXPLAIN` of the filter and
  the sort key as `nodes:scan` compiles them, and of the console's statement for `WHERE`, `IN`,
  `ORDER BY … LIMIT` and a keyset page, shows the declared index and no sort, and the same queries
  return the same rows without the indexes; a map match stays on the GIN index; REST filters match the
  stored type (number against string, boolean against string, `exists`, `not exists`, `!=`, `in`); an
  index on the text form, default-named and chosen-named, unique included, is rebuilt in place under
  its name, once; a rebuild that stopped after dropping the old index is finished; a unique index
  that cannot be rebuilt stays and registers; a unique index still refuses a duplicate with 409 and
  allows another type; the schema file builds the same indexes in another tenant; an index that is
  only dropped is built again at the next start and one removed by `force_shrink` and then dropped is
  not; an invalid
  build is redone; the `>=` check agrees with what an index scan does (rows lost exactly when the
  check says so), which fails the day AGE's behaviour and the check part ways; the console refuses
  `>=` and `30 <= n.x` on a tenant with a declared index while the bug is present, names the index,
  allows `>`, `=`, `<=` and the rewrites it suggests, does not touch the other tenant, allows the
  query again when the index is gone, and counts one made by hand.
- **Existing tests** that read the text form (`test_declared_db.py` plans) read the new form.
- **Documentation:** usage.md, features.md, concept.md, apache-age.md, the client README and
  `CHANGELOG.md`, as in the decision.
- **Repository checks** (`version.mjs --check`, `diagrams.mjs --check`, `api_docs_assets.py --check`),
  ruff, mypy, the unit and database suites, and the UI checks stay green.
