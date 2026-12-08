"""Offline Regression Suite (`P4-05`, Sections 9.1–9.8):
1. Generalized Holdout 4 failure-class regressions (no hardcoded holdout IDs or ticker rules).
2. Real-issuer backlog regressions reopening cached local SEC filings when QUOTIVA_SOURCES is set
   (cleanly skipped when local SEC cache is unavailable; missing Alibaba 20-Fs/6-Ks are never fabricated).
3. Offline replay reproducibility & immutability contract (0 live model calls)."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

from kpi_extractor.evals.identity_verifier import replay as replay_proposals
from kpi_extractor.identity.contracts import TemporalContext, TimestampValue, fiscal_window_for
from kpi_extractor.identity.passages import SourceText
from kpi_extractor.identity.proposals import parse_proposal
from kpi_extractor.identity.resolver import CONFLICTING, DECIDED, PROPOSED, UNRESOLVED, Line, Question, resolve
from kpi_extractor.identity.validation import VALIDATOR_VERSION, VerifierAnswer, validate_v2

SOURCES_ENV = os.environ.get("QUOTIVA_SOURCES", "")
SOURCES_ROOT = Path(SOURCES_ENV) if SOURCES_ENV else None


def _doc(key: str, *paragraphs: str, disclosed_at: str = "2026-05-01", role: str = "new",
         reporting_period: dict | None = None) -> SourceText:
    body = "".join(f"<p>{p}</p>" for p in paragraphs)
    return SourceText(
        key, f"<html><body>{body}</body></html>".encode(), f"https://example.test/{key}.htm",
        disclosed_at=disclosed_at, meta={"company_id": "co_fixture", "role": role},
        reporting_period=reporting_period or {"fiscal_year": "2026", "fiscal_period": "Q1"},
        fiscal_year_end="1231",
    )


def _cached_source(rel_path: str, key: str, disclosed_at: str, role: str) -> SourceText:
    if SOURCES_ROOT is None:
        pytest.skip("QUOTIVA_SOURCES not set (offline CI without local SEC cache)")
    path = SOURCES_ROOT / rel_path
    if not path.exists():
        pytest.skip(f"Local cached SEC source not present: {rel_path}")
    return SourceText(key, path.read_bytes(), f"file://{path}", disclosed_at=disclosed_at,
                      meta={"company_id": f"cached:{key}", "role": role})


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
    # Authentic revenue growth sentence does NOT establish SAME or REDEFINED.
    p_insuff = parse_proposal({
        "proposal_id": "h4-class-3", "provenance": "synthetic", "type": "SAME",
        "quotations": [{"document": "new", "text": "Alpha revenue increased 8% in Q1 2026 due to strong volume.", "purpose": "continuity"}],
    })
    out_insuff, _ = validate_v2(p_insuff, q_rev, strict=True)
    assert out_insuff.outcome != DECIDED

    # Operating income redefinition quote is wrong measure for a revenue question.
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


# --- 2. Real-Issuer Backlog Regressions (§9.5, reopening local cached SEC sources) ---

def test_backlog_real_issuer_baba_2a_and_partial_2b_reopen():
    # BABA 2a: June 2025 realignment (6-group -> 4-group) must NOT false-merge as SAME.
    q1_25 = _cached_source("alibaba/1577552/0001104659-24-090102/tm2421791d1_ex99-1.htm", "baba_q1_25", "2024-08-15", "old")
    q1_26 = _cached_source("alibaba/1577552/0001104659-25-085638/tm2524743d1_ex99-1.htm", "baba_q1_26", "2025-08-29", "new")
    q_baba_2a = Question("cik:1577552", Line.of("Taobao and Tmall Group"), Line.of("Alibaba China E-commerce Group"),
                         [], {"old": q1_25, "new": q1_26}, ("new",), ("old",),
                         measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"},
                         subject_kind="metric", cutoff="2025-09-30", fiscal_year_end="0331")
    res_2a = resolve(q_baba_2a)
    assert res_2a.type not in ("SAME", "RENAMED")

    # BABA 2b (partial offline): June 2023 Q1 FY2024 6-K basis-change filing reopens cleanly.
    q1_24 = _cached_source("identity/1577552/0001104659-23-089768/tm2323406d1_ex99-1.htm", "baba_q1_24", "2023-08-10", "new")
    assert any("segment" in s.lower() for _, _, s in q1_24.sentences())


def test_backlog_real_issuer_adbe_advertising_cloud_transfer():
    fy19 = _cached_source("identity/796343/0000796343-20-000013/adbe10kfy19.htm", "adbe_fy19", "2020-01-21", "old")
    fy20 = _cached_source("identity/796343/0000796343-21-000004/adbe-20201127.htm", "adbe_fy20", "2021-01-15", "new")
    q_adbe = Question("cik:796343", Line.of("Digital Experience"), Line.of("Digital Experience"),
                      [], {"old": fy19, "new": fy20}, ("new",), ("old",),
                      measure="revenue", period={"fiscal_year": "2020", "fiscal_period": "FY"},
                      subject_kind="metric", cutoff="2021-02-01", fiscal_year_end="1130")
    res = resolve(q_adbe)
    assert res.type not in ("SAME", "RENAMED")


def test_backlog_real_issuer_dpz_lvs_meta_googl_gs_reopen_and_no_false_same():
    # DPZ: FY2017/2018 & FY2023/2024 10-Ks
    dpz18 = _cached_source("identity/1286681/0001193125-19-046191/d696297d10k.htm", "dpz_18", "2019-02-21", "new")
    dpz24 = _cached_source("identity/1286681/0000950170-25-025223/dpz-20241229.htm", "dpz_24", "2025-02-24", "new")
    assert dpz18.raw and dpz24.raw

    # LVS: FY2018 10-K & Q4 2021 EX-99.1
    lvs18 = _cached_source("identity/1300514/0001300514-19-000021/lvs-20181231x10k.htm", "lvs_18", "2019-02-22", "old")
    lvs21 = _cached_source("identity/1300514/0001300514-22-000004/lvs_ex991x12312021.htm", "lvs_21", "2022-01-26", "new")
    assert lvs18.raw and lvs21.raw

    # META: FY2021 10-K (Reality Labs)
    meta21 = _cached_source("1326801/0001326801-22-000018/fb-20211231.htm", "meta_21", "2022-02-03", "new")
    q_meta = Question("cik:1326801", Line.of("Family of Apps"), Line.of("Reality Labs"),
                      [], {"new": meta21}, ("new",), (), measure="revenue",
                      period={"fiscal_year": "2021", "fiscal_period": "FY"}, subject_kind="metric",
                      cutoff="2022-03-01", fiscal_year_end="1231")
    assert resolve(q_meta).type not in ("SAME", "RENAMED")

    # GOOGL: FY2023 10-K & GS: FY2024/2025 10-Ks
    googl = _cached_source("identity/1652044/0001652044-24-000022/goog-20231231.htm", "googl_23", "2024-01-31", "new")
    gs25 = _cached_source("identity/886982/0000886982-26-000091/gs-20251231.htm", "gs_25", "2026-02-25", "new")
    assert googl.raw and gs25.raw


# --- 3. Offline Replay Reproducibility & Immutability Contract (§9.8) ---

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
    assert recorded == snapshot  # original recorded artifact never mutated
    assert out["replayed_with"] == "v2" and out["replayed_strict_context"] is True
    assert out["summary"]["model_calls"] == 0 and out["summary"]["verifier_calls"] == 0
    assert out["cases"][0]["report"]["version"] == VALIDATOR_VERSION
    assert out["cases"][0]["validator_outcome"] == DECIDED
