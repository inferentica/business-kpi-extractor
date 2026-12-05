"""Deterministic identity resolution: positive issuer evidence decides; labels, tags and numbers never do. Documents
named `synthetic` are SYNTHETIC; `cached` ones are the benchmark's public SEC disclosures (skipped without the cache)."""
from __future__ import annotations

from decimal import Decimal

from kpi_extractor.identity.candidates import (LABEL_EXACT, NUMBERS_AGREE, NUMBERS_DIFFER, Printed,
                                               agree_within_rounding, registry_candidates)
from kpi_extractor.identity.resolver import (CONFLICTING, DECIDED, ESTABLISHED, HELD, PROPOSED, UNRESOLVED, Overlap,
                                             Question, resolve)
from kpi_extractor.identity.statements import Line, find_statements, kinds_of
from kpi_extractor.registry.view import RegistryView
from tests.identity.conftest import cached, synthetic


def question(old: str, new: str, *documents, overlaps=(), new_sources=None, old_sources=None, **kw) -> Question:
    sources = {d.key: d for d in documents}
    keys = tuple(sources)
    return Question("co_fixture", Line.of(old), Line.of(new), list(overlaps), sources,
                    new_sources if new_sources is not None else keys[-1:], old_sources if old_sources is not None else keys[:1],
                    **kw)


def pair(old: str, new: str, old_scale=1_000_000, new_scale=1_000_000) -> Overlap:
    return Overlap("2025-FY", Printed(old, Decimal(old_scale)), Printed(new, Decimal(new_scale)), "old", "new", "x", "x")


OLD = synthetic("old", "The Widgets segment includes our widget hardware and widget subscriptions.")


def test_source_aware_rounding_compares_printings_never_a_percentage():
    assert agree_within_rounding(Printed("6,505,906", Decimal(1000)), Printed("6,506", Decimal(1_000_000)))
    assert not agree_within_rounding(Printed("885", Decimal(1_000_000)), Printed("168", Decimal(1_000_000)))
    assert not agree_within_rounding(Printed("100.4", Decimal(1)), Printed("100.0", Decimal(1)))   # 0.4% apart, not rounding


def test_an_issuer_rename_with_nothing_else_changed_is_renamed_with_its_reopened_quotation():
    new = synthetic("new", "Beginning this year, the Company renamed the segment formerly known as Widgets to Devices.",
                    "The Devices segment includes our widget hardware and widget subscriptions.")
    out = resolve(question("Widgets", "Devices", OLD, new, overlaps=[pair("1,000", "1,000")]))
    assert (out.outcome, out.type, out.decided_by) == (DECIDED, "RENAMED", "resolver:p3-1")
    purpose, passage = out.quotes[0]
    assert purpose == "relationship" and passage.reopened and "renamed" in passage.text
    assert passage.locator["block_sha256"] and isinstance(passage.locator["block_index"], int)


def test_a_rename_whose_overlapping_figures_differ_is_conflicting_never_continuous():
    new = synthetic("new", "The Company renamed the segment formerly known as Widgets to Devices.")
    out = resolve(question("Widgets", "Devices", OLD, new, overlaps=[pair("1,000", "1,400")]))
    assert (out.outcome, out.type, out.proposed) == (CONFLICTING, "UNCERTAIN", "RENAMED")
    assert NUMBERS_DIFFER in out.candidate.signals       # the gap is recorded; the candidate is kept


def test_a_large_gap_never_removes_a_candidate_and_an_issuer_change_still_decides():
    new = synthetic("new", "In the first quarter, we moved our Gadgets business from the Tools segment into the Widgets "
                           "segment, and prior periods were recast to conform to the current period presentation.",
                    "The Widgets segment includes widget hardware, widget subscriptions and gadgets.")
    out = resolve(question("Widgets", "Widgets", OLD, new, overlaps=[pair("1,000", "3,000")]))
    assert (out.outcome, out.type) == (DECIDED, "REDEFINED")
    assert {p for p, _ in out.quotes} >= {"relationship", "old_definition", "new_definition"}
    assert all(passage.reopened for _, passage in out.quotes)


