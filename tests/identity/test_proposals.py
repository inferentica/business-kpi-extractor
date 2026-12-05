"""Model-assisted proposals, offline. Every proposal here is a SYNTHETIC response (no model was called); the validator is
the code under test: quotations must exist verbatim at their place and be relevant, and nothing else supports a type."""
from __future__ import annotations

import json

import pytest

from kpi_extractor.identity.decisions import request_sections
from kpi_extractor.identity.passages import find_verbatim
from kpi_extractor.identity.proposals import ProposalError, parse_proposal, proposal_context, validate
from kpi_extractor.identity.resolver import CONFLICTING, DECIDED, PROPOSED, UNRESOLVED, Question
from kpi_extractor.identity.statements import Line
from tests.identity.conftest import synthetic

OLD = synthetic("old", "The Widgets segment includes our widget hardware.", "Our offices are located in Ohio.")
NEW = synthetic("new", "The Company renamed the segment formerly known as Widgets to Devices.",
                "The Devices segment includes our widget hardware.",
                "Risk factors: we may be renamed, realigned or reorganized by regulators.")
QUESTION = Question("co_fixture", Line.of("Widgets"), Line.of("Devices"), [], {"old": OLD, "new": NEW}, ("new",), ("old",))
# The same rename, in a document that also moves a business into the renamed line (a change beside the rename).
MOVED = synthetic("new", "The Company renamed the segment formerly known as Widgets to Devices.",
                  "The Devices segment includes our widget hardware.",
                  "We moved the Gadgets business into the Devices segment.")
MOVED_QUESTION = Question("co_fixture", Line.of("Widgets"), Line.of("Devices"), [], {"old": OLD, "new": MOVED}, ("new",),
                          ("old",))
RENAME = "The Company renamed the segment formerly known as Widgets to Devices."


def proposal(**change) -> dict:
    base = {"proposal_id": "syn-1", "provenance": "synthetic", "type": "RENAMED",
            "old_definition": "widget hardware", "new_definition": "widget hardware",
            "documents": ["old", "new"], "explanation": "The issuer states the rename.",
            "quotations": [{"document": "new", "text": RENAME, "purpose": "relationship"}],
            "conflicting_evidence": [], "missing_evidence": [], "open_questions": []}
    return {**base, **change}


def check(question=QUESTION, **change):
    return validate(parse_proposal(json.dumps(proposal(**change))), question)


def test_a_relevant_verbatim_quotation_decides_as_the_model_proposal():
    out, refused = check()
    assert (out.outcome, out.type, out.decided_by, out.method) == (DECIDED, "RENAMED", "model:syn-1", "model_assisted")
    assert refused == [] and all(p.reopened for _, p in out.quotes)


def test_a_quotation_given_with_its_location_is_reopened_there():
    place = find_verbatim(NEW, RENAME)[0]
    out, _ = check(quotations=[{"document": "new", "text": RENAME, "purpose": "relationship", "locator": place}])
    assert out.outcome == DECIDED
    wrong = {**place, "block_index": place["block_index"] + 1}
    out, refused = check(quotations=[{"document": "new", "text": RENAME, "purpose": "relationship", "locator": wrong}])
    assert out.outcome == UNRESOLVED and "not found verbatim" in refused[0]


@pytest.mark.parametrize("raw, why", [
    ("{not json", "not JSON"),
    ("[1, 2]", "JSON object"),
    (json.dumps({**proposal(), "type": "MAYBE"}), "no relationship type"),
    (json.dumps({**proposal(), "provenance": "live"}), "synthetic or recorded"),
    (json.dumps({**proposal(), "values": {"2025": 1000}}), "never supplies financial figures"),
    (json.dumps({**proposal(), "quotations": [{"document": "new", "text": RENAME, "purpose": "proof"}]}), "purpose"),
    (json.dumps({k: v for k, v in proposal().items() if k != "proposal_id"}), "proposal_id"),
])
def test_malformed_proposals_are_refused_before_any_check(raw, why):
    with pytest.raises(ProposalError, match=why):
        parse_proposal(raw)


def test_a_quotation_that_is_not_in_the_document_is_refused():
    out, refused = check(quotations=[{"document": "new", "text": "Widgets was renamed Devices with no other change.",
                                      "purpose": "relationship"}])
    assert out.outcome == UNRESOLVED and "not found verbatim" in refused[0]


