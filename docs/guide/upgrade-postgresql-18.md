# Upgrading the database: PostgreSQL 16 / AGE 1.6 to PostgreSQL 18 / AGE 1.8

graphos's bundled database is now **PostgreSQL 18 with Apache AGE 1.8**. PostgreSQL 16 with AGE
1.6, which graphos 0.9 and earlier shipped, is **no longer supported**: graphos-api refuses to
start on it and names this page ([ADR-0007](../adrs/ADR-0007-drop-postgresql-16.md)). Move before,
or as, you upgrade graphos.

With Docker Compose the move takes two steps: start **graphos 0.16.0**, whose compose file moves
the data by itself on its first start, then upgrade to the current release. From 0.16.1 the
release compose file no longer carries the move ([ADR-0016](../adrs/ADR-0016-release-compose-without-the-postgresql-16-move.md)):
**do not go from PostgreSQL 16 straight to 0.16.1 or later**, or graphos starts on a new, empty
database (your data stays untouched on `graphos_data`; see [Troubleshooting](#troubleshooting)).
This page says what the move does, how long it takes, how to check it and how to go back.

- [Why move](#why-move)
- [Before you start](#before-you-start)
- [Upgrade with Docker Compose](#upgrade-with-docker-compose)
- [What happens during the first start](#what-happens-during-the-first-start)
- [Check the result](#check-the-result)
- [Going back](#going-back)
- [Clean up](#clean-up)
- [Troubleshooting](#troubleshooting)
- [A database you run yourself](#a-database-you-run-yourself)
- [Why a dump and a restore, not pg_upgrade](#why-a-dump-and-a-restore-not-pg_upgrade)

## Why move

- **AGE 1.6 is the last AGE release for PostgreSQL 16.** Its fixes land only in AGE 1.8, released
  for PostgreSQL 15 and 18 (PostgreSQL 17's latest is AGE 1.7; checked 2026-10-15).
- **AGE 1.6 carries out Cypher `SET`, `REMOVE` and `DELETE` inside a read-only transaction.**
  graphos now refuses those clauses in its console before they reach the database, but anything
  else that runs Cypher against the database stays exposed on 1.6.
- **A variable-length pattern run directly against AGE 1.6 can wedge a database process** until
  it is killed (only `SIGKILL` stops it). On AGE 1.8 the same query fails at once with an error
  and the session stays usable. See [apache-age.md](apache-age.md).
- **It is faster.** On the same graph (251,000 nodes, 940,000 edges) and the same graphos, a mix
  of 12 reads ran in 67 s instead of 85 s with one user and in 35 s instead of 57 s with five.
  Paths and aggregate queries ran 1.7–2.3× faster.

graphos's API and data do not change: the same tenants, users, grants, saved queries, change
feed, revisions and sessions, the same requests and answers. (What else the release that brings
the move changes is in the [changelog](../../CHANGELOG.md).)

## Before you start

- **Back up.** The move leaves the PostgreSQL 16 volume `graphos_data` as it was, but take your
  usual backup anyway (a snapshot of the volume, or `pg_dump`).
- **Disk.** The new volume needs about the size of the restored database, which is usually
  *smaller* than today's (a restore does not carry the old database's dead rows: a 9.5 GB
  database came back as 4.3 GB). The dump in between is compressed; plan for the size of the
  database again, free, to be safe.
- **Downtime.** graphos-api is down from the start of the move until it is ready again. The move
  takes about as long as a dump and a restore of the database, plus the statistics: measured on
  a laptop, a 9.5 GB database with five tenants in about 12 minutes; a 2 GB tenant restore in
  72 s plus 36 s of statistics.
- **Secrets.** Keep `services/graphos/deploy/secrets/` as it is: the new database is created
  with the same passwords.
- **Your own compose overrides.** If you override `graphos-db` (image, volume, command), check
  them against the new file: the database runs on a new volume, `graphos_data_pg18`, and sets
  `PGDATA`. The igraph overlay (`docker-compose.igraph.yml`, `docker-compose.louvain.yml` up to 0.14.5) needs no change.

## Upgrade with Docker Compose

```bash
# 1. graphos 0.16.0, the last release whose compose file moves the data
#    (or your own copy of that release's compose file and services/graphos/deploy/)
git fetch --tags && git checkout 0.16.0

# 2. Start it: the first start moves the data
docker compose -f docker-compose.graphos.yml up -d

# 3. Follow the move
docker compose -f docker-compose.graphos.yml logs -f graphos-db-export graphos-db-import

# 4. Once the result checks out (below), the current release; --remove-orphans removes
#    the move's two finished containers, which its compose file no longer has
git checkout main
docker compose -f docker-compose.graphos.yml up -d --remove-orphans
```

Do not remove any volume before the move has finished and you have checked it. The current
release's compose file does not name `graphos_data` and `graphos_upgrade`; they stay on disk, as
they are, until you remove them ([Clean up](#clean-up)).

## What happens during the first start

This is 0.16.0's compose file (step 2 above). `docker compose up` stops the old PostgreSQL 16
`graphos-db` and then:

1. **`graphos-db`** starts PostgreSQL 18 / AGE 1.8 on the new, empty volume `graphos_data_pg18`;
   its init scripts create the extensions and graphos's roles, as for a new install.
2. **`graphos-db-export`** (one-shot, PostgreSQL 16 image, no network) starts PostgreSQL 16 on
   `graphos_data`, dumps the database to the volume `graphos_upgrade` (`pg_dump -Fc`) and stops
   it cleanly.
3. **`graphos-db-import`** (one-shot, PostgreSQL 18 image):
   - restores the dump into a database of its own;
   - points AGE's catalogue at the restored schemas (AGE records each graph by its schema's OID,
     which a restore changes);
   - adds AGE 1.8's cache-invalidation trigger to every label table (see
     [AGE 1.8's cache trigger](#age-18s-cache-trigger));
   - only then puts it in place of the new, empty `graphos` database;
   - gathers planner statistics in parallel.
4. **`graphos-api`** waits for the import to succeed, then starts as usual.

Rules that keep the move safe:

- **Every later start has nothing to do.** Both one-shots find the move made and exit at once;
  so do they on a new install.
- **A failed import changes nothing graphos uses** (its half-restored copy is dropped by the next
  try), keeps `graphos-api` from starting, and runs again from the start on the next `up`.
- **The dump is never loaded over a database graphos has used**, so data written after the move
  is never replaced by older data, even if `graphos_upgrade` is removed while `graphos_data` is
  kept.
- **`graphos_data` is only read.** It stays as it was, as the way back.

The log lines to expect:

```text
graphos-db-export: dumping the PostgreSQL 16 database for the move to PostgreSQL 18
graphos-db-export: done: 287M dumped; graphos-db-import loads it
graphos-db-import: loading the PostgreSQL 16 dump into PostgreSQL 18
graphos-db-import: gathering planner statistics
graphos-db-import: done: 5 graph(s) on PostgreSQL 18; the PostgreSQL 16 volume is kept as it was
```

## Check the result

```bash
curl -s http://127.0.0.1:8080/readyz
curl -s http://127.0.0.1:8080/v1/info
```

- `/readyz` answers `{"status": "ready", ...}` with your tenant count.
- `/v1/info` shows `postgres_version` 18.x and `age_version` 1.8.x.
- Sign in as usual: users, grants and sessions came across, and tokens issued before the move
  still verify (the signing key is in the database).
- Optionally check that no label table lacks AGE 1.8's cache trigger (the query in
  [AGE 1.8's cache trigger](#age-18s-cache-trigger) returns 0).
- Optionally compare a few counts with your own reads, or a dataset export of a tenant before and
  after.

## Going back

The compose file of the release you ran before the move (0.9 or earlier) runs on `graphos_data`,
untouched by the move:

```bash
git checkout <the release you ran before>    # its docker-compose.graphos.yml
docker compose -f docker-compose.graphos.yml up -d
```

It comes back as it was before the move: **what was written on PostgreSQL 18 since is not in
it.** To keep that, export the tenants first (`GET /v1/{tenant}/graph/snapshot`) and import them
(`POST /v1/{tenant}/graph/snapshot-import`) after going back.

## Clean up

Once you are content with the move:

```bash
docker volume rm graphos_data graphos_upgrade
```

`graphos_data` is the PostgreSQL 16 data (the way back); `graphos_upgrade` holds the dump and the
markers that say the move is done.

## Troubleshooting

| What you see | What it means | What to do |
|---|---|---|
| `graphos-api` does not start; `graphos-db-import` exited with an error | The restore failed (its log says why: often disk space) | Fix the cause and run `docker compose ... up -d` again: the import starts from the beginning |
| `graphos-db-import: graphos-db already holds graphos's data; not loading the PostgreSQL 16 dump over it` | The new database was already in use (the move was made before, or graphos ran on it) | Nothing: by design, the dump never replaces newer data |
| `graphos-db-export: the old volume holds PostgreSQL N, not 16` | `graphos_data` is not a PostgreSQL 16 volume | Nothing to move from it; check your volume names |
| `graphos-db-export: no PostgreSQL data on the old volume` | A new install, or `graphos_data` is empty | Nothing to move |
| `graphos-db` restarts with `database files are incompatible with server` | A PostgreSQL 16 volume was mounted on PostgreSQL 18 (an override that kept `graphos_data` on `graphos-db`) | Use the compose file's volumes: `graphos_data_pg18` for `graphos-db` |
| The first start is slow after the move | Planner statistics are gathered by the import; on very large databases it takes a while | Wait; later starts are quick |
| After an upgrade from PostgreSQL 16 straight to 0.16.1 or later, graphos starts with no tenants, and the admin `graphos` has its first password again | That release's compose file does not move the data: graphos started on a new, empty PostgreSQL 18 database. Your data is untouched on `graphos_data` | Stop the stack (`docker compose -f docker-compose.graphos.yml down`), remove the new volume, which holds only that empty database (`docker volume rm graphos_data_pg18`: the move refuses a database graphos has used), then follow [Upgrade with Docker Compose](#upgrade-with-docker-compose) from step 1 |

## A database you run yourself

If graphos runs against a PostgreSQL you manage (not the bundled `graphos-db`), move it the same
way by hand:

```bash
# 1. Stop graphos-api. Dump the PostgreSQL 16 database (custom format).
pg_dump -h OLD -U graphos -d graphos -Fc -f graphos.dump

# 2. On PostgreSQL 18 with AGE 1.8 (shared_preload_libraries=age,pg_stat_statements),
#    with graphos's roles created as in services/graphos/deploy/db-init/01-app-role.sh:
createdb -h NEW -U graphos graphos
pg_restore -h NEW -U graphos -d graphos --exit-on-error graphos.dump   # serial: no -j / --jobs

# 3. AGE's catalogue, AGE 1.8's cache trigger, then planner statistics
psql -h NEW -U graphos -d graphos -v ON_ERROR_STOP=1 <<'SQL'
BEGIN;
ALTER TABLE ag_catalog.ag_label DROP CONSTRAINT IF EXISTS fk_graph_oid;
UPDATE ag_catalog.ag_label l SET graph = g.namespace::oid
  FROM ag_catalog.ag_graph g WHERE l.graph = g.graphid AND g.graphid <> g.namespace::oid;
UPDATE ag_catalog.ag_graph SET graphid = namespace::oid WHERE graphid <> namespace::oid;
ALTER TABLE ag_catalog.ag_label
  ADD CONSTRAINT fk_graph_oid FOREIGN KEY (graph) REFERENCES ag_catalog.ag_graph (graphid);
COMMIT;
DO $$
DECLARE
  r RECORD;
BEGIN
  IF to_regprocedure('ag_catalog.age_invalidate_graph_cache()') IS NULL THEN
    RETURN;  -- before AGE 1.8
  END IF;
  FOR r IN
    SELECT n.nspname AS schema_name, c.relname AS table_name
      FROM ag_catalog.ag_label l
      JOIN pg_catalog.pg_class c ON c.oid = l.relation
      JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
     WHERE l.name NOT IN ('_ag_label_vertex', '_ag_label_edge')
       AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_trigger t
                        WHERE t.tgrelid = c.oid AND t.tgname = '_age_cache_invalidate')
  LOOP
    EXECUTE format(
      'CREATE TRIGGER _age_cache_invalidate '
      'AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON %I.%I '
      'FOR EACH STATEMENT EXECUTE FUNCTION ag_catalog.age_invalidate_graph_cache()',
      r.schema_name, r.table_name);
  END LOOP;
END $$;
GRANT CONNECT, CREATE ON DATABASE graphos TO graphos_app;
SQL
vacuumdb -h NEW -U graphos -d graphos --analyze-only --jobs 4

# 4. Point graphos-api at NEW (GRAPHOS_DB_HOST ...) and start it.
```

The roles must exist before step 2: the dump's objects belong to `graphos_app`, and `pg_dump` does
not carry roles. graphos-api's own set-up at start (`GRAPHOS_DB_ADMIN_USER`,
[installation §2](installation.md#the-databases-set-up)) comes too late for the restore, but with it
set, graphos-api gives the database-level grant at the end of step 3 by itself.

**AGE's catalogue.** The first part of step 3 points each graph in AGE's catalogue at its
schema's new OID; without it Cypher on the restored graphs fails ("graph with oid N does not
exist"). graphos-api also does it at start, as its own database role (in one statement, so the
catalogue's foreign key holds without being dropped), and logs the graphs it repaired; the SQL
above is for a database read by anything else first, or a role that may not update AGE's
catalogue.

**Restore serially.** Do not pass `-j` / `--jobs` to `pg_restore`: AGE's catalogue tables
`ag_graph` and `ag_label` are then restored in parallel, `ag_label` can load first, and the restore
fails (`COPY failed for table "ag_label"` … `violates foreign key constraint "fk_graph_oid"`, and
a worker dies). The same dump restores correctly without `-j` (checked on PostgreSQL 18 / AGE 1.8:
the contents matched by checksum). Only the restore must be serial: a parallel dump
(`pg_dump -Fd -j N`) is fine.

[`deploy/db-upgrade/import-pg18.sh`](../../services/graphos/deploy/db-upgrade/import-pg18.sh) is the
same procedure as 0.16.0's compose file runs it. On a managed PostgreSQL that offers AGE 1.8 on PostgreSQL 18,
the same steps apply where its tools allow them (a serial `pg_restore`, then the catalogue fix and the
trigger block);
check what it permits before moving.

### AGE 1.8's cache trigger

AGE 1.8 puts a statement-level trigger, `_age_cache_invalidate`, on every label table it creates,
so writes made in plain SQL (as graphos makes them) invalidate its in-memory graph, the one
variable-length patterns read. AGE's own upgrade script (1.7.0 to 1.8.0) adds it to the label
tables that already exist, but a restore runs no upgrade script: the tables of a 1.6 dump come
without it. The `DO` block in step 3 adds it where it is missing, the same way AGE's script does;
it can run any number of times, and does nothing before AGE 1.8.

graphos does not read that in-memory graph (its console refuses variable-length patterns and
AGE's graph functions), so a missing trigger changes nothing graphos does today; it matters to
anything else that runs such queries against the database. graphos-api also adds the trigger at
start, where missing, to the label tables of every tenant it serves; the `DO` block covers every
graph in the database, registered or not. To check a database (0 means none is missing):

```sql
SELECT count(*) FROM ag_catalog.ag_label l
  JOIN pg_class c ON c.oid = l.relation
 WHERE l.name NOT IN ('_ag_label_vertex', '_ag_label_edge')
   AND NOT EXISTS (SELECT 1 FROM pg_trigger t
                    WHERE t.tgrelid = c.oid AND t.tgname = '_age_cache_invalidate');
```

## Why a dump and a restore, not pg_upgrade

A PostgreSQL 16 data directory cannot be opened by PostgreSQL 18: each major version has its own
on-disk format. PostgreSQL's in-place tool, `pg_upgrade`, does not fit here:

- **It needs both versions' binaries and both AGE builds in one image.** The official images
  carry one each.
- **It refuses AGE's catalogue.** `ag_graph.namespace` has the type `regnamespace`, which
  `pg_upgrade` rejects. AGE's helper for that, `age_prepare_pg_upgrade()`, exists from AGE 1.8
  only, so a 1.6 database cannot be prepared.
- **Upstream has not tested it across AGE versions.**

A dump and a restore work with the official images as they are, leave the old volume untouched as
the way back, and give a compact database. Once on AGE 1.8, a later major upgrade can use
`pg_upgrade` with AGE's prepare and finish functions.
