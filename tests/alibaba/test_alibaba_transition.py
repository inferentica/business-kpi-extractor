"""Alibaba's June 2025 re-alignment fixture (kpi_extractor/evals/alibaba_transition.py): what the backend acceptance
relies on, checked on the committed fixture; regenerated from the cached SEC bytes when they are present."""
import json
from decimal import Decimal
from pathlib import Path

import pytest

from kpi_extractor.evals import alibaba_transition

FIXTURE = Path(__file__).parents[1] / "fixtures" / "alibaba" / "baba_june2025_realignment.json"
CASE = json.loads(FIXTURE.read_text())


def _members(group, structure, period):
    return [o for o in CASE["observations"] if (o["group_key"], o["attributes"]["structure"], f"{o['fiscal_year']}-{o['fiscal_period']}")
            == (group, structure, period)]


@pytest.mark.parametrize("group,structure,period,count", [
    ("seg_rev", "pre_june2025", "2025-Q1", 9), ("seg_eb", "pre_june2025", "2025-Q1", 9),
    ("seg_rev", "from_june2025", "2025-Q1", 6), ("seg_eb", "from_june2025", "2025-Q1", 6),
    ("seg_rev", "from_june2025", "2026-Q1", 6), ("seg_eb", "from_june2025", "2026-Q1", 6)])
def test_each_printing_ties_to_its_printed_total(group, structure, period, count):
    members = _members(group, structure, period)
    assert len(members) == count
    assert sum(Decimal(o["value"]) for o in members) == Decimal(CASE["printed_totals"][f"{group}|{structure}|{period}"])
    assert {o["basis_ref"] for o in members} == {f"basis:co_fixture:{group}:{structure}"}


def test_both_printings_of_fiscal_2025_q1_reach_the_same_consolidated_totals():
    totals = CASE["printed_totals"]
    assert totals["seg_rev|pre_june2025|2025-Q1"] == totals["seg_rev|from_june2025|2025-Q1"] == "243236000000"
    assert totals["seg_eb|pre_june2025|2025-Q1"] == totals["seg_eb|from_june2025|2025-Q1"] == "45035000000"


def test_every_figure_and_quotation_is_reproducible_in_a_registered_document():
    refs = {d["document_ref"] for d in CASE["source_documents"]}
    for o in CASE["observations"]:
        (e,) = o["evidence"]
        assert e["completeness"] == "reproducible" and e["document_ref"] in refs and e["unit_text"] == "RMB"
        assert "RMB" in e["locator"]["column_header"]
    for q in CASE["decision_evidence"]:
        assert q["completeness"] == "reproducible" and q["verification"]["reopened"] and q["document_ref"] in refs


def test_complete_set_adopted_for_both_groups_and_incomplete_for_neither():
    assert [t["adopted_for_default"] for t in CASE["recast_complete"]["basis_transitions"]] == [True, True]
    assert [t["adopted_for_default"] for t in CASE["recast_incomplete"]["basis_transitions"]] == [False, False]
    assert any("linked measure" in n for n in CASE["recast_incomplete"]["notes"])
    complete = {t["group_key"]: t for t in CASE["recast_complete"]["basis_transitions"]}
    assert complete["seg_rev"]["printed_totals"] == {"2025-Q1": 243236000000}
    assert "all_others_fy2026" not in CASE["recast_incomplete"]["basis_transitions"][0]["replacement_set"]


def test_regenerates_from_the_cached_sources():
    root = alibaba_transition.sources_root() / alibaba_transition.CIK
    if not all((root / d.accession / d.name).exists() for d in alibaba_transition.DOCS):
        pytest.skip("Alibaba sources are not cached here")
    assert _versionless(alibaba_transition.generate("co_fixture")) == _versionless(CASE)


def _versionless(value):
    """The case without reader versions (they carry the checkout's commit, so they change with every commit)."""
    if isinstance(value, dict):
        return {k: _versionless(v) for k, v in value.items() if k != "reader_version"}
    if isinstance(value, list):
        return [_versionless(v) for v in value]
    return value
