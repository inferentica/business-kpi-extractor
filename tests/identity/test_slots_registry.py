"""Automated legacy continuity (Phase 3 §14.4): SlotBook continues an existing series on a registry decision, never on
stored keys alone and never by pretending to be an owner mapping. Registry answers here are SYNTHETIC."""
from __future__ import annotations

from dataclasses import replace

from kpi_extractor.ops.slots import SlotBook
from kpi_extractor.registry.view import RegistryView
from tests.ops.test_publication_v2 import COMPANY, fixture, typed

DOC = fixture("valid_table")["document_ref"]          # the reading's document (fix-ex99.htm)
OTHER_DOC = "doc_" + "1" * 64
METRIC = "met_europe"
LEGACY = {"basis_ref": "legacy:unknown", "definition_ref": "legacy:unknown"}
REL = "00000000-0000-4000-8000-00000000r001"


def served(**change) -> dict:
    """The legacy series' served Q1 (a legacy-only series: basis and definition unknown)."""
    base = {"company_id": COMPANY, "group_key": "segments", "kpi_key": "europe", "fiscal_year": "2026", "fiscal_period": "Q1",
            "head_event_id": "00000000-0000-4000-8000-0000000000b1", "head_type": "PUBLISH", "observation_id": "obs_q1",
            "value": "9900000000", "unit": "currency", "currency": "USD", "xbrl_identity": None, "mapping_refs": [], **LEGACY}
    return {**base, **change}


def row(**change) -> dict:
    base = {"group_key": "segments", "kpi_key": "europe", "fiscal_year": "2026", "fiscal_period": "Q2",
            "period_end": "2026-06-27", "unit": "currency", "currency": "USD", "value": 10240000000.0}
    return {**base, **change}


def table_record():
    """An automated table reading of the Europe row: no owner mapping_ref."""
    return replace(typed(fixture("valid_table")), mapping_ref=None)


def view(links=(), relationships=(), mappings=(), definitions=(), bases=(), entities=(), metrics=None) -> RegistryView:
    return RegistryView(COMPANY, entities=list(entities),
                        metrics=metrics if metrics is not None else [{"metric_id": METRIC, "entity_id": "ent_europe",
                                                                      "measure": "revenue"}],
                        links=list(links), relationships=list(relationships), mappings=list(mappings),
                        definitions=list(definitions), bases=list(bases))


def link(status="established", **change) -> dict:
    return {"link_id": "l1", "group_key": "segments", "kpi_key": "europe", "metric_id": METRIC, "status": status,
            "definition_ref": None, "basis_ref": None, "effective_from": None, "effective_to": None, "decided_by": "resolver:p3-1",
            **change}


def same(documents=(DOC,), **change) -> dict:
    return {"relationship_id": REL, "type": "SAME", "from_series": [{"group_key": "segments", "kpi_key": "europe"}],
            "to_series": [{"group_key": "segments", "kpi_key": "europe"}], "decided_by": "resolver:p3-1",
            "effective_from": {"fiscal_year": "2026", "fiscal_period": "Q1"}, "effective_to": None,
            "evidence_ids": ["dev_" + "a" * 64], "evidence_documents": list(documents), **change}


def book(registry: RegistryView | None, slots=None) -> SlotBook:
    answer = {"slots": slots if slots is not None else [served()], "basis_defaults": [], "owner_mappings": []}
    return SlotBook(answer, COMPANY, {COMPANY: registry} if registry is not None else None)


def test_without_a_registry_a_legacy_series_is_held_as_in_phase_2():
    decision = book(None).decide(COMPANY, row(), (table_record(),))
    assert (decision.action, decision.reason) == ("hold", "continuity_unestablished")
    assert "registry" not in decision.why


def test_known_compatible_legacy_identity_continues_on_a_relationship_covering_the_document():
    decision = book(view([link()], [same()])).decide(COMPANY, row(), (table_record(),))
    assert decision.action == "publish"
    assert decision.continuity == {"kind": "relationship", "ref": REL}
    assert (decision.basis_ref, decision.definition_ref) == ("legacy:unknown", "legacy:unknown")   # references kept


def test_known_compatible_identity_continues_on_an_active_mapping_at_the_readings_place():
    mapping = {"mapping_id": "map_europe", "metric_id": METRIC, "group_key": "segments", "kpi_key": "europe",
               "definition_ref": "legacy:unknown", "basis_ref": "legacy:unknown", "source_kind": "table",
               "locator": {"anchor": "Segment Information", "row_label": "Europe"}, "state": "active",
               "effective_from": None, "effective_to": None}
    decision = book(view([link()], mappings=[mapping])).decide(COMPANY, row(), (table_record(),))
    assert decision.continuity == {"kind": "mapping", "ref": "map_europe"}
    # The same mapping does not carry a reading read at another place: the caller's keys are no proof.
    elsewhere = {**mapping, "locator": {"anchor": "Segment Information", "row_label": "Asia"}}
    held = book(view([link()], mappings=[elsewhere])).decide(COMPANY, row(), (table_record(),))
    assert held.action == "hold" and "no active mapping applies" in held.why
    retired = {**mapping, "state": "retired"}
    assert book(view([link()], mappings=[retired])).decide(COMPANY, row(), (table_record(),)).action == "hold"


