"""Canonical Phase 4 evaluation scorer enforcing exact denominators, hard gates G1-G10 + G6b,
decoupled Deterministic vs Model-Assisted readiness verdicts, 4-stage funnel separation, and
non-blended FDT dimensions (`P4-14`, `PR-E11`).

Authoritative contracts:
- `quotiva-v2-phase4-acceptance-matrix.md` §2.3, §2.5, §3.2
- `quotiva-v2-fdt-consumer-audit-and-implementation-plan.md` §4 `P4-14`, §5.2
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from .funnel import evaluate_funnel, score_fdt_dimensions
from .gates import (  # noqa: F401 - canonical re-exports for callers & tests
    ABSTENTION_TYPES,
    CONFUSION_LABELS,
    CONFLICT_TYPES,
    CONTINUITY_TYPES,
    FAIL,
    INSUFFICIENT_EVIDENCE,
    MATERIAL_FAMILIES,
    MIN_ENTITY_SLICE_N,
    MIN_MODEL_ACCEPTED_G5,
    MIN_NON_REV_SLICE_N,
    MIN_U_HIGH_G6B,
    MIN_U_MID_G6B,
    PASS,
    REFUSAL_CATEGORIES,
    REQUIRED_EVIDENCE_ELEMENTS,
    combine_statuses,
    evaluate_g1_to_g4,
    evaluate_g5_to_g7,
    evaluate_g8,
    evaluate_g9,
    evaluate_g10,
)
from .replay_manifest import ReplayManifest, compute_manifest_sha256
from .stats import cluster_bootstrap_ci, paired_sign_flip_pvalue

SCORER_VERSION = "phase4-canonical-scorer-v1"


def _issuer_of(case: Mapping) -> str:
    issuer = case.get("company_id") or case.get("issuer")
    if issuer:
        return str(issuer)
    cid = str(case.get("id") or "")
    return cid.split("#", 1)[0] if cid else "unknown_issuer"


def _is_decided(label: str | None) -> bool:
    return bool(label) and label not in ABSTENTION_TYPES and label not in CONFLICT_TYPES


def _all_relationships_supported(case: Mapping, *, path_prefix: str = "") -> tuple[bool, list[str]]:
    """Inspect EVERY relevant relationship and required evidence element (never only `rels[0]`)."""
    rels_key = f"{path_prefix}relationships" if path_prefix and f"{path_prefix}relationships" in case else "relationships"
    rels = case.get(rels_key)
    if isinstance(rels, list) and rels:
        failures: list[str] = []
        for idx, rel in enumerate(rels):
            if not isinstance(rel, Mapping):
                failures.append(f"rel[{idx}]:malformed")
                continue
            rid = str(rel.get("id") or f"rel[{idx}]")
            if rel.get("evidence_supported") is False:
                failures.append(f"{rid}:evidence_unsupported")
            elif rel.get("evidence_supported") is None and "evidence_elements" not in rel:
                failures.append(f"{rid}:evidence_status_missing")
            elems = rel.get("evidence_elements")
            if isinstance(elems, Mapping):
                for elem in REQUIRED_EVIDENCE_ELEMENTS:
                    if elem in elems and elems[elem] is not True:
                        failures.append(f"{rid}:missing_{elem}")
                    elif elem not in elems:
                        failures.append(f"{rid}:absent_{elem}")
            elif rel.get("evidence_supported") is not True:
                failures.append(f"{rid}:evidence_elements_missing")
        return (not failures), failures

    ev_key = f"{path_prefix}evidence_supported" if path_prefix and f"{path_prefix}evidence_supported" in case else "evidence_supported"
    if ev_key in case:
        ok = case[ev_key] is True
        return ok, ([] if ok else ["case:evidence_unsupported"])

    report = None if path_prefix else case.get("report")
    if isinstance(report, Mapping):
        blocking = list(report.get("authenticity") or []) + list(report.get("consistency") or []) + list(report.get("contradictions") or [])
        reqs = report.get("requirements") or {}
        bad_reqs = [k for k, v in reqs.items() if v not in ("deterministic", "verified")]
        if not blocking and reqs and not bad_reqs:
            # If a serialized publication request is attached, also verify it carries reopened decision evidence.
            req_payload = case.get("registry_request")
            if isinstance(req_payload, Mapping):
                ev_recs = req_payload.get("decision_evidence") or []
                is_reopened = lambda e: isinstance(e, Mapping) and (  # noqa: E731
                    e.get("reopened") is True
                    or (isinstance(e.get("verification"), Mapping) and e["verification"].get("reopened") is True)
                )
                if not ev_recs or not all(is_reopened(e) for e in ev_recs):
                    return False, ["registry_request:missing_or_unreopened_evidence"]
            return True, []
        reasons = ([f"report_blocking:{len(blocking)}"] if blocking else []) + [f"req:{k}" for k in bad_reqs]
        return False, (reasons or ["report:requirements_missing"])

    return False, ["case:evidence_status_missing"]


def _is_correct_non_acceptance(label: str | None, outcome: str | None, ref: str) -> bool:
    if ref != "UNCERTAIN":
        return False
    if label in ABSTENTION_TYPES or label in CONFLICT_TYPES:
        return True
    return str(outcome or "").lower() in ("uncertain", "unresolved", "conflicting")


def _normalize_rows(cases: Sequence[Mapping]) -> list[dict]:
    rows: list[dict] = []
    for case in cases:
        ref = str(case.get("reference") or "").strip()
        if not ref:
            raise ValueError(f"case {case.get('id')!r} is missing ground-truth 'reference'")
        det = str(case.get("deterministic") or "UNCERTAIN").strip()
        final = str(case.get("final") if case.get("final") is not None else det).strip()
        final_by = str(case.get("final_by") or ("deterministic" if final == det else "model_assisted"))
        det_decided = _is_decided(det)
        final_decided = _is_decided(final)
        is_model_accepted = (not det_decided) and final_by == "model_assisted" and final_decided

        det_ev_ok, det_ev_fails = _all_relationships_supported(case, path_prefix="det_") if det_decided else (True, [])
        fin_ev_ok, fin_ev_fails = _all_relationships_supported(case) if final_decided else (True, [])

        det_unsupported = det_decided and (ref == "UNCERTAIN" or not det_ev_ok)
        final_unsupported = final_decided and (ref == "UNCERTAIN" or not fin_ev_ok)
        is_cont = ref in CONTINUITY_TYPES
        is_non_cont = ref != "UNCERTAIN" and not is_cont
        det_exact = det_decided and det == ref
        final_exact = final_decided and final == ref
        rows.append({
            "id": str(case.get("id") or ""),
            "company_id": _issuer_of(case),
            "reference": ref,
            "deterministic": det,
            "final": final,
            "final_by": final_by,
            "subject_kind": case.get("subject_kind"),
            "measure": case.get("measure"),
            "det_decided": det_decided,
            "final_decided": final_decided,
            "is_model_accepted": is_model_accepted,
            "det_ev_ok": det_ev_ok,
            "det_ev_fails": det_ev_fails,
            "fin_ev_ok": fin_ev_ok,
            "fin_ev_fails": fin_ev_fails,
            "det_unsupported": det_unsupported,
            "model_unsupported": is_model_accepted and final_unsupported,
            "final_unsupported": final_unsupported,
            "is_cont": is_cont,
            "is_non_cont": is_non_cont,
            "det_false_merge": is_non_cont and det_decided and det in CONTINUITY_TYPES,
            "model_false_merge": is_non_cont and is_model_accepted and final in CONTINUITY_TYPES,
            "final_false_merge": is_non_cont and final_decided and final in CONTINUITY_TYPES,
            "det_false_split": is_cont and det_decided and det not in CONTINUITY_TYPES,
            "model_false_split": is_cont and is_model_accepted and final not in CONTINUITY_TYPES,
            "final_false_split": is_cont and final_decided and final not in CONTINUITY_TYPES,
            "is_unsupported_merge_refusal": (
                is_cont and (not final_decided) and str(case.get("refusal_kind") or "") == "unsupported_merge_refusal"
            ),
            "det_exact": det_exact,
            "final_exact": final_exact,
            "det_correct": det_exact if ref != "UNCERTAIN" else _is_correct_non_acceptance(det, case.get("deterministic_outcome"), ref),
            "final_correct": final_exact if ref != "UNCERTAIN" else _is_correct_non_acceptance(final, case.get("final_outcome"), ref),
            "post_cutoff_leak": bool(case.get("post_cutoff_leak", False)),
            "prior_year_comparative_error": bool(case.get("prior_year_comparative_error", False)),
            "cross_measure_misuse": bool(case.get("cross_measure_misuse", False)),
            "unsupported_continuity": bool(case.get("unsupported_continuity", False)),
            "cost_cny": float(case.get("cost_cny") or 0.0),
            "model_calls": int(case.get("model_calls") or 0),
            "verifier_calls": int(case.get("verifier_calls") or 0),
        })
    return rows


def _exact_denominators(rows: Sequence[Mapping]) -> dict[str, int]:
    n_total = len(rows)
    n_decidable = sum(1 for r in rows if r["reference"] != "UNCERTAIN")
    return {
        "N_total": n_total,
        "N_decidable": n_decidable,
        "N_uncertain": n_total - n_decidable,
        "N_det_decided": sum(1 for r in rows if r["det_decided"]),
        "N_model_accepted": sum(1 for r in rows if r["is_model_accepted"]),
        "N_cont": sum(1 for r in rows if r["is_cont"]),
        "N_non_cont": sum(1 for r in rows if r["is_non_cont"]),
        "N_non_cont_det": sum(1 for r in rows if r["is_non_cont"] and r["det_decided"]),
        "N_non_cont_model": sum(1 for r in rows if r["is_non_cont"] and r["is_model_accepted"]),
        "N_cont_det": sum(1 for r in rows if r["is_cont"] and r["det_decided"]),
        "N_cont_model": sum(1 for r in rows if r["is_cont"] and r["is_model_accepted"]),
    }


def _gate_applicability_verdict(gates: Mapping[str, Mapping], rows: Sequence[Mapping]) -> dict:
    det_checks = (
        ("G1", gates["G1"]["det_status"]), ("G2", gates["G2"]["det_status"]), ("G3", gates["G3"]["det_status"]),
        ("G4", gates["G4"]["det_status"]), ("G5", gates["G5"]["det_status"]), ("G7", gates["G7"]["det_status"]),
        ("G8", gates["G8"]["status"]), ("G9", gates["G9"]["status"]), ("G10", gates["G10"]["status"]),
    )
    model_checks = (
        ("G1", gates["G1"]["status"]), ("G2", gates["G2"]["status"]), ("G3", gates["G3"]["status"]),
        ("G4", gates["G4"]["status"]), ("G5", gates["G5"]["model_status"]), ("G6", gates["G6"]["status"]),
        ("G6b", gates["G6b"]["status"]), ("G7", gates["G7"]["model_status"]),
        ("G8", gates["G8"]["status"]), ("G9", gates["G9"]["status"]), ("G10", gates["G10"]["status"]),
    )
    det_correct = sum(1 for r in rows if r["det_correct"])
    return {
        "deterministic_readiness": combine_statuses(st for _, st in det_checks),
        "model_assisted_readiness": combine_statuses(st for _, st in model_checks),
        "model_assisted_requires_deterministic": True,
        "arm_a_e2e_for_owner_review": {
            "correct": det_correct,
            "total": len(rows),
            "rate": (det_correct / len(rows)) if rows else None,
        },
        "blocking_gates_deterministic": [k for k, st in det_checks if st != PASS],
        "blocking_gates_model_assisted": [k for k, st in model_checks if st != PASS],
    }


def score_evaluation(
    cases: Sequence[Mapping],
    *,
    expected_ids: Iterable[str] | None = None,
    funnel_inputs: Mapping | None = None,
    fdt_inputs: Mapping | None = None,
    boundary_results: Mapping | None = None,
    secondary_cohort: Mapping | None = None,
    run_integrity: Mapping | None = None,
    replay_manifest: ReplayManifest | Mapping | None = None,
    bootstrap_seed: int = 42,
    bootstrap_resamples: int = 10_000,
    confidence: float = 0.95,
) -> dict:
    """Compute the canonical Phase 4 evaluation report with exact denominators and hard gates."""
    rows = _normalize_rows(cases)
    denominators = _exact_denominators(rows)
    gates = evaluate_g1_to_g4(rows, denominators, confidence=confidence)
    gates.update(evaluate_g5_to_g7(
        rows, denominators,
        model_unsup=gates["G1"]["model_unsupported"],
        model_fm=gates["G2"]["model_false_merges"],
        confidence=confidence,
    ))
    gates["G8"] = evaluate_g8(boundary_results)
    gates["G9"] = evaluate_g9(secondary_cohort)
    gates["G10"] = evaluate_g10(cases, expected_ids, run_integrity)

    issuer_deltas: dict[str, list[float]] = {}
    for r in rows:
        issuer_deltas.setdefault(r["company_id"], []).append(float(r["final_correct"]) - float(r["det_correct"]))
    per_issuer_deltas = [sum(vs) / len(vs) for _, vs in sorted(issuer_deltas.items())]
    cluster_stats = {
        "paired_delta_bootstrap_ci": cluster_bootstrap_ci(
            issuer_deltas, n_resamples=bootstrap_resamples, confidence=confidence, seed=bootstrap_seed, cap_per_issuer=3
        ),
        "paired_sign_flip_pvalue": paired_sign_flip_pvalue(
            per_issuer_deltas, n_permutations=bootstrap_resamples, seed=bootstrap_seed
        ),
        "n_issuers": len(issuer_deltas),
    }

    manifest_sha256: str | None = None
    if replay_manifest is not None:
        m_dict = replay_manifest.to_dict() if isinstance(replay_manifest, ReplayManifest) else dict(replay_manifest)
        manifest_sha256 = compute_manifest_sha256(m_dict)

    funnel = evaluate_funnel(**dict(funnel_inputs), confidence=confidence) if funnel_inputs is not None else None
    fdt_dimensions = (
        score_fdt_dimensions(funnel=funnel, gates=gates, cluster_stats=cluster_stats, **dict(fdt_inputs or {}))
        if funnel is not None and fdt_inputs is not None
        else None
    )

    attribution = {
        "deterministic": {
            "decided": denominators["N_det_decided"],
            "exact": gates["G5"]["det_exact"],
            "exact_rate": gates["G5"]["det_exact_rate"],
            "unsupported": gates["G1"]["det_unsupported"],
            "false_merges": gates["G2"]["det_false_merges"],
            "false_splits": gates["G3"]["det_false_splits"],
            "evidence_covered": gates["G4"]["det_covered"],
        },
        "model_assisted": {
            "accepted": denominators["N_model_accepted"],
            "exact": gates["G5"]["model_exact"],
            "exact_rate": gates["G5"]["model_exact_rate"],
            "unsupported": gates["G1"]["model_unsupported"],
            "false_merges": gates["G2"]["model_false_merges"],
            "false_splits": gates["G3"]["model_false_splits"],
            "evidence_covered": gates["G4"]["model_covered"],
        },
        "combined": {
            "decided": gates["G4"]["overall_total"],
            "e2e_correct": gates["G6"]["e2e_correct"],
            "e2e_accuracy": gates["G6"]["e2e_accuracy"],
            "decidable_recall": gates["G6"]["decidable_recall"],
            "unsupported": gates["G1"]["overall_unsupported"],
            "false_merges": gates["G2"]["overall_false_merges"],
            "false_splits": gates["G3"]["overall_false_splits"],
            "evidence_covered": gates["G4"]["overall_covered"],
        },
    }

    report = {
        "scorer_version": SCORER_VERSION,
        "denominators": denominators,
        "attribution": attribution,
        "gates": gates,
        "confusion_matrix": gates["G6"]["confusion_matrix"],
        "material_family_recall": gates["G6"]["material_family_recall"],
        "cluster_stats": cluster_stats,
        "gate_applicability_verdict": _gate_applicability_verdict(gates, rows),
        "replay_manifest_sha256": manifest_sha256,
    }
    if funnel is not None:
        report["funnel"] = funnel
    if fdt_dimensions is not None:
        report["fdt_dimensions"] = fdt_dimensions
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="JSON evaluation payload with 'cases' list")
    parser.add_argument("--out", type=Path, default=None, help="Optional output JSON report path")
    args = parser.parse_args()
    payload = json.loads(args.input.read_text(encoding="utf-8"))
    report = score_evaluation(
        payload.get("cases") or [],
        expected_ids=payload.get("expected_ids"),
        funnel_inputs=payload.get("funnel_inputs"),
        fdt_inputs=payload.get("fdt_inputs"),
        boundary_results=payload.get("boundary_results"),
        secondary_cohort=payload.get("secondary_cohort"),
        run_integrity=payload.get("run_integrity"),
        replay_manifest=payload.get("replay_manifest"),
    )
    rendered = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out is not None:
        args.out.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)


if __name__ == "__main__":
    main()