def test_equal_numbers_and_the_same_label_without_a_statement_stay_uncertain():
    new = synthetic("new", "Widgets revenue was strong this year.", rows=(("Widgets", "1,000", "900"),))
    out = resolve(question("Widgets", "Widgets", OLD, new, overlaps=[pair("1,000", "1,000")]))
    assert (out.outcome, out.type) == (UNRESOLVED, "UNCERTAIN")
    assert {LABEL_EXACT, NUMBERS_AGREE} <= set(out.candidate.signals)   # strong candidates, still no decision
    assert out.missing


def test_a_change_beside_an_explicit_unchanged_statement_is_conflicting():
    new = synthetic("new", "We realigned the Widgets segment to include our services business.",
                    "The Widgets segment is otherwise unchanged and there were no changes to the composition of the segment.")
    out = resolve(question("Widgets", "Widgets", OLD, new))
    assert (out.outcome, out.type) == (CONFLICTING, "UNCERTAIN")


def test_an_explicitly_unchanged_line_is_same_and_a_corrected_error_keeps_identity_whatever_its_size():
    unchanged = synthetic("new", "The Widgets segment remains unchanged.")
    assert resolve(question("Widgets", "Widgets", OLD, unchanged)).type == "SAME"
    corrected = synthetic("new", "Widgets revenue for prior periods was restated to correct an error in the timing of "
                                 "recognition.")
    out = resolve(question("Widgets", "Widgets", OLD, corrected, overlaps=[pair("1,000", "2,000")]))
    assert (out.outcome, out.type) == (DECIDED, "SAME")


def test_a_keyword_without_the_lines_name_is_no_statement():
    new = synthetic("new", "We renamed several products and realigned certain teams during the year.")
    assert find_statements(new, Line.of("Widgets"), Line.of("Devices")) == []
    assert resolve(question("Widgets", "Devices", OLD, new)).outcome == UNRESOLVED


def test_a_policy_sentence_and_a_variance_explanation_are_no_change():
    assert not kinds_of("For ads placed on our network, we report revenues on a gross basis.")
    new = synthetic("new", "Widgets revenues increased $42 million, driven by the adoption of ASC 606 and higher volumes.")
    assert find_statements(new, Line.of("Widgets"), Line.of("Widgets")) == []


def test_a_statement_outside_the_new_documents_counts_only_when_it_names_both_lines():
    later = synthetic("later", "In the fourth quarter we moved the Gadgets business into the Widgets segment.")
    new = synthetic("new", "Widgets revenue grew.")
    out = resolve(question("Widgets", "Widgets", OLD, later, new, new_sources=("new",)))
    assert out.outcome == UNRESOLVED                     # a later reorganization is no statement about this comparison


def test_a_breakdown_wide_change_is_proposed_never_decided():
    new = synthetic("new", "Starting this quarter, segment revenue is presented before inter-segment eliminations, a "
                           "change in our segment reporting.")
    out = resolve(question("Widgets", "Widgets", OLD, new))
    assert (out.outcome, out.type, out.proposed) == (UNRESOLVED, "UNCERTAIN", "BASIS_CHANGE")
    assert "membership" in out.questions[0]


def test_a_change_without_quoted_definitions_is_proposed_not_decided():
    new = synthetic("new", "The Widgets segment was realigned this year.")
    bare_old = synthetic("old", "Our business has three segments.")
    out = resolve(question("Widgets", "Widgets", bare_old, new))
    assert (out.outcome, out.type, out.proposed) == (PROPOSED, "UNCERTAIN", "REDEFINED")
    assert any("old_definition" in m for m in out.missing)


