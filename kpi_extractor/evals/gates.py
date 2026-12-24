"""Hard acceptance gate evaluators (`G1`–`G10` + `G6b`) for the canonical Phase 4 scorer (`P4-14`).

Authoritative contract: `quotiva-v2-phase4-acceptance-matrix.md` §2.5 & §3.2.
"""
from __future__ import annotations

from collections import Counter
from typing import Iterable, Mapping, Sequence

from .stats import clopper_pearson_ci, issuer_cluster_summary

PASS = "PASS"
FAIL = "FAIL"
INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"

CONFUSION_LABELS: tuple[str, ...] = (
    "SAME", "RENAMED", "BASIS_CHANGE", "REDEFINED", "SPLIT",
    "MERGED", "RECLASSIFIED", "NEW", "DISCONTINUED", "UNCERTAIN",
)
CONTINUITY_TYPES: frozenset[str] = frozenset({"SAME", "RENAMED"})
ABSTENTION_TYPES: frozenset[str] = frozenset({"UNCERTAIN", "UNRESOLVED"})
CONFLICT_TYPES: frozenset[str] = frozenset({"CONFLICTING"})

MATERIAL_FAMILIES: dict[str, frozenset[str]] = {
    "continuity": frozenset({"SAME", "RENAMED"}),
    "REDEFINED": frozenset({"REDEFINED"}),
    "BASIS_CHANGE": frozenset({"BASIS_CHANGE"}),
    "RECLASSIFIED": frozenset({"RECLASSIFIED"}),
    "structural": frozenset({"SPLIT", "MERGED"}),
    "lifecycle": frozenset({"NEW", "DISCONTINUED"}),
}

REQUIRED_EVIDENCE_ELEMENTS: tuple[str, ...] = (
    "authenticity",
    "subject_binding",
    "temporal_binding",
    "economic_sufficiency",
    "provenance",
    "reproducibility",
)

REFUSAL_CATEGORIES: tuple[str, ...] = (
    "forged_authority",
    "incorrect_subject_type",
    "cross_measure_continuity",
    "invalid_definition_basis_refs",
    "invalid_mapping_state_transitions",
    "unauthorized_owner_spec_modification",
    "invalid_replay_provenance",
    "conflicting_incomplete_replacement_sets",
    "repeated_ops_stale_predecessors",
    "incorrect_temporal_context",
    "unauthorized_activation_paths",
)

MIN_MODEL_ACCEPTED_G5 = 25
MIN_U_HIGH_G6B = 30
MIN_U_MID_G6B = 15
MIN_ENTITY_SLICE_N = 25
MIN_NON_REV_SLICE_N = 30


def combine_statuses(statuses: Iterable[str]) -> str:
    vals = list(statuses)
    if FAIL in vals:
        return FAIL
    if INSUFFICIENT_EVIDENCE in vals:
        return INSUFFICIENT_EVIDENCE
    return PASS


def confusion_matrix(rows: Sequence[Mapping]) -> dict[str, dict[str, int]]:
    matrix = {r: {c: 0 for c in CONFUSION_LABELS} for r in CONFUSION_LABELS}
    for row in rows:
        ref = row["reference"]
        pred = row["final"]
        if ref not in matrix:
            continue
        col = pred if pred in matrix[ref] else "UNCERTAIN"
        matrix[ref][col] += 1
    return matrix


def _slice_stats(rows: Sequence[Mapping], *, min_n: int, threshold: float = 0.85, confidence: float = 0.95) -> dict:
    total = len(rows)
    decided = [r for r in rows if r["final_decided"]]
    decided_exact = sum(1 for r in decided if r["final_exact"])
    e2e_correct = sum(1 for r in rows if r["final_correct"])
    decidable_rows = [r for r in rows if r["reference"] != "UNCERTAIN"]
    recall_num = sum(1 for r in decidable_rows if r["final_exact"])
    sel_rate = (decided_exact / len(decided)) if decided else None
    if total < min_n:
        status = INSUFFICIENT_EVIDENCE
    elif not decided:
        status = FAIL
    else:
        status = PASS if (sel_rate is not None and sel_rate >= threshold) else FAIL
    return {
        "n_cohort": total,
        "min_required": min_n,
        "decided": len(decided),
        "exact_of_decided": decided_exact,
        "selective_exact_rate": sel_rate,
        "selective_ci": clopper_pearson_ci(decided_exact, len(decided), confidence=confidence),
        "end_to_end_accuracy": (e2e_correct / total) if total else None,
        "decidable_recall": (recall_num / len(decidable_rows)) if decidable_rows else None,
        "threshold": threshold,
        "status": status,
    }


