"""Identity validation v2 (closure review 2026-12-05): authenticity, sufficiency and registry consistency apart. Every
document and proposal here is SYNTHETIC; the verifier is a scripted fake (no model is called)."""
from __future__ import annotations

import json

from kpi_extractor.identity.assist import Assisted, decide, identity_assist_enabled
from kpi_extractor.identity.decisions import request_sections
from kpi_extractor.identity.passages import SourceText
from kpi_extractor.identity.proposals import parse_proposal
from kpi_extractor.identity.resolver import CONFLICTING, DECIDED, PROPOSED, UNRESOLVED, Question
from kpi_extractor.identity.statements import Line
from kpi_extractor.identity.validation import REQUIREMENTS, VerifierAnswer, VerifierRequest, validate_v2
from tests.identity.conftest import synthetic

OLD = synthetic("old", "The Widgets segment includes our widget hardware and repair services.",
                "Our offices are located in Ohio.")
# The change is stated in words the resolver's cue patterns do not know ("folded into", "now also carries").
NEW = synthetic("new", "Beginning this quarter, the Gadgets accessories business was folded into Widgets.",
                "The Widgets segment includes our widget hardware, repair services and Gadgets accessories.",
                "Widgets operating income was folded into the corporate review this quarter.",
                "Beginning this quarter, segment information is now presented net of inter-segment sales.")
LATE = SourceText("late", b"<html><body><p>Widgets now also carries the Gadgets accessories business.</p></body></html>",
                  "https://example.test/late.htm", disclosed_at="2026-05-20")


def dated(source: SourceText, day: str, role: str, reporting_period: dict | None = None) -> SourceText:
    """The SYNTHETIC document with its issuer, disclosure date and role (the context the safeguards need)."""
    return SourceText(source.key, source.raw, source.url, disclosed_at=day,
                      meta={"company_id": "co_fixture", "role": role},
                      reporting_period=reporting_period, fiscal_year_end="1231")


OLD = dated(OLD, "2025-05-01", "old", {"fiscal_year": "2025", "fiscal_period": "Q1"})
NEW = dated(NEW, "2026-05-01", "new", {"fiscal_year": "2026", "fiscal_period": "Q1"})
LATE = dated(LATE, "2026-05-20", "new", {"fiscal_year": "2026", "fiscal_period": "Q1"})
QUESTION = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {"old": OLD, "new": NEW, "late": LATE},
                    ("new", "late"), ("old",), measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"},
                    subject_kind="metric", cutoff="2026-06-30", fiscal_year_end="1231")
FOLDED = "Beginning this quarter, the Gadgets accessories business was folded into Widgets."
OLD_DEF = "The Widgets segment includes our widget hardware and repair services."
NEW_DEF = "The Widgets segment includes our widget hardware, repair services and Gadgets accessories."


def proposal(type_="REDEFINED", quotes=None, **extra):
    quotes = quotes if quotes is not None else [("new", FOLDED, "relationship"), ("old", OLD_DEF, "old_definition"),
                                                ("new", NEW_DEF, "new_definition")]
    return parse_proposal(json.dumps({"proposal_id": "syn-v2", "provenance": "synthetic", "type": type_,
                                      "explanation": "SYNTHETIC", "confidence": "very high",
                                      "quotations": [{"document": d, "text": t, "purpose": p} for d, t, p in quotes],
                                      **extra}))


class Scripted:
    """A fake verifier: answers by requirement name; records what it was shown."""

    def __init__(self, answers: dict[str, VerifierAnswer]):
        self.answers, self.seen = answers, []

    def verify(self, request: VerifierRequest) -> VerifierAnswer:
        self.seen.append(request)
        ans = self.answers.get(request.requirement, VerifierAnswer("not_stated", requirement=request.requirement))
        if not ans.requirement:
            return VerifierAnswer(ans.holds, ans.passage_id, ans.span, requirement=request.requirement)
        return ans


def yes(span=FOLDED, pid="p0"):
    return VerifierAnswer("yes", pid, span)


