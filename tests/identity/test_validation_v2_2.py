"""End-to-end offline tests for Semantic Validation v2.2 (`P4-04`, Sections 8.1–8.9)."""
from __future__ import annotations

import json

from kpi_extractor.evals.identity_boundary import registry_request
from kpi_extractor.evals.identity_verifier import verifier_prompt
from kpi_extractor.identity.assist import decide, identity_assist_enabled
from kpi_extractor.identity.continuity import continuity_dimensions, is_composition_only_continuity
from kpi_extractor.identity.contracts import SubjectContext, TemporalContext, TimestampValue, fiscal_window_for
from kpi_extractor.identity.passages import SourceText
from kpi_extractor.identity.proposals import parse_proposal
from kpi_extractor.identity.resolver import CONFLICTING, DECIDED, PROPOSED, UNRESOLVED, Line, Question
from kpi_extractor.identity.validation import (AUTHORITY_TIERS, BOUNDED_VERIFIER, DETERMINISTIC_ONLY,
                                               VALIDATOR_VERSION, VerifierAnswer, VerifierRequest, validate_v2)


def _doc(key: str, *paragraphs: str, disclosed_at: str | None = "2026-05-01", role: str = "new",
         reporting_period: dict | None = None, company_id: str = "co_fixture") -> SourceText:
    body = "".join(f"<p>{p}</p>" for p in paragraphs)
    return SourceText(
        key, f"<html><body>{body}</body></html>".encode(), f"https://example.test/{key}.htm",
        disclosed_at=disclosed_at, meta={"company_id": company_id, "role": role},
        reporting_period=reporting_period or {"fiscal_year": "2026", "fiscal_period": "Q1"},
        fiscal_year_end="1231",
    )


def _prop(type_: str, quotes: list[tuple[str, str, str]], **extra):
    return parse_proposal(json.dumps({
        "proposal_id": "p4-04-test", "provenance": "recorded", "type": type_,
        "explanation": "PROPOSER_SECRET_RATIONALE", "confidence": "99%",
        "quotations": [{"document": d, "text": t, "purpose": p} for d, t, p in quotes],
        **extra,
    }))


class RecordingVerifier:
    def __init__(self, fn):
        self.fn = fn
        self.seen: list[VerifierRequest] = []

    def verify(self, request: VerifierRequest) -> VerifierAnswer:
        self.seen.append(request)
        return self.fn(request)


def test_v2_2_version_authority_matrix_and_flag_defaults():
    assert VALIDATOR_VERSION == "identity-validation-v2.2"
    assert AUTHORITY_TIERS["unchanged"] == DETERMINISTIC_ONLY
    assert AUTHORITY_TIERS["authenticity"] == DETERMINISTIC_ONLY
    assert AUTHORITY_TIERS["scope_change"] == BOUNDED_VERIFIER
    assert identity_assist_enabled({}) is False


def test_verifier_request_context_opaque_doc_keys_and_proposer_blindness():
    old_def = "The Widgets segment includes widget hardware."
    new_def = "The Widgets segment includes widget hardware and cloud add-ons."
    folded = "Beginning this quarter, cloud add-ons were folded into Widgets."
    old = _doc("0000123456-25-000001/secret-acme-10q.htm", old_def, disclosed_at="2025-05-01", role="old",
               reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"})
    new = _doc("0000123456-26-000002/secret-acme-10q.htm", folded, new_def, disclosed_at="2026-05-01", role="new",
               reporting_period={"fiscal_year": "2026", "fiscal_period": "Q1"})
    tc = TemporalContext(target_period=fiscal_window_for("FY2026-Q1", "1231"),
                         observation_period=fiscal_window_for("FY2025-Q1", "1231"),
                         cutoff=TimestampValue.parse("2026-06-30"))
    sc = SubjectContext(subject_kind="metric", measure_family="operating_income", canonical_metric="adjusted_ebitda")
    q = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [],
                 {old.key: old, new.key: new}, (new.key,), (old.key,),
                 measure="operating_income", canonical_metric="adjusted_ebitda",
                 subject_kind="metric", temporal=tc, subject_context=sc, fiscal_year_end="1231")

    verifier = RecordingVerifier(lambda req: VerifierAnswer("yes", req.passages[0].id, folded, requirement=req.requirement))
    prop = _prop("REDEFINED", [(new.key, folded, "relationship"), (old.key, old_def, "old_definition"),
                               (new.key, new_def, "new_definition")])
    out, report = validate_v2(prop, q, verifier, strict=True)
    assert (out.outcome, out.type, out.validation_mode) == (DECIDED, "REDEFINED", "strict")
    assert len(verifier.seen) == 1
    req = verifier.seen[0]
    assert req.subject_kind == "metric"
    assert req.measure_family == "operating_income" and req.canonical_metric == "adjusted_ebitda"
    assert req.target_period == "FY2026-Q1" and req.observation_period == "FY2025-Q1"
    assert req.passages[0].document == "doc_1"
    assert req.passages[0].source_role == "new" and req.passages[0].disclosed_at == "2026-05-01"
    prompt = verifier_prompt(req)
    assert "secret-acme" not in prompt and "PROPOSER_SECRET_RATIONALE" not in prompt and "REDEFINED" not in prompt
    # Valid accepted request serialization against backend contract
    req_payload = registry_request("p4-04-case", out, q, "123456")
    assert req_payload["relationships"][0]["type"] == "REDEFINED"
    assert req_payload["relationships"][0]["decided_by"] == "model:p4-04-test"


