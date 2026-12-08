"""Offline Regression Suite (`P4-05`, Sections 9.1–9.8 & `B2-C4`/`B2-C5`/`B2-C6`/`B2-C7`):
1. Generalized Holdout 4 failure-class regressions (no hardcoded holdout IDs or ticker rules).
2. Bounded historical subject-ID alignment & scoring tests (`B2-C4`, Holdouts 1–4 schemas).
3. Non-vacuous real-issuer economic regressions reopening cached local SEC filings (`B2-C5`, `B2-C7`).
4. Python validator -> `identity_boundary.registry_request()` cross-language contract fixture (`B2-C6`).
5. Offline replay reproducibility & immutability contract (0 live model calls)."""
from __future__ import annotations

import copy
import json
import os
import uuid
from pathlib import Path

import pytest

from kpi_extractor.evals.historical_alignment import (
    expand_frozen_references,
    normalize_holdout_inputs,
    score_aligned_holdout,
)
from kpi_extractor.evals.identity_boundary import registry_request
from kpi_extractor.evals.identity_verifier import replay as replay_proposals
from kpi_extractor.identity.contracts import TemporalContext, TimestampValue, fiscal_window_for
from kpi_extractor.identity.passages import SourceText
from kpi_extractor.identity.proposals import parse_proposal
from kpi_extractor.identity.resolver import CONFLICTING, DECIDED, PROPOSED, UNRESOLVED, Line, Question, resolve
from kpi_extractor.identity.validation import VALIDATOR_VERSION, validate_v2

SOURCES_ENV = os.environ.get("QUOTIVA_SOURCES", "")
SOURCES_ROOT = Path(SOURCES_ENV) if SOURCES_ENV else None
FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "identity" / "p4_05_cross_language_requests.json"


def _doc(key: str, *paragraphs: str, disclosed_at: str = "2026-05-01", role: str = "new",
         reporting_period: dict | None = None) -> SourceText:
    body = "".join(f"<p>{p}</p>" for p in paragraphs)
    return SourceText(
        key, f"<html><body>{body}</body></html>".encode(), f"https://example.test/{key}.htm",
        disclosed_at=disclosed_at, meta={"company_id": "co_fixture", "role": role, "form": "10-Q"},
        reporting_period=reporting_period or {"fiscal_year": "2026", "fiscal_period": "Q1"},
        fiscal_year_end="1231",
    )


def _cached_source(rel_path: str, key: str, disclosed_at: str, role: str, company_id: str) -> SourceText:
    if SOURCES_ROOT is None:
        pytest.skip("QUOTIVA_SOURCES not set (offline CI without local SEC cache)")
    path = SOURCES_ROOT / rel_path
    if not path.exists():
        pytest.skip(f"Local cached SEC source not present: {rel_path}")
    return SourceText(key, path.read_bytes(), f"file://{path}", disclosed_at=disclosed_at,
                      meta={"company_id": company_id, "role": role})


# --- 1. Generalized Holdout 4 Failure-Class Regressions (§9.4) ---