def test_every_decided_type_has_requirements_and_a_change_needs_both_definitions():
    assert set(REQUIREMENTS) == {"SAME", "RENAMED", "REDEFINED", "RECLASSIFIED", "BASIS_CHANGE", "SPLIT", "MERGED", "NEW",
                                 "DISCONTINUED"}
    for type_ in ("REDEFINED", "BASIS_CHANGE", "SPLIT", "MERGED", "RECLASSIFIED"):
        assert {"old_definition", "new_definition"} <= {r.name for r in REQUIREMENTS[type_]}
    assert "new_definition" in {r.name for r in REQUIREMENTS["NEW"]}
    assert "old_definition" in {r.name for r in REQUIREMENTS["DISCONTINUED"]}


def test_reclassified_and_split_can_decide_when_definitions_are_established():
    split_text = "Effective Q1 2026, Widgets was divided into two new segments: Home Widgets and Pro Widgets."
    old_d = "The Widgets segment includes our widget hardware and repair services."
    new_d = "The Home Widgets segment includes consumer widget hardware."
    new_doc = dated(synthetic("new", split_text, new_d), "2026-05-01", "new")
    q = Question("co_fixture", Line.of("Widgets"), Line.of("Home Widgets / Pro Widgets"), [],
                 {"old": OLD, "new": new_doc}, ("new",), ("old",), measure="revenue",
                 period={"fiscal_year": "2026", "fiscal_period": "Q1"}, subject_kind="metric", cutoff="2026-06-30")
    out, report = validate_v2(proposal("SPLIT", [("new", split_text, "relationship"),
                                                 ("old", old_d, "old_definition"),
                                                 ("new", new_d, "new_definition")]), q)
    assert out.outcome == DECIDED and out.type == "SPLIT" and out.complete
    assert report.requirements == {"split": "deterministic", "old_definition": "deterministic",
                                   "new_definition": "deterministic"}
    # A delta passage in the new document naming the old line satisfies old_definition (matching resolver._DELTA).
    moved_text = "Effective Q1 2026, Widgets was previously included in our Legacy Hardware segment results."
    moved_new = "Widgets includes our consumer and pro widget hardware."
    moved_doc = dated(synthetic("new", moved_text, moved_new), "2026-05-01", "new")
    q_move = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {"new": moved_doc}, ("new",), (),
                      measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"}, subject_kind="entity",
                      cutoff="2026-06-30")
    out_m, rep_m = validate_v2(proposal("RECLASSIFIED", [("new", moved_text, "relationship"),
                                                         ("new", moved_new, "new_definition")]), q_move)
    assert out_m.outcome == DECIDED and out_m.type == "RECLASSIFIED" and out_m.complete
    assert rep_m.requirements["old_definition"] == "deterministic"


def test_without_a_verifier_unfamiliar_wording_is_not_accepted_and_the_layers_say_why():
    out, report = validate_v2(proposal(), QUESTION)
    assert out.outcome == PROPOSED and out.decided_by is None
    assert report.authenticity == [] and report.requirements["scope_change"] == "missing"
    assert report.requirements["old_definition"] == report.requirements["new_definition"] == "deterministic"


def test_a_verified_requirement_on_an_authentic_bound_passage_decides_as_the_model():
    verifier = Scripted({"scope_change": yes()})
    out, report = validate_v2(proposal(), QUESTION, verifier)
    assert (out.outcome, out.type, out.decided_by, out.method) == (DECIDED, "REDEFINED", "model:syn-v2", "model_assisted")
    assert report.requirements == {"scope_change": "verified", "old_definition": "deterministic", "new_definition": "deterministic"}
    assert report.verifier_calls == 1
    # The verifier saw the requirement and the passages only: not the type, explanation or confidence.
    shown = json.dumps(verifier.seen[0].__dict__, default=lambda o: o.__dict__)
    assert "REDEFINED" not in shown and "SYNTHETIC" not in shown and "very high" not in shown


