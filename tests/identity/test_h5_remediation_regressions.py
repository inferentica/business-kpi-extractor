"""Offline regression tests for generalizable Holdout 5 remediation fixes.

Every document here is SYNTHETIC (no issuer-specific rules, no real filing excerpts, zero model calls).
Covers:
1. Deterministic relationship accuracy & safety guards:
   - ASC 350 reporting-unit equivalence never triggers UNCHANGED/SAME; SAME never emitted when old != new.
   - Goodwill reporting-unit disaggregation & static segment-inventory enumerations never trigger SPLIT;
     1-to-1 cardinality never decides SPLIT.
   - MERGED with co-occurring reorganization wording & "consolidated X and Y into Z" resolves MERGED (not REDEFINED).
   - Cost-of-revenue <-> revenue presentation reclassification resolves BASIS_CHANGE (not REDEFINED).
   - Negated CODM/measure change ("The change in CODM did not change...") never fires BASIS_CHANGE.
   - GAAP OCI reclassification & combined-report cover boilerplate never create false conflicts.
   - Commercial product-addition marketing prose ("With the addition of ProductX...") never triggers SCOPE.
   - Subject-kind symmetry: entity parent-to-parent transfer -> RECLASSIFIED; metric unchanged-line scope change -> REDEFINED
     (and validator rejects RECLASSIFIED on metric with unchanged line name).
2. Deterministic SEC iXBRL / cover-page calendar extraction & source-role inference:
   - Extracts fiscal_year_end (MMDD) and reporting_period from iXBRL DEI tags (including non-calendar FYEs & year-started
     DocumentFiscalYearFocus) and cover-page text without guessing when absent.
   - Infers distinct old_sources / new_sources from cutoff-eligible filings' reporting periods relative to target_period;
     fails closed on post-cutoff or single-side filings.
3. Temporal binding refinements:
   - Exact Month + Year ("In January 2024", "In May 2026") resolves to exact fiscal quarter when FYE confirms single quarter.
   - Short-form quarter notation ("Q2'26") resolves cleanly.
   - "Beginning in fiscal 2025" binds to Q1 2025 (compatible with FY2025 and Q1 2025; rejects Q2/Q3/Q4), while
     "In fiscal 2025" remains FY2025 (still rejected for Q1 2025).
   - Tier-1 full enclosing sentence & Tier-3 same-block anaphoric continuation bind dated transitions while still
     rejecting prior-year comparative paragraphs and unlinked/undated sentences.
   - Parenthetical historical divestiture dates inside segment definitions do not cause false multi-date ambiguity.
4. Semantic evidence sufficiency & cross-measure precision:
   - Segment/business descriptions mentioning domain nouns ("customers", "loans", "deposits", "equity") are not
     falsely rejected by _wrong_measure, while genuine cross-measure statements still fail closed.
   - Anaphoric continuity sentence immediately following a subject-bound rename in the same block satisfies RENAMED
     deterministically (never verifier-only).
   - Past-tense divested old-line definition in a cutoff-eligible filing satisfies OLD_DEFINITION for DISCONTINUED.
   - Generic breakdown-wide reorganization intro does not override explicit line-specific "remains unchanged", while
     breakdown-wide BASIS_CHANGE still blocks SAME/RENAMED.
"""
from __future__ import annotations

import json

from kpi_extractor.evals.identity_resolve import question_of
from kpi_extractor.identity.passages import SourceText, extract_filing_calendar, infer_source_roles
from kpi_extractor.identity.proposals import _wrong_measure, parse_proposal
from kpi_extractor.identity.resolver import CONFLICTING, DECIDED, PROPOSED, UNRESOLVED, Question, resolve
from kpi_extractor.identity.statements import BASIS, MERGE, SCOPE, SPLIT, UNCHANGED, Line, kinds_of
from kpi_extractor.identity.temporal import bind_passage_time, temporal_problem
from kpi_extractor.identity.validation import context_of, validate_v2
from tests.identity.conftest import synthetic