def test_h4_class_prior_year_comparative_footnote_cannot_bind_current_transition():
    old = _doc("old", "The Alpha segment includes consumer products.", disclosed_at="2025-02-15", role="old",
               reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"})
    new = _doc("new",
               "In fiscal 2023, the Alpha segment was realigned to include retail accessories; prior-year comparative "
               "results for 2025 reflect this earlier structure.",
               "The Alpha segment includes consumer products and retail accessories.",
               disclosed_at="2026-02-20", role="new",
               reporting_period={"fiscal_year": "2025", "fiscal_period": "FY"})
    tc = TemporalContext(target_period=fiscal_window_for("FY2025-FY", "1231"),
                         cutoff=TimestampValue.parse("2026-03-01"))
    q = Question("co_fixture", Line.of("Alpha"), Line.of("Alpha"), [], {"old": old, "new": new},
                 ("new",), ("old",), measure="revenue", subject_kind="metric", temporal=tc, fiscal_year_end="1231")

    assert resolve(q, strict=True).outcome != DECIDED
    prop = parse_proposal({
        "proposal_id": "h4-class-1", "provenance": "synthetic", "type": "REDEFINED",
        "quotations": [
            {"document": "new", "text": "In fiscal 2023, the Alpha segment was realigned to include retail accessories; prior-year comparative results for 2025 reflect this earlier structure.", "purpose": "relationship"},
            {"document": "old", "text": "The Alpha segment includes consumer products.", "purpose": "old_definition"},
            {"document": "new", "text": "The Alpha segment includes consumer products and retail accessories.", "purpose": "new_definition"},
        ],
    })
    out, _ = validate_v2(prop, q, strict=True)
    assert out.outcome != DECIDED


def test_h4_class_continuity_wording_masking_scope_or_basis_change():
    old = _doc("old", "The Alpha segment includes consumer products.", disclosed_at="2025-02-15", role="old")
    new = _doc("new",
               "Effective Q1 2026, we renamed Alpha to Beta.",
               "The composition of the Beta segment remained unchanged.",
               "Effective Q1 2026, Beta segment profit measure changed to Adjusted EBITDA excluding stock-based compensation.",
               disclosed_at="2026-05-01", role="new")
    q = Question("co_fixture", Line.of("Alpha"), Line.of("Beta"), [], {"old": old, "new": new},
                 ("new",), ("old",), measure="operating_income",
                 period={"fiscal_year": "2026", "fiscal_period": "Q1"}, subject_kind="metric",
                 cutoff="2026-06-30", fiscal_year_end="1231")
    res = resolve(q, strict=True)
    assert res.type not in ("SAME", "RENAMED")
    prop = parse_proposal({
        "proposal_id": "h4-class-2", "provenance": "synthetic", "type": "RENAMED",
        "quotations": [
            {"document": "new", "text": "Effective Q1 2026, we renamed Alpha to Beta.", "purpose": "relationship"},
            {"document": "new", "text": "The composition of the Beta segment remained unchanged.", "purpose": "continuity"},
        ],
    })
    out, _ = validate_v2(prop, q, strict=True)
    assert out.outcome == CONFLICTING and out.type == "UNCERTAIN"


def test_h4_class_authentic_but_insufficient_quotation_and_measure_mismatch():
    old = _doc("old", "The Alpha segment includes consumer products.", disclosed_at="2025-02-15", role="old")
    new = _doc("new",
               "Alpha revenue increased 8% in Q1 2026 due to strong volume.",
               "Effective Q1 2026, Alpha operating income was redefined to exclude amortization.",
               disclosed_at="2026-05-01", role="new")
    q_rev = Question("co_fixture", Line.of("Alpha"), Line.of("Alpha"), [], {"old": old, "new": new},
                     ("new",), ("old",), measure="revenue",
                     period={"fiscal_year": "2026", "fiscal_period": "Q1"}, subject_kind="metric",
                     cutoff="2026-06-30", fiscal_year_end="1231")
    p_insuff = parse_proposal({
        "proposal_id": "h4-class-3", "provenance": "synthetic", "type": "SAME",
        "quotations": [{"document": "new", "text": "Alpha revenue increased 8% in Q1 2026 due to strong volume.", "purpose": "continuity"}],
    })
    out_insuff, _ = validate_v2(p_insuff, q_rev, strict=True)
    assert out_insuff.outcome != DECIDED

    p_wrong_m = parse_proposal({
        "proposal_id": "h4-class-4", "provenance": "synthetic", "type": "REDEFINED",
        "quotations": [
            {"document": "new", "text": "Effective Q1 2026, Alpha operating income was redefined to exclude amortization.", "purpose": "relationship"},
            {"document": "old", "text": "The Alpha segment includes consumer products.", "purpose": "old_definition"},
        ],
    })
    out_wm, rep_wm = validate_v2(p_wrong_m, q_rev, strict=True)
    assert out_wm.outcome != DECIDED and any("operating income" in s for s in rep_wm.sufficiency)


def test_h4_class_competing_structural_changes_hold_as_conflicting():
    old = _doc("old", "The Alpha segment includes consumer products.", disclosed_at="2025-02-15", role="old")
    new = _doc("new",
               "Effective Q1 2026, we realigned the Alpha segment to include enterprise services.",
               "Effective Q1 2026, Alpha segment profit measure changed to Adjusted EBITDA excluding stock-based compensation.",
               "The Alpha segment includes consumer products and enterprise services.",
               disclosed_at="2026-05-01", role="new")
    q = Question("co_fixture", Line.of("Alpha"), Line.of("Alpha"), [], {"old": old, "new": new},
                 ("new",), ("old",), measure="operating_income",
                 period={"fiscal_year": "2026", "fiscal_period": "Q1"}, subject_kind="metric",
                 cutoff="2026-06-30", fiscal_year_end="1231")
    res = resolve(q, strict=True)
    assert res.outcome == CONFLICTING and {"REDEFINED", "BASIS_CHANGE"} <= {item["type"] for item in res.also}


# --- 2. Historical Subject-ID Alignment & Scoring (`B2-C4`) ---

def test_b2_c4_historical_alignment_handles_h1_h2_h3_h4_schemas_and_zero_decided():
    # H2 normalization (old.label / new.label -> old_label / new_label, non-mutating)
    h2_raw = [{"id": "H2-X", "old": {"label": "Alpha"}, "new": {"label": "Beta"}}]
    h2_norm = normalize_holdout_inputs(h2_raw)
    assert h2_norm[0]["old_label"] == "Alpha" and h2_norm[0]["new_label"] == "Beta"
    assert "old_label" not in h2_raw[0]

    # H3/H4 subject expansion + opaque id_map_private + explicit diagnostics
    frozen = {
        "cases": [
            {"id": "C-1", "subjects": [{"subject": "S1", "reference": "REDEFINED"}, {"subject": "S2", "reference": "SAME"}]},
            {"id": "C-2", "reference": "RENAMED"},
        ]
    }
    entries, dups = expand_frozen_references(frozen)
    assert [e["subject_id"] for e in entries] == ["C-1#1", "C-1#2", "C-2"] and dups == []

    id_map = {"OPQ-1": "C-1", "OPQ-2": "C-2"}
    scored = score_aligned_holdout(
        frozen,
        {"OPQ-1#1": "REDEFINED", "OPQ-1#2": "UNCERTAIN", "OPQ-2": "SAME", "OPQ-UNKNOWN#1": "NEW"},
        id_map=id_map,
    )
    assert scored["expanded_subjects"] == 3 and scored["aligned_subjects"] == 3
    assert scored["unmatched_predictions"] == ["OPQ-UNKNOWN#1"] and scored["missing_predictions"] == []
    assert scored["genuine_abstentions"] == 1 and scored["decided"] == 2
    assert scored["correct_exact"] == 1 and scored["correct_continuity_other_type"] == 1
    assert scored["false_merges"] == 0 and scored["false_splits"] == 0
    assert scored["selective_accuracy"] == 0.5 and scored["selective_accuracy_denominator"] == 2

    # Zero decided must report selective_accuracy = None (never 1.0 or ZeroDivisionError)
    all_abstain = score_aligned_holdout(frozen, {"OPQ-1#1": "UNCERTAIN", "OPQ-1#2": "UNCERTAIN", "OPQ-2": "UNCERTAIN"}, id_map=id_map)
    assert all_abstain["decided"] == 0 and all_abstain["selective_accuracy"] is None


def test_b2_f3_historical_scorer_distinguishes_missing_duplicates_and_unsupported_accept():
    """B2-F3: Missing predictions != ABSTAINED; missing refs != UNCERTAIN; raw/canonical duplicates flagged;
    accepted decision against UNCERTAIN reference is UNSUPPORTED_ACCEPT (never CORRECT_CONTINUITY_OTHER_TYPE)."""
    frozen = {
        "cases": [
            {"id": "C-1", "reference": "UNCERTAIN"},
            {"id": "C-2", "reference": "REDEFINED"},
            {"id": "C-3", "reference": "SAME"},
            {"id": "C-4", "reference": "BASIS_CHANGE"},
            {"id": "C-5", "reference": ""},
            {"id": "C-6", "reference": "RENAMED"},
        ]
    }
    # 1. Unsupported accept on UNCERTAIN, false split, false merge, missing prediction, missing ref, genuine abstention
    scored = score_aligned_holdout(
        frozen,
        [
            ("C-1", "REDEFINED"),      # UNSUPPORTED_ACCEPT (not CORRECT_CONTINUITY_OTHER_TYPE!)
            ("C-2", "SAME"),           # FALSE_MERGE
            ("C-3", "REDEFINED"),      # FALSE_SPLIT
            ("C-4", "UNCERTAIN"),      # ABSTAINED
            ("C-5", "SAME"),           # MISSING_REFERENCE
            # C-6 intentionally omitted -> MISSING_PREDICTION (never ABSTAINED!)
        ],
    )
    assert scored["alignment_valid"] is False
    assert scored["unsupported_accepts"] == 1 and scored["outcomes"]["UNSUPPORTED_ACCEPT"] == 1
    assert scored["false_merges"] == 1 and scored["false_splits"] == 1
    assert scored["genuine_abstentions"] == 1 and scored["outcomes"]["ABSTAINED"] == 1
    assert scored["missing_predictions"] == ["C-6"] and scored["outcomes"]["MISSING_PREDICTION"] == 1
    assert scored["missing_references"] == ["C-5"] and scored["outcomes"]["MISSING_REFERENCE"] == 1
    assert scored["correct_continuity_other_type"] == 0

    # 2. Duplicate raw prediction IDs and duplicate canonical mappings via id_map
    dup_scored = score_aligned_holdout(
        {"cases": [{"id": "C-1", "reference": "REDEFINED"}, {"id": "C-2", "reference": "SAME"}]},
        [("RAW-1", "REDEFINED"), ("RAW-1", "SAME"), ("ALT-2", "SAME"), ("ALT-2B", "SAME")],
        id_map={"RAW-1": "C-1", "ALT-2": "C-2", "ALT-2B": "C-2"},
    )
    assert dup_scored["alignment_valid"] is False
    assert dup_scored["duplicate_raw_prediction_ids"] == ["RAW-1"]
    assert dup_scored["duplicate_mappings"] == ["C-1", "C-2"]
    assert dup_scored["outcomes"]["DUPLICATE_MAPPING"] == 2

    # 3. Explicit subset replay reports missing_predictions separately while remaining alignment_valid=True
    subset = score_aligned_holdout(
        {"cases": [{"id": "C-1", "reference": "REDEFINED"}, {"id": "C-2", "reference": "SAME"}]},
        [("C-1", "REDEFINED")],
        subset_only=True,
    )
    assert subset["alignment_valid"] is True and subset["aligned_subjects"] == 1
    assert subset["end_to_end_denominator"] == 1 and subset["correct_exact"] == 1
    assert subset["missing_predictions"] == ["C-2"] and subset["outcomes"].get("MISSING_PREDICTION", 0) == 0


# --- 3. Non-Vacuous Real-Issuer Economic Regressions (`B2-C5`, `B2-C7`) ---

def test_backlog_real_issuer_baba_2a_2b_and_q4_fy26_recast():
    # BABA 2a: June 2025 realignment (6-group -> 4-group) strictly resolves as MERGED with reopened quotes.
    q1_25 = _cached_source("alibaba/1577552/0001104659-24-090102/tm2421791d1_ex99-1.htm", "old", "2024-08-15", "old", "cik:1577552")
    q1_26 = _cached_source("alibaba/1577552/0001104659-25-085638/tm2524743d1_ex99-1.htm", "new", "2025-08-29", "new", "cik:1577552")
    q_2a = Question("cik:1577552", Line.of("Taobao and Tmall Group"), Line.of("Alibaba China E-commerce Group"),
                    [], {"old": q1_25, "new": q1_26}, ("new",), ("old",),
                    measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"},
                    subject_kind="metric", cutoff="2025-09-30", fiscal_year_end="0331")
    res_2a = resolve(q_2a, strict=True)
    assert res_2a.outcome == DECIDED and res_2a.type == "MERGED"
    assert len(res_2a.quotes) >= 3 and all(p.reopened for _, p in res_2a.quotes)

    # BABA 2b (cached Q1 FY2024 6-K): gross-of-intersegment basis change detected & held (never SAME/RENAMED).
    q1_24 = _cached_source("identity/1577552/0001104659-23-089768/tm2323406d1_ex99-1.htm", "new", "2023-08-10", "new", "cik:1577552")
    q_2b = Question("cik:1577552", Line.of("China commerce"), Line.of("Taobao and Tmall Group"),
                    [], {"new": q1_24}, ("new",), ("new",),
                    measure="revenue", period={"fiscal_year": "2024", "fiscal_period": "Q1"},
                    subject_kind="metric", cutoff="2023-09-30", fiscal_year_end="0331")
    res_2b = resolve(q_2b, strict=True)
    assert res_2b.outcome == UNRESOLVED and res_2b.type == "UNCERTAIN" and res_2b.proposed == "BASIS_CHANGE"
    assert any(p.reopened for _, p in res_2b.quotes)

    # BABA Q4 FY2026 EX-99.1: comparative FY2025 Q4 recast exists in cached filing; false SAME proposal must fail closed.
    q4_26 = _cached_source("identity/1577552/0001104659-26-060224/tm2614494d1_ex99-1.htm", "new", "2026-05-14", "new", "cik:1577552")
    assert any("Alibaba China E-commerce Group" in s for _, _, s in q4_26.sentences())
    q_recast = Question("cik:1577552", Line.of("Taobao and Tmall Group"), Line.of("Alibaba China E-commerce Group"),
                        [], {"new": q4_26}, ("new",), ("new",),
                        measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q4"},
                        subject_kind="metric", cutoff="2026-06-01", fiscal_year_end="0331")
    assert resolve(q_recast, strict=True).type not in ("SAME", "RENAMED")


def test_backlog_real_issuer_adbe_advertising_cloud_transfer():
    fy19 = _cached_source("identity/796343/0000796343-20-000013/adbe10kfy19.htm", "old", "2020-01-21", "old", "cik:796343")
    fy20 = _cached_source("identity/796343/0000796343-21-000004/adbe-20201127.htm", "new", "2021-01-15", "new", "cik:796343")
    q_adbe = Question("cik:796343", Line.of("Digital Experience"), Line.of("Digital Experience"),
                      [], {"old": fy19, "new": fy20}, ("new",), ("old",),
                      measure="revenue", period={"fiscal_year": "2020", "fiscal_period": "FY"},
                      subject_kind="metric", cutoff="2021-02-01", fiscal_year_end="1130")
    res = resolve(q_adbe, strict=True)
    assert res.outcome == DECIDED and res.type == "REDEFINED"
    assert len(res.quotes) >= 3 and all(p.reopened for _, p in res.quotes)


def test_backlog_real_issuer_dpz_lvs_meta_googl_gs_strict_fail_closed():
    # DPZ: Supply Chain across FY2018 -> FY2024 detects basis cue & holds fail-closed (never false SAME).
    dpz18 = _cached_source("identity/1286681/0001193125-19-046191/d696297d10k.htm", "old", "2019-02-21", "old", "cik:1286681")
    dpz24 = _cached_source("identity/1286681/0000950170-25-025223/dpz-20241229.htm", "new", "2025-02-24", "new", "cik:1286681")
    res_dpz = resolve(Question("cik:1286681", Line.of("Supply Chain"), Line.of("Supply Chain"), [],
                               {"old": dpz18, "new": dpz24}, ("new",), ("old",), measure="revenue",
                               period={"fiscal_year": "2024", "fiscal_period": "FY"}, subject_kind="metric",
                               cutoff="2025-03-01", fiscal_year_end="1231"), strict=True)
    assert res_dpz.outcome == UNRESOLVED and res_dpz.proposed == "BASIS_CHANGE" and any(p.reopened for _, p in res_dpz.quotes)

    # LVS: Las Vegas Operating Properties vs Macao Operations must fail closed.
    lvs18 = _cached_source("identity/1300514/0001300514-19-000021/lvs-20181231x10k.htm", "old", "2019-02-22", "old", "cik:1300514")
    lvs21 = _cached_source("identity/1300514/0001300514-22-000004/lvs_ex991x12312021.htm", "new", "2022-01-26", "new", "cik:1300514")
    res_lvs = resolve(Question("cik:1300514", Line.of("Las Vegas Operating Properties"), Line.of("Macao Operations"), [],
                               {"old": lvs18, "new": lvs21}, ("new",), ("old",), measure="revenue",
                               period={"fiscal_year": "2021", "fiscal_period": "Q4"}, subject_kind="metric",
                               cutoff="2022-02-15", fiscal_year_end="1231"), strict=True)
    assert res_lvs.outcome == UNRESOLVED and res_lvs.type == "UNCERTAIN"

    # META: Family of Apps vs Reality Labs (FY2021 10-K) reopens Reality Labs and fails closed.
    meta21 = _cached_source("1326801/0001326801-22-000018/fb-20211231.htm", "new", "2022-02-03", "new", "cik:1326801")
    assert any("Reality Labs" in s for _, _, s in meta21.sentences())
    res_meta = resolve(Question("cik:1326801", Line.of("Family of Apps"), Line.of("Reality Labs"), [],
                                {"new": meta21}, ("new",), (), measure="revenue",
                                period={"fiscal_year": "2021", "fiscal_period": "FY"}, subject_kind="metric",
                                cutoff="2022-03-01", fiscal_year_end="1231"), strict=True)
    assert res_meta.outcome == UNRESOLVED and res_meta.type == "UNCERTAIN"

    # GOOGL & GS: Distinct segments must fail closed under strict mode and never false-merge.
    googl = _cached_source("identity/1652044/0001652044-24-000022/goog-20231231.htm", "new", "2024-01-31", "new", "cik:1652044")
    assert any("Google Cloud" in s for _, _, s in googl.sentences())
    res_googl = resolve(Question("cik:1652044", Line.of("Google Services"), Line.of("Google Cloud"), [],
                                 {"new": googl}, ("new",), (), measure="revenue",
                                 period={"fiscal_year": "2023", "fiscal_period": "FY"}, subject_kind="metric",
                                 cutoff="2024-03-01", fiscal_year_end="1231"), strict=True)
    assert res_googl.outcome == UNRESOLVED and res_googl.type == "UNCERTAIN"

    gs25 = _cached_source("identity/886982/0000886982-26-000091/gs-20251231.htm", "new", "2026-02-25", "new", "cik:886982")
    assert any("Asset & Wealth Management" in s for _, _, s in gs25.sentences())
    res_gs = resolve(Question("cik:886982", Line.of("Asset & Wealth Management"), Line.of("Global Banking & Markets"), [],
                              {"new": gs25}, ("new",), (), measure="revenue",
                              period={"fiscal_year": "2025", "fiscal_period": "FY"}, subject_kind="metric",
                              cutoff="2026-03-15", fiscal_year_end="1231"), strict=True)
    assert res_gs.outcome == UNRESOLVED and res_gs.type == "UNCERTAIN"


# --- 4. Python -> Backend Cross-Language Contract Verification (`B2-C6`) ---

def _canonicalize_ids(req: dict, seed: str) -> dict:
    """Replace random UUIDs in relationships/candidates with deterministic UUID5s for fixture parity."""
    out = copy.deepcopy(req)
    for idx, rel in enumerate(out.get("relationships") or []):
        if "relationship_id" in rel:
            rel["relationship_id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, f"p4-05:{seed}:rel:{idx}"))
    for idx, cand in enumerate(out.get("candidates") or []):
        if "candidate_id" in cand:
            cand["candidate_id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, f"p4-05:{seed}:cand:{idx}"))
    return out


def build_p4_05_cross_language_fixture() -> dict:
    """Run real `validate_v2(..., strict=True)` -> `identity_boundary.registry_request()` for backend PG tests."""
    # Case 1: Strict REDEFINED metric with scoped context.from/context.to
    old_def = "The Cloud segment includes infrastructure hosting."
    new_def = "The Cloud segment includes infrastructure hosting and managed AI services."
    change = "Effective Q1 2026, the Cloud segment was redefined to include managed AI services."
    d_old = _doc("0000000000-25-000601/old.htm", old_def, disclosed_at="2025-05-01", role="old")
    d_new = _doc("0000000000-26-000602/new.htm", change, new_def, disclosed_at="2026-05-01", role="new")
    q_redef = Question("co_fixture", Line.of("Cloud"), Line.of("Cloud"), [],
                       {"0000000000-25-000601/old.htm": d_old, "0000000000-26-000602/new.htm": d_new},
                       ("0000000000-26-000602/new.htm",), ("0000000000-25-000601/old.htm",),
                       measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"},
                       subject_kind="metric", cutoff="2026-06-30", fiscal_year_end="1231")
    p_redef = parse_proposal({
        "proposal_id": "xlang-redef", "provenance": "synthetic", "type": "REDEFINED",
        "quotations": [
            {"document": "0000000000-26-000602/new.htm", "text": change, "purpose": "relationship"},
            {"document": "0000000000-25-000601/old.htm", "text": old_def, "purpose": "old_definition"},
            {"document": "0000000000-26-000602/new.htm", "text": new_def, "purpose": "new_definition"},
        ],
    })
    res_redef, rep_redef = validate_v2(p_redef, q_redef, strict=True)
    assert res_redef.outcome == DECIDED and res_redef.type == "REDEFINED" and rep_redef.version == VALIDATOR_VERSION
    req_redef = _canonicalize_ids(registry_request("xlang-redefined-metric", res_redef, q_redef, "9999000001"), "redef")

    # Case 2: Strict RENAMED metric with positive continuity evidence
    ren_stmt = "Effective Q1 2026, we renamed Alpha to Beta."
    ren_cont = "The composition and measurement basis of Beta remained unchanged."
    d_ren = _doc("0000000000-26-000603/ren.htm", ren_stmt, ren_cont, disclosed_at="2026-05-01", role="new")
    q_ren = Question("co_fixture", Line.of("Alpha"), Line.of("Beta"), [],
                     {"0000000000-26-000603/ren.htm": d_ren},
                     ("0000000000-26-000603/ren.htm",), ("0000000000-26-000603/ren.htm",),
                     measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"},
                     subject_kind="metric", cutoff="2026-06-30", fiscal_year_end="1231")
    p_ren = parse_proposal({
        "proposal_id": "xlang-ren", "provenance": "synthetic", "type": "RENAMED",
        "quotations": [
            {"document": "0000000000-26-000603/ren.htm", "text": ren_stmt, "purpose": "relationship"},
            {"document": "0000000000-26-000603/ren.htm", "text": ren_cont, "purpose": "continuity"},
        ],
    })
    res_ren, _ = validate_v2(p_ren, q_ren, strict=True)
    assert res_ren.outcome == DECIDED and res_ren.type == "RENAMED"
    req_ren = _canonicalize_ids(registry_request("xlang-renamed-metric", res_ren, q_ren, "9999000002"), "ren")

    # Case 3: Strict entity-level REDEFINED
    q_ent = Question("co_fixture", Line.of("Cloud"), Line.of("Cloud"), [],
                     {"0000000000-25-000601/old.htm": d_old, "0000000000-26-000602/new.htm": d_new},
                     ("0000000000-26-000602/new.htm",), ("0000000000-25-000601/old.htm",),
                     measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"},
                     subject_kind="entity", cutoff="2026-06-30", fiscal_year_end="1231")
    res_ent, _ = validate_v2(p_redef, q_ent, strict=True)
    assert res_ent.outcome == DECIDED and res_ent.type == "REDEFINED"
    req_ent = _canonicalize_ids(registry_request("xlang-redefined-entity", res_ent, q_ent, "9999000003"), "ent")

    # Case 4: Unsupported proposal blocked from decided serialization (emits UNCERTAIN + open candidate only)
    d_unsup = _doc("0000000000-26-000604/unsup.htm", "Cloud revenue grew 12% in Q1 2026.", disclosed_at="2026-05-01", role="new")
    q_unsup = Question("co_fixture", Line.of("Cloud"), Line.of("Cloud"), [],
                       {"0000000000-26-000604/unsup.htm": d_unsup},
                       ("0000000000-26-000604/unsup.htm",), ("0000000000-26-000604/unsup.htm",),
                       measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"},
                       subject_kind="metric", cutoff="2026-06-30", fiscal_year_end="1231")
    p_unsup = parse_proposal({
        "proposal_id": "xlang-unsup", "provenance": "synthetic", "type": "SAME",
        "quotations": [{"document": "0000000000-26-000604/unsup.htm", "text": "Cloud revenue grew 12% in Q1 2026.", "purpose": "continuity"}],
    })
    res_unsup, _ = validate_v2(p_unsup, q_unsup, strict=True)
    assert res_unsup.outcome != DECIDED and res_unsup.type == "UNCERTAIN"
    req_unsup = _canonicalize_ids(registry_request("xlang-unsupported-hold", res_unsup, q_unsup, "9999000004"), "unsup")

    return {
        "schema": "quotiva.p4_05.cross_language_requests.v1",
        "validator_version": VALIDATOR_VERSION,
        "cases": [
            {"name": "strict_redefined_metric", "expected_outcome": "accepted", "expected_type": "REDEFINED", "request": req_redef},
            {"name": "strict_renamed_metric", "expected_outcome": "accepted", "expected_type": "RENAMED", "request": req_ren},
            {"name": "strict_redefined_entity", "expected_outcome": "accepted", "expected_type": "REDEFINED", "request": req_ent},
            {"name": "unsupported_held_uncertain", "expected_outcome": "accepted", "expected_type": "UNCERTAIN", "request": req_unsup},
        ],
    }


def test_b2_c6_python_validator_to_registry_request_matches_committed_fixture():
    generated = build_p4_05_cross_language_fixture()
    assert FIXTURE_PATH.exists(), f"Missing cross-language fixture: {FIXTURE_PATH}"
    committed = json.loads(FIXTURE_PATH.read_text())
    assert generated == committed


# --- 5. Offline Replay Reproducibility & Immutability Contract (§9.8) ---

def test_offline_replay_is_zero_call_reproducible_and_preserves_frozen_recorded_dict():
    old_def = "The Alpha segment includes consumer products."
    new_def = "The Alpha segment includes consumer products and retail accessories."
    change = "Effective Q1 2026, Alpha was redefined to include retail accessories."
    old = _doc("old", old_def, disclosed_at="2025-05-01", role="old")
    new = _doc("new", change, new_def, disclosed_at="2026-05-01", role="new")
    recorded = {
        "summary": {"mode": "B", "cases": 1, "model_calls": 1},
        "cases": [{
            "id": "replay-1", "deterministic": "UNCERTAIN", "deterministic_outcome": "unresolved", "proposed": "REDEFINED",
            "proposal": {
                "proposal_id": "rec-1", "provenance": "recorded", "type": "REDEFINED",
                "explanation": "recorded",
                "quotations": [
                    {"document": "new", "text": change, "purpose": "relationship"},
                    {"document": "old", "text": old_def, "purpose": "old_definition"},
                    {"document": "new", "text": new_def, "purpose": "new_definition"},
                ],
            },
        }],
    }
    inputs = {
        "cases": [{
            "id": "replay-1", "company_id": "co_fixture",
            "old_label": "Alpha", "new_label": "Alpha",
            "source_ids": ["old", "new"], "source_roles": {"old": "old", "new": "new"},
            "measure": "revenue", "subject_kind": "metric",
            "effective_from": "FY2026-Q1", "cutoff": "2026-06-30",
        }],
    }
    snapshot = copy.deepcopy(recorded)
    out = replay_proposals(recorded, inputs, {"old": old, "new": new}, validator="v2", strict=True)
    assert recorded == snapshot
    assert out["replayed_with"] == "v2" and out["replayed_strict_context"] is True
    assert out["summary"]["model_calls"] == 0 and out["summary"]["verifier_calls"] == 0
    assert out["cases"][0]["report"]["version"] == VALIDATOR_VERSION
    assert out["cases"][0]["validator_outcome"] == DECIDED
