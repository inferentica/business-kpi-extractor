"""Proposal validation beyond finding the text (§12.4): a found quotation must be about the question's line (subject), its
measure and period (financial context), and say what the proposed type needs (support); the proposal as a whole must not
contradict itself or leave out the issuer's conflicting statements. Every proposal is a SYNTHETIC response (no model was
called) and every document is SYNTHETIC."""
from __future__ import annotations

import json

from kpi_extractor.identity.passages import find_verbatim
from kpi_extractor.identity.proposals import parse_proposal, validate
from kpi_extractor.identity.resolver import CONFLICTING, DECIDED, UNRESOLVED, Question
from kpi_extractor.identity.statements import Line
from tests.identity.conftest import synthetic

RENAME = "In fiscal 2025, the Company renamed the segment formerly known as Widgets to Devices."
OLD = synthetic("old", "The Widgets segment includes our widget hardware.")
NEW = synthetic("new", RENAME, "The Devices segment includes our widget hardware.",
                "In fiscal 2025, we also renamed our Gizmos business to Devices Services.",
                "In fiscal 2025, we renamed Widgets operating income to Devices operating income.",
                "In fiscal 2019, the Company renamed the segment formerly known as Widgets to Devices.",
                "The adoption of ASU 2016-02 had no impact on our segment results for Devices.",
                "The Devices segment adopted ASU 2016-02, which changed its lease liabilities.")
PERIOD = {"fiscal_year": "2025", "fiscal_period": "FY"}


def question(new=NEW, **kw) -> Question:
    return Question("co_fixture", Line.of("Widgets"), Line.of("Devices"), [], {"old": OLD, "new": new}, ("new",), ("old",),
                    period=kw.pop("period", PERIOD), measure=kw.pop("measure", "revenue"), **kw)


def check(type_="RENAMED", quotes=((RENAME, "relationship"),), q=None, **extra):
    raw = {"proposal_id": "syn-v", "provenance": "synthetic", "type": type_, "documents": ["old", "new"],
           "explanation": "synthetic", "quotations": [{"document": d, "text": t, "purpose": p}
                                                     for t, p, *rest in quotes for d in [rest[0] if rest else "new"]],
           **extra}
    return validate(parse_proposal(json.dumps(raw)), q or question())


def test_the_control_proposal_is_decided():
    out, refused = check()
    assert (out.outcome, out.type) == (DECIDED, "RENAMED") and refused == []


def test_a_correct_quotation_about_another_business_entity_is_refused():
    out, refused = check(quotes=(("In fiscal 2025, we also renamed our Gizmos business to Devices Services.", "relationship"),))
    assert out.outcome == UNRESOLVED and "another line's rename" in refused[0]


def test_a_correct_quotation_about_another_metric_is_refused():
    text = "In fiscal 2025, we renamed Widgets operating income to Devices operating income."
    out, refused = check(quotes=((text, "relationship"),))
    assert out.outcome == UNRESOLVED and "operating income, not the series' revenue" in refused[0]
    out, _ = check(quotes=((text, "relationship"),), q=question(measure="operating_income"))
    assert out.outcome == DECIDED          # the same passage is evidence for the operating-income series


def test_a_correct_quotation_about_another_reporting_period_is_refused():
    text = "In fiscal 2019, the Company renamed the segment formerly known as Widgets to Devices."
    out, refused = check(quotes=((text, "relationship"),))
    assert out.outcome == UNRESOLVED and "dates itself to 2019" in refused[0]


def test_a_real_quotation_about_an_unrelated_accounting_change_is_refused():
    no_impact = "The adoption of ASU 2016-02 had no impact on our segment results for Devices."
    out, refused = check("BASIS_CHANGE", ((no_impact, "relationship"),))
    assert out.outcome == UNRESOLVED and "did not affect the line" in refused[0]
    leases = "The Devices segment adopted ASU 2016-02, which changed its lease liabilities."
    out, refused = check("BASIS_CHANGE", ((leases, "relationship"),))
    assert out.outcome == UNRESOLVED and "balance-sheet, tax" in refused[0]


