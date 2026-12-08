"""Registry-bound mappings (mappings/record.py): one format with the owner sources, the backend's fingerprints computed
the same way here, and applicability that never follows a series' name across a changed definition or basis."""
import pytest

from kpi_extractor.mappings.fingerprint import jsonb_text, mapping_id_of
from kpi_extractor.mappings.record import MappingError, MappingRecord, from_owner_line, source_of
from kpi_extractor.owner.sources import LineMapping, OwnerSources, TableSource, XbrlSource
from kpi_extractor.registry.view import RegistryView
from tests.mappings.helpers import DELL, DELL_SPEC, PREFIXES, basis, definition
from tests.owner.mappings import owner_mappings

# Computed by PostgreSQL's registry.mapping_id_of on the local test template (2026-12-05) for these exact sections.
XBRL_SECTION = {"company_id": "co_goog", "metric_key": "google_spd:revenue", "group_key": "revenue_by_type",
                "kpi_key": "google_subscriptions_platforms_devices", "definition_ref": "def:x:1", "basis_ref": "basis:x:1",
                "source_kind": "xbrl",
                "locator": {"kind": "xbrl", "concepts": ["RevenueFromContractWithCustomerExcludingAssessedTax"],
                            "members": {"ProductOrServiceAxis": "SubscriptionsPlatformsAndDevicesRevenueMember",
                                        "StatementBusinessSegmentsAxis": "GoogleServicesMember"},
                            "ignore": [], "sign": 1, "instant": False, "side": "report",
                            "concept": "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"},
                "filing_types": ["10-Q", "10-K"], "period_semantics": "year", "unit": "USD", "version": 1, "evidence_ids": []}


def test_the_fingerprint_is_the_backends():
    assert mapping_id_of(XBRL_SECTION) == "map_82a2a713920161b05f73bc4e9c37fcbc"
    # Evidence never changes the fingerprint; what decides the place, the scope or the identity always does.
    assert mapping_id_of({**XBRL_SECTION, "evidence_ids": ["dev_1"]}) == mapping_id_of(XBRL_SECTION)
    for change in ({"definition_ref": "def:x:2"}, {"basis_ref": "basis:x:2"}, {"effective_from": {"fiscal_year": "2024", "fiscal_period": "FY"}},
                   {"locator": {**XBRL_SECTION["locator"], "sign": -1}}, {"version": 2}, {"unit": "EUR"}):
        assert mapping_id_of({**XBRL_SECTION, **change}) != mapping_id_of(XBRL_SECTION), change


def test_jsonb_text_prints_as_postgresql_does():
    assert jsonb_text({"bb": 1, "a": [1.0, None, True], "c": "é"}) == '{"a": [1.0, null, true], "c": "é", "bb": 1}'
    assert jsonb_text(1e-05) == "0.00001"


def test_owner_lines_convert_with_their_phase2_fingerprint_and_read_the_same_place():
    expected = {m["line"]: m["mapping_ref"] for m in owner_mappings(DELL, {"version": 2, "sources": DELL_SPEC})}
    sources = OwnerSources.model_validate(DELL_SPEC)
    converted = 0
    for key, line in sources.lines.items():
        group, kpi = key.split(".")
        records, skipped = from_owner_line(DELL, key, line, metric_key=key, definition_ref=definition(DELL, group, kpi),
                                           basis_ref=basis(DELL, group), spec_version=2, stored_line=DELL_SPEC["lines"][key],
                                           currency="USD", prefixes=PREFIXES)
        assert not skipped, skipped
        for record in records:
            converted += 1
            assert record.owner_mapping_ref == expected[key]           # the backend's owner_mapping_ref, kept
            original = getattr(line, record.side)
            assert record.owner_source() == original                   # one format: the same owner source
            assert record.section()["locator"]["kind"] == original.kind
        if line.hand:
            assert records == []                                       # a hand-read line has nothing to map
    assert converted == sum((l.release is not None) + (l.report is not None) for l in sources.lines.values())


def test_a_concept_without_a_known_namespace_is_not_guessed():
    line = LineMapping(report=XbrlSource(concepts=["Revenues"]))
    records, skipped = from_owner_line(DELL, "segments.x", line, metric_key="x", definition_ref="d", basis_ref="b")
    assert records == [] and "namespace" in skipped[0]


def test_a_locator_that_is_no_owner_source_is_refused():
    with pytest.raises(MappingError):
        source_of({"kind": "python", "code": "print(1)"})
    with pytest.raises(MappingError):
        source_of({"kind": "table", "anchor": "x", "row": "y", "eval": "1+1"})   # extra fields are refused too


def _view(link_definition="def:c:g:k:1", link_basis="basis:c:g:1", definitions=(), state="test_active", metric="met_a"):
    record = MappingRecord("c", "g.k", "g", "k", "def:c:g:k:1", "basis:c:g:1", "table",
                           {**TableSource(anchor="Segments", row="Cloud", scale=1e6).model_dump(mode="json"),
                            "side": "release", "row_label": "Cloud"}, ("8-K",), "quarter", "USD", 6, state=state, metric_id="met_a")
    view = RegistryView("c", links=[{"group_key": "g", "kpi_key": "k", "metric_id": metric, "definition_ref": link_definition,
                                     "basis_ref": link_basis, "status": "established"}],
                        definitions=list(definitions), mappings=[record.view_item()])
    return view, view.mappings[0]


Q = {"fiscal_year": "2026", "fiscal_period": "Q3"}


def test_a_mapping_never_runs_on_across_a_changed_definition_basis_or_identity():
    view, item = _view()
    assert view.mapping_applies(item, Q) is None
    assert "definition" in _view(link_definition="def:c:g:k:2")[0].mapping_applies(item, Q)
    assert "basis" in _view(link_basis="basis:c:g:2")[0].mapping_applies(item, Q)
    # The same series name linked to another metric: the name alone never makes the mapping apply.
    assert "another metric" in _view(metric="met_b")[0].mapping_applies(item, Q)
    redefined = [{"definition_ref": "def:c:g:k:2", "metric_id": "met_a", "effective_from": {"fiscal_year": "2026", "fiscal_period": "Q3"}}]
    assert "another definition version" in _view(definitions=redefined)[0].mapping_applies(item, Q)
    assert _view(definitions=redefined)[0].mapping_applies(item, {"fiscal_year": "2026", "fiscal_period": "Q2"}) is None
    candidate_view, candidate = _view(state="candidate")
    assert "not active" in candidate_view.mapping_applies(candidate, Q)