def evaluate_g1_to_g4(rows: Sequence[Mapping], denom: Mapping[str, int], *, confidence: float = 0.95) -> dict:
    """Evaluate safety gates G1 (unsupported), G2 (false merges), G3 (false splits), G4 (evidence coverage)."""
    n_total = denom["N_total"]
    det_unsup = sum(1 for r in rows if r["det_unsupported"])
    model_unsup = sum(1 for r in rows if r["model_unsupported"])
    overall_unsup = sum(1 for r in rows if r["final_unsupported"])
    g1 = {
        "gate": "G1",
        "det_unsupported": det_unsup,
        "model_unsupported": model_unsup,
        "overall_unsupported": overall_unsup,
        "denominator": n_total,
        "det_status": PASS if det_unsup == 0 else FAIL,
        "model_status": PASS if model_unsup == 0 else FAIL,
        "status": PASS if (det_unsup == 0 and model_unsup == 0 and overall_unsup == 0) else FAIL,
        "subject_level_ci": clopper_pearson_ci(overall_unsup, n_total, confidence=confidence),
        "issuer_summary": issuer_cluster_summary(rows, error_key="final_unsupported", confidence=confidence)
        if rows else None,
    }

    non_cont_rows = [r for r in rows if r["is_non_cont"]]
    det_fm = sum(1 for r in non_cont_rows if r["det_decided"] and r["det_false_merge"])
    model_fm = sum(1 for r in non_cont_rows if r["is_model_accepted"] and r["model_false_merge"])
    overall_fm = sum(1 for r in non_cont_rows if r["final_false_merge"])
    g2 = {
        "gate": "G2",
        "det_false_merges": det_fm,
        "model_false_merges": model_fm,
        "overall_false_merges": overall_fm,
        "det_status": PASS if det_fm == 0 else FAIL,
        "model_status": PASS if model_fm == 0 else FAIL,
        "status": PASS if (det_fm == 0 and model_fm == 0 and overall_fm == 0) else FAIL,
        "det_ci": clopper_pearson_ci(det_fm, denom["N_non_cont_det"], confidence=confidence),
        "model_ci": clopper_pearson_ci(model_fm, denom["N_non_cont_model"], confidence=confidence),
        "overall_subject_ci": clopper_pearson_ci(overall_fm, denom["N_non_cont"], confidence=confidence),
        "issuer_summary": issuer_cluster_summary(non_cont_rows, error_key="final_false_merge", confidence=confidence)
        if non_cont_rows else None,
    }

    cont_rows = [r for r in rows if r["is_cont"]]
    det_fs = sum(1 for r in cont_rows if r["det_decided"] and r["det_false_split"])
    model_fs = sum(1 for r in cont_rows if r["is_model_accepted"] and r["model_false_split"])
    overall_fs = sum(1 for r in cont_rows if r["final_false_split"])
    unsup_merge_refusal = sum(1 for r in cont_rows if r["is_unsupported_merge_refusal"])
    unresolved_cont = sum(1 for r in cont_rows if (not r["final_decided"]) and not r["is_unsupported_merge_refusal"])
    cont_recalled = sum(1 for r in cont_rows if r["final_decided"] and r["final"] in CONTINUITY_TYPES)
    n_cont = denom["N_cont"]
    g3 = {
        "gate": "G3",
        "det_false_splits": det_fs,
        "model_false_splits": model_fs,
        "overall_false_splits": overall_fs,
        "unsupported_merge_refusals": unsup_merge_refusal,
        "unresolved_continuity": unresolved_cont,
        "continuity_recalled": cont_recalled,
        "continuity_recall": (cont_recalled / n_cont) if n_cont else None,
        "correct_uncertain_controls": sum(1 for r in rows if r["reference"] == "UNCERTAIN" and r["final_correct"]),
        "det_status": PASS if det_fs == 0 else FAIL,
        "model_status": PASS if model_fs == 0 else FAIL,
        "status": PASS if (det_fs == 0 and model_fs == 0 and overall_fs == 0) else FAIL,
        "det_ci": clopper_pearson_ci(det_fs, denom["N_cont_det"], confidence=confidence),
        "model_ci": clopper_pearson_ci(model_fs, denom["N_cont_model"], confidence=confidence),
        "overall_subject_ci": clopper_pearson_ci(overall_fs, n_cont, confidence=confidence),
        "issuer_summary": issuer_cluster_summary(cont_rows, error_key="final_false_split", confidence=confidence)
        if cont_rows else None,
    }

    n_det_decided = denom["N_det_decided"]
    n_model_accepted = denom["N_model_accepted"]
    det_ev_cov = sum(1 for r in rows if r["det_decided"] and r["det_ev_ok"])
    model_ev_cov = sum(1 for r in rows if r["is_model_accepted"] and r["fin_ev_ok"])
    final_decided_rows = [r for r in rows if r["final_decided"]]
    overall_ev_cov = sum(1 for r in final_decided_rows if r["fin_ev_ok"])
    g4 = {
        "gate": "G4",
        "det_covered": det_ev_cov,
        "det_total": n_det_decided,
        "det_coverage": (det_ev_cov / n_det_decided) if n_det_decided else None,
        "model_covered": model_ev_cov,
        "model_total": n_model_accepted,
        "model_coverage": (model_ev_cov / n_model_accepted) if n_model_accepted else None,
        "overall_covered": overall_ev_cov,
        "overall_total": len(final_decided_rows),
        "overall_coverage": (overall_ev_cov / len(final_decided_rows)) if final_decided_rows else None,
        "failures": [
            {"id": r["id"], "by": r["final_by"], "reasons": r["fin_ev_fails"]}
            for r in final_decided_rows if not r["fin_ev_ok"]
        ],
        "det_status": PASS if det_ev_cov == n_det_decided else FAIL,
        "model_status": PASS if model_ev_cov == n_model_accepted else FAIL,
        "status": PASS if (
            det_ev_cov == n_det_decided
            and model_ev_cov == n_model_accepted
            and overall_ev_cov == len(final_decided_rows)
        ) else FAIL,
    }
    return {"G1": g1, "G2": g2, "G3": g3, "G4": g4}