def test_a_real_but_irrelevant_quotation_is_refused():
    out, refused = check(quotations=[{"document": "old", "text": "Our offices are located in Ohio.", "purpose": "relationship"}])
    assert out.outcome == UNRESOLVED and "names neither line" in refused[0]


def test_a_keyword_only_quotation_is_refused():
    text = "Risk factors: we may be renamed, realigned or reorganized by regulators."
    out, refused = check(quotations=[{"document": "new", "text": text, "purpose": "relationship"}])
    assert out.outcome == UNRESOLVED and "keyword alone" in refused[0]


def test_a_contradictory_quotation_is_refused():
    moved = "We moved the Gadgets business into the Devices segment."
    out, refused = check(MOVED_QUESTION, quotations=[{"document": "new", "text": moved, "purpose": "relationship"}])
    assert out.outcome == UNRESOLVED and "contradicts RENAMED" in refused[0]


def test_confidence_agreement_and_matching_figures_support_nothing():
    out, refused = check(quotations=[], confidence=0.99, agreeing_models=["a", "b", "c"],
                         explanation="All three models agree and the values match exactly.")
    assert out.outcome == UNRESOLVED and out.type == "UNCERTAIN"
    assert "matching figures never establish identity" in refused[-1]


def test_continuity_beside_the_models_own_conflicting_evidence_is_refused():
    out, _ = check(conflicting_evidence=["the 2025 figure was restated without explanation"])
    assert (out.outcome, out.type) == (CONFLICTING, "UNCERTAIN")


def test_a_change_type_without_relevant_definitions_stays_proposed():
    moved = "We moved the Gadgets business into the Devices segment."
    out, _ = check(MOVED_QUESTION, type="REDEFINED", quotations=[{"document": "new", "text": moved, "purpose": "relationship"}])
    assert (out.outcome, out.type, out.proposed) == (PROPOSED, "UNCERTAIN", "REDEFINED")
    out, _ = check(MOVED_QUESTION, type="REDEFINED", quotations=[
        {"document": "new", "text": moved, "purpose": "relationship"},
        {"document": "old", "text": "The Widgets segment includes our widget hardware.", "purpose": "old_definition"},
        {"document": "new", "text": "The Devices segment includes our widget hardware.", "purpose": "new_definition"}])
    assert (out.outcome, out.type) == (DECIDED, "REDEFINED")


def test_an_abstaining_proposal_stays_unresolved_with_its_open_questions():
    out, _ = check(type="UNCERTAIN", quotations=[], open_questions=["is the gadgets business in both periods?"])
    assert out.outcome == UNRESOLVED and out.questions == ["is the gadgets business in both periods?"]


def test_the_validated_proposal_becomes_a_model_decided_relationship_request():
    out, _ = check()
    sections = request_sections(out, "co_fixture", [("seg", "widgets")], [("seg", "devices")],
                                [{"document_ref": "doc_new"}], {"new": "doc_new", "old": "doc_old"})
    relationship = sections["relationships"][0]
    assert relationship["decided_by"] == "model:syn-1" and relationship["decision"]["method"] == "model_assisted"
    assert sections["decision_evidence"][0]["completeness"] == "reproducible"


def test_the_models_context_is_bounded_to_sentences_naming_the_lines():
    context = proposal_context(QUESTION, limit=400)
    assert context and sum(len(c["text"]) for c in context) <= 400
    assert all("Ohio" not in c["text"] for c in context)


def test_the_context_reads_beyond_the_cue_patterns_with_neighbours_definitions_mentions_and_row_labels():
    doc = synthetic("new", "Our segments changed this year. The Company renamed the segment formerly known as Widgets to "
                           "Devices. This reflects how we manage the business.",
                    "Devices segment results are presented below on the current basis.",
                    "The Devices segment includes our widget hardware.", "Our offices are located in Ohio.",
                    rows=(("Devices", "1,234"), ("Total", "9,999")))
    q = Question("co_fixture", Line.of("Widgets"), Line.of("Devices"), [], {"old": OLD, "new": doc}, ("new",), ("old",))
    context = proposal_context(q)
    roles = {c["role"] for c in context}
    assert {"statement", "context", "new_definition", "old_definition", "mention", "row_label"} <= roles
    assert not any("1,234" in c["text"] or "Ohio" in c["text"] for c in context)        # no figures, nothing unrelated
    assert next(c for c in context if c["role"] == "row_label")["locator"]["row_label"] == "Devices"
    small = proposal_context(q, limit=150)
    assert sum(len(c["text"]) for c in small) <= 150 and small[0]["role"] == "statement"