def test_verifier_response_guards_wrong_requirement_bad_span_exception_and_no_escalation():
    old_def = "The Widgets segment includes widget hardware."
    new_def = "The Widgets segment includes widget hardware and cloud add-ons."
    folded = "Beginning this quarter, cloud add-ons were folded into Widgets."
    old = _doc("old", old_def, disclosed_at="2025-05-01", role="old")
    new = _doc("new", folded, new_def, disclosed_at="2026-05-01", role="new")
    q = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {"old": old, "new": new},
                 ("new",), ("old",), measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"},
                 subject_kind="metric", cutoff="2026-06-30", fiscal_year_end="1231")
    prop = _prop("REDEFINED", [("new", folded, "relationship"), ("old", old_def, "old_definition"),
                               ("new", new_def, "new_definition")])

    # 1. Wrong requirement -> refused (PROPOSED, never DECIDED)
    out_wr, rep_wr = validate_v2(prop, q, RecordingVerifier(lambda r: VerifierAnswer("yes", "p0", folded, requirement="basis_change")))
    assert out_wr.outcome == PROPOSED and any("wrong" in s or "basis_change" in s for s in rep_wr.sufficiency)

    # 2. Nonexistent span -> refused
    out_sp, _ = validate_v2(prop, q, RecordingVerifier(lambda r: VerifierAnswer("yes", "p0", "invented span not in passage")))
    assert out_sp.outcome == PROPOSED

    # 3. Invalid holds -> refused
    out_iv, _ = validate_v2(prop, q, RecordingVerifier(lambda r: VerifierAnswer("maybe", "p0", folded)))
    assert out_iv.outcome == PROPOSED

    # 4. Verifier raises exception -> refused cleanly, never silent acceptance
    def boom(_req):
        raise RuntimeError("verifier timeout")

    out_err, rep_err = validate_v2(prop, q, RecordingVerifier(boom))
    assert out_err.outcome == PROPOSED and any("verifier error" in s for s in rep_err.sufficiency)

    # 5. Verifier holds="no" -> escalates to CONFLICTING
    out_no, rep_no = validate_v2(prop, q, RecordingVerifier(lambda r: VerifierAnswer("no", "p0", folded)))
    assert out_no.outcome == CONFLICTING and rep_no.contradictions


def test_generalized_continuity_dimensions_and_unsupported_same_renamed():
    # Generalized dimension taxonomy: bare scope/operations/composition are entity_operational only (§8.6)
    assert continuity_dimensions("There were no changes to the scope of Widgets.", "operating_income") == {"entity_operational"}
    assert continuity_dimensions("Operations of Widgets remained unchanged.", "operating_income") == {"entity_operational"}
    assert is_composition_only_continuity("There were no changes to segment scope.", "operating_income") is True
    assert is_composition_only_continuity("There were no changes to segment composition or historical results.", "operating_income") is False

    old = _doc("old", "The Widgets segment includes widget hardware.", disclosed_at="2025-05-01", role="old")
    new = _doc("new",
               "Effective Q1 2026, we renamed Widgets to Devices.",
               "There were no changes to the scope of Devices.",
               "There were no changes to the composition or historical results of Devices.",
               disclosed_at="2026-05-01", role="new")
    q_metric = Question("co_fixture", Line.of("Widgets"), Line.of("Devices"), [], {"old": old, "new": new},
                        ("new",), ("old",), measure="operating_income",
                        period={"fiscal_year": "2026", "fiscal_period": "Q1"}, subject_kind="metric",
                        cutoff="2026-06-30", fiscal_year_end="1231")

    # Scope-only continuity on metric RENAMED -> NOT DECIDED (even with a verifier saying yes, verifier cannot establish continuity!)
    prop_scope_only = _prop("RENAMED", [
        ("new", "Effective Q1 2026, we renamed Widgets to Devices.", "relationship"),
        ("new", "There were no changes to the scope of Devices.", "continuity"),
    ])
    v_yes = RecordingVerifier(lambda r: VerifierAnswer("yes", r.passages[0].id, r.passages[0].text))
    out_partial, _ = validate_v2(prop_scope_only, q_metric, v_yes, strict=True)
    assert out_partial.outcome != DECIDED and v_yes.seen == []

    # Complete continuity (composition + historical results) on metric RENAMED -> DECIDED
    prop_complete = _prop("RENAMED", [
        ("new", "Effective Q1 2026, we renamed Widgets to Devices.", "relationship"),
        ("new", "There were no changes to the composition or historical results of Devices.", "continuity"),
    ])
    out_ok, _ = validate_v2(prop_complete, q_metric, strict=True)
    assert (out_ok.outcome, out_ok.type) == (DECIDED, "RENAMED")