def _doc(key: str, *paragraphs: str, disclosed_at: str = "2026-05-01", role: str | None = "new",
         reporting_period: dict | None = None, fiscal_year_end: str | None = "1231") -> SourceText:
    base = synthetic(key, *paragraphs)
    meta = {"company_id": "co_fixture"}
    if role:
        meta["role"] = role
    return SourceText(key, base.raw, base.url, disclosed_at=disclosed_at,
                      reporting_period=reporting_period, fiscal_year_end=fiscal_year_end, meta=meta)


def _prop(type_: str, quotes: list[tuple[str, str, str]]):
    return parse_proposal(json.dumps({
        "proposal_id": "h5-reg", "provenance": "synthetic", "type": type_,
        "explanation": "SYNTHETIC",
        "quotations": [{"document": d, "text": t, "purpose": p} for d, t, p in quotes],
    }))


# 1. Deterministic relationship safety & accuracy
def test_asc350_reporting_unit_and_static_enumeration_never_false_same_or_split():
    ru_same = "Our reporting units are the same as our reportable operating segments for goodwill testing."
    assert UNCHANGED not in kinds_of(ru_same)

    ru_split = "Our Alpha operating segment is disaggregated into two reporting units: Alpha East and Alpha West."
    assert SPLIT not in kinds_of(ru_split)

    static_enum = "Historically, our business was divided into four reportable segments: Alpha, Beta, Gamma and Delta."
    assert SPLIT not in kinds_of(static_enum)

    # Even if an UNCHANGED cue appears on old, SAME must never emit when old != new labels
    old = _doc("old", "Alpha includes alpha products.", disclosed_at="2024-03-01", role="old",
               reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"})
    new = _doc("new", "Effective Q1 2025, Alpha remains unchanged.", disclosed_at="2025-05-01", role="new",
               reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"})
    q = Question("co_fixture", Line.of("Alpha"), Line.of("Beta"), [], {"old": old, "new": new},
                 ("new",), ("old",), period={"fiscal_year": "2025", "fiscal_period": "Q1"}, cutoff="2025-06-30")
    res = resolve(q)
    assert res.type != "SAME"


def test_merged_with_reorganization_and_gross_net_basis_change():
    old = _doc("old", "Alpha includes alpha lines. Beta includes beta lines.", disclosed_at="2024-03-01", role="old",
               reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"})
    new_merge = _doc(
        "new",
        "Effective Q1 2025, as a result of the segment reorganization, the Company consolidated its Alpha and Beta "
        "segments into a new Gamma segment.",
        "The Gamma segment includes alpha and beta products.",
        disclosed_at="2025-05-01", role="new", reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"},
    )
    q_merge = Question("co_fixture", Line.of("Alpha / Beta"), Line.of("Gamma"), [], {"old": old, "new": new_merge},
                       ("new",), ("old",), measure="revenue", subject_kind="metric",
                       period={"fiscal_year": "2025", "fiscal_period": "Q1"}, cutoff="2025-06-30")
    res_m = resolve(q_merge)
    assert (res_m.outcome, res_m.type) == (DECIDED, "MERGED")

    # Gross-vs-net cost-of-revenues to revenues reclassification -> BASIS_CHANGE (not REDEFINED)
    old_b = _doc("old", "Home sales revenues include single-family homes.", disclosed_at="2023-02-01", role="old",
                 reporting_period={"fiscal_year": "2022", "fiscal_period": "FY"})
    new_b = _doc(
        "new",
        "Effective with our first quarter 2023 reporting, we reclassified our closing incentives provided to buyers, "
        "including financing credits, from home sales cost of revenues to home sales revenues.",
        "Home sales revenues consist of residential home deliveries.",
        disclosed_at="2023-05-01", role="new", reporting_period={"fiscal_year": "2023", "fiscal_period": "Q1"},
    )
    q_basis = Question("co_fixture", Line.of("Home sales revenues"), Line.of("Home sales revenues"), [],
                       {"old": old_b, "new": new_b}, ("new",), ("old",), measure="revenue", subject_kind="metric",
                       period={"fiscal_year": "2023", "fiscal_period": "Q1"}, cutoff="2023-06-30")
    res_b = resolve(q_basis)
    assert (res_b.outcome, res_b.type) == (DECIDED, "BASIS_CHANGE")


def test_negated_codm_oci_combined_report_and_marketing_prose_guards():
    neg_codm = ("The change in CODM did not change the Company's operating segments, the financial information "
                "regularly provided to the CODM, or the measure of segment profitability.")
    k = kinds_of(neg_codm)
    assert UNCHANGED in k and BASIS not in k

    codm_person = "Effective October 27, 2026, our CODM is our Executive Chair of the Board."
    assert BASIS not in kinds_of(codm_person)

    oci = "Amounts reclassified from accumulated other comprehensive income to interest expense within Acme Corp."
    assert not kinds_of(oci)

    comb_report = "This report combines the Annual Reports on Form 10-K of Acme Corp. and Acme Operating Partnership."
    assert MERGE not in kinds_of(comb_report)

    hyphen_comb = "We do not report Merger-Combined Same-Store metrics for non-reportable segments."
    assert MERGE not in kinds_of(hyphen_comb)

    mkt = "With the addition of WidgetPro, Alpha has expanded the breadth and depth of its sales capabilities."
    assert SCOPE not in kinds_of(mkt)


def test_subject_kind_symmetry_entity_reclassified_vs_metric_redefined():
    old = _doc("old", "The Core segment includes core banking platforms.", disclosed_at="2025-05-01", role="old",
               reporting_period={"fiscal_year": "2025", "fiscal_period": "FY"})
    move = "During the fiscal three months ended September 30, 2026, the Company transferred a product from the Core segment to the Complementary segment."
    new = _doc("new", move, "The Core segment includes core platforms.", "The Complementary segment includes digital platforms.",
               disclosed_at="2026-11-05", role="new", reporting_period={"fiscal_year": "2027", "fiscal_period": "Q1"},
               fiscal_year_end="0630")

    # Entity parent-to-parent transfer -> RECLASSIFIED
    q_ent = Question("co_fixture", Line.of("Core"), Line.of("Complementary"), [], {"old": old, "new": new},
                     ("new",), ("old",), measure="revenue", subject_kind="entity", fiscal_year_end="0630",
                     period={"fiscal_year": "2027", "fiscal_period": "Q1"}, cutoff="2026-12-01")
    res_ent = resolve(q_ent)
    assert (res_ent.outcome, res_ent.type) == (DECIDED, "RECLASSIFIED")

    # Metric unchanged-line scope change -> REDEFINED; validator rejects RECLASSIFIED on metric same-line
    q_met = Question("co_fixture", Line.of("Core"), Line.of("Core"), [], {"old": old, "new": new},
                     ("new",), ("old",), measure="revenue", subject_kind="metric", fiscal_year_end="0630",
                     period={"fiscal_year": "2027", "fiscal_period": "Q1"}, cutoff="2026-12-01")
    res_met = resolve(q_met)
    assert (res_met.outcome, res_met.type) == (DECIDED, "REDEFINED")

    bad_prop = _prop("RECLASSIFIED", [
        ("new", move, "relationship"),
        ("old", "The Core segment includes core banking platforms.", "old_definition"),
        ("new", "The Core segment includes core platforms.", "new_definition"),
    ])
    v_out, v_rep = validate_v2(bad_prop, q_met, strict=True)
    assert v_out.outcome != DECIDED and any("REDEFINED" in c for c in v_rep.consistency)


# 2. SEC iXBRL calendar extraction & deterministic source-role inference
def test_extract_filing_calendar_and_source_role_inference():
    # Non-calendar March 31 FYE where SEC DEI FiscalYearFocus uses year-started (2026) for period ended 2026-09-30 (FY2027-Q2)
    ix_q2 = (
        '<html><ix:header><ix:nonNumeric name="dei:DocumentType">10-Q</ix:nonNumeric>'
        '<ix:nonNumeric name="dei:CurrentFiscalYearEndDate">--03-31</ix:nonNumeric>'
        '<ix:nonNumeric name="dei:DocumentPeriodEndDate">2026-09-30</ix:nonNumeric>'
        '<ix:nonNumeric name="dei:DocumentFiscalYearFocus">2026</ix:nonNumeric>'
        '<ix:nonNumeric name="dei:DocumentFiscalPeriodFocus">Q2</ix:nonNumeric></ix:header></html>'
    ).encode()
    fye, rp = extract_filing_calendar(ix_q2, form="10-Q")
    assert fye == "0331" and rp == {"fiscal_year": "2027", "fiscal_period": "Q2"}

    # Cover-page fallback when iXBRL tags are absent
    cover_10k = b"<html><body><p>For the fiscal year ended December 31, 2025</p></body></html>"
    assert extract_filing_calendar(cover_10k, form="10-K") == ("1231", {"fiscal_year": "2025", "fiscal_period": "FY"})

    # No dates anywhere -> returns (None, None), NEVER guesses 1231
    assert extract_filing_calendar(b"<html><body><p>Plain text</p></body></html>") == (None, None)

    # Source-role inference on cutoff-eligible sources without explicit source_roles
    s_old = _doc("old_10k", "Alpha includes widgets.", disclosed_at="2025-02-20", role=None,
                 reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"})
    s_new = _doc("new_10q", "Alpha includes widgets and gadgets.", disclosed_at="2025-05-10", role=None,
                 reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"})
    s_late = _doc("late_10q", "Post-cutoff text.", disclosed_at="2025-08-10", role=None,
                  reporting_period={"fiscal_year": "2025", "fiscal_period": "Q2"})
    old_k, new_k, inferred = infer_source_roles(
        ("old_10k", "new_10q", "late_10q"), {"old_10k": s_old, "new_10q": s_new, "late_10q": s_late},
        {"fiscal_year": "2025", "fiscal_period": "Q1"}, cutoff="2025-06-30",
    )
    assert inferred is True and old_k == ("old_10k",) and new_k == ("new_10q",)

    # question_of() populates distinct old_sources/new_sources so context_of reports source_roles="checked"
    q = question_of({
        "company_id": "co_fixture", "source_ids": ["old_10k", "new_10q"],
        "old_label": "Alpha", "new_label": "Alpha", "effective_from": "FY2025-Q1",
        "cutoff": "2025-06-30", "measure": "revenue", "subject_kind": "metric",
    }, {"old_10k": s_old, "new_10q": s_new})
    assert context_of(q, q.cutoff)["source_roles"] == "checked"

    # Fail closed when cutoff leaves only one side
    _, _, inf_fail = infer_source_roles(
        ("old_10k", "late_10q"), {"old_10k": s_old, "late_10q": s_late},
        {"fiscal_year": "2025", "fiscal_period": "Q1"}, cutoff="2025-06-30",
    )
    assert inf_fail is False


# 3. Temporal binding refinements (Month YYYY, Q2'26, Beginning in FY, Tier-1/Tier-3 paragraph context, prior-year guard)
def test_temporal_month_year_short_quarter_start_fy_and_enclosing_context():
    src = _doc("new",
               "In May 2026, the Company sold the Alpha business.",
               "Given the divestiture of Alpha in Q2'26, results exclude Alpha.",
               "Beginning in fiscal 2025, we aggregated Wine and Vodka with Rest of Portfolio.",
               "In fiscal 2025, we aggregated Wine and Vodka with Rest of Portfolio.",
               disclosed_at="2026-08-01", reporting_period={"fiscal_year": "2026", "fiscal_period": "Q2"},
               fiscal_year_end="1231")
    q_q2_26 = Question("co_fixture", Line.of("Alpha"), Line.of(""), [], {"new": src}, ("new",), (),
                       period={"fiscal_year": "2026", "fiscal_period": "Q2"}, fiscal_year_end="1231")
    assert temporal_problem("In May 2026, the Company sold the Alpha business.", "relationship", q_q2_26, src) is None
    assert temporal_problem("Given the divestiture of Alpha in Q2'26, results exclude Alpha.", "relationship", q_q2_26, src) is None

    # "Beginning in fiscal 2025" binds to Q1 2025 (passes Q1 & FY, rejects Q2); "In fiscal 2025" still rejects Q1!
    q_q1_25 = Question("co_fixture", Line.of("Wine"), Line.of("Rest of Portfolio"), [], {"new": src}, ("new",), (),
                       period={"fiscal_year": "2025", "fiscal_period": "Q1"}, fiscal_year_end="1231")
    q_q2_25 = Question("co_fixture", Line.of("Wine"), Line.of("Rest of Portfolio"), [], {"new": src}, ("new",), (),
                       period={"fiscal_year": "2025", "fiscal_period": "Q2"}, fiscal_year_end="1231")
    assert temporal_problem("Beginning in fiscal 2025, we aggregated Wine and Vodka with Rest of Portfolio.", "relationship", q_q1_25, src) is None
    assert temporal_problem("Beginning in fiscal 2025, we aggregated Wine and Vodka with Rest of Portfolio.", "relationship", q_q2_25, src) is not None
    assert temporal_problem("In fiscal 2025, we aggregated Wine and Vodka with Rest of Portfolio.", "relationship", q_q1_25, src) is not None

    # Tier-3 same-block anaphoric continuation binds dated transition AND rejects prior-year comparative paragraph!
    para_good = ("Effective January 1, 2025, we reorganized our reporting segments. "
                 "As part of this reorganization, the legacy Alpha segment was divided into Beta and Gamma.")
    para_prior = ("In the first quarter of 2023, we reorganized our reporting segments. "
                  "As part of this reorganization, Alpha was previously reported within Legacy.")
    doc_p = _doc("new", para_good, para_prior, disclosed_at="2025-05-01",
                 reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"}, fiscal_year_end="1231")
    q_25 = Question("co_fixture", Line.of("Alpha"), Line.of("Beta / Gamma"), [], {"new": doc_p}, ("new",), (),
                    period={"fiscal_year": "2025", "fiscal_period": "Q1"}, fiscal_year_end="1231")
    good_q = "As part of this reorganization, the legacy Alpha segment was divided into Beta and Gamma."
    prior_q = "As part of this reorganization, Alpha was previously reported within Legacy."
    bidx = next(i for i, (_, b) in enumerate(doc_p.document.blocks.items()) if good_q in b.text)
    p_good = doc_p.sentence_passage(list(doc_p.document.blocks)[bidx], bidx, good_q)
    p_prior = doc_p.sentence_passage(list(doc_p.document.blocks)[bidx], bidx, prior_q)
    assert temporal_problem(good_q, "relationship", q_25, doc_p, p_good, strict=True) is None
    assert temporal_problem(prior_q, "relationship", q_25, doc_p, p_prior, strict=True) is not None

    # Parenthetical historical divestiture dates inside a segment definition do not trigger false ambiguity
    def_txt = "Rest of Portfolio includes Brand A, Brand B (divested on April 30, 2024), and Brand C (divested on November 1, 2023)."
    assert temporal_problem(def_txt, "new_definition", q_q1_25, src, strict=True) is None


# 4. Semantic evidence sufficiency & cross-measure precision
def test_wrong_measure_precision_anaphoric_rename_and_partial_reorg_same():
    # Everyday business nouns in segment descriptions do not trigger false cross-measure refusals
    bank_desc = "Core provides platforms to banks to process deposit and loan transactions for customers."
    assert _wrong_measure(bank_desc, "revenue") is None
    assert _wrong_measure("Segment operating income decreased due to amortization.", "revenue") == "operating_income"
    assert _wrong_measure("AUM managed by the subsidiary.", "assets") is None

    # Anaphoric continuity sentence in same block satisfies RENAMED deterministically
    old = _doc("old", "Private Cloud includes hosted cloud services.", disclosed_at="2026-02-01", role="old",
               reporting_period={"fiscal_year": "2026", "fiscal_period": "FY"})
    rename_para = ("We changed the name of our segment from Private Cloud to Cloud Services beginning in the first "
                   "quarter of fiscal 2027. This change does not represent any change to previously reported financial results.")
    new = _doc("new", rename_para, disclosed_at="2026-11-05", role="new",
               reporting_period={"fiscal_year": "2027", "fiscal_period": "Q1"}, fiscal_year_end="0630")
    q_ren = Question("co_fixture", Line.of("Private Cloud"), Line.of("Cloud Services"), [], {"old": old, "new": new},
                     ("new",), ("old",), measure="revenue", subject_kind="metric", fiscal_year_end="0630",
                     period={"fiscal_year": "2027", "fiscal_period": "Q1"}, cutoff="2026-12-01")
    prop_ren = _prop("RENAMED", [
        ("new", "We changed the name of our segment from Private Cloud to Cloud Services beginning in the first quarter of fiscal 2027.", "relationship"),
        ("new", "This change does not represent any change to previously reported financial results.", "continuity"),
    ])
    out_ren, _ = validate_v2(prop_ren, q_ren, strict=True)
    assert (out_ren.outcome, out_ren.type) == (DECIDED, "RENAMED")

    # Partial reorganization intro ("we reorganized our reportable segments") + explicit "Pool segment remains unchanged"
    old_p = _doc("old", "The Pool segment includes pool equipment.", disclosed_at="2025-02-20", role="old",
                 reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"})
    new_p = _doc("new",
                 "In the first quarter of 2026, we reorganized the composition of our reportable segments. "
                 "The Pool segment remains unchanged.",
                 disclosed_at="2026-05-01", role="new", reporting_period={"fiscal_year": "2026", "fiscal_period": "Q1"})
    q_pool = Question("co_fixture", Line.of("Pool"), Line.of("Pool"), [], {"old": old_p, "new": new_p},
                      ("new",), ("old",), measure="revenue", subject_kind="metric",
                      period={"fiscal_year": "2026", "fiscal_period": "Q1"}, cutoff="2026-06-30")
    assert (resolve(q_pool).outcome, resolve(q_pool).type) == (DECIDED, "SAME")

    # Past-tense divested old-line definition in cutoff-eligible filing satisfies DISCONTINUED
    new_d = _doc("new",
                 "In the first quarter of 2026, we completed the sale of our controlling ownership in the Alpha business.",
                 "The Alpha business that was divested is defined as the legacy Alpha reportable segment, excluding Beta.",
                 disclosed_at="2026-05-01", role="new", reporting_period={"fiscal_year": "2026", "fiscal_period": "Q1"})
    q_disc = Question("co_fixture", Line.of("Alpha"), Line.of(""), [], {"old": old_p, "new": new_d},
                      ("new",), ("old",), measure="revenue", subject_kind="entity",
                      period={"fiscal_year": "2026", "fiscal_period": "Q1"}, cutoff="2026-06-30")
    prop_disc = _prop("DISCONTINUED", [
        ("new", "In the first quarter of 2026, we completed the sale of our controlling ownership in the Alpha business.", "relationship"),
        ("new", "The Alpha business that was divested is defined as the legacy Alpha reportable segment, excluding Beta.", "old_definition"),
    ])
    out_d, _ = validate_v2(prop_disc, q_disc, strict=True)
    assert (out_d.outcome, out_d.type) == (DECIDED, "DISCONTINUED")


# 5. Adversarial financial-safety regression tests (Independent Review findings)
def test_adversarial_compound_basis_group_masking_old_def_sold_and_tier3_unlinked():
    # BLOCKING #1: compound rename+basis and unchanged+but-basis MUST preserve BASIS!
    comp1 = ("We changed the name of Alpha to Beta and modified our segment operating profitability measure "
             "to exclude share-based compensation.")
    assert BASIS in kinds_of(comp1)

    comp2 = ("This reorganization did not change the composition of our segments, but we changed the basis of "
             "measurement of segment profit to exclude stock-based compensation.")
    assert BASIS in kinds_of(comp2)

    # BLOCKING #2: breakdown-wide REDEFINED intro MUST NOT mask a subsequent breakdown-wide BASIS_CHANGE!
    old_g = _doc("old", "The Pool segment includes pool equipment.", disclosed_at="2025-02-20", role="old",
                 reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"})
    new_g = _doc(
        "new",
        "In the first quarter of 2026, we reorganized the composition of our reportable segments.",
        "Effective Q1 2026, segment operating profit is now measured before stock-based compensation and corporate overhead.",
        "The Pool segment remains unchanged.",
        disclosed_at="2026-05-01", role="new", reporting_period={"fiscal_year": "2026", "fiscal_period": "Q1"},
    )
    q_g = Question("co_fixture", Line.of("Pool"), Line.of("Pool"), [], {"old": old_g, "new": new_g},
                   ("new",), ("old",), measure="operating_income", subject_kind="metric",
                   period={"fiscal_year": "2026", "fiscal_period": "Q1"}, cutoff="2026-06-30")
    res_g = resolve(q_g)
    assert res_g.outcome == CONFLICTING and res_g.type == "UNCERTAIN"
    prop_same = _prop("SAME", [("new", "The Pool segment remains unchanged.", "relationship")])
    out_g, rep_g = validate_v2(prop_same, q_g, strict=True)
    assert out_g.outcome == CONFLICTING and rep_g.contradictions

    # BLOCKING #3: ordinary new-filing definition containing "sold" must NOT satisfy OLD_DEFINITION on REDEFINED!
    new_sold = _doc(
        "new",
        "Effective Q1 2026, the Core segment was realigned to include cloud hosting.",
        "The Core segment includes software licenses sold to enterprise customers.",
        disclosed_at="2026-05-01", role="new", reporting_period={"fiscal_year": "2026", "fiscal_period": "Q1"},
    )
    old_empty = _doc("old", "Corporate overview without segment definitions.", disclosed_at="2025-02-20", role="old",
                     reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"})
    q_sold = Question("co_fixture", Line.of("Core"), Line.of("Core"), [], {"old": old_empty, "new": new_sold},
                      ("new",), ("old",), measure="revenue", subject_kind="metric",
                      period={"fiscal_year": "2026", "fiscal_period": "Q1"}, cutoff="2026-06-30")
    prop_redef = _prop("REDEFINED", [
        ("new", "Effective Q1 2026, the Core segment was realigned to include cloud hosting.", "relationship"),
        ("new", "The Core segment includes software licenses sold to enterprise customers.", "old_definition"),
        ("new", "The Core segment includes software licenses sold to enterprise customers.", "new_definition"),
    ])
    out_s, _ = validate_v2(prop_redef, q_sold, strict=True)
    assert out_s.outcome != DECIDED

    # BLOCKING #4: unrelated same-block sentence mentioning "previously reported" must NOT inherit date of prior rename!
    mixed_para = ("Effective Q1 2025, we renamed Beta to Gamma. "
                  "Alpha, previously reported as a separate segment, was discontinued.")
    doc_m = _doc("new", mixed_para, disclosed_at="2025-05-01",
                 reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"})
    q_m = Question("co_fixture", Line.of("Alpha"), Line.of(""), [], {"new": doc_m}, ("new",), (),
                   period={"fiscal_year": "2025", "fiscal_period": "Q1"}, fiscal_year_end="1231")
    unlinked_s = "Alpha, previously reported as a separate segment, was discontinued."
    bidx = next(i for i, (_, b) in enumerate(doc_m.document.blocks.items()) if unlinked_s in b.text)
    p_unlinked = doc_m.sentence_passage(list(doc_m.document.blocks)[bidx], bidx, unlinked_s)
    assert temporal_problem(unlinked_s, "relationship", q_m, doc_m, p_unlinked, strict=True) is not None

    # Bonus: "Effective in fiscal 2025" binds to Q1 2025 cleanly
    assert temporal_problem("Effective in fiscal 2025, Alpha was reorganized.", "relationship", q_m, doc_m) is None
