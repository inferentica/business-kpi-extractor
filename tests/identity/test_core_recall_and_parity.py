"""Offline regression tests for retrieval, recall, source-role fail-closed, runtime/eval parity, and AI attribution.

Every document here is SYNTHETIC (no issuer-specific rules, no real filing excerpts, zero model calls).
"""
from __future__ import annotations

import json
from types import SimpleNamespace

from kpi_extractor.evals.identity_model_eval import CaseResult, FakeTransport, Client, Limits, Pricing, fake_reply, run_case
from kpi_extractor.evals.identity_resolve import holdout_inputs, question_of
from kpi_extractor.evals.identity_verifier import finish
from kpi_extractor.evals.score import score_evaluation
from kpi_extractor.identity.assist import decide
from kpi_extractor.identity.passages import SourceText
from kpi_extractor.identity.proposals import parse_proposal, proposal_context
from kpi_extractor.identity.resolver import DECIDED, UNRESOLVED, Question, resolve
from kpi_extractor.identity.statements import Line, defines, find_statements, with_document_aliases
from kpi_extractor.identity.validation import context_of, validate_v2
from kpi_extractor.steps.registry_identity import _source_text_from_doc
from tests.identity.conftest import synthetic


def _doc(key: str, *paragraphs: str, disclosed_at: str = "2026-05-01", role: str | None = "new",
         reporting_period: dict | None = None, fiscal_year_end: str | None = "1231") -> SourceText:
    base = synthetic(key, *paragraphs)
    meta = {"company_id": "co_fixture"}
    if role:
        meta["role"] = role
    return SourceText(key, base.raw, base.url, disclosed_at=disclosed_at,
                      reporting_period=reporting_period, fiscal_year_end=fiscal_year_end, meta=meta)


# 1. Source-role fail-closed behavior (no cross-case role leakage; single-side fails closed)
def test_source_role_isolation_and_fail_closed_when_single_sided(tmp_path):
    # Write two synthetic filings into a local sources cache tree
    f1 = tmp_path / "0001" / "acc-24" / "doc24.htm"
    f2 = tmp_path / "0001" / "acc-25" / "doc25.htm"
    f1.parent.mkdir(parents=True)
    f2.parent.mkdir(parents=True)
    f1.write_text("<html><body><p>Alpha segment includes widgets.</p></body></html>", encoding="utf-8")
    f2.write_text("<html><body><p>Effective Q1 2025, Alpha segment was realigned.</p></body></html>", encoding="utf-8")

    # Case 1 supplies explicit roles; Case 2 omits roles on the EXACT same files (with no reporting_period -> must fail closed!)
    cases = [
        {
            "id": "C1", "cik": "0001", "effective_from": "FY2025-Q1", "cutoff": "2025-06-30",
            "old_label": "Alpha", "new_label": "Alpha", "measure": "revenue", "subject_kind": "metric",
            "documents": [
                {"accession": "acc-24", "document": "doc24.htm", "form": "10-K", "filed": "2025-02-20", "role": "old"},
                {"accession": "acc-25", "document": "doc25.htm", "form": "10-Q", "filed": "2025-05-01", "role": "new"},
            ],
        },
        {
            "id": "C2", "cik": "0001", "effective_from": "FY2025-Q1", "cutoff": "2025-06-30",
            "old_label": "Alpha", "new_label": "Alpha", "measure": "revenue", "subject_kind": "metric",
            "documents": [
                {"accession": "acc-24", "document": "doc24.htm", "form": "10-K", "filed": "2025-02-20"},
                {"accession": "acc-25", "document": "doc25.htm", "form": "10-Q", "filed": "2025-05-01"},
            ],
        },
    ]
    inputs, sources, missing = holdout_inputs(cases, tmp_path)
    assert not missing
    q1 = question_of(inputs["cases"][0], sources)
    q2 = question_of(inputs["cases"][1], sources)
    assert context_of(q1, q1.cutoff)["source_roles"] == "checked"
    # C2 has no roles AND no iXBRL/cover reporting periods -> MUST fail closed as unknown (never leak C1's roles!)
    assert context_of(q2, q2.cutoff)["source_roles"] == "unknown"


