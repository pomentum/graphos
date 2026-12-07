# Architecture decision records

An ADR records one decision about graphos: what was decided, why, what else
was considered and what it costs. [`concept.md`](../guide/concept.md) describes how
graphos works today; the ADRs say how it came to work that way.

## When to write one

Write an ADR before the code when a change:

- changes a data-model invariant
  ([services/graphos/DEVELOPMENT.md §3](../../services/graphos/DEVELOPMENT.md#3-data-model-invariants));
- adds a public surface: an endpoint family, a protocol, a client feature
  other programs rely on;
- changes the supported databases, AGE versions or deployment;
- adds a dependency with licence or security consequences;
- reverses or replaces an earlier decision.

A bug fix, a refactoring or a new endpoint in an existing family does not
need one.

## Files

- One file per decision: `ADR-NNNN-short-slug.md`, numbered in order,
  four digits. A number is never reused.
- ADRs here are public. The [privacy rules](../guide/development.md#7-privacy)
  apply: no customer names, schemas, hosts or paths, and no links to
  `docs/design/`. A draft may start in `docs/design/`; it moves here only
  once it is clean.
- An accepted ADR is not rewritten. A later decision gets a new ADR, and the
  old one's status says `Superseded by ADR-NNNN`.

## Status

| Status | Meaning |
|---|---|
| `Proposed` | Written, under discussion; nothing built on it yet |
| `Accepted` | Decided; the code follows it |
| `Rejected` | Considered and not taken; kept for the reasoning |
| `Superseded by ADR-NNNN` | Replaced by a later decision |
| `Deprecated` | No longer applies, with nothing replacing it |

Each status carries its date: `Accepted (2026-10-16)`.

## Template

```markdown
# ADR-NNNN: Title in plain words

- **Status:** Proposed (YYYY-MM-DD)
- **Scope:** what part of graphos it touches
- **Related:** concept.md sections, other ADRs, upstream issues

## Context

The problem and the constraints, with what is known for a fact.

## Decision

What graphos will do, precisely enough to build it.

## Decision options

The options considered, and why each was taken or left.

## Evidence

Measurements, reproductions, upstream behaviour the decision rests on.

## Consequences

What gets better, what gets worse, what must change with it (docs, client, UI).

## Open questions

What is not decided yet.

## Acceptance

What has to be true for the decision to count as carried out (tests, docs).
```

## Index

| ADR | Title | Status |
|---|---|---|
| [ADR-0001](ADR-0001-edge-reconciliation.md) | Edge reconciliation by difference | Accepted (2026-10-16) |
| [ADR-0002](ADR-0002-mcp-surface.md) | An MCP surface for agents, and a schema summary | Accepted (2026-10-16); its token rules superseded by ADR-0008 |
| [ADR-0003](ADR-0003-variable-length-cypher.md) | Variable-length Cypher patterns in the console | Proposed (2026-10-16) |
| [ADR-0004](ADR-0004-team-annotations.md) | Team annotations: saved views, notes and flags | Proposed (2026-10-16) |
| [ADR-0005](ADR-0005-geo-view-and-external-calls.md) | A geographic view, and no third-party calls from the UI by default | Proposed (2026-10-16), to be built only on demand |
| [ADR-0006](ADR-0006-console-on-by-default.md) | The Cypher console is on by default | Accepted (2026-10-19) |
| [ADR-0007](ADR-0007-drop-postgresql-16.md) | PostgreSQL 16 / AGE 1.6 is no longer supported | Accepted (2026-10-19); the move in the compose file superseded by ADR-0016 |
| [ADR-0008](ADR-0008-mcp-uses-the-api-tokens.md) | `/mcp` takes the tokens the REST API takes, signs its clients in, and is on by default | Accepted (2026-10-19) |
| [ADR-0009](ADR-0009-rename-and-deprecate.md) | Renaming and deprecating labels, edge types and properties | Accepted (2026-10-19) |
| [ADR-0010](ADR-0010-analysis-results-outside-properties.md) | Analysis results outside `properties` | Rejected (2026-10-21): the churn, not the storage, is the cost |
| [ADR-0011](ADR-0011-communities-from-the-previous-partition.md) | Communities computed from the previous partition (Leiden) | Accepted (2026-10-21) |
| [ADR-0012](ADR-0012-database-setup-at-start.md) | graphos-api sets its database up at start | Accepted (2026-10-29) |
| [ADR-0013](ADR-0013-schema-manager-and-drift-reports.md) | A tenant's schema manager, and drift reports | Proposed (2026-10-29), revised (2026-10-29); amended by ADR-0014 |
| [ADR-0014](ADR-0014-schema-manager-after-review.md) | The schema manager, after an independent review | Accepted (2026-10-29) |
| [ADR-0015](ADR-0015-graceful-shutdown-and-drain.md) | graphos-api drains on SIGTERM, and hands back what it could not finish | Accepted (2026-11-22) |
| [ADR-0016](ADR-0016-release-compose-without-the-postgresql-16-move.md) | The release compose file no longer moves PostgreSQL 16 | Accepted (2026-11-22) |
| [ADR-0017](ADR-0017-cypher-form-property-indexes.md) | One declared property index for REST and Cypher | Accepted (2026-12-01), revised (2026-12-01) |
| [ADR-0018](ADR-0018-sbom-and-cbom.md) | An SBOM with every published image, and a CBOM kept by a test | Accepted (2026-12-06), attaching superseded by ADR-0020 |
| [ADR-0019](ADR-0019-sso-id-tokens-and-browser-binding.md) | An ID token is not an API token, and a sign-in is finished by its own browser | Accepted (2026-12-06), its cookie superseded by ADR-0021 |
| [ADR-0020](ADR-0020-ci-attaches-release-files.md) | CI attaches the SBOMs and the CBOM to a version's release | Accepted (2026-12-07) |
| [ADR-0021](ADR-0021-sso-access-from-configuration.md) | Single sign-on access from configuration, one cookie, ending sessions | Accepted (2026-12-07) |
