"""Comprehensive unit & contract tests for Phase 4 Batch 5 Canonical Scorer & Evaluation Harness (`P4-14`).

Covers:
1. Exact Clopper-Pearson two-sided CIs & one-sided UCBs (reference values from Acceptance Matrix §2.3 & §2.5),
   issuer-level cluster summaries, deterministic seeded cluster-bootstrap CIs, and paired sign-flip p-values.
2. Opaque `doc_k` round-trip anonymization & zero-filename/accession-leakage checks across proposer & verifier.
3. Explicit 4-stage financial evaluation funnel strictly separating `candidate_volume`, `source_reproducibility`,
   `economically_valid_observations`, and `publication_eligibility` (+ all 10 non-blended FDT dimensions).
4. Canonical `score.py` exact denominators, path intersections, `G1`–`G10` + `G6b` hard gates,
   10×10 confusion matrix, decoupled Deterministic vs Model-Assisted readiness verdicts, and CLI.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from kpi_extractor.evals import identity_model_eval as ime
from kpi_extractor.evals.anonymize import DocumentAnonymizer, assert_no_filename_leaks, find_filename_leaks
from kpi_extractor.evals.funnel import evaluate_funnel, score_fdt_dimensions
from kpi_extractor.evals.identity_verifier import ModelVerifier, verifier_prompt
from kpi_extractor.evals.replay_manifest import build_replay_manifest
from kpi_extractor.evals.score import (
    CONFUSION_LABELS,
    FAIL,
    INSUFFICIENT_EVIDENCE,
    MATERIAL_FAMILIES,
    PASS,
    REFUSAL_CATEGORIES,
    REQUIRED_EVIDENCE_ELEMENTS,
    score_evaluation,
)
from kpi_extractor.evals.stats import (
    ISSUER_CLUSTER_LEVEL,
    UNADJUSTED_SUBJECT_LEVEL,
    clopper_pearson_ci,
    cluster_bootstrap_ci,
    issuer_cluster_summary,
    paired_sign_flip_pvalue,
)
from kpi_extractor.identity.passages import SourceText
from kpi_extractor.identity.resolver import Question
from kpi_extractor.identity.statements import Line
from kpi_extractor.identity.verifier_contract import VerifierPassage, VerifierRequest
from tests.identity.conftest import synthetic


def _full_elements(ok: bool = True) -> dict[str, bool]:
    return {k: ok for k in REQUIRED_EVIDENCE_ELEMENTS}


def _case(
    cid: str,
    reference: str,
    *,
    company_id: str | None = None,
    deterministic: str = "UNCERTAIN",
    final: str | None = None,
    final_by: str | None = None,
    evidence_supported: bool = True,
    relationships: list[dict] | None = None,
    subject_kind: str = "metric",
    measure: str = "revenue",
    refusal_kind: str = "",
    **extra,
) -> dict:
    fin = final if final is not None else deterministic
    by = final_by if final_by is not None else ("deterministic" if fin == deterministic else "model_assisted")
    row = {
        "id": cid,
        "company_id": company_id or cid.split("#")[0],
        "reference": reference,
        "deterministic": deterministic,
        "final": fin,
        "final_by": by,
        "evidence_supported": evidence_supported,
        "subject_kind": subject_kind,
        "measure": measure,
        "refusal_kind": refusal_kind,
        **extra,
    }
    if relationships is not None:
        row["relationships"] = relationships
    return row


def _passing_g8() -> dict:
    return {
        "valid_published": 10,
        "valid_total": 10,
        "refusal_tests": {cat: {"passed": True} for cat in REFUSAL_CATEGORIES},
    }


def _passing_g9() -> dict:
    return {
        "passed": 20,
        "total": 20,
        "capabilities_supported": ["c1", "c2", "c3"],
        "required_components": ["c1", "c2"],
        "exact": True,
        "append_only_preserved": True,
        "operational_vs_economic_resilience": True,
    }


def _passing_g10() -> dict:
    return {
        "unknown_context": 0,
        "unbudgeted_stops": 0,
        "ledger_reconciled": True,
        "arm_b2_replay_verified": True,
    }


# ----------------------------------------------------------------------------------------------------------------------
# 1. Exact statistics (pure stdlib, zero scipy)
# ----------------------------------------------------------------------------------------------------------------------


def test_clopper_pearson_reference_values():
    r_150 = clopper_pearson_ci(0, 150, 0.95)
    assert r_150["numerator"] == 0 and r_150["denominator"] == 150 and r_150["rate"] == 0.0
    assert r_150["lower"] == 0.0
    assert r_150["ucb_one_sided"] == pytest.approx(0.019773, abs=1e-5)
    assert r_150["cluster_adjusted"] is False
    assert r_150["cluster_level"] == UNADJUSTED_SUBJECT_LEVEL

    r_60 = clopper_pearson_ci(0, 60, 0.95, cluster_level=ISSUER_CLUSTER_LEVEL)
    assert r_60["ucb_one_sided"] == pytest.approx(0.048701, abs=1e-5)
    assert r_60["cluster_adjusted"] is False
    assert r_60["cluster_level"] == ISSUER_CLUSTER_LEVEL

    r_14_15 = clopper_pearson_ci(14, 15, 0.95)
    assert r_14_15["rate"] == pytest.approx(14 / 15)
    assert r_14_15["lower"] == pytest.approx(0.6805, abs=1e-3)
    assert r_14_15["upper"] == pytest.approx(0.9983, abs=1e-3)

    r_full = clopper_pearson_ci(10, 10, 0.95)
    assert r_full["upper"] == 1.0 and r_full["ucb_one_sided"] == 1.0
    assert r_full["lower"] == pytest.approx(0.025 ** 0.1, abs=1e-10)

    r_empty = clopper_pearson_ci(0, 0, 0.95)
    assert r_empty["rate"] is None and r_empty["ucb_one_sided"] is None
    assert r_empty["cluster_adjusted"] is False


def test_issuer_cluster_summary_collapses_correlated_errors():
    items = [
        {"company_id": "co_a", "err": True},
        {"company_id": "co_a", "err": True},
        {"company_id": "co_a", "err": False},
        {"company_id": "co_b", "err": False},
        {"company_id": "co_c", "err": False},
    ]
    summary = issuer_cluster_summary(items, error_key="err")
    assert summary["n_issuers"] == 3
    assert summary["issuers_with_error"] == 1
    assert summary["issuers_with_error_ids"] == ["co_a"]
    assert summary["total_items"] == 5
    assert summary["item_errors"] == 2
    assert summary["issuer_level_ci"]["cluster_level"] == ISSUER_CLUSTER_LEVEL
    assert summary["issuer_level_ci"]["cluster_adjusted"] is False
    assert summary["subject_level_ci"]["cluster_level"] == UNADJUSTED_SUBJECT_LEVEL


def test_cluster_bootstrap_ci_deterministic_and_dual_weighted():
    data = {
        "co_1": [0.1, 0.1, 0.1, 0.1, 0.1],
        "co_2": [0.5, 0.5],
        "co_3": [0.9],
        "co_4": [0.2, 0.2],
    }
    a = cluster_bootstrap_ci(data, n_resamples=2000, seed=123, cap_per_issuer=3)
    b = cluster_bootstrap_ci(dict(reversed(list(data.items()))), n_resamples=2000, seed=123, cap_per_issuer=3)
    assert a == b
    # Equal mean: (0.1 + 0.5 + 0.9 + 0.2) / 4 = 0.425
    assert a["equal_issuer_weighted"]["point"] == pytest.approx(0.425)
    # Capped weights: co_1 -> 3, co_2 -> 2, co_3 -> 1, co_4 -> 2 (sum = 8)
    expected_wt = (0.1 * 3 + 0.5 * 2 + 0.9 * 1 + 0.2 * 2) / 8
    assert a["capped_metric_weighted"]["point"] == pytest.approx(expected_wt)
    assert a["equal_issuer_weighted"]["lower"] <= a["equal_issuer_weighted"]["point"] <= a["equal_issuer_weighted"]["upper"]
    assert a["capped_metric_weighted"]["lower"] <= a["capped_metric_weighted"]["point"] <= a["capped_metric_weighted"]["upper"]


def test_paired_sign_flip_pvalue_exact_and_mc():
    # Exact enumeration (n=6 <= 14): all positive -> 2 / 2^6 = 0.03125
    assert paired_sign_flip_pvalue([1.0, 2.0, 3.0, 4.0, 5.0, 6.0]) == pytest.approx(2 / 64)
    # Zero deltas -> 1.0
    assert paired_sign_flip_pvalue([0.0, 0.0, 0.0]) == 1.0
    # Monte Carlo branch (n=20 > 14): deterministic under seed and strictly in (0, 1]
    vals = [0.25] * 20
    p1 = paired_sign_flip_pvalue(vals, n_permutations=2000, seed=7)
    p2 = paired_sign_flip_pvalue(vals, n_permutations=2000, seed=7)
    assert p1 == p2
    assert 0.0 < p1 < 0.01


# ----------------------------------------------------------------------------------------------------------------------
# 2. Opaque doc_k anonymization & zero-leakage validator (OD-4)
# ----------------------------------------------------------------------------------------------------------------------


def test_opaque_document_anonymizer_round_trip_and_zero_leakage():
    doc_old = "0001193125-24-012345/acme-20240331.htm"
    doc_new = "0001193125-25-054321/acme-20250331.htm"
    anon = DocumentAnonymizer([doc_old, doc_new])

    context = [
        {
            "document": doc_new,
            "role": "new",
            "locator": {
                "block_id": "b1",
                "block_index": 1,
                "block_sha256": "abc123",
                "filename": "acme-20250331.htm",
                "accession": "0001193125-25-054321",
                "url": "https://www.sec.gov/Archives/edgar/data/1/000119312525054321/acme-20250331.htm",
            },
            "text": "Beginning this quarter, Alpha was renamed Beta.",
        }
    ]
    scrubbed_ctx = anon.anonymize_context(context)
    assert scrubbed_ctx[0]["document"] == anon.anonymize_doc(doc_new)
    assert scrubbed_ctx[0]["document"].startswith("doc_")
    assert "block_id" in scrubbed_ctx[0]["locator"]
    assert "filename" not in scrubbed_ctx[0]["locator"]
    assert "accession" not in scrubbed_ctx[0]["locator"]
    assert "url" not in scrubbed_ctx[0]["locator"]
    assert find_filename_leaks(json.dumps(scrubbed_ctx), [doc_old, doc_new]) == []

    # Verifier request anonymization
    vreq = VerifierRequest(
        requirement="rename",
        question="Did Alpha become Beta?",
        old_names=("Alpha",),
        new_names=("Beta",),
        passages=(
            VerifierPassage(id="p0", document=doc_new, text="Alpha was renamed Beta."),
            VerifierPassage(id="p1", document=doc_old, text="Alpha includes hardware."),
        ),
    )
    scrubbed_vreq = anon.anonymize_verifier_request(vreq)
    vprompt = verifier_prompt(scrubbed_vreq)
    assert_no_filename_leaks(vprompt, [doc_old, doc_new])
    assert "doc_1" in vprompt and "doc_2" in vprompt

    # Leak detector catches filenames, basenames, accessions, and extensions
    assert find_filename_leaks("see acme-20250331.htm", [doc_old, doc_new])
    assert find_filename_leaks("filing 0001193125-25-054321", [doc_old, doc_new])
    assert find_filename_leaks("report.pdf attached", [])

    # Round-trip restoration back to real document keys
    proposal = {
        "type": "RENAMED",
        "documents": [anon.anonymize_doc(doc_old), anon.anonymize_doc(doc_new)],
        "quotations": [
            {"document": anon.anonymize_doc(doc_new), "purpose": "relationship", "text": "Alpha was renamed Beta."},
        ],
    }
    restored = anon.restore_proposal(proposal)
    assert restored["documents"] == [doc_old, doc_new]
    assert restored["quotations"][0]["document"] == doc_new


def test_identity_model_eval_anonymizes_proposer_and_verifier_prompts(tmp_path):
    old_key = "0001193125-25-000001/widgets-20250331.htm"
    new_key = "0001193125-26-000002/widgets-20260331.htm"
    defn = "The Widgets segment includes our widget hardware and repair services."
    renamed_txt = "Beginning this quarter, the Gadgets accessories business was folded into Widgets."
    new_def = "The Widgets segment includes our widget hardware, repair services and Gadgets accessories."
    old_raw = synthetic("old", defn)
    new_raw = synthetic("new", renamed_txt, new_def)
    old_src = SourceText(old_key, old_raw.raw, old_raw.url, disclosed_at="2025-05-01",
                         meta={"company_id": "co_fixture", "role": "old"},
                         reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"}, fiscal_year_end="1231")
    new_src = SourceText(new_key, new_raw.raw, new_raw.url, disclosed_at="2026-05-01",
                         meta={"company_id": "co_fixture", "role": "new"},
                         reporting_period={"fiscal_year": "2026", "fiscal_period": "Q1"}, fiscal_year_end="1231")
    q = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [],
                 {old_key: old_src, new_key: new_src}, (new_key,), (old_key,),
                 measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"},
                 subject_kind="metric", cutoff="2026-06-30", fiscal_year_end="1231")

    anon = DocumentAnonymizer([old_key, new_key])
    proposal = json.dumps({
        "type": "REDEFINED",
        "quotations": [
            {"document": anon.anonymize_doc(new_key), "text": renamed_txt, "purpose": "relationship"},
            {"document": anon.anonymize_doc(old_key), "text": defn, "purpose": "old_definition"},
            {"document": anon.anonymize_doc(new_key), "text": new_def, "purpose": "new_definition"},
        ],
    })
    verdict = json.dumps({"holds": "yes", "passage_id": "p0", "span": renamed_txt})
    transport = ime.FakeTransport([ime.fake_reply(proposal), ime.fake_reply(verdict)])
    client = ime.Client(transport, ime.Limits(), ime.Pricing(), tmp_path / "calls.jsonl", "model-x", "high", False)

    result = ime.run_case("c_anon", q, "B", client, "run_anon", validator="v2", verify=True, anonymize=True)
    assert result.final == "REDEFINED" and result.final_by == "model_assisted"
    proposer_prompt = transport.requests[0]["messages"][1]["content"]
    verifier_sent = transport.requests[1]["messages"][1]["content"]
    assert_no_filename_leaks(proposer_prompt, [old_key, new_key])
    assert_no_filename_leaks(verifier_sent, [old_key, new_key])
    # Restored proposal carries real document keys
    assert result.proposal["quotations"][0]["document"] == new_key

    # Direct ModelVerifier anonymization safety check
    v_client = ime.Client(ime.FakeTransport([ime.fake_reply(verdict)]), ime.Limits(), ime.Pricing(), None, "model-x", "high", False)
    mv = ModelVerifier(v_client, "c_v", anonymizer=anon)
    mv.verify(VerifierRequest(
        requirement="scope_change", question="Changed?", old_names=("Widgets",), new_names=("Widgets",),
        passages=(VerifierPassage(id="p0", document=new_key, text=renamed_txt),),
    ))
    assert_no_filename_leaks(v_client.transport.requests[0]["messages"][1]["content"], [old_key, new_key])


# ----------------------------------------------------------------------------------------------------------------------
# 3. 4-Stage financial evaluation funnel & 10 non-blended FDT dimensions
# ----------------------------------------------------------------------------------------------------------------------


def test_four_stage_funnel_strictly_separates_all_denominators():
    # Stage 1: 100 raw candidates (95 retained, 5 dropped)
    candidates = [
        {"id": f"c_{i}", "kind": "xbrl" if i < 60 else "table", "status": "open", "cohort": "1",
         "sector": "tech", "retained": i < 95}
        for i in range(100)
    ]
    # Stage 2: 85 claimed reproducible (80 verified, 5 phantom!), 15 partial -> total 100 evidence records
    evidence = (
        [{"id": f"ev_ok_{i}", "kind": "table", "completeness": "reproducible", "reopened_verified": True}
         for i in range(80)]
        + [{"id": f"ev_ph_{i}", "kind": "xbrl", "completeness": "reproducible", "reopened_verified": False,
            "reopen_error": "missing_fact"} for i in range(5)]
        + [{"id": f"ev_p_{i}", "kind": "text", "completeness": "partial"} for i in range(15)]
    )
    # Stage 3: 70 observations (60 valid with explicit validation evidence, 10 held with distinct reasons; + 4 dupes)
    valid_obs_checks = {
        "reopened_verified": True,
        "period_valid": True,
        "unit_valid": True,
        "identity_valid": True,
        "basis_compatible": True,
    }
    observations = (
        [{"series_key": f"s_{i}", "period_key": "2026-Q1", "value": i + 1, **valid_obs_checks}
         for i in range(60)]
        + [{"series_key": f"s_du_{i}", "period_key": "2026-Q1", "value": 99,
            **{**valid_obs_checks, "period_valid": False}} for i in range(4)]
        + [{"series_key": f"s_u_{i}", "period_key": "2026-Q1", "value": 99,
            **{**valid_obs_checks, "unit_valid": False}} for i in range(3)]
        + [{"series_key": f"s_b_{i}", "period_key": "2026-Q1", "value": 99,
            **{**valid_obs_checks, "basis_compatible": False, "basis_status": "incompatible"}} for i in range(3)]
        + [{"series_key": "s_0", "period_key": "2026-Q1", "value": 1, **valid_obs_checks} for _ in range(4)]  # dupes
    )
    # Stage 4: 60 evaluated for publication (50 eligible with explicit boundary checks, 10 ineligible)
    valid_pub_checks = {
        "printed_value_check": True,
        "public_key_safety": True,
        "authority": True,
        "evidence_sufficiency": True,
        "period_or_basis_conflict": False,
    }
    publishable = (
        [{"eligible": True, **valid_pub_checks} for _ in range(50)]
        + [{**valid_pub_checks, "printed_value_check": False} for _ in range(4)]
        + [{**valid_pub_checks, "public_key_safety": False} for _ in range(3)]
        + [{**valid_pub_checks, "boundary_refusals": ["cross_measure_continuity"]} for _ in range(3)]
    )
    funnel = evaluate_funnel(
        candidates=candidates,
        evidence_records=evidence,
        observations=observations,
        publishable_observations=publishable,
    )
    assert funnel["conflated_denominators"] is False
    assert funnel["candidate_volume"]["total"] == 100
    assert funnel["candidate_volume"]["retained"] == 95
    assert funnel["candidate_volume"]["fdt_g4_pass"] is False

    sr = funnel["source_reproducibility"]
    assert sr["claimed_reproducible"] == 85
    assert sr["reopened_verified"] == 80
    assert sr["phantom_reproducible"] == 5
    assert sr["partial_evidence"] == 15
    assert sr["reproducibility_pass"] is False
    assert sr["reopen_rate"] == pytest.approx(80 / 85)

    vo = funnel["economically_valid_observations"]
    assert vo["input_rows"] == 74
    assert vo["duplicate_rows"] == 4
    assert vo["unique_observations"] == 70
    assert vo["valid_observations"] == 60
    assert vo["held_observations"] == 10
    assert vo["held_breakdown"] == {"incompatible_basis": 3, "invalid_period": 4, "invalid_unit": 3}

    pe = funnel["publication_eligibility"]
    assert pe["evaluated_observations"] == 60
    assert pe["eligible_observations"] == 50
    assert pe["ineligible_observations"] == 10
    assert pe["ineligible_breakdown"]["printed_value_check"] == 4
    assert pe["ineligible_breakdown"]["public_key_safety"] == 3
    assert pe["ineligible_breakdown"]["boundary_refusals"] == 3

    # Distinct stage denominators are preserved in conversion ratios
    assert funnel["conversion_ratios"]["reproducible_to_valid"] == {"numerator": 60, "denominator": 80, "rate": 0.75}
    assert funnel["conversion_ratios"]["valid_to_publishable"] == {"numerator": 50, "denominator": 60, "rate": 50 / 60}
    assert funnel["conversion_ratios"]["candidate_to_publishable"] == {"numerator": 50, "denominator": 100, "rate": 0.5}

    dims = score_fdt_dimensions(funnel=funnel, gates={}, cluster_stats={"n_issuers": 5})
    assert dims["non_blended"] is True
    assert len([k for k in dims if k != "non_blended"]) == 10
    assert dims["1_financial_discovery_recall"] == {"status": "NOT_SUPPLIED"}


def test_funnel_fails_closed_when_validation_evidence_is_missing():
    # Stage 3: empty/partial observation dicts MUST NOT count as economically valid
    obs = [
        {"series_key": "s_empty", "period_key": "2026-Q1"},
        {"series_key": "s_no_repro", "period_key": "2026-Q1", "value": 100,
         "period_valid": True, "unit_valid": True, "identity_valid": True, "basis_compatible": True},
        {"series_key": "s_no_period", "period_key": "2026-Q1", "value": 100,
         "reopened_verified": True, "unit_valid": True, "identity_valid": True, "basis_compatible": True},
        {"series_key": "s_no_basis", "period_key": "2026-Q1", "value": 100,
         "reopened_verified": True, "period_valid": True, "unit_valid": True, "identity_valid": True},
        {"series_key": "s_unresolved_basis", "period_key": "2026-Q1", "value": 100,
         "reopened_verified": True, "period_valid": True, "unit_valid": True, "identity_valid": True,
         "basis_status": "unresolved"},
        {"series_key": "s_nan", "period_key": "2026-Q1", "value": float("nan"),
         "reopened_verified": True, "period_valid": True, "unit_valid": True, "identity_valid": True,
         "basis_compatible": True},
        {"series_key": "s_inf", "period_key": "2026-Q1", "value": float("inf"), "has_concrete_value": True,
         "reopened_verified": True, "period_valid": True, "unit_valid": True, "identity_valid": True,
         "basis_compatible": True},
        {"series_key": "s_flag_none", "period_key": "2026-Q1", "value": None, "has_concrete_value": True,
         "reopened_verified": True, "period_valid": True, "unit_valid": True, "identity_valid": True,
         "basis_compatible": True},
        {"series_key": "s_flag_bool", "period_key": "2026-Q1", "value": True, "has_concrete_value": True,
         "reopened_verified": True, "period_valid": True, "unit_valid": True, "identity_valid": True,
         "basis_compatible": True},
        {"series_key": "s_no_unit_id", "period_key": "2026-Q1", "value": 100,
         "reopened_verified": True, "period_valid": True, "basis_compatible": True},
        {"series_key": "s_incompat_override", "period_key": "2026-Q1", "value": 100,
         "reopened_verified": True, "period_valid": True, "unit_valid": True, "identity_valid": True,
         "basis_status": "incompatible", "basis_compatible": True},
    ]
    # Stage 4: empty dicts or bare {"eligible": True} MUST NOT count as publication-eligible
    pub_obs = [
        {},
        {"eligible": True},
        {"public_key_safety": True, "authority": True, "evidence_sufficiency": True, "period_or_basis_conflict": False},
        {"printed_value_check": True, "public_key_safety": True, "authority": True, "evidence_sufficiency": True},
    ]
    pub_decs = [
        {},
        {"eligible": True},
        {"printed_value_check": "invalid", "public_key_safety": True, "authority": True,
         "evidence_sufficiency": True, "period_or_basis_conflict": False},
        {"public_key_safety": True, "authority": True, "evidence_sufficiency": True, "period_or_basis_conflict": False},
    ]
    funnel = evaluate_funnel(
        observations=obs,
        publishable_observations=pub_obs,
        publishable_decisions=pub_decs,
    )
    vo = funnel["economically_valid_observations"]
    assert vo["unique_observations"] == 11
    assert vo["valid_observations"] == 0
    assert vo["held_observations"] == 11
    assert vo["held_breakdown"]["missing_value"] == 5
    assert vo["held_breakdown"]["missing_reproducibility_validation"] == 2
    assert vo["held_breakdown"]["missing_period_validation"] == 2
    assert vo["held_breakdown"]["missing_unit_validation"] == 2
    assert vo["held_breakdown"]["missing_identity_validation"] == 2
    assert vo["held_breakdown"]["missing_basis_validation"] == 2
    assert vo["held_breakdown"]["unresolved_basis"] == 1
    assert vo["held_breakdown"]["incompatible_basis"] == 1

    pe = funnel["publication_eligibility"]
    assert pe["evaluated_observations"] == 4
    assert pe["eligible_observations"] == 0
    assert pe["ineligible_observations"] == 4
    assert pe["evaluated_decisions"] == 4
    assert pe["eligible_decisions"] == 1  # only the decision with all 4 explicit boundary checks passes
    assert pe["ineligible_decisions"] == 3


# ----------------------------------------------------------------------------------------------------------------------
# 4. Canonical Phase 4 scorer: denominators, G1-G10 + G6b, confusion matrix, decoupled verdicts, CLI
# ----------------------------------------------------------------------------------------------------------------------


def _build_full_passing_cohort() -> list[dict]:
    """Synthetic cohort passing all gates G1-G7 (including N_model_accepted=30, U=30, entity=25, non_rev=30)."""
    cases: list[dict] = []
    # 20 deterministic continuity + structural/lifecycle exact decisions (revenue & entity)
    det_refs = (
        ["SAME"] * 5 + ["RENAMED"] * 5 + ["REDEFINED"] * 3 + ["BASIS_CHANGE"] * 2
        + ["RECLASSIFIED"] * 2 + ["SPLIT"] * 1 + ["MERGED"] * 1 + ["NEW"] * 1
    )
    for i, ref in enumerate(det_refs):
        cases.append(_case(
            f"co_det_{i}#1", ref,
            deterministic=ref, final=ref, final_by="deterministic",
            subject_kind="entity" if i < 10 else "metric",
            measure="revenue" if i < 10 else "operating_income",
            relationships=[{"id": "r1", "evidence_supported": True, "evidence_elements": _full_elements(True)}],
        ))
    # 30 Arm A unresolved -> Arm B3 model-accepted exact (covers all 6 material families incl. DISCONTINUED)
    model_refs = (
        ["SAME"] * 4 + ["RENAMED"] * 4 + ["REDEFINED"] * 5 + ["BASIS_CHANGE"] * 5
        + ["RECLASSIFIED"] * 4 + ["SPLIT"] * 2 + ["MERGED"] * 2 + ["NEW"] * 2 + ["DISCONTINUED"] * 2
    )
    for i, ref in enumerate(model_refs):
        cases.append(_case(
            f"co_mod_{i}#1", ref,
            deterministic="UNCERTAIN", final=ref, final_by="model_assisted",
            subject_kind="entity" if i < 15 else "metric",
            measure="operating_income" if i < 20 else "revenue",
            cost_cny=0.05, model_calls=1, verifier_calls=1,
            relationships=[
                {"id": "r1", "evidence_supported": True, "evidence_elements": _full_elements(True)},
                {"id": "r2", "evidence_supported": True, "evidence_elements": _full_elements(True)},
            ],
        ))
    # 10 genuine UNCERTAIN controls correctly left uncertain
    for i in range(10):
        cases.append(_case(
            f"co_unc_{i}#1", "UNCERTAIN",
            deterministic="UNCERTAIN", final="UNCERTAIN", final_by="deterministic",
            evidence_supported=False,
        ))
    return cases


def test_canonical_scorer_full_pass_and_exact_denominators():
    cases = _build_full_passing_cohort()
    manifest = build_replay_manifest(git_sha="abc123", scorer_sha256="def456", exact=True)
    report = score_evaluation(
        cases,
        expected_ids=[c["id"] for c in cases],
        boundary_results=_passing_g8(),
        secondary_cohort=_passing_g9(),
        run_integrity=_passing_g10(),
        replay_manifest=manifest,
        bootstrap_resamples=500,
    )
    d = report["denominators"]
    assert d["N_total"] == 60
    assert d["N_decidable"] == 50
    assert d["N_uncertain"] == 10
    assert d["N_det_decided"] == 20
    assert d["N_model_accepted"] == 30
    assert d["N_cont"] == 18
    assert d["N_non_cont"] == 32
    assert d["N_non_cont_det"] == 10
    assert d["N_non_cont_model"] == 22
    assert d["N_cont_det"] == 10
    assert d["N_cont_model"] == 8

    for gate in ("G1", "G2", "G3", "G4", "G5", "G6", "G6b", "G7", "G8", "G9", "G10"):
        assert report["gates"][gate]["status"] == PASS, f"{gate} failed: {report['gates'][gate]}"
    assert report["gate_applicability_verdict"]["deterministic_readiness"] == PASS
    assert report["gate_applicability_verdict"]["model_assisted_readiness"] == PASS
    assert report["replay_manifest_sha256"] == manifest.manifest_sha256
    assert report["gates"]["G6b"]["cost_per_additional_correct"] == pytest.approx(0.05)

    # 10x10 confusion matrix exact dimensions
    cm = report["confusion_matrix"]
    assert tuple(cm.keys()) == CONFUSION_LABELS
    assert all(tuple(row.keys()) == CONFUSION_LABELS for row in cm.values())
    assert sum(sum(row.values()) for row in cm.values()) == 60


def test_g1_fails_economically_correct_guess_lacking_evidence():
    cases = [_case("co_1#1", "REDEFINED", deterministic="UNCERTAIN", final="REDEFINED",
                   final_by="model_assisted", evidence_supported=False)]
    r = score_evaluation(cases, bootstrap_resamples=100)
    assert r["gates"]["G1"]["model_unsupported"] == 1
    assert r["gates"]["G1"]["status"] == FAIL
    assert r["gates"]["G1"]["det_status"] == PASS


def test_g2_and_g3_distinguish_false_split_from_refusal_and_unresolved():
    cases = [
        # False merge by model
        _case("co_fm#1", "BASIS_CHANGE", deterministic="UNCERTAIN", final="SAME", final_by="model_assisted"),
        # Actual false split by det
        _case("co_fs#1", "SAME", deterministic="REDEFINED", final="REDEFINED", final_by="deterministic"),
        # Unsupported merge refusal on continuity case (NOT a false split!)
        _case("co_mr#1", "RENAMED", deterministic="UNCERTAIN", final="UNCERTAIN", refusal_kind="unsupported_merge_refusal"),
        # Unresolved continuity (NOT a false split!)
        _case("co_unr#1", "SAME", deterministic="UNCERTAIN", final="UNCERTAIN"),
        # Correct UNCERTAIN control
        _case("co_unc#1", "UNCERTAIN", deterministic="UNCERTAIN", final="UNCERTAIN"),
    ]
    r = score_evaluation(cases, bootstrap_resamples=100)
    assert r["gates"]["G2"]["model_false_merges"] == 1 and r["gates"]["G2"]["status"] == FAIL
    assert r["gates"]["G2"]["det_status"] == PASS
    g3 = r["gates"]["G3"]
    assert g3["det_false_splits"] == 1 and g3["model_false_splits"] == 0
    assert g3["unsupported_merge_refusals"] == 1
    assert g3["unresolved_continuity"] == 1
    assert g3["correct_uncertain_controls"] == 1


def test_g4_inspects_all_relationships_not_only_first():
    cases = [_case(
        "co_rel#1", "SPLIT", deterministic="SPLIT", final="SPLIT", final_by="deterministic",
        relationships=[
            {"id": "rels[0]", "evidence_supported": True, "evidence_elements": _full_elements(True)},
            {"id": "rels[1]", "evidence_supported": True, "evidence_elements": {**_full_elements(True), "temporal_binding": False}},
        ],
    )]
    r = score_evaluation(cases, bootstrap_resamples=100)
    assert r["gates"]["G4"]["det_status"] == FAIL
    assert r["gates"]["G4"]["failures"][0]["reasons"] == ["rels[1]:missing_temporal_binding"]
    assert r["gates"]["G1"]["det_unsupported"] == 1


def test_g5_insufficient_evidence_decoupled_from_deterministic_readiness():
    # Det has 20/20 exact passing, model has only 10/10 (< 25 required) -> det PASS, model INSUFFICIENT_EVIDENCE
    cases = [
        _case(f"co_d_{i}#1", "SAME", deterministic="SAME", final="SAME", final_by="deterministic",
              subject_kind="entity", measure="operating_income")
        for i in range(20)
    ] + [
        _case(f"co_m_{i}#1", "REDEFINED", deterministic="UNCERTAIN", final="REDEFINED", final_by="model_assisted",
              subject_kind="entity", measure="operating_income")
        for i in range(10)
    ]
    r = score_evaluation(
        cases,
        expected_ids=[c["id"] for c in cases],
        boundary_results=_passing_g8(),
        secondary_cohort=_passing_g9(),
        run_integrity=_passing_g10(),
        bootstrap_resamples=100,
    )
    assert r["gates"]["G5"]["det_status"] == PASS
    assert r["gates"]["G5"]["model_status"] == INSUFFICIENT_EVIDENCE
    assert r["gates"]["G5"]["autonomous_activation_eligible"] is False
    assert r["gate_applicability_verdict"]["deterministic_readiness"] == PASS
    assert r["gate_applicability_verdict"]["model_assisted_readiness"] != PASS


def test_g6_joint_and_and_six_material_families():
    # High e2e/recall (> 90%) but missing recall in 'lifecycle' -> FAIL!
    cases = [
        _case(f"co_{i}#1", fam_label, deterministic=fam_label, final=fam_label)
        for i, fam_label in enumerate(["SAME"] * 5 + ["REDEFINED"] * 5 + ["BASIS_CHANGE"] * 5 + ["RECLASSIFIED"] * 5 + ["SPLIT"] * 5)
    ] + [_case("co_lc#1", "NEW", deterministic="UNCERTAIN", final="UNCERTAIN")]
    r = score_evaluation(cases, bootstrap_resamples=100)
    assert r["gates"]["G6"]["e2e_accuracy"] > 0.65
    assert r["gates"]["G6"]["decidable_recall"] > 0.60
    assert r["gates"]["G6"]["material_family_recall"]["lifecycle"]["nonzero"] is False
    assert r["gates"]["G6"]["status"] == FAIL
    assert set(r["material_family_recall"].keys()) == set(MATERIAL_FAMILIES.keys())


def test_g6b_all_three_regimes_and_regression_failure():
    # U < 15 -> INSUFFICIENT_EVIDENCE
    c_low = [_case(f"co_l_{i}#1", "REDEFINED", deterministic="UNCERTAIN", final="REDEFINED", final_by="model_assisted")
             for i in range(10)]
    r_low = score_evaluation(c_low, bootstrap_resamples=100)
    assert r_low["gates"]["G6b"]["regime"] == "U<15"
    assert r_low["gates"]["G6b"]["status"] == INSUFFICIENT_EVIDENCE

    # 15 <= U < 30: rescue 8/20 = 40% >= 35% and net_lift = 8 >= 6 -> PASS (shadow_bounded_only)
    c_mid = (
        [_case(f"co_m_{i}#1", "REDEFINED", deterministic="UNCERTAIN", final="REDEFINED", final_by="model_assisted")
         for i in range(8)]
        + [_case(f"co_u_{i}#1", "REDEFINED", deterministic="UNCERTAIN", final="UNCERTAIN") for i in range(12)]
    )
    r_mid = score_evaluation(c_mid, bootstrap_resamples=100)
    assert r_mid["gates"]["G6b"]["regime"] == "15<=U<30"
    assert r_mid["gates"]["G6b"]["status"] == PASS
    assert r_mid["gates"]["G6b"]["qualification"] == "shadow_bounded_only"

    # U >= 30 with net_lift = 9 < 10 -> FAIL
    c_hi = (
        [_case(f"co_h_{i}#1", "REDEFINED", deterministic="UNCERTAIN", final="REDEFINED", final_by="model_assisted")
         for i in range(9)]
        + [_case(f"co_hu_{i}#1", "REDEFINED", deterministic="UNCERTAIN", final="UNCERTAIN") for i in range(21)]
    )
    r_hi = score_evaluation(c_hi, bootstrap_resamples=100)
    assert r_hi["gates"]["G6b"]["regime"] == "U>=30"
    assert r_hi["gates"]["G6b"]["status"] == FAIL

    # Regression on Arm A correct decision -> FAIL immediately regardless of U
    c_reg = c_mid + [_case("co_reg#1", "SAME", deterministic="SAME", final="UNCERTAIN", final_by="model_assisted")]
    r_reg = score_evaluation(c_reg, bootstrap_resamples=100)
    assert r_reg["gates"]["G6b"]["regressions"] == 1
    assert r_reg["gates"]["G6b"]["status"] == FAIL


def test_g7_g8_g9_g10_failure_and_insufficiency_handling():
    cases = [
        _case("co_t#1", "SAME", deterministic="SAME", final="SAME", post_cutoff_leak=True),
        _case("co_t#2", "SAME", deterministic="SAME", final="SAME", prior_year_comparative_error=True),
    ]
    bad_g8 = _passing_g8()
    bad_g8["refusal_tests"]["forged_authority"] = {"passed": False}
    bad_g9 = {**_passing_g9(), "required_components": ["c1", "missing_cap"], "exact": True}
    bad_g10 = {**_passing_g10(), "arm_b2_replay_verified": False}
    r = score_evaluation(
        cases,
        expected_ids=["co_t#1", "co_t#2", "co_missing#1"],
        boundary_results=bad_g8,
        secondary_cohort=bad_g9,
        run_integrity=bad_g10,
        bootstrap_resamples=100,
    )
    assert r["gates"]["G7"]["status"] == FAIL
    assert r["gates"]["G7"]["post_cutoff_leaks"] == 1
    assert r["gates"]["G7"]["prior_year_comparative_errors"] == 1
    assert r["gates"]["G8"]["status"] == FAIL
    assert r["gates"]["G8"]["failed_categories"] == ["forged_authority"]
    assert r["gates"]["G9"]["status"] == FAIL
    assert r["gates"]["G9"]["exact"] is False
    assert r["gates"]["G9"]["missing_capabilities"] == ["missing_cap"]
    assert r["gates"]["G10"]["status"] == FAIL
    assert r["gates"]["G10"]["missing_ids"] == ["co_missing#1"]


def test_g10_requires_reconciliation_against_frozen_expected_ids():
    cases = [_case("co_1#1", "SAME", deterministic="SAME", final="SAME")]

    # Omitting expected_ids MUST NOT PASS even when run_integrity passes
    r_none = score_evaluation(
        cases,
        expected_ids=None,
        boundary_results=_passing_g8(),
        secondary_cohort=_passing_g9(),
        run_integrity=_passing_g10(),
        bootstrap_resamples=100,
    )
    assert r_none["gates"]["G10"]["status"] == INSUFFICIENT_EVIDENCE
    assert r_none["gates"]["G10"]["expected_ids_supplied"] is False
    assert r_none["gates"]["G10"]["expected_ids_reconciled"] is False
    assert r_none["gate_applicability_verdict"]["deterministic_readiness"] == INSUFFICIENT_EVIDENCE
    assert "G10" in r_none["gate_applicability_verdict"]["blocking_gates_deterministic"]

    # Empty frozen expected_ids -> FAIL
    r_empty = score_evaluation(cases, expected_ids=[], run_integrity=_passing_g10(), bootstrap_resamples=100)
    assert r_empty["gates"]["G10"]["status"] == FAIL
    assert r_empty["gates"]["G10"]["expected_ids_reconciled"] is False

    # Missing required run_integrity counters, floats, bools, or non-numeric strings -> FAIL
    for bad_ri in (
        {"ledger_reconciled": True, "arm_b2_replay_verified": True},
        {**_passing_g10(), "unknown_context": 0.5},
        {**_passing_g10(), "unknown_context": False},
        {**_passing_g10(), "unbudgeted_stops": "bad"},
    ):
        r_bad = score_evaluation(cases, expected_ids=["co_1#1"], run_integrity=bad_ri, bootstrap_resamples=100)
        assert r_bad["gates"]["G10"]["status"] == FAIL

    # Duplicate/blank IDs stay FAIL even when expected_ids=None, and bad expected_ids surface diagnostics
    r_dup_none = score_evaluation(
        [_case("co_1#1", "SAME", deterministic="SAME", final="SAME"),
         _case("co_1#1", "SAME", deterministic="SAME", final="SAME")],
        expected_ids=None,
        run_integrity=_passing_g10(),
        bootstrap_resamples=100,
    )
    assert r_dup_none["gates"]["G10"]["status"] == FAIL
    r_bad_exp = score_evaluation(
        cases,
        expected_ids=["co_1#1", "co_1#1", ""],
        run_integrity=_passing_g10(),
        bootstrap_resamples=100,
    )
    assert r_bad_exp["gates"]["G10"]["status"] == FAIL
    assert r_bad_exp["gates"]["G10"]["expected_blank_ids"] == 1
    assert r_bad_exp["gates"]["G10"]["expected_duplicate_ids"] == ["co_1#1"]

    # Matching frozen expected_ids + full passing run_integrity -> PASS
    r_ok = score_evaluation(cases, expected_ids=["co_1#1"], run_integrity=_passing_g10(), bootstrap_resamples=100)
    assert r_ok["gates"]["G10"]["status"] == PASS
    assert r_ok["gates"]["G10"]["expected_ids_reconciled"] is True


def test_score_cli_produces_valid_json(tmp_path):
    inp = tmp_path / "eval_input.json"
    out = tmp_path / "report.json"
    cases = _build_full_passing_cohort()
    inp.write_text(json.dumps({
        "cases": cases,
        "expected_ids": [c["id"] for c in cases],
        "boundary_results": _passing_g8(),
        "secondary_cohort": _passing_g9(),
        "run_integrity": _passing_g10(),
    }), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "kpi_extractor.evals.score", "--input", str(inp), "--out", str(out)],
        capture_output=True, text=True, cwd=Path(__file__).resolve().parents[2],
    )
    assert proc.returncode == 0, proc.stderr
    parsed = json.loads(out.read_text(encoding="utf-8"))
    assert parsed["gate_applicability_verdict"]["deterministic_readiness"] == PASS
    assert parsed["gate_applicability_verdict"]["model_assisted_readiness"] == PASS