def test_rename_wording_beside_an_actual_definition_change_is_never_a_rename():
    both = "We renamed the Widgets segment to Devices to reflect the addition of Gadgets, which moved into Devices."
    out, refused = check(quotes=((both, "relationship"),), q=question(synthetic("new", both)))
    assert out.outcome == UNRESOLVED and "contradicts RENAMED" in refused[0]
    moved = synthetic("new", RENAME, "We moved the Gadgets business from our Services segment into the Devices segment.")
    out, refused = check(q=question(moved))
    assert (out.outcome, out.type) == (CONFLICTING, "UNCERTAIN")
    assert "omits conflicting" in refused[-1] and "REDEFINED" in out.conflicting[0]


def test_a_proposal_that_omits_the_issuers_conflicting_statement_is_conflicting():
    moved = "In fiscal 2025, we moved the Gadgets business from our Services segment into the Devices segment."
    doc = synthetic("new", moved, "The Devices segment includes widget hardware and gadgets.",
                    "The Widgets segment is otherwise unchanged.")
    out, refused = check("REDEFINED", ((moved, "relationship"),
                                       ("The Widgets segment includes our widget hardware.", "old_definition", "old"),
                                       ("The Devices segment includes widget hardware and gadgets.", "new_definition")),
                         q=question(doc))
    assert out.outcome == CONFLICTING and "unchanged" in out.conflicting[-1]
    disclosed, refused = check("REDEFINED", ((moved, "relationship"),
                                             ("The Widgets segment includes our widget hardware.", "old_definition", "old"),
                                             ("The Devices segment includes widget hardware and gadgets.", "new_definition")),
                               q=question(doc), conflicting_evidence=["Widgets is said to be unchanged"])
    assert disclosed.outcome == CONFLICTING and "documents hold conflicting" in refused[-1]


def test_multiple_contradictory_passages_in_one_proposal_are_conflicting():
    moved = "We moved the Gadgets business into the Devices segment."
    doc = synthetic("new", RENAME, moved)
    out, refused = check(quotes=((RENAME, "relationship"), (moved, "scope")), q=question(doc))
    assert out.outcome == CONFLICTING and "contradict each other" in refused[-1]


def test_fabricated_and_mislocated_quotations_are_refused():
    out, refused = check(quotes=(("In fiscal 2025, Widgets became Devices with no other change.", "relationship"),))
    assert out.outcome == UNRESOLVED and "not found verbatim" in refused[0]
    out, refused = check(quotes=((RENAME, "relationship", "old"),))           # a real sentence, in the wrong document
    assert out.outcome == UNRESOLVED and "not found verbatim" in refused[0]
    place = find_verbatim(NEW, RENAME)[0]
    raw = {"proposal_id": "syn-v", "provenance": "synthetic", "type": "RENAMED",
           "quotations": [{"document": "new", "text": RENAME, "purpose": "relationship",
                           "locator": {**place, "block_sha256": "0" * 64}}]}
    out, refused = validate(parse_proposal(raw), question())
    assert out.outcome == UNRESOLVED and "not found verbatim" in refused[0]


def test_continuity_needs_an_unchanged_statement_or_the_old_definition_word_for_word():
    old = synthetic("old", "The Widgets segment includes our widget hardware and repair services.")
    same = synthetic("new", "The Widgets segment includes our widget hardware and repair services.", "Widgets revenue grew.")
    q = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {"old": old, "new": same}, ("new",), ("old",))
    defined = (("The Widgets segment includes our widget hardware and repair services.", "old_definition", "old"),
               ("The Widgets segment includes our widget hardware and repair services.", "continuity"))
    out, refused = check("SAME", defined, q=q)
    assert (out.outcome, out.type) == (DECIDED, "SAME") and refused == []
    out, refused = check("SAME", (("Widgets revenue grew.", "continuity"),), q=q)
    assert out.outcome == UNRESOLVED and "word for word" in refused[0]
    changed = synthetic("new", "The Widgets segment includes our widget hardware.")
    q2 = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {"old": old, "new": changed}, ("new",), ("old",))
    out, refused = check("SAME", (defined[0], ("The Widgets segment includes our widget hardware.", "continuity")), q=q2)
    assert out.outcome == UNRESOLVED and "word for word" in refused[0]
