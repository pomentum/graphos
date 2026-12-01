"""The schema document (``graphos.schema``): built from a spec, read back as a
registration body, and what a registration would leave (no database)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from graphos import schema_document
from graphos.bootstrap import TenantSpec
from graphos.contracts.tenants import TenantSpecBody
from graphos.schema_changes import diff

NOW = datetime(2026, 10, 12, 9, 30, tzinfo=UTC)
RULE_A = {"src_has_array": "tags", "dst_value_from": "name"}
RULE_B = {"src_has_array": "topics", "dst_value_from": "name"}
INDEX = {"label": "Doc", "properties": ["kind"], "kind": "equality", "unique": False,
         "name": None}
COLUMN = {"label": "Doc", "column": "kind", "property": "kind", "type": "text"}

SPEC = TenantSpec(
    name="acme",
    vertex_labels=("Person", "Doc", "Employee"),
    edge_labels=("TAGGED", "AUTHORED"),
    property_indexes=(INDEX,),
    generated_columns=(COLUMN,),
    resolve_rules=(("TAGGED", RULE_B), ("TAGGED", RULE_A)),
    label_hierarchy=(("Employee", "Person"),),
    meta={"z": "1", "a": "2"},
    search_indexes={"names": {"labels": ["*"], "properties": ["name"],
                              "analyzer": "identifier", "language": "simple"}},
    edge_endpoints=(("AUTHORED", "Person", "Doc"), ("AUTHORED", "Employee", "Doc")),
    strict_endpoints=True,
)


def test_the_document_is_a_registration_body_and_says_what_it_is() -> None:
    doc = schema_document.document(SPEC, now=NOW)
    assert doc["_export"] == {
        "format": "graphos.schema", "version": 1, "graphos": doc["_export"]["graphos"],
        "tenant": "acme", "exported_at": "2026-10-12T09:30:00Z",
    }
    assert list(doc)[1:] == [
        "name", "vertex_labels", "edge_labels", "label_hierarchy", "edge_endpoints",
        "strict_endpoints", "search_indexes", "property_indexes", "generated_columns", "meta",
        "display",
    ]
    # Sorted, and one entry per resolve rule beside the plain names.
    assert doc["vertex_labels"] == ["Doc", "Employee", "Person"]
    assert doc["edge_labels"] == [
        "AUTHORED",
        {"name": "TAGGED", "resolve_rule": RULE_A},
        {"name": "TAGGED", "resolve_rule": RULE_B},
    ]
    assert doc["edge_endpoints"] == {"AUTHORED": [
        {"src": "Employee", "dst": "Doc"}, {"src": "Person", "dst": "Doc"},
    ]}
    assert list(doc["meta"]) == ["a", "z"]
    body = TenantSpecBody.model_validate(doc)
    assert body.strict_endpoints is True
    assert [e.resolve_rule for e in body.edge_labels if e.name == "TAGGED"] == [RULE_A, RULE_B]


def test_the_same_schema_gives_the_same_document() -> None:
    shuffled = TenantSpec(
        name="acme",
        vertex_labels=tuple(reversed(SPEC.vertex_labels)),
        edge_labels=tuple(reversed(SPEC.edge_labels)),
        property_indexes=SPEC.property_indexes,
        generated_columns=SPEC.generated_columns,
        resolve_rules=tuple(reversed(SPEC.resolve_rules)),
        label_hierarchy=SPEC.label_hierarchy,
        meta=dict(reversed(list(SPEC.meta.items()))),
        search_indexes=SPEC.search_indexes,
        edge_endpoints=tuple(reversed(SPEC.edge_endpoints)),
        strict_endpoints=True,
    )
    assert schema_document.document(shuffled, now=NOW) == schema_document.document(SPEC, now=NOW)


@pytest.mark.parametrize(
    ("header", "needle"),
    [
        ({"format": "graphos.schema", "version": 6, "graphos": "9.0.0"}, "version 6"),
        ({"format": "something.else", "version": 1}, "something.else"),
        ({"version": "1"}, "positive integer"),
        ("graphos.schema", "object"),
    ],
)
def test_a_header_from_elsewhere_or_later_is_refused(header: object, needle: str) -> None:
    with pytest.raises(ValidationError, match=needle):
        TenantSpecBody.model_validate({"_export": header, "name": "acme"})


def test_a_body_without_a_header_is_accepted() -> None:
    assert TenantSpecBody.model_validate({"name": "acme"}).name == "acme"


# ── merged: what a registration would leave ────────────────────────────────


def test_merge_adds_and_keeps() -> None:
    incoming = TenantSpec(
        name="acme", vertex_labels=("Invoice",), meta={"a": "3"},
        search_indexes={"names": {"labels": ["Doc"], "properties": ["title"],
                                  "analyzer": "identifier", "language": "simple"}},
        edge_endpoints=(("AUTHORED", "Person", "Doc"),),
    )
    after = schema_document.merged(SPEC, incoming, replace=False, endpoints_stated=True)
    assert set(after.vertex_labels) == {"Doc", "Employee", "Person", "Invoice"}
    assert after.meta == {"z": "1", "a": "3"}
    assert after.search_indexes["names"]["properties"] == ["title"]   # replaced by name
    assert set(after.edge_endpoints) == set(SPEC.edge_endpoints)      # added, never removed
    assert after.strict_endpoints is True                             # left out: as stored
    # The change feed names search indexes, so a redefinition is not listed.
    # meta keys by name: the text of one changed.
    assert diff(SPEC, after) == {
        "added": {"vertex_labels": ["Invoice"]},
        "changed": {"meta": ["a"], "search_indexes": ["names"]},   # a redefined index (ADR-0014)
    }


def test_a_null_meta_key_is_removed_by_a_merge() -> None:
    body = TenantSpecBody.model_validate({"name": "acme", "meta": {"z": None, "b": "new"}})
    assert body.meta == {"z": None, "b": "new"}
    incoming = TenantSpec(name="acme", meta={"b": "new"})
    after = schema_document.merged(
        SPEC, incoming, replace=False, endpoints_stated=False, meta_removed=("z",),
    )
    assert after.meta == {"a": "2", "b": "new"}
    assert diff(SPEC, after) == {"added": {"meta": ["b"]}, "removed": {"meta": ["z"]}}
    # Replacing keeps only the keys sent (a null one is simply left out).
    replaced = schema_document.merged(
        SPEC, incoming, replace=True, endpoints_stated=False, meta_removed=("z",),
    )
    assert replaced.meta == {"b": "new"}


def test_replace_keeps_declared_pairs_unless_stated() -> None:
    incoming = TenantSpec(name="acme", vertex_labels=("Doc",), strict_endpoints=None)
    kept = schema_document.merged(SPEC, incoming, replace=True, endpoints_stated=False)
    assert kept.vertex_labels == ("Doc",)
    assert kept.edge_endpoints == SPEC.edge_endpoints and kept.strict_endpoints is True
    dropped = schema_document.merged(SPEC, incoming, replace=True, endpoints_stated=True)
    assert dropped.edge_endpoints == ()
    removed = diff(SPEC, dropped)
    assert removed is not None
    assert set(removed["removed"]["vertex_labels"]) == {"Employee", "Person"}


def test_a_new_tenant_is_the_incoming_spec() -> None:
    after = schema_document.merged(None, SPEC, replace=False, endpoints_stated=True)
    assert after == replace(SPEC, community_algorithm="louvain")   # never left empty
    assert diff(None, after)["registered"] is True  # type: ignore[index]


def test_display_entries_are_checked() -> None:
    body = TenantSpecBody.model_validate({"name": "acme", "display": {
        "vertex": {"Person": {"color": "#5fa584", "caption": "full_name", "size_by":
                              "graphos_pagerank", "icon": "person"}, "Doc": None},
        "edge": {"AUTHORED": {"caption": "role"}},
    }})
    assert body.display.vertex["Person"] is not None
    assert body.display.vertex["Person"].color == "#5FA584"          # kept upper case
    assert body.display.vertex["Doc"] is None                         # a removal
    for bad in (
        {"vertex": {"Person": {"color": "green"}}},
        {"vertex": {"Person": {"caption": "full name"}}},
        {"vertex": {"Person": {"icon": "rocket"}}},
        {"vertex": {"person": {"color": "#5FA584"}}},
        {"vertex": {"Person": {"colour": "#5FA584"}}},
        {"edge": {"AUTHORED": {"icon": "link"}}},                     # icons are for vertices
        {"nodes": {}},
    ):
        with pytest.raises(ValidationError):
            TenantSpecBody.model_validate({"name": "acme", "display": bad})


def test_display_merges_by_entry() -> None:
    stored = TenantSpec(name="acme", vertex_labels=("Person", "Doc"), edge_labels=("AUTHORED",),
                        display={"vertex": {"Person": {"color": "#5FA584"},
                                            "Doc": {"icon": "document"}},
                                 "edge": {"AUTHORED": {"color": "#8D97AE"}}})
    incoming = TenantSpec(name="acme", display={"vertex": {"Person": {"caption": "full_name"}}})
    after = schema_document.merged(
        stored, incoming, replace=False, endpoints_stated=False,
        display_removed=(("edge", "AUTHORED"),),
    )
    assert after.display == {"vertex": {"Person": {"caption": "full_name"},
                                        "Doc": {"icon": "document"}}}
    assert diff(stored, after) == {
        "removed": {"display": ["edge:AUTHORED"]}, "changed": {"display": ["vertex:Person"]},
    }
    doc = schema_document.document(after, now=NOW)
    assert doc["display"] == {"vertex": {"Doc": {"icon": "document"},
                                         "Person": {"caption": "full_name"}}}


def test_contrast_against_the_canvases() -> None:
    assert schema_document.contrast("#000000", "#FFFFFF") == pytest.approx(21)
    # The UI's own category colours read on both canvases.
    for color in ("#C9825B", "#5FA584", "#8D97AE"):
        assert schema_document.contrast(color, "#E3E5E9") >= 1.6
        assert schema_document.contrast(color, "#26292E") >= 1.6


def test_the_community_algorithm_is_kept_unless_a_registration_sends_one() -> None:
    stored = replace(SPEC, community_algorithm="leiden")
    for shrink in (False, True):
        kept = schema_document.merged(stored, SPEC, replace=shrink, endpoints_stated=True)
        assert kept.community_algorithm == "leiden"
        sent = replace(SPEC, community_algorithm="louvain")
        assert schema_document.merged(
            stored, sent, replace=shrink, endpoints_stated=True,
        ).community_algorithm == "louvain"


def test_an_export_names_the_community_algorithm_only_when_not_the_default() -> None:
    now = datetime(2026, 10, 21, tzinfo=UTC)
    plain = schema_document.document(replace(SPEC, community_algorithm="louvain"), now=now)
    assert "community_algorithm" not in plain
    leiden = schema_document.document(replace(SPEC, community_algorithm="leiden"), now=now)
    assert leiden["community_algorithm"] == "leiden" and leiden["_export"]["version"] == 4
    body = {k: v for k, v in leiden.items() if k != "_export"}
    assert TenantSpecBody.model_validate(body).community_algorithm == "leiden"


def test_an_export_is_version_5_only_when_it_holds_a_cypher_index() -> None:
    cypher = {"label": "Doc", "properties": ["ref"], "kind": "cypher", "unique": False,
              "name": None}
    plain = schema_document.document(SPEC, now=NOW)
    assert plain["_export"]["version"] == 1
    with_cypher = schema_document.document(
        replace(SPEC, property_indexes=(INDEX, cypher)), now=NOW,
    )
    assert with_cypher["_export"]["version"] == 5  # noqa: PLR2004
    body = {k: v for k, v in with_cypher.items() if k != "_export"}
    assert [x.kind for x in TenantSpecBody.model_validate(body).property_indexes] == [
        "equality", "cypher",
    ]
    # The highest version wins when the document needs others too.
    leiden = schema_document.document(
        replace(SPEC, property_indexes=(cypher,), community_algorithm="leiden"), now=NOW,
    )
    assert leiden["_export"]["version"] == 5  # noqa: PLR2004


def test_a_server_before_version_5_refuses_the_file_by_its_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cypher = {"label": "Doc", "properties": ["ref"], "kind": "cypher", "unique": False,
              "name": None}
    doc = schema_document.document(replace(SPEC, property_indexes=(cypher,)), now=NOW)
    schema_document.check_header(doc["_export"])
    monkeypatch.setattr(schema_document, "VERSION", 4)
    with pytest.raises(ValueError, match="reads up to version 4"):
        schema_document.check_header(doc["_export"])


def test_a_cypher_index_is_added_and_removed_as_its_own_entry() -> None:
    cypher = {"label": "Doc", "properties": ["kind"], "kind": "cypher", "unique": False,
              "name": None}
    both = replace(SPEC, property_indexes=(INDEX, cypher))
    assert diff(SPEC, both)["added"]["property_indexes"] == ["Doc(kind) cypher"]
    assert diff(both, SPEC)["removed"]["property_indexes"] == ["Doc(kind) cypher"]


class _IndexRows:
    def __init__(self, rows: list[dict[str, str]]) -> None:
        self.rows = rows

    async def fetch(self, _sql: str, _tenant: str) -> list[dict[str, str]]:
        return self.rows


_FORM = "agtype_access_operator(VARIADIC ARRAY[properties, '\"ref\"'::agtype])"


def _row(table: str, name: str, columns: str = _FORM, suffix: str = "") -> dict[str, str]:
    return {
        "tbl": table, "name": name,
        "definition": f'CREATE INDEX {name} ON "acme"."{table}" USING btree ({columns}){suffix}',
    }


@pytest.mark.asyncio
async def test_an_index_made_by_hand_says_what_adopts_it_or_why_nothing_can() -> None:
    declared_one = {"label": "Doc", "properties": ["x"], "kind": "cypher", "unique": False,
                    "name": "Doc_x_cypher_idx"}
    spec = replace(SPEC, property_indexes=(INDEX, declared_one))
    pool = _IndexRows([
        _row("Doc", "by_hand"),                                    # adoptable
        _row("Doc", "Doc_x_cypher_idx"),                           # already declared: not listed
        _row("TAGGED", "on_an_edge"),                              # an edge type
        _row("Doc", "partial", suffix=" WHERE (true)"),            # not a plain btree
        _row("_ag_label_vertex", "parent"),                        # graphos's own table
    ])
    found = await schema_document.hand_made_indexes(pool, spec)  # type: ignore[arg-type]
    assert [e["name"] for e in found] == ["by_hand", "on_an_edge", "partial"]
    by_hand, on_an_edge, partial = found
    assert by_hand["declaration"] == {
        "label": "Doc", "properties": ["ref"], "kind": "cypher", "name": "by_hand",
    }
    assert "edge type" in on_an_edge["why"] and "declaration" not in on_an_edge
    assert "plain btree" in partial["why"] and "declaration" not in partial
    assert schema_document.describe_hand_made(by_hand) == (
        "Doc(ref) cypher (made by hand: index by_hand)"
    )
    assert schema_document.describe_hand_made(on_an_edge).startswith(
        "TAGGED: index on_an_edge on the Cypher form of its properties (made by hand; "
        "a schema cannot declare it: it is on an edge type"
    )
