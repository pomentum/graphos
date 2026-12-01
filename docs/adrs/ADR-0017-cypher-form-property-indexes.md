# ADR-0017: Declared property indexes for Cypher

- **Status:** Accepted (2026-12-01), revised (2026-12-01): the `>=` bound, found by testing before
  anything shipped
- **Scope:** `property_indexes` of a tenant's registration (`contracts/tenants.py`, `declared.py`,
  `bootstrap.py`), the schema file's version (`schema_document.py`); the guides and the client's
  docstring, and one console guard (`console.py`, `api/cypher.py`). Not the REST reads or the
  writes.
- **Related:** [ADR-0006](ADR-0006-console-on-by-default.md) (the Cypher console),
  [concept.md §2.3](../guide/concept.md#23-indexes-created-at-registration) (indexes created at
  registration), [apache-age.md](../guide/apache-age.md) (§4, Index strategy: the two access paths and
  which index Cypher uses), [usage.md, property indexes](../guide/usage.md); upstream:
  apache/age#2587 and #2577 (`>=` on a btree), #2582 (`IN $param`), #2348 and #1000 (indexes
  not used by Cypher property filters)

## Context

A tenant declares the properties it wants indexed in `property_indexes`. graphos builds each one
on the expression its own reads use, `((properties::text)::jsonb ->> '<property>')`, so the
`where` filters of `nodes:scan` and the other REST reads use it (usage guide, features guide).

Cypher does not. AGE compiles a property access in a Cypher query, `n.ref` in a `WHERE` or an
`ORDER BY`, to a different expression:

```
agtype_access_operator(VARIADIC ARRAY[properties, '"ref"'::agtype])
```

No index graphos builds is on that expression, so no declared index, and not the unique id index
either (`properties->'"id"'`, which the `ON CONFLICT` of every node write needs), serves a Cypher
`WHERE` or `ORDER BY`. Only a property map match, `MATCH (n:Label {id: $x})`, is served, by the
GIN index on `properties` (it compiles to `properties @> '{"id": …}'`; apache-age.md says so for
the id index). Everything graphos itself runs is SQL (the console is the only place that sends Cypher to the
database, ADR-0006), so none of its own reads are affected.

A consumer that queries a tenant through the console, or reads the database with Cypher, reported
the consequence: a keyset page ordered by a property, with a row limit, was a sequential scan and
a sort of the whole label table, and a btree on the compiled expression made the query six to ten
times faster in their test. The documentation does not say that a declared index is not used by
Cypher, so the declaration reads as a promise it does not keep for that path.

What is known, and measured (see Evidence):