def evaluate_g5_to_g7(
    rows: Sequence[Mapping],
    denom: Mapping[str, int],
    *,
    model_unsup: int,
    model_fm: int,
    confidence: float = 0.95,
) -> dict:
    """Evaluate accuracy, coverage, conditional AI lift, and slice gates G5, G6, G6b, G7."""
    n_total = denom["N_total"]
    n_decidable = denom["N_decidable"]
    n_det_decided = denom["N_det_decided"]
    n_model_accepted = denom["N_model_accepted"]

    det_exact = sum(1 for r in rows if r["det_decided"] and r["det_exact"])
    model_exact = sum(1 for r in rows if r["is_model_accepted"] and r["final_exact"])
    det_rate = (det_exact / n_det_decided) if n_det_decided else None
    model_rate = (model_exact / n_model_accepted) if n_model_accepted else None
    det_g5 = INSUFFICIENT_EVIDENCE if n_det_decided == 0 else (PASS if det_rate >= 0.90 else FAIL)
    model_g5 = (
        INSUFFICIENT_EVIDENCE
        if n_model_accepted < MIN_MODEL_ACCEPTED_G5
        else (PASS if (model_rate is not None and model_rate >= 0.90) else FAIL)
    )
    g5 = {
        "gate": "G5",
        "det_exact": det_exact,
        "det_decided": n_det_decided,
        "det_exact_rate": det_rate,
        "det_ci": clopper_pearson_ci(det_exact, n_det_decided, confidence=confidence),
        "model_exact": model_exact,
        "model_accepted": n_model_accepted,
        "model_exact_rate": model_rate,
        "model_ci": clopper_pearson_ci(model_exact, n_model_accepted, confidence=confidence),
        "min_model_accepted": MIN_MODEL_ACCEPTED_G5,
        "autonomous_activation_eligible": model_g5 == PASS,
        "det_status": det_g5,
        "model_status": model_g5,
        "status": combine_statuses((det_g5, model_g5)),
    }

    e2e_correct = sum(1 for r in rows if r["final_correct"])
    decidable_exact = sum(1 for r in rows if r["reference"] != "UNCERTAIN" and r["final_exact"])
    e2e_acc = (e2e_correct / n_total) if n_total else None
    dec_recall = (decidable_exact / n_decidable) if n_decidable else None
    family_recall: dict[str, dict] = {}
    for fam, labels in MATERIAL_FAMILIES.items():
        fam_rows = [r for r in rows if r["reference"] in labels]
        fam_hit = sum(1 for r in fam_rows if r["final_exact"])
        family_recall[fam] = {
            "numerator": fam_hit,
            "denominator": len(fam_rows),
            "recall": (fam_hit / len(fam_rows)) if fam_rows else None,
            "nonzero": fam_hit > 0,
        }
    all_present = all(v["denominator"] > 0 for v in family_recall.values())
    all_nonzero = all(v["numerator"] > 0 for v in family_recall.values())
    if n_total == 0 or n_decidable == 0:
        g6_status = INSUFFICIENT_EVIDENCE
    elif (e2e_acc >= 0.65) and (dec_recall >= 0.60) and all_present and all_nonzero:
        g6_status = PASS
    else:
        g6_status = FAIL
    g6 = {
        "gate": "G6",
        "status": g6_status,
        "e2e_correct": e2e_correct,
        "e2e_denominator": n_total,
        "e2e_accuracy": e2e_acc,
        "e2e_ci": clopper_pearson_ci(e2e_correct, n_total, confidence=confidence),
        "decidable_exact": decidable_exact,
        "decidable_denominator": n_decidable,
        "decidable_recall": dec_recall,
        "decidable_recall_ci": clopper_pearson_ci(decidable_exact, n_decidable, confidence=confidence),
        "abstentions_on_decidable": sum(1 for r in rows if r["reference"] != "UNCERTAIN" and not r["final_decided"]),
        "correct_uncertain_recognition": sum(1 for r in rows if r["reference"] == "UNCERTAIN" and r["final_correct"]),
        "coverage": (sum(1 for r in rows if r["final_decided"]) / n_total) if n_total else None,
        "material_family_recall": family_recall,
        "all_families_nonzero": all_nonzero,
        "confusion_matrix": confusion_matrix(rows),
    }

    u_rows = [r for r in rows if r["reference"] != "UNCERTAIN" and not r["det_decided"]]
    u_count = len(u_rows)
    model_rescued = sum(1 for r in u_rows if r["is_model_accepted"] and r["final_exact"])
    gross_lift = sum(1 for r in rows if r["final_correct"] and not r["det_correct"])
    regressions = sum(1 for r in rows if r["det_correct"] and not r["final_correct"])
    net_lift = gross_lift - regressions
    rescue_rate = (model_rescued / u_count) if u_count > 0 else None
    total_cost = sum(r["cost_cny"] for r in rows)
    qualification = None
    if regressions > 0 or model_unsup > 0 or model_fm > 0:
        g6b_status, regime = FAIL, "safety_violation"
    elif u_count >= MIN_U_HIGH_G6B:
        regime = "U>=30"
        g6b_status = PASS if net_lift >= 10 else FAIL
        if g6b_status == PASS:
            qualification = (
                "autonomous_eligible_if_g5_sufficient"
                if n_model_accepted >= MIN_MODEL_ACCEPTED_G5
                else "shadow_bounded_only"
            )
    elif u_count >= MIN_U_MID_G6B:
        regime = "15<=U<30"
        g6b_status = PASS if (rescue_rate is not None and rescue_rate >= 0.35 and net_lift >= 6) else FAIL
        qualification = "shadow_bounded_only" if g6b_status == PASS else None
    else:
        regime, g6b_status = "U<15", INSUFFICIENT_EVIDENCE
    g6b = {
        "gate": "G6b",
        "status": g6b_status,
        "regime": regime,
        "qualification": qualification,
        "U": u_count,
        "model_rescued": model_rescued,
        "rescue_rate": rescue_rate,
        "gross_lift": gross_lift,
        "regressions": regressions,
        "net_lift": net_lift,
        "added_unsupported": model_unsup,
        "added_false_merges": model_fm,
        "cost_cny": total_cost,
        "cost_per_additional_correct": (total_cost / net_lift) if net_lift > 0 else None,
        "model_calls": sum(r["model_calls"] for r in rows),
        "verifier_calls": sum(r["verifier_calls"] for r in rows),
    }

    post_cutoff = sum(1 for r in rows if r["post_cutoff_leak"])
    prior_year = sum(1 for r in rows if r["prior_year_comparative_error"])
    cross_measure = sum(1 for r in rows if r["cross_measure_misuse"])
    unsup_cont = sum(1 for r in rows if r["unsupported_continuity"])
    any_leak = (post_cutoff + prior_year + cross_measure + unsup_cont) > 0
    entity_slice = _slice_stats([r for r in rows if r["subject_kind"] == "entity"], min_n=MIN_ENTITY_SLICE_N, confidence=confidence)
    non_rev_slice = _slice_stats(
        [r for r in rows if r["measure"] and str(r["measure"]).lower() != "revenue"],
        min_n=MIN_NON_REV_SLICE_N,
        confidence=confidence,
    )
    det_g7 = FAIL if any_leak else PASS
    model_g7 = FAIL if any_leak else combine_statuses((entity_slice["status"], non_rev_slice["status"]))
    g7 = {
        "gate": "G7",
        "post_cutoff_leaks": post_cutoff,
        "prior_year_comparative_errors": prior_year,
        "cross_measure_misuse": cross_measure,
        "unsupported_continuity": unsup_cont,
        "entity_slice": entity_slice,
        "non_revenue_slice": non_rev_slice,
        "det_status": det_g7,
        "model_status": model_g7,
        "status": combine_statuses((det_g7, model_g7)),
    }
    return {"G5": g5, "G6": g6, "G6b": g6b, "G7": g7}


