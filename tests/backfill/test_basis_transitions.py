"""Coherent basis transitions (P3-19, Alibaba's acceptance case). Figures here are synthetic shapes, not issuer data."""
from decimal import Decimal

from kpi_extractor.discovery.transitions import Recast, transition_records


def recast(group, members, total, period="Q1"):
    return Recast(group, f"basis:co:{group}:external", f"basis:co:{group}:gross", "2026", period,
                  {k: Decimal(v) for k, v in members.items()}, None if total is None else Decimal(total),
                  terms={"revenue_scope": "gross_of_intersegment", "structure": "recast"})


def test_complete_linked_sets_move_together():
    records, notes = transition_records("co", [recast("segments", {"a": 60, "b": 40}, 100),
                                               recast("segment_ebita", {"a": 6, "b": 4}, 10)],
                                        known_from="2026-05-15T00:00:00Z", evidence_ids=["&q"], linked=[{"segments", "segment_ebita"}])
    assert [t["adopted_for_default"] for t in records["basis_transitions"]] == [True, True] and not notes
    assert {m["kpi_key"] for m in records["memberships"]} == {"a", "b"}
    assert records["basis_transitions"][0]["printed_totals"] == {"2026-Q1": 100}


def test_an_incomplete_recast_keeps_the_original_default_for_every_linked_measure():
    records, notes = transition_records("co", [recast("segments", {"a": 60, "b": 40}, 100),
                                               recast("segment_ebita", {"a": 6}, 10)],
                                        known_from="2026-05-15T00:00:00Z", evidence_ids=["&q"], linked=[{"segments", "segment_ebita"}])
    assert [t["adopted_for_default"] for t in records["basis_transitions"]] == [False, False]
    assert any("not the printed total" in n for n in notes) and any("linked measure" in n for n in notes)
    unprinted, why = transition_records("co", [recast("segments", {"a": 1}, None)], known_from="x", evidence_ids=["&q"])
    assert unprinted["basis_transitions"][0]["adopted_for_default"] is False and "no total" in why[0]
