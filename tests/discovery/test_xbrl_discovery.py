"""XBRL discovery (P3-13): structural rules only; an unmatched number is not a metric and an equal value never discards a
candidate."""
from datetime import date

from kpi_extractor.discovery.model import Known, candidate_id_of, jsonb_text
from kpi_extractor.discovery.xbrl import XbrlDiscovery, breakdown_facts
from kpi_extractor.owner.resolve import Fact

R = "RevenueFromContractWithCustomerExcludingAssessedTax"
END = date(2026, 6, 30)
Q = date(2026, 4, 1)
SEG = "StatementBusinessSegmentsAxis"


def fact(concept, value, **dims):
    return Fact(concept, Q, END, frozenset(dims.items()), float(value))


def known(**labels):
    lines = {f"segments.{key}": {"report": {"kind": "xbrl", "concepts": [R], "members": {SEG: member},
                                            "ignore": ["OperatingSegmentsMember"]}}
             for key, member in (("tinder", "TinderSegmentMember"), ("hinge", "HingeSegmentMember"),
                                 ("ee", "EvergreenSegmentMember"))}
    return Known.from_sources(lines, labels)


def test_new_member_of_a_known_group_and_ended_members():
    facts = [fact(R, 100, **{SEG: "TinderSegmentMember", "ConsolidationItemsAxis": "OperatingSegmentsMember"}),
             fact(R, 50, **{SEG: "HingeSegmentMember"}),
             fact(R, 50, **{SEG: "EveryoneSegmentMember"}),             # equal to Hinge: still a candidate
             fact(R, 200),                                                # the total
             fact(R, -3, ConsolidationItemsAxis="IntersegmentEliminationMember"),
             fact(R, 7, StatementEquityComponentsAxis="RetainedEarningsMember"),
             fact(R, 50, **{SEG: "EveryoneSegmentMember"})]               # repeated
    result = XbrlDiscovery("co", known(), lambda m: {"EveryoneSegmentMember": "Everyone"}.get(m)).discover(facts, END, "quarter")
    new = [d for d in result.discoveries if d.kind == "new_member"]
    assert [(d.group_key, d.label) for d in new] == [("segments", "Everyone")]
    assert set(result.carried) == {("segments", "tinder"), ("segments", "hinge")}
    assert result.excluded == {"total": 1, "consolidating": 1, "unrelated_dimension": 1, "repeated": 1}
    change = next(d for d in result.discoveries if d.kind == "reporting_change")
    assert change.detail["ended"] == ["ee"] and change.detail["added"] == ["StatementBusinessSegmentsAxis=EveryoneSegmentMember"]


def test_a_relabeled_member_holds_its_line_and_a_retired_member_is_a_conflict():
    facts = [fact(R, 100, **{SEG: "TinderSegmentMember"}), fact(R, 60, **{SEG: "HingeSegmentMember"}),
             fact(R, 70, **{SEG: "EvergreenSegmentMember"})]
    labels = {"segments.ee": "Evergreen", "segments.tinder": "Tinder", "segments.hinge": "Hinge"}
    relabeled = {"EvergreenSegmentMember": "Everyone Everywhere", "TinderSegmentMember": "Tinder", "HingeSegmentMember": "Hinge"}
    result = XbrlDiscovery("co", known(**labels), relabeled.get).discover(facts, END, "quarter")
    assert ("segments", "ee") in result.held
    assert any(d.signature.get("change") == "member_relabeled" for d in result.discoveries)
    from dataclasses import replace
    retired = Known([replace(line, retired=line.kpi_key == "ee") for line in known(**labels).lines])
    again = XbrlDiscovery("co", retired, relabeled.get).discover(facts, END, "quarter")
    assert "conflict" in again.held[("segments", "ee")]
    assert not [d for d in again.discoveries if d.kind == "new_member"]


def test_new_group_needs_two_members_and_holds_a_subtotal():
    pos = "ProductOrServiceAxis"
    facts = [fact(R, 10, **{pos: "AMember"}), fact(R, 20, **{pos: "BMember"}), fact(R, 30, **{pos: "ABMember"}),
             fact("OperatingIncomeLoss", 5, **{pos: "AMember"}),             # profit by product: not a segment
             fact(R, 9, StatementGeographicalAxis="USMember")]               # one member is no breakdown
    result = XbrlDiscovery("co", Known()).discover(facts, END, "quarter")
    groups = [d for d in result.discoveries if d.kind == "new_group"]
    assert len(groups) == 1 and groups[0].signature == {"source": "xbrl", "concept": R, "axes": [pos]}
    members = {d.label: d for d in result.discoveries if d.kind == "new_member"}
    assert set(members) == {"AMember", "BMember", "ABMember"}
    assert members["ABMember"].status == "held" and members["ABMember"].detail["parts"] == ["AMember", "BMember"]
    assert result.excluded["not_reportable_segment"] == 1 and result.excluded["single_member"] == 1


def test_breakdown_facts_in_the_finder_scope_keeps_its_rules():
    facts = [fact(R, 1, **{SEG: "AMember"}), fact(R, 2, ConsolidationItemsAxis="CorporateNonSegmentMember"),
             fact("OperatingIncomeLoss", 3, ProductOrServiceAxis="XMember")]
    reasons = [reason for _, _, reason in breakdown_facts(facts, END, "quarter", {R, "OperatingIncomeLoss"},
                                                          {SEG, "ProductOrServiceAxis", "StatementGeographicalAxis"}, set())]
    assert reasons == [None, "unrelated_dimension", "not_reportable_segment"]


def test_candidate_ids_are_the_backends_content_address():
    # Checked against PostgreSQL: 'cand_' || left(sha256(company|kind|signature::jsonb::text), 32).
    signature = {"source": "xbrl", "concept": "OperatingIncomeLoss",
                 "members": {"StatementBusinessSegmentsAxis": "EveryoneEverywhereSegmentMember"}, "ä": [1, "x"]}
    assert jsonb_text(signature) == ('{"ä": [1, "x"], "source": "xbrl", "concept": "OperatingIncomeLoss", '
                                     '"members": {"StatementBusinessSegmentsAxis": "EveryoneEverywhereSegmentMember"}}')
    assert candidate_id_of("co_x", "new_member", signature) == "cand_394f571aaa358aa291410515d7256a06"
    assert candidate_id_of("co_x", "new_member", dict(reversed(list(signature.items())))) == \
        candidate_id_of("co_x", "new_member", signature)