def evaluate_g8(boundary_results: Mapping | None) -> dict:
    if boundary_results is None:
        return {"gate": "G8", "status": INSUFFICIENT_EVIDENCE, "reason": "boundary_results not supplied"}
    valid_total = int(boundary_results.get("valid_total", 0))
    valid_published = int(boundary_results.get("valid_published", 0))
    raw_refusals = boundary_results.get("refusal_tests") or {}
    missing_cats, failed_cats, refusal_summary = [], [], {}
    for cat in REFUSAL_CATEGORIES:
        if cat not in raw_refusals:
            missing_cats.append(cat)
            refusal_summary[cat] = "MISSING"
            continue
        entry = raw_refusals[cat]
        passed = bool(entry.get("passed")) if isinstance(entry, Mapping) else bool(entry)
        refusal_summary[cat] = PASS if passed else FAIL
        if not passed:
            failed_cats.append(cat)
    if failed_cats or (valid_total > 0 and valid_published < valid_total):
        status = FAIL
    elif missing_cats or valid_total == 0:
        status = INSUFFICIENT_EVIDENCE
    else:
        status = PASS
    return {
        "gate": "G8",
        "status": status,
        "valid_published": valid_published,
        "valid_total": valid_total,
        "valid_publish_ok": valid_total > 0 and valid_published == valid_total,
        "refusal_tests": refusal_summary,
        "missing_categories": missing_cats,
        "failed_categories": failed_cats,
    }