def test_stored_keys_alone_never_continue_an_established_link_without_mapping_or_covering_relationship():
    decision = book(view([link()])).decide(COMPANY, row(), (table_record(),))
    assert decision.action == "hold" and "registry identity is established, but" in decision.why
    elsewhere = book(view([link()], [same(documents=(OTHER_DOC,))])).decide(COMPANY, row(), (table_record(),))
    assert elsewhere.action == "hold"                       # the relationship's quotations cite another document
    unknown_scope = book(view([link()], [same(documents=())])).decide(COMPANY, row(), (table_record(),))
    assert unknown_scope.action == "hold"                   # a read without evidence documents continues nothing


def test_unresolved_legacy_identity_is_held():
    provisional = book(view([link("provisional")])).decide(COMPANY, row(), (table_record(),))
    assert provisional.action == "hold" and "provisional" in provisional.why
    uncertain = book(view([link()], [same(type="UNCERTAIN")])).decide(COMPANY, row(), (table_record(),))
    assert uncertain.action == "hold" and "uncertain" in uncertain.why
    legacy = book(view([link()], [same(decided_by="legacy")])).decide(COMPANY, row(), (table_record(),))
    assert legacy.action == "hold"                          # a legacy-decided relationship is re-decided before it counts
    unlinked = book(view([])).decide(COMPANY, row(), (table_record(),))
    assert unlinked.action == "hold" and "no established registry link" in unlinked.why


def test_changed_definition_is_held():
    linked = book(view([link(definition_ref="def:co_fixture:segments:europe:2")], [same()]))
    decision = linked.decide(COMPANY, row(), (table_record(),))
    assert decision.action == "hold" and "changed definition" in decision.why
    version = {"definition_ref": "def:co_fixture:segments:europe:2", "metric_id": METRIC,
               "effective_from": {"fiscal_year": "2026", "fiscal_period": "Q2"}, "effective_to": None}
    decision = book(view([link()], [same()], definitions=[version])).decide(COMPANY, row(), (table_record(),))
    assert decision.action == "hold" and "changed definition" in decision.why
    redefined = {**same(), "relationship_id": "r-redef", "type": "REDEFINED",
                 "effective_from": {"fiscal_year": "2026", "fiscal_period": "Q2"}}
    decision = book(view([link()], [redefined, same()])).decide(COMPANY, row(), (table_record(),))
    assert decision.action == "hold"


def test_changed_basis_is_held():
    decision = book(view([link(basis_ref="basis:co_fixture:segments:2")], [same()])).decide(COMPANY, row(), (table_record(),))
    assert decision.action == "hold" and "changed basis" in decision.why
    basis = {"basis_ref": "basis:co_fixture:segments:2", "group_key": "segments",
             "effective_from": {"fiscal_year": "2026", "fiscal_period": "Q2"}, "effective_to": None}
    decision = book(view([link()], [same()], bases=[basis])).decide(COMPANY, row(), (table_record(),))
    assert decision.action == "hold" and "changed basis" in decision.why


def test_an_entity_change_holds_every_measure_of_the_entity():
    entity_change = {"relationship_id": "r-ent", "type": "MERGED", "from_series": [], "to_series": [],
                     "from_entities": ["ent_europe", "ent_uk"], "to_entities": ["ent_emea"], "decided_by": "resolver:p3-1",
                     "effective_from": {"fiscal_year": "2026", "fiscal_period": "Q2"}}
    decision = book(view([link()], [same(), entity_change])).decide(COMPANY, row(), (table_record(),))
    assert decision.action == "hold" and "cross_measure" in decision.why


def test_earlier_equivalent_disclosure_joins_with_relationship_continuity():
    head = served(fiscal_period="Q2", value="10240000000", observation_id="obs_q2")
    decision = book(view([link()], [same()]), [served(), head]).decide(COMPANY, row(), (table_record(),))
    assert decision.action == "add"
    assert [continuity for _, continuity in decision.added] == [{"basis": "relationship", "ref": REL}]


def test_earlier_non_equivalent_disclosure_is_held():
    head = served(fiscal_period="Q2", value="10240000000", observation_id="obs_q2")
    other_document = book(view([link()], [same(documents=(OTHER_DOC,))]), [served(), head])
    decision = other_document.decide(COMPANY, row(), (table_record(),))
    assert (decision.action, decision.reason) == ("hold", "attachment_unestablished")
    differs = book(view([link()], [same()]), [served(), {**head, "value": "10300000000"}])
    assert differs.decide(COMPANY, row(), (table_record(),)).reason == "served_figure_differs"
    renamed_before = same(effective_from={"fiscal_year": "2026", "fiscal_period": "Q3"})   # not yet in force for Q2
    decision = book(view([link()], [renamed_before]), [served(), head]).decide(COMPANY, row(), (table_record(),))
    assert decision.action == "hold"
