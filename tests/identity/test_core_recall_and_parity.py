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


# 6. Output token limit, quarter-of-FY-ended temporal binding, and same-block transition linking
def test_output_limit_and_temporal_binding_improvements():
    from kpi_extractor.evals.identity_model_eval import Limits
    from kpi_extractor.identity.temporal import bind_passage_time, temporal_problem

    assert Limits().max_output_tokens == 16000

    # Quarter of fiscal year ended date -> binds to exact quarter, not FY
    src_q4 = _doc(
        "fy24",
        "During the fourth quarter of our fiscal year ended December 28, 2024, we revised our reportable segments.",
        disclosed_at="2025-02-20", role="new", reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"},
    )
    q_q4 = Question("co_fixture", Line.of("Alpha"), Line.of("Beta"), [], {"fy24": src_q4}, ("fy24",), ("fy24",),
                    measure="revenue", subject_kind="metric", period={"fiscal_year": "2024", "fiscal_period": "Q4"},
                    cutoff="2025-03-31", fiscal_year_end="1228")
    b_q4 = bind_passage_time("During the fourth quarter of our fiscal year ended December 28, 2024, we revised our reportable segments.", src_q4, q_q4)
    assert b_q4.period is not None and (str(b_q4.period.fiscal_year), b_q4.period.fiscal_period) == ("2024", "Q4")
    assert temporal_problem("During the fourth quarter of our fiscal year ended December 28, 2024, we revised our reportable segments.",
                            "relationship", q_q4, src_q4, strict=True) is None

    # Same-block _PARA_LINK after ceased operations / modified segment performance measure binds cleanly; standalone undated still fails closed
    s1 = "In February 2025, we ceased business operations at our Western plant."
    s2 = "Accordingly, our Western business, previously disclosed as the Western segment, is reported as a discontinued operation."
    s3 = "The Western segment is reported as a discontinued operation."
    src_disc = _doc("q1_25", f"{s1} {s2}", s3, disclosed_at="2025-05-01", role="new",
                    reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"})
    q_disc = Question("co_fixture", Line.of("Western"), Line.of(""), [], {"q1_25": src_disc}, ("q1_25",), ("q1_25",),
                      measure="revenue", subject_kind="entity", period={"fiscal_year": "2025", "fiscal_period": "Q1"},
                      cutoff="2025-06-30", fiscal_year_end="1231")
    sents_disc = list(src_disc.sentences())
    p_s2 = next(src_disc.sentence_passage(b, i, t) for b, i, t in sents_disc if t == s2)
    p_s3 = next(src_disc.sentence_passage(b, i, t) for b, i, t in sents_disc if t == s3)
    assert temporal_problem(s2, "relationship", q_disc, src_disc, p_s2, strict=True) is None
    assert temporal_problem(s3, "relationship", q_disc, src_disc, p_s3, strict=True) is not None
    # Coarser FY still cannot bind to Q1
    assert temporal_problem("In fiscal 2025, we changed our segment measure.", "relationship", q_disc, src_disc, strict=True) is not None


# 7. Independent per-entity evidence in MERGED transitions & same-company multi-subject reconciliation
def test_independent_entity_evidence_and_same_company_entity_kind_reconciliation():
    from kpi_extractor.evals.identity_boundary import reconcile_company_entity_kinds, registry_request
    from kpi_extractor.identity.proposals import parse_proposal
    from kpi_extractor.identity.validation import validate_v2

    old_doc = _doc(
        "0000000000-24-000001/old.htm",
        "Sparkling Wines includes our domestic wine brands.",
        "Craft Vodka includes our distilled vodka brands.",
        "Specialty Portfolio includes ready-to-drink brands.",
        disclosed_at="2024-06-01", role="old", reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"},
    )
    new_doc = _doc(
        "0000000000-25-000002/new.htm",
        "Effective Q1 2025, we merged Sparkling Wines and Craft Vodka into Specialty Portfolio.",
        "Effective Q1 2025, Specialty Portfolio was redefined to include Sparkling Wines and Craft Vodka.",
        "Specialty Portfolio now includes ready-to-drink, Sparkling Wines, and Craft Vodka brands.",
        disclosed_at="2025-06-01", role="new", reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"},
    )
    srcs = {old_doc.key: old_doc, new_doc.key: new_doc}
    q_ent = Question("co_fixture", Line.of("Sparkling Wines / Craft Vodka"), Line.of("Specialty Portfolio"), [],
                     srcs, (new_doc.key,), (old_doc.key,), measure="revenue", subject_kind="entity",
                     period={"fiscal_year": "2025", "fiscal_period": "Q1"}, cutoff="2025-07-01", fiscal_year_end="1231")
    ctx = proposal_context(q_ent)
    assert any("Sparkling Wines includes" in item["text"] for item in ctx)
    assert any("Craft Vodka includes" in item["text"] for item in ctx)

    prop_ent = parse_proposal({
        "proposal_id": "merge-ent", "provenance": "synthetic", "type": "MERGED",
        "quotations": [
            {"document": new_doc.key, "text": "Effective Q1 2025, we merged Sparkling Wines and Craft Vodka into Specialty Portfolio.", "purpose": "relationship"},
            {"document": old_doc.key, "text": "Sparkling Wines includes our domestic wine brands.", "purpose": "old_definition"},
            {"document": old_doc.key, "text": "Craft Vodka includes our distilled vodka brands.", "purpose": "old_definition"},
            {"document": new_doc.key, "text": "Specialty Portfolio now includes ready-to-drink, Sparkling Wines, and Craft Vodka brands.", "purpose": "new_definition"},
        ],
    })
    res_ent, _ = validate_v2(prop_ent, q_ent, strict=True)
    assert res_ent.outcome == DECIDED and res_ent.type == "MERGED"
    req_ent = registry_request("c1#1", res_ent, q_ent, "123456")
    ents = {e["entity_key"]: e for e in req_ent["entities"]}
    ev_by_ref = {f"&{e['ref']}": e["quote"] for e in req_ent["decision_evidence"]}
    # Each entity cites ONLY its own definition evidence, never a sibling's!
    assert len(ents["sparkling_wines"]["evidence_ids"]) == 1 and "Sparkling Wines" in ev_by_ref[ents["sparkling_wines"]["evidence_ids"][0]]
    assert len(ents["craft_vodka"]["evidence_ids"]) == 1 and "Craft Vodka" in ev_by_ref[ents["craft_vodka"]["evidence_ids"][0]]
    assert ents["sparkling_wines"]["evidence_ids"] != ents["craft_vodka"]["evidence_ids"]

    # Same-company sibling metric subject on Specialty Portfolio reconciles entity.kind to "segment" cleanly!
    q_met = Question("co_fixture", Line.of("Specialty Portfolio"), Line.of("Specialty Portfolio"), [],
                     srcs, (new_doc.key,), (old_doc.key,), measure="revenue", subject_kind="metric",
                     period={"fiscal_year": "2025", "fiscal_period": "Q1"}, cutoff="2025-07-01", fiscal_year_end="1231")
    prop_met = parse_proposal({
        "proposal_id": "redef-met", "provenance": "synthetic", "type": "REDEFINED",
        "quotations": [
            {"document": new_doc.key, "text": "Effective Q1 2025, Specialty Portfolio was redefined to include Sparkling Wines and Craft Vodka.", "purpose": "relationship"},
            {"document": old_doc.key, "text": "Specialty Portfolio includes ready-to-drink brands.", "purpose": "old_definition"},
            {"document": new_doc.key, "text": "Specialty Portfolio now includes ready-to-drink, Sparkling Wines, and Craft Vodka brands.", "purpose": "new_definition"},
        ],
    })
    res_met, _ = validate_v2(prop_met, q_met, strict=True)
    assert res_met.outcome == DECIDED and res_met.type == "REDEFINED"
    req_met = registry_request("c1#2", res_met, q_met, "123456")
    batch = [{"registry_request": req_ent}, {"registry_request": req_met}]
    reconcile_company_entity_kinds(batch)
    ents_after = {e["entity_key"]: e["kind"] for e in req_ent["entities"]}
    assert ents_after["specialty_portfolio"] == "segment"
    assert ents_after["sparkling_wines"] == "business_unit" and ents_after["craft_vodka"] == "business_unit"


# 8. Issuer-grounded resolution of unknown `other_kpi` contexts + fail-closed safety + score.py authenticity check
def test_issuer_grounded_other_kpi_resolution_and_fail_closed_safety():
    from kpi_extractor.evals.score import score_evaluation
    from kpi_extractor.identity.assist import scoped_question
    from kpi_extractor.identity.validation import context_of

    # Grounded metric (LAE expanded to loss adjustment expenses) + grounded ARR + grounded entity
    doc_kpi = _doc(
        "new",
        "Beginning in Q3 2026, the Company introduced net reserve for losses and loss adjustment expenses before impact of ADC.",
        "Subscription ARR is calculated as the annualized recurring contract value of active customer subscriptions.",
        "Effective July 1, 2026, Alpha Holdings, Inc. changed its corporate name to Beta Corp.",
        disclosed_at="2026-10-15", role="new", reporting_period={"fiscal_year": "2026", "fiscal_period": "Q3"},
    )
    q_lae = scoped_question(Question("co_fixture", Line.of(""), Line.of("Net reserve for losses and LAE before impact of ADC"), [],
                                     {"new": doc_kpi}, ("new",), ("new",), measure="other_kpi", subject_kind="metric",
                                     period={"fiscal_year": "2026", "fiscal_period": "Q3"}, cutoff="2026-11-01"), strict=True)
    assert q_lae.measure == "financial_position" and q_lae.canonical_metric and context_of(q_lae, q_lae.cutoff)["measure"] == "checked"

    q_arr = scoped_question(Question("co_fixture", Line.of("Subscription ARR"), Line.of("Subscription ARR"), [],
                                     {"new": doc_kpi}, ("new",), ("new",), measure="other_kpi", subject_kind="metric",
                                     period={"fiscal_year": "2026", "fiscal_period": "Q3"}, cutoff="2026-11-01"), strict=True)
    assert q_arr.measure == "other_kpi" and q_arr.canonical_metric == "subscription_arr" and context_of(q_arr, q_arr.cutoff)["measure"] == "checked"

    q_ent = scoped_question(Question("co_fixture", Line.of("Alpha Holdings, Inc."), Line.of("Beta Corp."), [],
                                     {"new": doc_kpi}, ("new",), ("new",), measure="other_kpi", subject_kind="entity",
                                     period={"fiscal_year": "2026", "fiscal_period": "Q3"}, cutoff="2026-11-01"), strict=True)
    assert q_ent.canonical_metric == "entity_identity" and context_of(q_ent, q_ent.cutoff)["measure"] == "checked"

    # Fail-closed: generic label OR post-cutoff-only filing MUST stay unknown!
    q_generic = scoped_question(Question("co_fixture", Line.of("Custom Metric A"), Line.of("Custom Metric A"), [],
                                         {"new": doc_kpi}, ("new",), ("new",), measure="other_kpi", subject_kind="metric",
                                         period={"fiscal_year": "2026", "fiscal_period": "Q3"}, cutoff="2026-11-01"), strict=True)
    assert q_generic.canonical_metric is None and context_of(q_generic, q_generic.cutoff)["measure"] == "unknown"

    q_late = scoped_question(Question("co_fixture", Line.of("Subscription ARR"), Line.of("Subscription ARR"), [],
                                      {"new": doc_kpi}, ("new",), ("new",), measure="other_kpi", subject_kind="metric",
                                      period={"fiscal_year": "2026", "fiscal_period": "Q3"}, cutoff="2026-09-01"), strict=True)
    assert q_late.canonical_metric is None and context_of(q_late, q_late.cutoff)["measure"] == "unknown"

    # score.py fail-closed when report.authenticity is non-empty
    auth_bad = {
        "id": "M3", "company_id": "cik:3", "reference": "REDEFINED",
        "deterministic": "UNCERTAIN", "final": "REDEFINED", "final_by": "model_assisted",
        "report": {"authenticity": ["A: quote not found"], "sufficiency": [], "consistency": [], "contradictions": [],
                   "requirements": {"scope_change": "verified", "old_definition": "deterministic", "new_definition": "deterministic"}},
        "registry_request": {"decision_evidence": [{"ref": "q1", "verification": {"reopened": True}}]},
    }
    assert score_evaluation([auth_bad], expected_ids=["M3"])["gates"]["G1"]["model_unsupported"] == 1

    # BLOCKING #1 regression: bound other_kpi metric MUST STILL reject cross-measure passages (e.g. Adjusted EBITDA / total debt)!
    from kpi_extractor.identity.proposals import parse_proposal
    from kpi_extractor.identity.validation import validate_v2
    doc_xm = _doc(
        "new",
        "Subscription ARR is calculated as the annualized recurring contract value of active customer subscriptions.",
        "Effective Q3 2026, Subscription ARR adjusted EBITDA increased due to lower operating expenses.",
        disclosed_at="2026-10-15", role="new", reporting_period={"fiscal_year": "2026", "fiscal_period": "Q3"},
    )
    q_arr_xm = scoped_question(Question("co_fixture", Line.of("Subscription ARR"), Line.of("Subscription ARR"), [],
                                        {"new": doc_xm}, ("new",), ("new",), measure="other_kpi", subject_kind="metric",
                                        period={"fiscal_year": "2026", "fiscal_period": "Q3"}, cutoff="2026-11-01"), strict=True)
    p_xm = parse_proposal({
        "proposal_id": "arr-xm", "provenance": "synthetic", "type": "BASIS_CHANGE",
        "quotations": [{"document": "new", "text": "Effective Q3 2026, Subscription ARR adjusted EBITDA increased due to lower operating expenses.", "purpose": "relationship"}],
    })
    res_xm, rep_xm = validate_v2(p_xm, q_arr_xm, strict=True)
    assert res_xm.outcome != DECIDED and any("not the series' other kpi" in s for s in rep_xm.sufficiency)

    # BLOCKING #2 regression: GAAP abbreviation expansion (R&D, SG&A, LAE) MUST preserve 1 core per part in Layer C cardinality!
    from kpi_extractor.identity.verifier_contract import _distinct_cores, cardinality_and_subject_problems
    assert len(_distinct_cores(Line.of("R&D"))) == 1
    assert len(_distinct_cores(Line.of("SG&A"))) == 1
    assert len(_distinct_cores(Line.of("Net reserve for losses and LAE"))) == 1
    q_sga = Question("co_fixture", Line.of("SG&A"), Line.of("Selling Expenses / General & Administrative"), [], {}, (), (),
                     measure="cost_expense", subject_kind="metric", period={"fiscal_year": "2026", "fiscal_period": "Q1"}, cutoff="2026-06-01")
    p_split = parse_proposal({"proposal_id": "sga-split", "provenance": "synthetic", "type": "SPLIT", "quotations": []})
    assert cardinality_and_subject_problems(p_split, q_sga, []) == []


# 9. Em-dash bullets, multi-word lowercase & CODM defines(), BEGUN recognizing, RECLASSIFIED cardinality, entity measure
def test_em_dash_codm_defines_begun_reclassified_cardinality_and_entity_evidence():
    from kpi_extractor.identity.proposals import parse_proposal
    from kpi_extractor.identity.statements import BEGUN, defines, kinds_of
    from kpi_extractor.identity.validation import validate_v2
    from kpi_extractor.identity.verifier_contract import cardinality_and_subject_problems

    # Em-dash bullet normalization & multi-word lowercase defines()
    bullet = "•Signal and Power Solutions—This segment, which includes connectors and cables, provides engineered assemblies."
    assert Line.of("Signal and Power Solutions").found_in(bullet)
    assert defines(bullet, Line.of("Signal and Power Solutions"))

    lower_def = "Other consists of a non-reportable operating segment (beverage packaging, other) that manufactures aluminum cans."
    assert defines(lower_def, Line.of("Beverage packaging, other"))

    # CODM performance-measure definition (with negation/contrast guard) & BEGUN recognizing & goodwill core separation
    from kpi_extractor.identity.statements import core
    codm_def = "We evaluate our performance based on income from operations before interest expense and taxes."
    assert defines(codm_def, Line.of("Income from operations before interest expense and taxes"), measure="operating_income")
    assert not defines("We evaluate segment performance based on Adjusted EBITDA rather than Operating income.",
                       Line.of("Operating income"), measure="operating_income")
    assert core("Alpha goodwill") != core("Alpha")
    assert BEGUN in kinds_of("The Company began recognizing product revenues following regulatory approval in August 2026.")

    # Layer C RECLASSIFIED cardinality: 2->1 must be MERGED, 1->2 must be SPLIT; 1->1 allowed
    q_2to1 = Question("co_fixture", Line.of("Region A / Region Other"), Line.of("Region A"), [], {}, (), (),
                      measure="revenue", subject_kind="entity", period={"fiscal_year": "2026", "fiscal_period": "Q1"}, cutoff="2026-06-01")
    p_rec = parse_proposal({"proposal_id": "r1", "provenance": "synthetic", "type": "RECLASSIFIED", "quotations": []})
    assert any("use MERGED" in m for m in cardinality_and_subject_problems(p_rec, q_2to1, []))
    q_1to2 = Question("co_fixture", Line.of("Legacy"), Line.of("Core A / Core B"), [], {}, (), (),
                      measure="revenue", subject_kind="entity", period={"fiscal_year": "2026", "fiscal_period": "Q1"}, cutoff="2026-06-01")
    assert any("use SPLIT" in m for m in cardinality_and_subject_problems(p_rec, q_1to2, []))

    # Entity-level structural SPLIT mentioning segment profit measure is NOT falsely rejected as cross-measure;
    # Metric-level cross-measure (operating_income passage for revenue metric) is STILL rejected!
    d_old = _doc("old", "We operate as one reportable segment.", disclosed_at="2025-05-01", role="old",
                 reporting_period={"fiscal_year": "2025", "fiscal_period": "FY"})
    d_new = _doc(
        "new",
        "Effective Q1 2026, our portfolio was split into two reportable segments, Alpha Platform and Beta Solutions, with segment profit updated to operating income.",
        "Alpha Platform includes security software.",
        "Beta Solutions includes identity services.",
        disclosed_at="2026-05-01", role="new", reporting_period={"fiscal_year": "2026", "fiscal_period": "Q1"},
    )
    q_ent = Question("co_fixture", Line.of("One reportable segment"), Line.of("Alpha Platform / Beta Solutions"), [],
                     {"old": d_old, "new": d_new}, ("new",), ("old",), measure="revenue", subject_kind="entity",
                     period={"fiscal_year": "2026", "fiscal_period": "Q1"}, cutoff="2026-06-30", fiscal_year_end="1231")
    p_sp = parse_proposal({
        "proposal_id": "ent-split", "provenance": "synthetic", "type": "SPLIT",
        "quotations": [
            {"document": "new", "text": "Effective Q1 2026, our portfolio was split into two reportable segments, Alpha Platform and Beta Solutions, with segment profit updated to operating income.", "purpose": "relationship"},
            {"document": "old", "text": "We operate as one reportable segment.", "purpose": "old_definition"},
            {"document": "new", "text": "Alpha Platform includes security software.", "purpose": "new_definition"},
            {"document": "new", "text": "Beta Solutions includes identity services.", "purpose": "new_definition"},
        ],
    })
    res_e, rep_e = validate_v2(p_sp, q_ent, strict=True)
    assert res_e.outcome != "conflicting" and not any("not the series' revenue" in s for s in rep_e.sufficiency)
    q_met = Question("co_fixture", Line.of("Alpha Platform"), Line.of("Alpha Platform"), [],
                     {"old": d_old, "new": d_new}, ("new",), ("old",), measure="revenue", subject_kind="metric",
                     period={"fiscal_year": "2026", "fiscal_period": "Q1"}, cutoff="2026-06-30", fiscal_year_end="1231")
    p_met_xm = parse_proposal({
        "proposal_id": "met-xm", "provenance": "synthetic", "type": "BASIS_CHANGE",
        "quotations": [{"document": "new", "text": "Effective Q1 2026, our portfolio was split into two reportable segments, Alpha Platform and Beta Solutions, with segment profit updated to operating income.", "purpose": "relationship"}],
    })
    res_m, rep_m = validate_v2(p_met_xm, q_met, strict=True)
    assert res_m.outcome != DECIDED and any("not the series' revenue" in s for s in rep_m.sufficiency)

    # _evidence_for_label falls back to all_items naming the entity before falling back to a sibling's definition
    from kpi_extractor.evals.identity_boundary import _evidence_for_label
    ev_sel = _evidence_for_label(
        "Craft Vodka",
        [{"ref": "q2", "quote": "Sparkling Wines includes wine brands."}],
        [{"ref": "q1", "quote": "We merged Sparkling Wines and Craft Vodka into Specialty."},
         {"ref": "q2", "quote": "Sparkling Wines includes wine brands."}],
        {}, {}, ["&q2"],
    )
    assert ev_sel == ["&q1"]

    # Identical unchanged definition in both old and new docs is preserved on BOTH sides in proposal_context()
    same_sent = "Alpha Platform provides cloud security subscriptions."
    d1 = _doc("d1", same_sent, disclosed_at="2025-03-01", role="old", reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"})
    d2 = _doc("d2", same_sent, disclosed_at="2026-03-01", role="new", reporting_period={"fiscal_year": "2025", "fiscal_period": "FY"})
    q_dup = Question("co_fixture", Line.of("Alpha Platform"), Line.of("Alpha Platform"), [],
                     {"d1": d1, "d2": d2}, ("d2",), ("d1",), measure="revenue", subject_kind="metric",
                     period={"fiscal_year": "2025", "fiscal_period": "FY"}, cutoff="2026-04-01", fiscal_year_end="1231")
    ctx_dup = proposal_context(q_dup)
    assert {item["document"] for item in ctx_dup if item["text"] == same_sent} == {"d1", "d2"}

    # G3 false-split guard: routine M&A equity-interest sale notice cannot establish REDEFINED scope_change!
    from kpi_extractor.identity.verifier_contract import VerifierAnswer
    ma_doc = _doc(
        "new",
        "On December 27, 2024, the Company completed the sale of its 50% equity interest in the Beta closures business, which was fully consolidated under the Global Rigid segment, for cash consideration of $123 million.",
        "Global Rigid manufactures containers and closures globally.",
        disclosed_at="2025-08-15", role="new", reporting_period={"fiscal_year": "2025", "fiscal_period": "FY"},
    )
    old_r = _doc("old", "Rigid Packaging manufactures containers.", disclosed_at="2024-08-15", role="old",
                 reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"})
    q_ma = Question("co_fixture", Line.of("Rigid Packaging"), Line.of("Global Rigid"), [],
                    {"old": old_r, "new": ma_doc}, ("new",), ("old",), measure="revenue", subject_kind="entity",
                    period={"fiscal_year": "2025", "fiscal_period": "FY"}, cutoff="2025-09-01", fiscal_year_end="0630")
    p_ma = parse_proposal({
        "proposal_id": "ma-redef", "provenance": "synthetic", "type": "REDEFINED",
        "quotations": [
            {"document": "new", "text": "On December 27, 2024, the Company completed the sale of its 50% equity interest in the Beta closures business, which was fully consolidated under the Global Rigid segment, for cash consideration of $123 million.", "purpose": "scope"},
            {"document": "old", "text": "Rigid Packaging manufactures containers.", "purpose": "old_definition"},
            {"document": "new", "text": "Global Rigid manufactures containers and closures globally.", "purpose": "new_definition"},
        ],
    })
    class _AlwaysYes:
        def verify(self, req):
            return VerifierAnswer("yes", req.passages[0].id, req.passages[0].text, requirement=req.requirement)
    res_ma, rep_ma = validate_v2(p_ma, q_ma, _AlwaysYes(), strict=True)
    assert res_ma.outcome != DECIDED and rep_ma.verifier_calls == 0

    # Same-company sibling basis_ref/definition_ref deduplication
    from kpi_extractor.evals.identity_boundary import reconcile_company_entity_kinds
    r1 = {"registry_request": {
        "bases": [{"basis_ref": "basis:co_1:segment_income:1"}, {"basis_ref": "basis:co_1:segment_income:2"}],
        "definitions": [{"definition_ref": "def:co_1:segment_income:op:1", "version": 1}],
        "relationships": [{"context": {"from": {"basis_ref": "basis:co_1:segment_income:1", "definition_ref": "def:co_1:segment_income:op:1"},
                                       "to": {"basis_ref": "basis:co_1:segment_income:2"}}}],
    }}
    r2 = {"registry_request": {
        "bases": [{"basis_ref": "basis:co_1:segment_income:1"}, {"basis_ref": "basis:co_1:segment_income:2"}],
        "definitions": [{"definition_ref": "def:co_1:segment_income:op:1", "version": 1}],
        "relationships": [{"context": {"from": {"basis_ref": "basis:co_1:segment_income:1", "definition_ref": "def:co_1:segment_income:op:1"},
                                       "to": {"basis_ref": "basis:co_1:segment_income:2"}}}],
    }}
    reconcile_company_entity_kinds([r1, r2])
    assert [b["basis_ref"] for b in r2["registry_request"]["bases"]] == ["basis:co_1:segment_income:3", "basis:co_1:segment_income:4"]
    assert r2["registry_request"]["relationships"][0]["context"]["from"]["basis_ref"] == "basis:co_1:segment_income:3"
    assert r2["registry_request"]["definitions"][0]["definition_ref"] == "def:co_1:segment_income:op:2"