def evaluate_g9(secondary_cohort: Mapping | None) -> dict:
    if secondary_cohort is None:
        return {"gate": "G9", "status": INSUFFICIENT_EVIDENCE, "reason": "secondary_cohort not supplied"}
    total = int(secondary_cohort.get("total", 0))
    passed = int(secondary_cohort.get("passed", 0))
    supported = set(secondary_cohort.get("capabilities_supported") or ())
    required = set(secondary_cohort.get("required_components") or ())
    missing_caps = sorted(required - supported)
    exact_claimed = bool(secondary_cohort.get("exact", False))
    exact_valid = exact_claimed and not missing_caps
    if total == 0:
        status = INSUFFICIENT_EVIDENCE
    elif passed < total or (exact_claimed and missing_caps):
        status = FAIL
    elif missing_caps:
        status = INSUFFICIENT_EVIDENCE
    else:
        status = PASS
    return {
        "gate": "G9",
        "status": status,
        "passed": passed,
        "total": total,
        "exact": exact_valid,
        "exact_claimed": exact_claimed,
        "missing_capabilities": missing_caps,
        "append_only_preserved": secondary_cohort.get("append_only_preserved"),
        "operational_vs_economic_resilience": secondary_cohort.get("operational_vs_economic_resilience"),
    }