def registry(**change) -> RegistryView:
    base = dict(entities=[{"entity_id": "e1"}], metrics=[{"metric_id": "m1", "entity_id": "e1", "measure": "revenue"}],
                names=[{"subject_id": "m1", "name": "Widgets"}],
                links=[{"group_key": "seg", "kpi_key": "widgets", "metric_id": "m1", "status": "established"}],
                mappings=[{"mapping_id": "map1", "metric_id": "m1", "group_key": "seg", "kpi_key": "widgets",
                           "definition_ref": "d1", "basis_ref": "b1", "source_kind": "xbrl", "state": "active",
                           "locator": {"concept": "us-gaap:Revenues", "dimensions": {"srt:ProductOrServiceAxis": "x:WidgetsMember"}}}])
    return RegistryView("co_fixture", **{**base, **change})


def test_an_active_mapping_whose_scope_covers_the_period_is_an_established_identity():
    period = {"fiscal_year": "2026", "fiscal_period": "Q2"}
    out = resolve(question("Widgets", "Widgets", OLD, registry=registry(), new_series=("seg", "widgets"), period=period))
    assert (out.outcome, out.type, out.via) == (ESTABLISHED, "SAME", {"mapping_id": "map1"})
    ended = registry(mappings=[{**registry().mappings[0], "effective_to": {"fiscal_year": "2025", "fiscal_period": "Q4"}}])
    assert resolve(question("Widgets", "Widgets", OLD, registry=ended, new_series=("seg", "widgets"),
                            period=period)).outcome != ESTABLISHED


def test_an_entity_level_change_holds_the_measure_and_names_every_measure_of_the_entity():
    change = {"relationship_id": "r1", "type": "MERGED", "from_entities": ["e1", "e2"], "to_entities": ["e3"],
              "from_series": [], "to_series": [], "effective_from": {"fiscal_year": "2026", "fiscal_period": "Q1"}}
    profit = {"metric_id": "m2", "entity_id": "e1", "measure": "adjusted_ebita"}
    view = registry(metrics=registry().metrics + [profit], relationships=[change],
                    links=registry().links + [{"group_key": "seg_ebita", "kpi_key": "widgets", "metric_id": "m2",
                                               "status": "established"}])
    out = resolve(question("Widgets", "Widgets", OLD, registry=view, new_series=("seg", "widgets"),
                           period={"fiscal_year": "2026", "fiscal_period": "Q2"}))
    assert out.outcome == HELD and "seg.widgets" in out.rationale and "seg_ebita.widgets" in out.rationale


def test_registry_candidates_are_the_union_of_signals():
    found = {c.subject: c.signals for c in registry_candidates(
        registry(), "Widgets", "seg", {"concept": "us-gaap:Revenues", "dimensions": {"srt:ProductOrServiceAxis": "x:WidgetsMember"}})}
    assert set(found["seg.widgets"]) >= {"alias", "label_exact", "hierarchy", "xbrl_concept", "xbrl_member", "mapping"}


# --- real cached disclosures (public SEC documents of the identity benchmark) ------------------------------------------

def test_real_rename_statement_decides_renamed():
    old, new = cached("app-2023-10k"), cached("app-2024-10k")
    out = resolve(question("Software Platform", "Advertising", old, new))
    assert (out.outcome, out.type) == (DECIDED, "RENAMED")
    assert "renamed the segment formerly known as Software Platform to Advertising" in out.quotes[0][1].text


def test_real_recast_statement_decides_redefined_with_old_and_new_definitions():
    old, new = cached("jci-2021-10k"), cached("jci-2022-10k")
    out = resolve(question("Building Solutions EMEA/LA", "Building Solutions EMEA/LA", old, new))
    assert (out.outcome, out.type) == (DECIDED, "REDEFINED")
    assert {p for p, q in out.quotes if q.reopened} >= {"relationship", "old_definition", "new_definition"}


def test_real_unchanged_label_with_no_statement_abstains():
    old, new = cached("adbe-2019-10k"), cached("adbe-2020-10k")
    out = resolve(question("Digital Media", "Digital Media", old, new,
                           overlaps=[pair("7,707,573", "7,708", 1000, 1_000_000)]))
    assert out.type == "UNCERTAIN"