def test_the_model_conclusion_and_a_line_naming_quotation_are_not_proof():
    # The verifier says no: escalates to CONFLICTING under v2.2 (P4-04 §3.3), never accepted.
    out, report = validate_v2(proposal(), QUESTION, Scripted({"scope_change": VerifierAnswer("no", "p0", FOLDED)}))
    assert out.outcome == CONFLICTING and "contradicted" in " ".join(report.contradictions)
    # "yes" with a span that is not the passage's words, or cites no authenticated passage: refused.
    for answer in (VerifierAnswer("yes", "p0", "Gadgets was transferred into Widgets."), VerifierAnswer("yes", "p9", FOLDED)):
        out, report = validate_v2(proposal(), QUESTION, Scripted({"scope_change": answer}))
        assert out.outcome == PROPOSED


def test_authenticity_refuses_fabricated_late_and_foreign_documents():
    quotes = [("new", "Gadgets moved into Widgets, the company said.", "relationship"), ("old", OLD_DEF, "old_definition"),
              ("new", NEW_DEF, "new_definition")]
    out, report = validate_v2(proposal(quotes=quotes), QUESTION, Scripted({"scope_change": yes("Gadgets moved into Widgets")}))
    assert out.outcome == PROPOSED and "not found verbatim" in report.authenticity[0]
    late = [("late", "Widgets now also carries the Gadgets accessories business.", "relationship"),
            ("old", OLD_DEF, "old_definition"), ("new", NEW_DEF, "new_definition")]
    out, report = validate_v2(proposal(quotes=late), QUESTION, Scripted({"scope_change": yes("Widgets now also carries the Gadgets")}),
                              cutoff="2025-08-29")
    assert out.outcome == PROPOSED and "after the cutoff" in report.authenticity[0]
    foreign = SourceText("other", OLD.raw, OLD.url, disclosed_at="2025-05-01", meta={"company_id": "co_other"})
    q = Question(QUESTION.company_id, QUESTION.old, QUESTION.new, [], {**QUESTION.sources, "other": foreign}, ("new",), ("old",),
                 measure="revenue", cutoff="2026-06-30")
    out, report = validate_v2(proposal(quotes=[("other", OLD_DEF, "old_definition")]), q)
    assert "another company's document" in report.authenticity[0]


def test_hard_negatives_win_over_a_verifier_yes():
    # The same wording about operating income: another measure, refused before the verifier is asked.
    quotes = [("new", "Widgets operating income was folded into the corporate review this quarter.", "relationship"),
              ("old", OLD_DEF, "old_definition"), ("new", NEW_DEF, "new_definition")]
    verifier = Scripted({"scope_change": yes("Widgets operating income was folded", pid="p0")})
    out, report = validate_v2(proposal(quotes=quotes), QUESTION, verifier)
    assert out.outcome == PROPOSED and "operating income" in report.sufficiency[0]
    assert all("operating income" not in p.text for r in verifier.seen for p in r.passages)   # never shown to the verifier


def test_a_passage_not_about_the_line_never_reaches_the_verifier_except_breakdown_wide_basis():
    net = "Beginning this quarter, segment information is now presented net of inter-segment sales."
    verifier = Scripted({"scope_change": yes(net)})
    out, report = validate_v2(proposal(quotes=[("new", net, "relationship"), ("old", OLD_DEF, "old_definition"),
                                               ("new", NEW_DEF, "new_definition")]), QUESTION, verifier)
    assert out.outcome == PROPOSED and all(p.text != net for r in verifier.seen for p in r.passages)
    # A basis change: a statement about the whole breakdown may carry it (verified), with both definitions.
    verifier = Scripted({"basis_change": yes("now presented net of inter-segment sales")})
    out, report = validate_v2(proposal("BASIS_CHANGE", [("new", net, "basis"), ("old", OLD_DEF, "old_definition"),
                                                        ("new", NEW_DEF, "new_definition")]), QUESTION, verifier)
    assert out.outcome == DECIDED and report.requirements["basis_change"] in ("deterministic", "verified")


def test_missing_definition_and_basis_evidence_is_reported_apart_from_cue_wording():
    out, report = validate_v2(proposal(quotes=[("new", FOLDED, "relationship")]), QUESTION, Scripted({"scope_change": yes()}))
    assert out.outcome == PROPOSED
    assert report.requirements["scope_change"] == "verified"
    assert report.requirements["old_definition"] == report.requirements["new_definition"] == "missing (no passage offered)"