def test_omitted_conflicts_undated_change_blocks_continuity_but_post_cutoff_excluded():
    old = _doc("old", "The Widgets segment includes widget hardware.", disclosed_at="2025-05-01", role="old")
    new = _doc("new",
               "Effective Q1 2026, we renamed Widgets to Devices.",
               "There were no changes to the composition or historical results of Devices.",
               "Devices now also includes cloud hosting services.",  # undated credible scope change in eligible doc!
               disclosed_at="2026-05-01", role="new")
    q = Question("co_fixture", Line.of("Widgets"), Line.of("Devices"), [], {"old": old, "new": new},
                 ("new",), ("old",), measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"},
                 subject_kind="metric", cutoff="2026-06-30", fiscal_year_end="1231")
    prop = _prop("RENAMED", [
        ("new", "Effective Q1 2026, we renamed Widgets to Devices.", "relationship"),
        ("new", "There were no changes to the composition or historical results of Devices.", "continuity"),
    ])
    out, rep = validate_v2(prop, q, strict=True)
    assert out.outcome == CONFLICTING and rep.contradictions

    # Same contradictory disclosure in a POST-CUTOFF document must NOT influence historical decision.
    clean_new = _doc("new",
                     "Effective Q1 2026, we renamed Widgets to Devices.",
                     "There were no changes to the composition or historical results of Devices.",
                     disclosed_at="2026-05-01", role="new")
    late_contra = _doc("late", "Devices now also includes cloud hosting services.", disclosed_at="2026-08-01", role="new")
    q_cutoff = Question("co_fixture", Line.of("Widgets"), Line.of("Devices"), [],
                        {"old": old, "new": clean_new, "late": late_contra}, ("new", "late"), ("old",),
                        measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"},
                        subject_kind="metric", cutoff="2026-06-30", fiscal_year_end="1231")
    out_clean, _ = validate_v2(prop, q_cutoff, strict=True)
    assert (out_clean.outcome, out_clean.type) == (DECIDED, "RENAMED")