- A btree on the compiled expression is used by Cypher for `=`, `IN` with a list written in the
  query, `>`, `<`, `<=`, `IS NOT NULL` and `ORDER BY … LIMIT`, alone or over several properties,
  and the row limit stops early. **Not correctly for `>=`:** AGE 1.6.0 and 1.8.0 register `>=`
  under the btree strategy number PostgreSQL reads as `>` (apache/age#2587, fixed on AGE master
  by #2577, in no release), so a scan that starts at a `>=` bound skips the rows equal to it:
  silently fewer rows, not a slow query. The database graphos pins has the bug, and graphos's
  own notes already say never to send `>=` to an agtype btree (its keyset cursors do not).
- Reported upstream and not measured here: a list given as a parameter (`n.p IN $ids`) is not
  served by the index, while the same list written into the query is (apache/age#2582).
- It is not used for `STARTS WITH`, and it does not change a `{id: x}` map match, which stays on
  the GIN index.
- It costs index space and insert time on every label it is built on. graphos's own reads gain
  nothing from it.
- A new expression index has no statistics until the table is analyzed, and graphos only analyzes
  tables it never analyzed.
- A registration accepts no SQL (since 0.6.0): graphos writes the DDL from a declaration. An index
  made by hand is in Postgres but not in the schema, so it is not rebuilt by a restore or an
  import of the schema file.

## Decision

**A declared property index gets a third kind, `cypher`.** Nothing is built unless it is declared,
and the indexes graphos creates itself do not change.

- **What it is.** `{"label": "Document", "properties": ["ref"], "kind": "cypher"}` is a btree on
  `agtype_access_operator(VARIADIC ARRAY[properties, '"ref"'::agtype])`, one expression per
  property, in the order given:

  ```sql
  CREATE INDEX CONCURRENTLY "Document_ref_cypher_idx" ON "<tenant>"."Document"
    USING btree (agtype_access_operator(VARIADIC ARRAY[properties, '"ref"'::agtype]));
  ```

  It serves the Cypher the console and any direct Cypher run: `WHERE n.ref = …`, `IN`, `<`, `>`,
  `IS NOT NULL`, and `ORDER BY n.ref [, n.other] LIMIT n`, in the order of the index. To also serve
  `nodes:scan` filters on the same property, declare the `equality` index too; they are two
  entries, two indexes.
- **Shape.** `properties` has 1 to 4 names, as for `equality`. `unique` is refused with 422:
  uniqueness is enforced by an `equality` index, which stays the way to declare it. `name`,
  validation of the label and of the property names, and the 63-character rule work as for the
  other kinds. The default name is `<Label>_<properties>_cypher_idx` (`_KIND_SUFFIX` gets
  `"cypher": "cypher"`).
- **The id.** `{"label": "Document", "properties": ["id"], "kind": "cypher"}` gives Cypher
  `ORDER BY n.id` and `WHERE n.id = …`. `<Label>_id_unique` is not touched and not replaced: the
  `ON CONFLICT ((properties->'"id"'))` arbiter of every node write and the SQL id reads need it
  in that form.
- **Build.** Through the path every declared index takes (`_ensure_property_indexes`,
  `_ensure_index_concurrently`): `CREATE INDEX CONCURRENTLY`, writes go on, an interrupted build
  is dropped and redone, the same 422 if a value is too long for a btree (for this kind the
  message does not suggest `trigram`). `_ensure_index_concurrently` returns whether it built the
  index.
- **Statistics.** When a registration built at least one `cypher` index, graphos runs `ANALYZE`
  once on each label table that got one, after the build. An expression index has no statistics
  before that, and bootstrap's own analyze only takes tables that were never analyzed. A
  registration that builds nothing runs no `ANALYZE`.
- **Where it shows.** `describe_index` renders it `Document(ref) cypher`, so the dry run, the
  change feed (`property_indexes` added or removed), the drift lines of `ensure_tenant` and the
  registration response show it with no other change. A property rename carries it like any other
  declared index (the new index is built, the old one dropped).
- **The schema file** (`GET /v1/tenants/{name}/spec`, which is also a registration body for
  `POST /v1/tenants`). An export that
  holds a `cypher` index has `_export.version` 5; every other export keeps the version it has. A
  server that reads up to version 4 refuses the file with the version message it already has
  (`check_header`), instead of a 422 on an unknown kind.
- **What a schema cannot declare.** A `cypher` declaration is a plain btree, ascending, on one to
  four vertex-label properties, each the compiled expression of one property. Not declarable,
  so only made by hand: an index on an **edge type** (a relationship property, `WHERE
  r.weight > 3`), a unique one (uniqueness is an `equality` index's job), a partial one
  (`WHERE`), a descending or mixed-order one or one with `NULLS FIRST` (a plain index also
  serves `ORDER BY … DESC` backwards, but not `a ASC, b DESC`), a covering one (`INCLUDE`), one of
  another kind (hash, GIN, BRIN), one on a nested path (`n.address.city`) or on a function of a
  property, one mixing the two forms of a property in its columns (declare two), and one over
  more than four properties. Such an index is reported as one a schema cannot declare, with the
  reason (`schema_document.hand_made_indexes`), and the `>=` guard counts it. Indexes on edge
  types are the likeliest need; they would be a change to `property_indexes` (an `edge_type`
  beside `label`) and get their own ADR.
- **Removing one.** As for every declared index, graphos never drops it (a rename's old index is
  the one exception, as today), and a merge never removes an entry from the stored spec. To drop
  one: register the whole schema without it with `?force_shrink=true`, which replaces the
  stored spec, **then** `DROP INDEX CONCURRENTLY "<tenant>"."<name>"` in the database. An
  index that is only dropped is built again, because its entry is still in the stored spec,
  which every start and every registration re-applies. One made by hand, and not adopted, is
  only dropped. There is no endpoint that drops an index; one would be a new public surface
  and gets its own ADR if wanted.
- **The `>=` bound.** On a database whose AGE has the bug above, the console refuses a query on a
  tenant that has an index on the compiled expression when it contains `>=`, or `<=` with anything but a
  property access on its left (`30 <= n.age` is `n.age >= 30` to the planner; `n.age <= 30` is
  fine): 400, saying to write `>` and `=` (`n.age > 30 OR n.age = 30`) or the property on the
  left. Outside strings, comments and quoted names (`ge_bound_operators`, the console's own
  tokens). Whether the database has the bug is read once, at the console's start, from
  `pg_amop`: the strategy of `>=` in `agtype_ops_btree` is not 4 (`age_loses_ge_rows`); when the
  catalogue cannot be read as expected the answer is "has the bug". On an AGE with the fix the
  guard is off by itself. "Has an index" is a declared `cypher` index, or any index of the
  tenant's tables whose definition holds `agtype_access_operator`, **made by hand too** (the
  report this answers made one by hand): read from the catalogue only when a query has a bound
  to judge, through the API's pool, and remembered per tenant for 30 s
  (`COMPILED_INDEX_CACHE_S`), so a hand-made index is found within that time; when the catalogue
  cannot be read the answer is yes. A tenant with no such index is not guarded: no btree on the
  compiled expression exists to lose rows. What graphos cannot guard is Cypher run directly on
  the database, which the documentation warns about; graphos's REST reads never send `>=` to an
  agtype btree.
- **Said when it is declared.** A dry run of a registration that adds a `cypher` index, for a new
  tenant or an existing one, puts a line in its `warnings` on a database with the bug: the console
  will refuse `>=` on this tenant, write `>` and `=` (`schema_document.warnings`). A registration
  that adds none, or that repeats one already declared, says nothing.
- **Said when it is not declared (an index made by hand).** A tenant's schema is what makes its
  behaviour, so an index of its tables on the compiled expression that the schema does not
  declare is reported, never adopted silently. In the dry run of a merge, `drift.not_declared.
  property_indexes` lists it as `Doc(ref) cypher (made by hand: index by_hand)`, and a `warnings`
  line gives the declaration that adopts it, `{"label": "Doc", "properties": ["ref"],
  "kind": "cypher", "name": "by_hand"}`, with the reasons (not in the schema file, not
  rebuilt by a restore, and on a database with the bug the console refuses `>=` because of it).
  It is read from the tenant's own tables only (`pg_index`, by schema), as a btree whose
  columns are the compiled expression (`declared.adopt_declaration`); a replace reports none,
  because it drops nothing from the database; `ensure_tenant` shows the line as information,
  like any `not_declared` item, and `on_drift="fail"` is not affected. **Adopting** is declaring
  it under its own `name`: an index of that name that exists is kept as it is, so nothing is
  built twice, and from then on it is in the schema file. The console's 400 names the
  indexes it found. graphos does not write a found index into a schema by itself: the report
  says, the owner declares, as with every other drift (ADR-0013).
- **No default.** graphos builds no `cypher` index on its own, not on `id` and not on any
  declared `equality` property. The documentation says which path each index serves, and
  recommends declaring one per Cypher-ordered or Cypher-filtered property, measured.
- **Documentation, in the same change:** usage.md (the kind's row, the sentence that says an
  `equality` index serves the REST reads and not Cypher, and the schema file's versions, where
  5 is the one that carries a `cypher` index, and the `>=` refusal), features.md, concept.md
  (§2.3, the console's section), apache-age.md (the compiled expression, next to the two access
  paths, and the `>=` bug it meets), CHANGELOG, and the client's `ensure_tenant` /
  `register_tenant` docstrings and README. The client's models need no change: a property
  index is a mapping there.

## Decision options

- **A. An opt-in kind `cypher` (chosen).** It says what the index serves, as `equality` and
  `trigram` do. It adds no field, keeps every existing registration as it is, shows in the
  existing descriptions, and costs only what is declared.
- **B. Build the Cypher form beside every declared `equality` index.** Rejected: every tenant pays
  the space and insert cost (measured below) for an index only Cypher readers use, and graphos's
  own reads, which most tenants only use, gain nothing.
- **C. A flag on an `equality` entry (`"cypher": true`).** Rejected: one entry would make two
  indexes, one unique and one not, and the two forms cannot be declared over different properties.
  A kind keeps one entry, one index.
- **D. Move graphos's reads to the compiled expression and keep one index.** Rejected: its reads
  are SQL on `->>` jsonb text on purpose (typed comparison, trigram, the planner settings in
  concept.md §3), the `ON CONFLICT` arbiter of the writes needs `properties->'"id"'`, and a
  change of every read's semantics is far larger than the problem.
- **E. Build a `cypher` index on `id` for every label.** Rejected: it adds an index to every label
  of every tenant to serve Cypher readers that order or filter by id, who can declare it.
- **F. Only document that declared indexes are not used by Cypher.** Rejected as the whole answer
  (the sentence is part of this change): the consumer would still have only a hand-made index
  that the schema does not know and a restore does not rebuild.
- **G. Accept an expression or SQL in the registration.** Rejected: SQL stopped being accepted in
  0.6.0 for the reasons the guides give.
- **H. Replace the id index's expression by the compiled one.** Rejected, see "The id": the
  writes and reads that need `properties->'"id"'` would stop using it.
- **I. Refuse to build a `cypher` index while AGE has the `>=` bug.** Rejected: no AGE release
  has the fix, so the kind would not exist for anyone; the bug is in `>=` only.
- **J. Only document `>=`.** Rejected: a documented hazard still answers with silently fewer
  rows, which is worse than a slow query, and graphos already designs around the bug
  elsewhere (its keyset cursors never send `>=`).
- **K. Refuse `>=` on every tenant.** Rejected: without a `cypher` index nothing can lose rows,
  and `>=` is common in Cypher.
- **L. Rewrite `>=` into `> OR =` in the console.** Rejected: the console runs the caller's text
  as written (ADR-0006) and a rewrite of an expression it only tokenizes would be a parser.
- **M. Count only declared indexes in the guard.** Rejected: an index made by hand (the report
  this answers made one) would silently return fewer rows on `>=`.
- **N. Adopt a found index into the schema automatically.** Rejected: graphos reports drift and
  does not rewrite a tenant's schema from what it finds (ADR-0013); declaring it is one line.

## Evidence

On the pinned database image (PostgreSQL 18, AGE 1.8.0), synthetic data, one machine, labels built
the way a registration builds them (GIN on `properties`, unique id index, a declared `equality`
index). Plans from `EXPLAIN (ANALYZE)` of `cypher(...)` calls.

| Query | Without a `cypher` index | With one |
|---|---|---|
| `ORDER BY n.id LIMIT 101`, 30,000 vertices | sequential scan and sort, 20 ms, 371 buffers | ordered index scan, no sort, 0.06 ms, 4 buffers |
| the same, as the console runs it (outer `LIMIT 101`, prepared, custom plan) | scan and sort, 14 ms | index scan, 0.05 ms |
| `WHERE n.id = 'x'`, 30,000 | sequential scan, 7.9 ms | index scan, 0.05 ms |
| `WHERE n.ref = 'r42'` (10 rows of 30,000), declared `equality` index present | sequential scan, 7.8 ms | index scan, 0.13 ms |
| the same filter as `nodes:scan` runs it (`->>` form) | declared `equality` index, 0.06 ms | not needed |
| `n.ref IN […]`; `n.ref IS NOT NULL ORDER BY n.ref LIMIT 101` | not measured | index scan, 0.12 and 0.13 ms |
| `n.ref STARTS WITH 'r4'` | not measured | sequential scan, 8.8 ms: not served |
| `n.n > 99000` over a number property, 100,000 | not measured | index scan; 1,000 rows, in numeric order |
| keyset page `n.ref = 'r0042' AND n.id > cursor ORDER BY n.ref, n.id LIMIT 101`, 100,000, two-property index | not measured | index scan, no sort, 0.17 ms |
| `MATCH (n:Doc {id: 'x'})` | GIN, 0.3 ms | GIN, 0.2 ms: unchanged |

- **`>=` through the index, measured on the pinned release image** (5,000 vertices, 100 values,
  50 rows each; sequential scan against index scan): `n.n >= 50` 2,500 rows against 2,450, and
  `n.s >= 's050'` 2,500 against 2,450; `>`, `<`, `<=` and `=` return the same rows both ways.
  The plan shows the index serving the `>=`. A closed range `>= a AND <= b` loses its lower
  bound (apache/age#2587). In that database `agtype_ops_btree` has `>=` at strategy 5.

- **Write and space cost.** 200,000 rows inserted into a label with GIN, unique id, a declared
  property, `community_id` and the `name` trigram, against the same plus two `cypher` indexes
  (`id`, one property): 5.1 s and 5.0 s, against 7.6 s and 5.3 s, so +7% to +49% across two runs
  (noisy); the indexes grew from 55 MB to 73 MB (+33%). At 1.1 million rows, below, +35% to +62%.
- **At volume** (1,100,000 vertices in one label, the same indexes, 1 GB of shared buffers, a warm
  cache, rows written by SQL as graphos writes them, idle, no concurrent writers):
  `ORDER BY n.id LIMIT 101` 211 ms (parallel scan and sort) against 0.05 ms; `n.ref = 'r42'`
  (55 rows) 124 ms against 0.16 ms; `n.id = 'x'` 134 ms against 0.02 ms; a `{id: x}` map match
  on the GIN index 1.3 ms and 2.5 ms (not the new index; both small); a keyset page 0.15 ms
  (a bitmap scan and a sort of 50 rows). Four `CREATE INDEX CONCURRENTLY` took 0.8 to 1.8 s each
  and the `ANALYZE` after them 0.4 s; the four indexes are 33 to 52 MB each (171 MB) beside
  260 MB of existing ones. Inserting 100,000 rows took 2.1 s and 2.2 s with the built-in
  indexes and 2.9 s and 3.4 s with two `cypher` indexes added (+35% to +62%). `n.n >= 500` returned
  550,000 rows by sequential scan and 548,900 by index scan: the 1,100 rows equal to the bound
  were lost; `>` returned 548,900 both ways.
- **Statistics.** A `cypher` index built on an analyzed table has 0 rows in `pg_stats` until the
  table is analyzed, 3 for three indexes after. Before it, the planner used the indexes for
  selective filters and ordered limits with its default estimates, but had no distribution to tell
  a selective filter from an unselective one.
- **A plan that got worse.** The consumer also reported one query, which first collects a list of
  ids and then matches each by `{id: …}`, that went from 7 ms to 66 to 89 ms after their index
  existed. This was not reproduced with a single `{id: x}` match (above). It is why the kind is
  opt-in, why the documentation tells a consumer to measure both kinds of query, and why the
  acceptance below includes a map match with the index present.

## Consequences

- **Better:** a consumer that orders or filters in Cypher can declare an index that its queries
  use, in the schema, rebuilt by a restore and by an import of the schema file, and visible in
  the dry run and the change feed. The documentation now says which index serves which path.
- **Worse:** a `cypher` index costs space and insert time on its label, and can change the plan of
  a Cypher query that did not need it; the consumer declares it per property and measures. A value
  too long for a btree refuses the build (422), as for `equality`.
- **Nothing changes by itself.** An existing tenant gets no index until its registration declares
  one. A tenant that does registers as before (`CONCURRENTLY`, writes go on); on a large label the
  build takes as long as an `equality` index of the same size, and the `ANALYZE` after it reads a
  sample, not the table.
- **`>=` is refused on a tenant with an index on the compiled expression, today.** A Cypher query
  that wrote `>=` on such a tenant, declared or made by hand, gets a 400 that says what to write
  instead, and no wrong answer. The guard goes with the bug: it turns itself off on an AGE with
  the fix, and the code and its notes can be removed when the AGE graphos supports has it.
  Direct Cypher on the database is outside it.
- **Compatibility.** A server before this change refuses the entry (422, an unknown `kind`), and a
  schema file that holds one has version 5. A client registering a `cypher` index against an older
  server gets that refusal; there is no client method to add.
- **Documentation and client:** as listed in the decision. The UI does not show declared indexes
  and changes nothing.

## Open questions

None. The questions the report left open are decided above: replacing the unique id index (no, it
stays and a `cypher` one is added), a default for every label (no), one entry or two for a
property used by both paths (two), statistics (analyzed once after a build), a unique `cypher`
index (no), how a row limit applies (an outer `LIMIT n + 1` on the `cypher()` call, which stops
early when an ordered index serves the query, measured above), the `>=` bug (a console guard on
tenants with a `cypher` index, read from the catalogue at start, off on a fixed AGE).

## Acceptance

- **Unit tests** (`tests/test_declared.py` and a schema-document test): the kind is accepted with
  1 to 4 properties; `unique` and more than 4 or no property are refused with 422;
  `index_definition` is the `USING btree (agtype_access_operator(VARIADIC ARRAY[properties,
  '"a"'::agtype]), …)` text for one and for several properties; `index_name` is
  `<Label>_<properties>_cypher_idx`, shortened with the digest when over 63 characters;
  `describe_index` is `Document(ref) cypher`; an export has version 5 with a `cypher` index and
  the version it had without; `check_header` refuses it on a server that reads up to version 4
  (a test with the constant lowered); a property rename rewrites the entry.
- **Database tests** (`tests/test_cypher_indexes_db.py`, `@requires_db`, neutral names): a
  registration builds the index, valid, with the definition above (`pg_get_indexdef`); it is
  built once and a second registration builds nothing and runs no `ANALYZE`; `pg_stats` has a row
  for the expression after the build; `EXPLAIN` of the console's statement for `ORDER BY n.p
  LIMIT 101`, `WHERE n.p = …` and the two-property keyset page shows an index scan, and the same
  queries return the same rows without the index; `MATCH (n:L {id: …})` still uses the GIN index
  with the index present; the `equality` and the `cypher` index on one property both exist; an
  interrupted (invalid) build is redone; a value too long for a btree gives 422 without a
  `trigram` suggestion; a dry run lists `Document(ref) cypher` under `property_indexes`.
- **The `>=` guard** (`tests/test_console.py`, `tests/test_cypher_indexes_db.py`): the scanner finds
  `>=` and a `<=` without a property on its left, and nothing in strings, comments or quoted
  names, and nothing for `>`, `<`, `<>` or `n.p <= v`; the catalogue check answers yes for
  strategy 5, no for 4, and yes when it cannot be read; the console refuses on a tenant with a
  `cypher` index, or one found in the catalogue, while the bug is present and lets through the
  same query for a tenant without one, with the fix, or written with `>` and `=`; the catalogue is
  read only when a query has a bound, is remembered per tenant and expires, and is read as "yes"
  when it fails, and names the indexes it found; a database test that an index made by hand is
  refused once found, belongs to its own tenant only, and is adopted by declaring it under its
  name without a second index; a database test that a dry run reports it under
  `drift.not_declared`, with the declaration in a warning, not for another tenant, not for a
  replace, and not once declared; unit tests that a definition is read back as the declaration
  that adopts it, and other indexes are not; a database
  test that a dry run warns when it declares a `cypher` index on a database with the bug, for a
  new and for an existing tenant, and not otherwise; and a database test that the check agrees with
  what an index scan does (rows lost exactly when the check says so), which fails the day AGE's
  behaviour and the check part ways, and that the rewrites it suggests are right through the
  index.
- **Client:** a test that `register_tenant` sends the entry as given (the drift lines come from
  the server's dry run, so the client needs no code for them).
- **Documentation:** usage.md, features.md, concept.md, apache-age.md, the client's docstrings and
  README, and `CHANGELOG.md` (`Added`, and a `Docs` line for the sentence that an `equality`
  index does not serve Cypher), as in the decision.
- **Repository checks** (`version.mjs --check`, `diagrams.mjs --check`, `api_docs_assets.py
  --check`), ruff, mypy, the unit and database suites, and the UI checks stay green.