def test_the_verifier_is_not_authorized_to_establish_continuity_by_itself():
    # A SAME beside a change the cue patterns do not recognise ("folded into"): even a verifier "yes" is not asked.
    verifier = Scripted({"unchanged": yes()})
    out, report = validate_v2(proposal("SAME", [("new", FOLDED, "continuity")]), QUESTION, verifier)
    assert out.outcome != DECIDED and verifier.seen == [] and report.requirements["unchanged"].startswith("missing")
    renamed = Scripted({"rename": yes(), "unchanged": yes()})
    out, report = validate_v2(proposal("RENAMED", [("new", FOLDED, "relationship")]), QUESTION, renamed)
    assert out.outcome != DECIDED and "unchanged" not in [r.requirement for r in renamed.seen]


def test_assist_is_off_by_default_and_deterministic_first():
    assert identity_assist_enabled({}) is False and identity_assist_enabled({"KPI_IDENTITY_ASSIST": "1"}) is True

    class Proposer:
        calls = 0

        def propose(self, question, context):
            Proposer.calls += 1
            return {"proposal_id": "ignored", "provenance": "synthetic", "type": "REDEFINED",
                    "quotations": [{"document": "new", "text": FOLDED, "purpose": "relationship"},
                                   {"document": "old", "text": OLD_DEF, "purpose": "old_definition"},
                                   {"document": "new", "text": NEW_DEF, "purpose": "new_definition"}]}

    assert decide(QUESTION).path == "deterministic" and Proposer.calls == 0
    got: Assisted = decide(QUESTION, Proposer(), Scripted({"scope_change": yes()}), proposal_id="run-1:case-1")
    assert got.path == "model_assisted" and got.resolution.decided_by == "model:run-1:case-1"
    # The same interface as a deterministic decision: registry sections under the extractor's authority.
    sections = request_sections(got.resolution, "co_fixture", [("segments", "widgets")], [("segments", "widgets")],
                                [], {"old": "doc_old", "new": "doc_new"}, effective_from={"fiscal_year": "2026", "fiscal_period": "Q1"})
    rel = sections["relationships"][0]
    assert (rel["type"], rel["decided_by"], rel["decision"]["method"]) == ("REDEFINED", "model:run-1:case-1", "model_assisted")
    assert {q["purpose"] for q in sections["decision_evidence"]} >= {"relationship", "old_definition", "new_definition"}
    # Not validated: the deterministic outcome stands and the proposal is kept for review only.
    refused = decide(QUESTION, Proposer(), None)
    assert refused.path == "deterministic_after_model" and refused.resolution.outcome == UNRESOLVED and refused.proposal


# Requirement A (owner 2026-12-06): the context the safeguards need is applied, and unknown context is explicit.
def test_unknown_context_is_reported_and_blocks_a_model_decision_when_strict():
    out, report = validate_v2(proposal(), QUESTION, Scripted({"scope_change": yes()}))
    assert set(report.context.values()) == {"checked"} and out.outcome == DECIDED
    bare = Question("co_fixture", QUESTION.old, QUESTION.new, [],
                    {k: SourceText(v.key, v.raw, v.url) for k, v in QUESTION.sources.items()}, ("new", "late"), ("old",))
    out, report = validate_v2(proposal(), bare, Scripted({"scope_change": yes()}))
    assert out.outcome != DECIDED
    assert {k for k, v in report.context.items() if v == "unknown"} == {"issuer", "disclosure", "cutoff", "measure", "period", "subject_kind"}
    assert any("context unknown" in p for p in report.consistency)
    # Not strict (diagnostic runs only): the same unknowns are still reported, never counted as passed.
    out, report = validate_v2(proposal(), bare, Scripted({"scope_change": yes()}), strict=False)
    assert report.context["measure"] == "unknown" and report.context["cutoff"] == "unknown"


def test_a_definition_must_come_from_its_sides_documents_when_roles_are_known():
    swapped = [("new", FOLDED, "relationship"), ("new", NEW_DEF, "old_definition"), ("new", NEW_DEF, "new_definition")]
    out, report = validate_v2(proposal(quotes=swapped), QUESTION, Scripted({"scope_change": yes()}))
    assert out.outcome != DECIDED and report.requirements["old_definition"].startswith("missing")


