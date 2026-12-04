"""Registry-backed derivation safeguards (Phase 3 §8.7): a share of a total (or a remainder) combines a TOTAL and a
component only when the registry relates them; same issuer, group, basis and document never do. SYNTHETIC registry."""
from __future__ import annotations

from kpi_extractor.ops.publication import PublicationRequest
from kpi_extractor.ops.slots import SlotBook
from kpi_extractor.registry.view import RegistryView
from kpi_extractor.steps import publish as step
from kpi_extractor.steps.publish_derived import DerivedReading, place_derived, registry_relation_problem
from tests.ops.test_publication_v2 import COMPANY

BASIS = "basis:co_fixture:regions:1"


def row(kpi: str, **change) -> dict:
    base = {"group_key": "regions", "kpi_key": kpi, "kpi_label": kpi.title(), "fiscal_year": "2026", "fiscal_period": "Q3",
            "period_end": "2026-09-28", "unit": "currency", "currency": "EUR", "value": 1925836000.0}
    return {**base, **change}


def item(**inputs) -> DerivedReading:
    readings = {"SHARE": step.EvidencedReading(row("china", unit="percent", value=23), (), role="supporting"),
                "TOTAL": step.EvidencedReading(row("total", value=8373200000.0), (), role="supporting"), **inputs}
    return DerivedReading(row("china"), readings)


def view(**change) -> RegistryView:
    base = dict(entities=[{"entity_id": "e_all"}, {"entity_id": "e_china", "parent_entity_id": "e_all"},
                          {"entity_id": "e_other"}],
                metrics=[{"metric_id": "m_total", "entity_id": "e_all", "measure": "net_system_sales"},
                         {"metric_id": "m_china", "entity_id": "e_china", "measure": "net_system_sales"}],
                links=[{"group_key": "regions", "kpi_key": "total", "metric_id": "m_total", "status": "established",
                        "basis_ref": BASIS},
                       {"group_key": "regions", "kpi_key": "china", "metric_id": "m_china", "status": "established",
                        "basis_ref": BASIS}])
    return RegistryView(COMPANY, **{**base, **change})


def test_a_component_member_of_the_totals_entity_on_one_basis_is_related():
    assert registry_relation_problem(view(), item(), BASIS) is None


def test_without_a_registry_the_phase_2_checks_alone_apply():
    assert registry_relation_problem(None, item(), BASIS) is None


def test_unrelated_or_unestablished_inputs_are_held():
    unlinked = view(links=view().links[:1])
    assert "no established registry identity" in registry_relation_problem(unlinked, item(), BASIS)
    stranger = view(metrics=[view().metrics[0], {"metric_id": "m_china", "entity_id": "e_other", "measure": "net_system_sales"}])
    assert "not a member of the TOTAL's entity" in registry_relation_problem(stranger, item(), BASIS)
    other_measure = view(metrics=[view().metrics[0], {"metric_id": "m_china", "entity_id": "e_china", "measure": "gross_profit"}])
    assert "measures gross_profit" in registry_relation_problem(other_measure, item(), BASIS)
    other_basis = view(links=[view().links[0], {**view().links[1], "basis_ref": "basis:co_fixture:regions:2"}])
    assert "on basis basis:co_fixture:regions:2" in registry_relation_problem(other_basis, item(), BASIS)
    provisional = view(links=[view().links[0], {**view().links[1], "status": "provisional"}])
    assert registry_relation_problem(provisional, item(), BASIS) is not None
    changed = view(relationships=[{"relationship_id": "r1", "type": "REDEFINED", "decided_by": "resolver:p3-1",
                                   "from_series": [{"group_key": "regions", "kpi_key": "total"}], "to_series": [],
                                   "effective_from": {"fiscal_year": "2026", "fiscal_period": "Q1"}}])
    assert "changed (REDEFINED)" in registry_relation_problem(changed, item(), BASIS)


def test_a_remainders_rows_must_be_members_of_the_totals_entity_too():
    rest = step.EvidencedReading(row("rest"), (), role="supporting")
    no_rest = registry_relation_problem(view(), item(ROW1=rest), BASIS)
    assert "regions.rest has no established registry identity" in no_rest


def test_place_derived_holds_an_unrelated_share_before_any_arithmetic(monkeypatch):
    from kpi_extractor.steps import publish_derived
    # The Phase 2 structural checks pass (their own tests cover them); the registry relation is what is missing here.
    monkeypatch.setattr(publish_derived, "cross_series_problem", lambda *_: None)
    book = SlotBook({"slots": [], "basis_defaults": [], "owner_mappings": [], "company_id": COMPANY}, COMPANY,
                    {COMPANY: view(links=view().links[:1])})
    batch = step.Batch(book, COMPANY, "filing", PublicationRequest(run_id="r", job="j", filing="filing"), owner=False)
    place_derived(batch, item())
    (outcome,) = batch.outcomes
    assert (outcome.decision, outcome.reason) == ("held", "inputs_unrelated")
    assert "no established registry identity" in outcome.detail