# 2. Runtime / evaluation parity
def test_runtime_eval_parity_calendar_extraction_and_cutoff_scoping():
    # Runtime _source_text_from_doc extracts iXBRL fiscal calendar when caller passes None
    ix_html = (
        '<html><ix:header><ix:nonNumeric name="dei:DocumentType">10-Q</ix:nonNumeric>'
        '<ix:nonNumeric name="dei:CurrentFiscalYearEndDate">--12-31</ix:nonNumeric>'
        '<ix:nonNumeric name="dei:DocumentPeriodEndDate">2026-03-31</ix:nonNumeric></ix:header>'
        '<body><p>Test filing.</p></body></html>'
    ).encode()
    doc = SimpleNamespace(raw=ix_html, form="10-Q", accession="acc-1", accepted="2026-05-01", company_id="co_1", registration=None)
    st = _source_text_from_doc(doc, "k1", "new", None, None)
    assert st is not None and st.fiscal_year_end == "1231" and st.reporting_period == {"fiscal_year": "2026", "fiscal_period": "Q1"}

    # Missing metadata still stays None (never guesses 1231)
    plain_doc = SimpleNamespace(raw=b"<html><body><p>No dates.</p></body></html>", form="10-Q", accession="acc-2",
                                accepted="2026-05-01", company_id="co_1", registration=None)
    st_plain = _source_text_from_doc(plain_doc, "k2", "new", None, None)
    assert st_plain is not None and st_plain.fiscal_year_end is None and st_plain.reporting_period is None

    # run_case() and runtime decide(strict=True) both enforce cutoff scoping identically
    old = _doc("old", "Alpha includes widgets.", disclosed_at="2025-02-20", role="old",
               reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"})
    in_time = _doc("in_time", "Alpha revenue grew 4%.", disclosed_at="2025-05-01", role="new",
                   reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"})
    late = _doc("late", "Effective Q1 2025, Alpha was realigned to include gadgets.",
                "Alpha includes widgets and gadgets.", disclosed_at="2025-08-01", role="new",
                reporting_period={"fiscal_year": "2025", "fiscal_period": "Q2"})
    q = Question("co_fixture", Line.of("Alpha"), Line.of("Alpha"), [],
                 {"old": old, "in_time": in_time, "late": late}, ("in_time", "late"), ("old",),
                 measure="revenue", subject_kind="metric", period={"fiscal_year": "2025", "fiscal_period": "Q1"},
                 cutoff="2025-06-30", fiscal_year_end="1231")
    rt = decide(q, strict=True)
    ev = run_case("parity-1", q, "A", None, "r1", validator="v2", strict_context=True)
    assert rt.resolution.outcome == UNRESOLVED and ev.deterministic == "UNCERTAIN"

    # Measure-aware is_off_topic in find_statements: goodwill statement allowed for measure="assets", blocked for "revenue"
    gw_doc = _doc("new", "Effective Q1 2025, Alpha goodwill was realigned following the segment reorganization.",
                  disclosed_at="2025-05-01", role="new", reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"})
    assert len(find_statements(gw_doc, Line.of("Alpha"), Line.of("Alpha"), measure="assets")) == 1
    assert len(find_statements(gw_doc, Line.of("Alpha"), Line.of("Alpha"), measure="revenue")) == 0


# 3. Correct attribution of incremental AI-assisted decisions
def test_incremental_ai_attribution_in_finish_and_score():
    # In Mode B, a deterministic decision MUST stay attributed to deterministic even if a replay row has a validated proposal
    row_b = CaseResult(id="S1", deterministic="REDEFINED", deterministic_outcome=DECIDED,
                       validator_outcome=DECIDED, validator_type="REDEFINED")
    finish(row_b, "B")
    assert row_b.final == "REDEFINED" and row_b.final_by == "deterministic"

    # In Mode B, when deterministic abstained, a validated proposal is attributed to model_assisted
    row_b_ai = CaseResult(id="S2", deterministic="UNCERTAIN", deterministic_outcome=UNRESOLVED,
                          validator_outcome=DECIDED, validator_type="RENAMED")
    finish(row_b_ai, "B")
    assert row_b_ai.final == "RENAMED" and row_b_ai.final_by == "model_assisted"

    # In score_evaluation(), a valid PG17-ready model decision with an extra unused quote dropped in report.sufficiency
    # is properly attributed as supported (G1=0, G4=1/1), whereas a missing requirement or un-reopened evidence fails closed.
    good_case = {
        "id": "M1", "company_id": "cik:1", "reference": "REDEFINED",
        "deterministic": "UNCERTAIN", "final": "REDEFINED", "final_by": "model_assisted",
        "report": {
            "authenticity": [],
            "sufficiency": ["B: scope: undated passage cannot bind to 2026 Q1"],
            "consistency": [],
            "contradictions": [],
            "requirements": {"scope_change": "verified", "old_definition": "deterministic", "new_definition": "deterministic"},
        },
        "registry_request": {
            "decision_evidence": [{"ref": "q1", "verification": {"reopened": True, "reader": "identity-statements"}}],
            "relationships": [{"type": "REDEFINED"}],
        },
    }
    bad_case = {
        "id": "M2", "company_id": "cik:2", "reference": "REDEFINED",
        "deterministic": "UNCERTAIN", "final": "REDEFINED", "final_by": "model_assisted",
        "report": {
            "authenticity": [], "sufficiency": [], "consistency": [], "contradictions": [],
            "requirements": {"scope_change": "verified", "old_definition": "deterministic", "new_definition": "deterministic"},
        },
        "registry_request": {
            "decision_evidence": [{"ref": "q1", "verification": {"reopened": False, "reader": "identity-statements"}}],
            "relationships": [{"type": "REDEFINED"}],
        },
    }
    sc_good = score_evaluation([good_case], expected_ids=["M1"])
    assert sc_good["gates"]["G1"]["model_unsupported"] == 0 and sc_good["gates"]["G4"]["model_covered"] == 1
    sc_bad = score_evaluation([bad_case], expected_ids=["M2"])
    assert sc_bad["gates"]["G1"]["model_unsupported"] == 1 and sc_bad["gates"]["G4"]["model_covered"] == 0


# 4. Retrieval & semantic understanding (issuer-declared acronyms, line names, proposal_context, defines verbs)
def test_issuer_declared_aliases_line_names_defines_and_proposal_context():
    doc = _doc(
        "new",
        'We operate in two reportable segments: Industrial Precision Solutions ("IPS") and Advanced Technology Solutions ("ATS"). '
        'Effective January 1, 2025, the Motion unit was transferred from the IPS segment to the ATS segment due to a reorganization.',
        "The IPS segment manufactures precision dispensing systems for industrial clients.",
        "The ATS segment provides automated test systems for electronics manufacturers.",
        disclosed_at="2025-05-01", role="new", reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"},
    )
    old_doc = _doc(
        "old",
        'Industrial Precision Solutions ("IPS") manufactures precision dispensing and motion systems.',
        disclosed_at="2024-03-01", role="old", reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"},
    )
    old_l = with_document_aliases(doc, Line.of("Industrial Precision Solutions"))
    new_l = with_document_aliases(doc, Line.of("Advanced Technology Solutions"))
    assert "IPS" in old_l.names and old_l.count(("Industrial Precision Solutions", "IPS")) == 1
    assert "ATS" in new_l.names

    q = Question("co_fixture", Line.of("Industrial Precision Solutions"), Line.of("Advanced Technology Solutions"), [],
                 {"old": old_doc, "new": doc}, ("new",), ("old",), measure="revenue", subject_kind="entity",
                 period={"fiscal_year": "2025", "fiscal_period": "Q1"}, cutoff="2025-06-30", fiscal_year_end="1231")
    res = resolve(q, strict=True)
    assert (res.outcome, res.type) == (DECIDED, "RECLASSIFIED")

    # Multi-word financial line labels, `, net` suffix, quoted generic names, and segment description verbs
    assert Line.of("Operating income").found_in("Segment Operating income is the CODM measure.")
    assert Line.of("Total revenues").found_in("Total revenues include homebuilding sales.")
    assert Line.of("Product revenue, net").found_in("The Company began recognizing product revenues in Q2 2026.")
    assert Line.of("Other").found_in('Remaining units are reported in an all other category ("Other").')
    assert defines("The Services segment provides insurance-related claims administration.", Line.of("Services"))
    assert not defines("The Services segment provides 40% growth driven by pricing.", Line.of("Services"))

    # proposal_context() carries opaque source metadata and includes structural sentences with $ amounts
    dollar_doc = _doc(
        "new",
        "Effective Q1 2025, the impact of this recast was to reclassify approximately $57.9 million of Net revenues from Products to Services and software.",
        "Services and software includes cloud subscriptions and support.",
        disclosed_at="2025-05-01", role="new", reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"},
    )
    q_d = Question("co_fixture", Line.of("Services and software"), Line.of("Services and software"), [],
                   {"old": old_doc, "new": dollar_doc}, ("new",), ("old",), measure="revenue", subject_kind="metric",
                   period={"fiscal_year": "2025", "fiscal_period": "Q1"}, cutoff="2025-06-30", fiscal_year_end="1231")
    ctx = proposal_context(q_d)
    assert any("$57.9 million" in item["text"] for item in ctx)
    assert all(item.get("reporting_period") and item.get("source_role") for item in ctx)


# 5. Adversarial alias-cardinality & collective-alias safety regressions (Independent Review findings)
def test_alias_cardinality_in_structural_and_collective_generic_alias_rejection():
    # BLOCKING #1: a single line + its own issuer-declared alias MUST count as 1 in _structural(), NEVER 2 (no false MERGED/SPLIT!)
    old_doc = _doc("old", 'Alpha Precision ("AP") manufactures valves.', disclosed_at="2024-03-01", role="old",
                   reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"})
    new_doc = _doc(
        "new",
        'Effective Q1 2025, Alpha Precision ("AP") was combined into Gamma Solutions.',
        "Gamma Solutions manufactures valves and pumps.",
        disclosed_at="2025-05-01", role="new", reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"},
    )
    q_one = Question("co_fixture", Line.of("Alpha Precision"), Line.of("Gamma Solutions"), [],
                     {"old": old_doc, "new": new_doc}, ("new",), ("old",), measure="revenue", subject_kind="entity",
                     period={"fiscal_year": "2025", "fiscal_period": "Q1"}, cutoff="2025-06-30", fiscal_year_end="1231")
    res_one = resolve(q_one, strict=True)
    assert res_one.type != "MERGED"

    # BLOCKING #2: collective multi-line aliases and generic/lowercase nouns MUST NOT bind to a single line!
    coll_doc = _doc(
        "new",
        'Segment Alpha and Segment Beta (collectively, "AB") are described below. '
        'Segment Beta ("segment") and Segment Beta ("business") and Segment Beta ("Company") operate globally.',
        disclosed_at="2025-05-01", role="new", reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"},
    )
    beta_l = with_document_aliases(coll_doc, Line.of("Segment Beta"))
    assert beta_l.names == ("Segment Beta",)