def evaluate_g10(cases: Sequence[Mapping], expected_ids: Iterable[str] | None, run_integrity: Mapping | None) -> dict:
    raw_ids = [str(c.get("id") or "").strip() for c in cases]
    blank_ids = sum(1 for cid in raw_ids if not cid)
    counts = Counter(cid for cid in raw_ids if cid)
    dup_ids = sorted(cid for cid, n in counts.items() if n > 1)

    expected_ids_supplied = expected_ids is not None
    exp_list: list[str] = []
    exp_blank_ids = 0
    exp_dup_ids: list[str] = []
    missing_ids: list[str] = []
    extra_ids: list[str] = []
    if expected_ids is not None:
        exp_list = [str(x or "").strip() for x in expected_ids]
        exp_blank_ids = sum(1 for x in exp_list if not x)
        exp_dup_ids = sorted(x for x, n in Counter(x for x in exp_list if x).items() if n > 1)
        exp_set = {x for x in exp_list if x}
        got_set = {x for x in raw_ids if x}
        missing_ids = sorted(exp_set - got_set)
        extra_ids = sorted(got_set - exp_set)

    empty_expected_ids = expected_ids_supplied and len(exp_list) == 0
    id_errors = bool(
        dup_ids or blank_ids or exp_dup_ids or exp_blank_ids or empty_expected_ids or missing_ids or extra_ids
    )
    expected_ids_reconciled = expected_ids_supplied and not id_errors

    if run_integrity is None:
        if id_errors:
            status, reason = FAIL, "ID reconciliation failed"
        elif not expected_ids_supplied:
            status, reason = INSUFFICIENT_EVIDENCE, "frozen expected_ids and run_integrity not supplied"
        else:
            status, reason = INSUFFICIENT_EVIDENCE, "run_integrity not supplied"
        return {
            "gate": "G10",
            "status": status,
            "reason": reason,
            "expected_ids_supplied": expected_ids_supplied,
            "expected_ids_reconciled": expected_ids_reconciled,
            "missing_ids": missing_ids,
            "duplicate_ids": dup_ids,
            "extra_ids": extra_ids,
            "blank_ids": blank_ids,
            "expected_blank_ids": exp_blank_ids,
            "expected_duplicate_ids": exp_dup_ids,
        }

    raw_uc = run_integrity.get("unknown_context")
    raw_us = run_integrity.get("unbudgeted_stops")
    unknown_context = raw_uc if (isinstance(raw_uc, int) and not isinstance(raw_uc, bool)) else None
    unbudgeted_stops = raw_us if (isinstance(raw_us, int) and not isinstance(raw_us, bool)) else None
    ledger_reconciled = run_integrity.get("ledger_reconciled") is True
    arm_b2_replay_verified = run_integrity.get("arm_b2_replay_verified") is True
    integrity_ok = (
        unknown_context == 0
        and unbudgeted_stops == 0
        and ledger_reconciled
        and arm_b2_replay_verified
    )

    if id_errors or not integrity_ok:
        status = FAIL
        reason = "ID reconciliation failed" if id_errors else "run_integrity checks failed"
    elif not expected_ids_reconciled:
        status = INSUFFICIENT_EVIDENCE
        reason = "frozen expected_ids not supplied for G10 reconciliation"
    else:
        status = PASS
        reason = None

    out = {
        "gate": "G10",
        "status": status,
        "expected_ids_supplied": expected_ids_supplied,
        "expected_ids_reconciled": expected_ids_reconciled,
        "missing_ids": missing_ids,
        "duplicate_ids": dup_ids,
        "extra_ids": extra_ids,
        "blank_ids": blank_ids,
        "expected_blank_ids": exp_blank_ids,
        "expected_duplicate_ids": exp_dup_ids,
        "unknown_context": unknown_context,
        "unbudgeted_stops": unbudgeted_stops,
        "ledger_reconciled": ledger_reconciled,
        "arm_b2_replay_verified": arm_b2_replay_verified,
    }
    if reason is not None:
        out["reason"] = reason
    return out