def test_cardinality_subject_kind_purpose_substitution_and_assist_strict():
    old_def = "The Widgets segment includes widget hardware."
    new_def = "The Widgets segment includes widget hardware and cloud."
    new = _doc("new",
               "Effective Q1 2026, segment information is now presented net of inter-segment sales.",
               "Widgets was redefined to include cloud.",  # undated!
               new_def, disclosed_at="2026-05-01", role="new")
    old = _doc("old", old_def, disclosed_at="2025-05-01", role="old")

    # 1. Entity cannot BASIS_CHANGE
    q_ent = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {"old": old, "new": new},
                     ("new",), ("old",), measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"},
                     subject_kind="entity", cutoff="2026-06-30", fiscal_year_end="1231")
    p_basis = _prop("BASIS_CHANGE", [
        ("new", "Effective Q1 2026, segment information is now presented net of inter-segment sales.", "basis"),
        ("old", old_def, "old_definition"), ("new", new_def, "new_definition"),
    ])
    out_ent, rep_ent = validate_v2(p_basis, q_ent, strict=True)
    assert out_ent.outcome != DECIDED and any("not an entity" in c for c in rep_ent.consistency)

    # 2. Quotation-purpose substitution: undated transition quote tagged as "definition" cannot establish scope_change
    q_met = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {"old": old, "new": new},
                     ("new",), ("old",), measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"},
                     subject_kind="metric", cutoff="2026-06-30", fiscal_year_end="1231")
    p_sub = _prop("REDEFINED", [
        ("new", "Widgets was redefined to include cloud.", "definition"),
        ("old", old_def, "old_definition"), ("new", new_def, "new_definition"),
    ])
    out_sub, _ = validate_v2(p_sub, q_met, strict=True)
    assert out_sub.outcome != DECIDED

    # 3. Invalid SPLIT cardinality (only one successor name and no multi-successor text)
    split_bad_doc = _doc("new", "Effective Q1 2026, Widgets was split into Devices.",
                         "The Devices segment includes widget hardware.", disclosed_at="2026-05-01", role="new")
    q_split = Question("co_fixture", Line.of("Widgets"), Line.of("Devices"), [], {"old": old, "new": split_bad_doc},
                       ("new",), ("old",), measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"},
                       subject_kind="metric", cutoff="2026-06-30", fiscal_year_end="1231")
    p_split = _prop("SPLIT", [
        ("new", "Effective Q1 2026, Widgets was split into Devices.", "relationship"),
        ("old", old_def, "old_definition"), ("new", "The Devices segment includes widget hardware.", "new_definition"),
    ])
    out_sp, rep_sp = validate_v2(p_split, q_split, strict=True)
    assert out_sp.outcome != DECIDED and any("SPLIT" in c for c in rep_sp.consistency)

    # 4. Parametric-knowledge refusal (correct answer with no eligible supporting passage) + assist.decide(strict=True)
    silent = _doc("new", "Widgets revenue grew 12% in Q1 2026.", disclosed_at="2026-05-01", role="new")
    q_silent = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {"old": old, "new": silent},
                        ("new",), ("old",), measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"},
                        subject_kind="metric", cutoff="2026-06-30", fiscal_year_end="1231")

    class ParametricProposer:
        def propose(self, _q, _ctx):
            return {"type": "REDEFINED", "explanation": "I know from training data Widgets changed.", "quotations": []}

    assisted = decide(q_silent, proposer=ParametricProposer(), strict=True)
    assert assisted.path == "deterministic_after_model" and assisted.resolution.outcome == UNRESOLVED


def test_review_fixes_subject_context_measure_omitted_undated_basis_and_constituents():
    # 1. SubjectContext-only measure_family="revenue" (question.measure=None) enforces _wrong_measure in Layer B.
    old = _doc("old", "The Widgets segment includes widget hardware.", disclosed_at="2025-05-01", role="old")
    new = _doc("new",
               "Effective Q1 2026, Widgets operating income was redefined to exclude amortization.",
               "The Widgets segment includes widget hardware and cloud.",
               disclosed_at="2026-05-01", role="new")
    sc_rev = SubjectContext(subject_kind="metric", measure_family="revenue")
    q_sc = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {"old": old, "new": new},
                    ("new",), ("old",), period={"fiscal_year": "2026", "fiscal_period": "Q1"},
                    subject_context=sc_rev, cutoff="2026-06-30", fiscal_year_end="1231")
    prop_op = _prop("REDEFINED", [
        ("new", "Effective Q1 2026, Widgets operating income was redefined to exclude amortization.", "relationship"),
        ("old", "The Widgets segment includes widget hardware.", "old_definition"),
        ("new", "The Widgets segment includes widget hardware and cloud.", "new_definition"),
    ])
    out_sc, rep_sc = validate_v2(prop_op, q_sc, strict=True)
    assert out_sc.outcome != DECIDED and any("operating income" in s for s in rep_sc.sufficiency)

    # 2. Undated BASIS_CHANGE statement not matching _CHANGED still blocks RENAMED on Phase 4 TemporalContext.
    new_basis = _doc("new",
                     "Effective Q1 2026, we renamed Widgets to Devices.",
                     "There were no changes to the composition or historical results of Devices.",
                     "Devices segment profit is now presented net of inter-segment sales.",
                     disclosed_at="2026-05-01", role="new")
    tc = TemporalContext(target_period=fiscal_window_for("FY2026-Q1", "1231"), cutoff=TimestampValue.parse("2026-06-30"))
    q_p4 = Question("co_fixture", Line.of("Widgets"), Line.of("Devices"), [], {"old": old, "new": new_basis},
                    ("new",), ("old",), measure="operating_income", subject_kind="metric",
                    temporal=tc, fiscal_year_end="1231")
    prop_ren = _prop("RENAMED", [
        ("new", "Effective Q1 2026, we renamed Widgets to Devices.", "relationship"),
        ("new", "There were no changes to the composition or historical results of Devices.", "continuity"),
    ])
    out_b, rep_b = validate_v2(prop_ren, q_p4, strict=True)
    assert out_b.outcome == CONFLICTING and rep_b.contradictions

    # 3. "constituents" alone is entity_operational only and held on metric questions.
    assert is_composition_only_continuity("The constituents of Devices remained unchanged.", "operating_income") is True