# Requirement B: irrelevant evidence is excluded; a material contradiction about the line blocks the decision.
CONFLICT_DOC = dated(synthetic("new", FOLDED, NEW_DEF, "The Widgets segment was not affected by the reorganization.",
                               "The Tools segment was not affected by the reorganization."), "2026-05-01", "new")
CONFLICT_Q = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {"old": OLD, "new": CONFLICT_DOC},
                      ("new",), ("old",), measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"},
                      cutoff="2026-06-30")


def test_supporting_and_contradicting_passages_together_block_the_decision():
    quotes = [("new", FOLDED, "relationship"), ("old", OLD_DEF, "old_definition"), ("new", NEW_DEF, "new_definition"),
              ("new", "The Widgets segment was not affected by the reorganization.", "conflict")]
    out, report = validate_v2(proposal(quotes=quotes), CONFLICT_Q, Scripted({"scope_change": yes()}))
    assert out.outcome == "conflicting" and out.decided_by is None
    assert report.requirements["scope_change"] == "verified"         # supported, and still blocked
    assert any("not affected" in c or "points the other way" in c for c in report.contradictions)


def test_a_contradiction_offered_as_support_blocks_rather_than_being_dropped():
    quotes = [("new", FOLDED, "relationship"), ("new", "The Widgets segment was not affected by the reorganization.", "relationship"),
              ("old", OLD_DEF, "old_definition"), ("new", NEW_DEF, "new_definition")]
    out, report = validate_v2(proposal(quotes=quotes), CONFLICT_Q, Scripted({"scope_change": yes()}))
    assert out.outcome == "conflicting" and report.contradictions


def test_an_uncited_issuer_statement_against_continuity_blocks_it():
    moved = dated(synthetic("new", "The Widgets segment includes our widget hardware and repair services.",
                            "We moved the Gadgets business into the Widgets segment."), "2026-05-01", "new")
    q = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {"old": OLD, "new": moved}, ("new",), ("old",),
                 measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"}, cutoff="2026-06-30")
    same = proposal("SAME", [("old", OLD_DEF, "old_definition"), ("new", OLD_DEF, "continuity")])
    out, report = validate_v2(same, q)
    assert out.outcome == "conflicting" and report.contradictions


def test_irrelevant_passages_are_excluded_without_blocking():
    quotes = [("new", FOLDED, "relationship"), ("old", OLD_DEF, "old_definition"), ("new", NEW_DEF, "new_definition"),
              ("new", "The Tools segment was not affected by the reorganization.", "conflict"),
              ("new", "Widgets operating income was folded into the corporate review this quarter.", "relationship")]
    q = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [],
                 {"old": OLD, "new": dated(synthetic("new", *[t for d, t, _ in quotes if d == "new"]), "2026-05-01", "new")},
                 ("new",), ("old",), measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"},
                 subject_kind="metric", cutoff="2026-06-30")
    out, report = validate_v2(proposal(quotes=quotes), q, Scripted({"scope_change": yes()}))
    assert out.outcome == DECIDED and report.contradictions == []
    assert any("does not name the line" in r for r in report.sufficiency) and any("operating income" in r for r in report.sufficiency)


def test_unaffected_wording_about_another_line_is_no_contradiction():
    text = "Beginning this quarter, the Gadgets business was folded into Widgets, and the Tools segment was not affected."
    doc = dated(synthetic("new", text, NEW_DEF), "2026-05-01", "new")
    q = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {"old": OLD, "new": doc}, ("new",), ("old",),
                 measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"}, subject_kind="metric",
                 cutoff="2026-06-30")
    quotes = [("new", text, "relationship"), ("old", OLD_DEF, "old_definition"), ("new", NEW_DEF, "new_definition")]
    out, report = validate_v2(proposal(quotes=quotes), q, Scripted({"scope_change": yes(text)}))
    assert report.contradictions == [] and out.outcome == DECIDED
