"""4-stage financial evaluation funnel & 10 non-blended FDT + Phase 4 dimension scorer (`P4-14`).

Strictly separates the 4 owner-mandated evaluation stages (never conflated into one denominator):
1. `candidate_volume`: raw candidate discoveries & retention (`FDT-G4`).
2. `source_reproducibility`: completeness flags vs ACTUAL raw-byte source reopening (`phantom_reproducible`).
3. `economically_valid_observations`: deduplicated `(series, period)` observations passing value, period,
   unit/currency, economic identity, and basis-compatibility checks.
4. `publication_eligibility`: observations & decisions eligible to pass `publication.publish()` boundary checks.

Also reports all 10 non-blended FDT dimensions from `quotiva-v2-fdt-consumer-audit-and-implementation-plan.md` §4.
"""
from __future__ import annotations

from collections import Counter
import math
from typing import Mapping, Sequence

from .stats import clopper_pearson_ci

FUNNEL_STAGES: tuple[str, ...] = (
    "candidate_volume",
    "source_reproducibility",
    "economically_valid_observations",
    "publication_eligibility",
)

INELIGIBLE_CATEGORIES: tuple[str, ...] = (
    "printed_value_check",
    "public_key_safety",
    "authority",
    "evidence_sufficiency",
    "period_or_basis_conflict",
    "boundary_refusals",
)


def _ratio(numerator: int, denominator: int) -> dict:
    return {
        "numerator": numerator,
        "denominator": denominator,
        "rate": (numerator / denominator) if denominator > 0 else None,
    }


def score_candidate_volume(
    candidates: Sequence[Mapping],
    *,
    confidence: float = 0.95,
) -> dict:
    """Stage 1: Raw candidate discovery volume and retention (`FDT-G4`)."""
    by_kind: Counter[str] = Counter()
    by_status: Counter[str] = Counter()
    by_cohort: Counter[str] = Counter()
    by_sector: Counter[str] = Counter()
    retained = 0
    for c in candidates:
        by_kind[str(c.get("kind") or "unknown")] += 1
        by_status[str(c.get("status") or "unknown")] += 1
        if c.get("cohort") is not None:
            by_cohort[str(c["cohort"])] += 1
        if c.get("sector") is not None:
            by_sector[str(c["sector"])] += 1
        if c.get("retained", True):
            retained += 1
    total = len(candidates)
    dropped = total - retained
    return {
        "stage": "candidate_volume",
        "total": total,
        "retained": retained,
        "dropped": dropped,
        "candidate_retention_rate": (retained / total) if total > 0 else None,
        "retention_ci": clopper_pearson_ci(retained, total, confidence=confidence),
        "fdt_g4_pass": (dropped == 0) if total > 0 else None,
        "by_kind": dict(sorted(by_kind.items())),
        "by_status": dict(sorted(by_status.items())),
        "by_cohort": dict(sorted(by_cohort.items())),
        "by_sector": dict(sorted(by_sector.items())),
    }


def score_source_reproducibility(
    evidence_records: Sequence[Mapping],
    *,
    confidence: float = 0.95,
    max_phantom_samples: int = 20,
) -> dict:
    """Stage 2: Distinguish completeness flags from ACTUAL raw-byte source reopening.

    Any record claiming `completeness == "reproducible"` (or `claimed_reproducible=True`) that fails
    actual source reopening counts as `phantom_reproducible` and fails reproducibility immediately.
    """
    claimed_reproducible = 0
    reopened_verified = 0
    phantom_reproducible = 0
    partial_evidence = 0
    phantom_samples: list[str] = []
    by_kind: dict[str, dict[str, int]] = {}

    for rec in evidence_records:
        kind = str(rec.get("kind") or "unknown")
        bucket = by_kind.setdefault(
            kind, {"claimed": 0, "reopened_verified": 0, "phantom": 0, "partial": 0}
        )
        claimed = rec.get("claimed_reproducible")
        if claimed is None:
            claimed = rec.get("completeness") == "reproducible"
        claimed = bool(claimed)
        if claimed:
            claimed_reproducible += 1
            bucket["claimed"] += 1
            reopened = rec.get("reopened_verified")
            if reopened is None:
                reopened = rec.get("reopened", False)
            if bool(reopened):
                reopened_verified += 1
                bucket["reopened_verified"] += 1
            else:
                phantom_reproducible += 1
                bucket["phantom"] += 1
                if len(phantom_samples) < max_phantom_samples:
                    desc = str(rec.get("reopen_error") or rec.get("reason") or rec.get("id") or kind)
                    phantom_samples.append(desc)
        else:
            partial_evidence += 1
            bucket["partial"] += 1

    reopen_rate = (reopened_verified / claimed_reproducible) if claimed_reproducible > 0 else None
    if claimed_reproducible == 0:
        repro_pass: bool | None = None
    else:
        repro_pass = phantom_reproducible == 0

    return {
        "stage": "source_reproducibility",
        "total_evidence_records": len(evidence_records),
        "claimed_reproducible": claimed_reproducible,
        "reopened_verified": reopened_verified,
        "phantom_reproducible": phantom_reproducible,
        "partial_evidence": partial_evidence,
        "reopen_rate": reopen_rate,
        "reopen_ci": clopper_pearson_ci(reopened_verified, claimed_reproducible, confidence=confidence),
        "reproducibility_pass": repro_pass,
        "phantom_samples": phantom_samples,
        "by_kind": dict(sorted(by_kind.items())),
    }


def _observation_dedup_key(obs: Mapping, idx: int) -> tuple:
    if obs.get("series_key") is not None and obs.get("period_key") is not None:
        return ("sp", str(obs["series_key"]), str(obs["period_key"]))
    if obs.get("group_key") is not None and obs.get("kpi_key") is not None:
        return (
            "gk",
            str(obs["group_key"]),
            str(obs["kpi_key"]),
            str(obs.get("fiscal_year") or ""),
            str(obs.get("fiscal_period") or ""),
        )
    if obs.get("observation_id") is not None:
        return ("oid", str(obs["observation_id"]))
    return ("idx", idx)


def score_economically_valid_observations(
    observations: Sequence[Mapping],
    *,
    excluded_counts: Mapping[str, int] | None = None,
    confidence: float = 0.95,
) -> dict:
    """Stage 3: Deduplicated `(series, period)` observations passing economic & structural validity checks."""
    seen: set[tuple] = set()
    duplicate_rows = 0
    valid_count = 0
    held_count = 0
    held_breakdown: Counter[str] = Counter()
    unit_ok_count = 0
    period_ok_count = 0
    basis_compat_count = 0
    basis_incompat_count = 0
    basis_unresolved_count = 0

    for idx, obs in enumerate(observations):
        key = _observation_dedup_key(obs, idx)
        if key in seen:
            duplicate_rows += 1
            continue
        seen.add(key)

        reasons: list[str] = []
        if obs.get("hold_reason"):
            reasons.append(str(obs["hold_reason"]))

        has_concrete_value = obs.get("has_concrete_value")
        if "value" in obs:
            value = obs["value"]
            value_ok = (
                value is not None
                and not isinstance(value, bool)
                and not (isinstance(value, float) and not math.isfinite(value))
                and not (isinstance(value, str) and not value.strip())
            )
            concrete_ok = (has_concrete_value is True and value_ok) if has_concrete_value is not None else value_ok
        elif has_concrete_value is not None:
            concrete_ok = has_concrete_value is True
        else:
            concrete_ok = False
        if not concrete_ok:
            reasons.append("missing_value")

        if "reopened_verified" in obs and obs["reopened_verified"] is not None:
            repro_ok = obs["reopened_verified"] is True
            repro_missing = False
        elif "has_reproducible_evidence" in obs and obs["has_reproducible_evidence"] is not None:
            repro_ok = obs["has_reproducible_evidence"] is True
            repro_missing = False
        else:
            repro_ok = False
            repro_missing = True
        if not repro_ok:
            reasons.append("missing_reproducibility_validation" if repro_missing else "unreproduced_evidence")

        raw_period = obs.get("period_valid")
        period_ok = raw_period is True
        if period_ok:
            period_ok_count += 1
        else:
            reasons.append("missing_period_validation" if raw_period is None else "invalid_period")

        raw_unit = obs.get("unit_valid")
        unit_ok = raw_unit is True
        if unit_ok:
            unit_ok_count += 1
        else:
            reasons.append("missing_unit_validation" if raw_unit is None else "invalid_unit")

        raw_identity = obs.get("identity_valid")
        identity_ok = raw_identity is True
        if not identity_ok:
            reasons.append("missing_identity_validation" if raw_identity is None else "invalid_identity")

        basis_status = obs.get("basis_status")
        raw_basis = obs.get("basis_compatible")
        if basis_status == "unresolved":
            basis_unresolved_count += 1
            reasons.append("unresolved_basis")
        elif basis_status == "incompatible" or raw_basis is False:
            basis_incompat_count += 1
            reasons.append("incompatible_basis")
        elif raw_basis is True:
            basis_compat_count += 1
        else:
            basis_unresolved_count += 1
            reasons.append("missing_basis_validation")

        if reasons:
            held_count += 1
            for r in dict.fromkeys(reasons):
                held_breakdown[r] += 1
        else:
            valid_count += 1

    unique = len(seen)
    return {
        "stage": "economically_valid_observations",
        "input_rows": len(observations),
        "duplicate_rows": duplicate_rows,
        "unique_observations": unique,
        "valid_observations": valid_count,
        "held_observations": held_count,
        "validity_rate": (valid_count / unique) if unique > 0 else None,
        "validity_ci": clopper_pearson_ci(valid_count, unique, confidence=confidence),
        "unit_accuracy": clopper_pearson_ci(unit_ok_count, unique, confidence=confidence),
        "period_accuracy": clopper_pearson_ci(period_ok_count, unique, confidence=confidence),
        "basis_summary": {
            "compatible": basis_compat_count,
            "incompatible": basis_incompat_count,
            "unresolved": basis_unresolved_count,
        },
        "held_breakdown": dict(sorted(held_breakdown.items())),
        "excluded_breakdown": dict(sorted((str(k), int(v)) for k, v in (excluded_counts or {}).items())),
    }


def score_publication_eligibility(
    observations: Sequence[Mapping] = (),
    decisions: Sequence[Mapping] = (),
    *,
    confidence: float = 0.95,
) -> dict:
    """Stage 4: Observations & decisions eligible to pass `publication.publish()` boundary checks."""
    ineligible_breakdown: Counter[str] = Counter({cat: 0 for cat in INELIGIBLE_CATEGORIES})
    boundary_refusal_counts: Counter[str] = Counter()

    def _check_item(item: Mapping, *, is_decision: bool = False) -> bool:
        failed_cats: list[str] = []
        if item.get("eligible") is False:
            reason = str(item.get("ineligible_reason") or "boundary_refusals")
            if reason in INELIGIBLE_CATEGORIES:
                failed_cats.append(reason)
            else:
                failed_cats.append("boundary_refusals")
                boundary_refusal_counts[reason] += 1
        raw_pv = item.get("printed_value_check")
        if (not is_decision and raw_pv is not True) or (is_decision and raw_pv is not None and raw_pv is not True):
            failed_cats.append("printed_value_check")
        if item.get("public_key_safety") is not True:
            failed_cats.append("public_key_safety")
        if item.get("authority") is not True:
            failed_cats.append("authority")
        if item.get("evidence_sufficiency") is not True:
            failed_cats.append("evidence_sufficiency")
        if item.get("period_or_basis_conflict") is not False:
            failed_cats.append("period_or_basis_conflict")
        refusals = item.get("boundary_refusals") or ()
        if isinstance(refusals, str):
            refusals = (refusals,)
        for ref in refusals:
            if ref:
                failed_cats.append("boundary_refusals")
                boundary_refusal_counts[str(ref)] += 1
        for cat in dict.fromkeys(failed_cats):
            ineligible_breakdown[cat] += 1
        return not failed_cats

    eligible_obs = sum(1 for o in observations if _check_item(o, is_decision=False))
    eligible_dec = sum(1 for d in decisions if _check_item(d, is_decision=True))
    eval_obs = len(observations)
    eval_dec = len(decisions)

    return {
        "stage": "publication_eligibility",
        "evaluated_observations": eval_obs,
        "eligible_observations": eligible_obs,
        "ineligible_observations": eval_obs - eligible_obs,
        "eligibility_rate": (eligible_obs / eval_obs) if eval_obs > 0 else None,
        "eligibility_ci": clopper_pearson_ci(eligible_obs, eval_obs, confidence=confidence),
        "evaluated_decisions": eval_dec,
        "eligible_decisions": eligible_dec,
        "ineligible_decisions": eval_dec - eligible_dec,
        "decision_eligibility_rate": (eligible_dec / eval_dec) if eval_dec > 0 else None,
        "ineligible_breakdown": dict(sorted(ineligible_breakdown.items())),
        "boundary_refusal_counts": dict(sorted(boundary_refusal_counts.items())),
    }


def evaluate_funnel(
    *,
    candidates: Sequence[Mapping] = (),
    evidence_records: Sequence[Mapping] = (),
    observations: Sequence[Mapping] = (),
    publishable_observations: Sequence[Mapping] | None = None,
    publishable_decisions: Sequence[Mapping] = (),
    excluded_counts: Mapping[str, int] | None = None,
    confidence: float = 0.95,
) -> dict:
    """Compute the 4 strictly separated evaluation funnel stages and explicit conversion ratios."""
    stage1 = score_candidate_volume(candidates, confidence=confidence)
    stage2 = score_source_reproducibility(evidence_records, confidence=confidence)
    stage3 = score_economically_valid_observations(
        observations, excluded_counts=excluded_counts, confidence=confidence
    )
    pub_obs_input = publishable_observations if publishable_observations is not None else observations
    stage4 = score_publication_eligibility(
        pub_obs_input, publishable_decisions, confidence=confidence
    )

    return {
        "stages": list(FUNNEL_STAGES),
        "conflated_denominators": False,
        "candidate_volume": stage1,
        "source_reproducibility": stage2,
        "economically_valid_observations": stage3,
        "publication_eligibility": stage4,
        "conversion_ratios": {
            "reproducible_to_valid": _ratio(stage3["valid_observations"], stage2["reopened_verified"]),
            "valid_to_publishable": _ratio(stage4["eligible_observations"], stage3["valid_observations"]),
            "candidate_to_publishable": _ratio(stage4["eligible_observations"], stage1["total"]),
        },
    }


def score_fdt_dimensions(
    *,
    funnel: Mapping,
    gates: Mapping,
    cluster_stats: Mapping,
    discovery_recall: Mapping | None = None,
    classification_accuracy: Mapping | None = None,
    fdt_g6: Mapping | None = None,
    fdt_g5: Mapping | None = None,
    fdt_g7: Mapping | None = None,
    r11_reclassification: Mapping | None = None,
    e1_evidence: Mapping | None = None,
) -> dict:
    """Assemble all 10 non-blended FDT + Phase 4 dimensions from FDT Plan §4 `P4-14`."""
    def _dim_or_not_supplied(data: Mapping | None) -> dict:
        if data is None:
            return {"status": "NOT_SUPPLIED"}
        return dict(data)

    return {
        "non_blended": True,
        "1_financial_discovery_recall": _dim_or_not_supplied(discovery_recall),
        "2_candidate_retention": {
            "fdt_g4_pass": funnel["candidate_volume"]["fdt_g4_pass"],
            "retained": funnel["candidate_volume"]["retained"],
            "total": funnel["candidate_volume"]["total"],
            "rate": funnel["candidate_volume"]["candidate_retention_rate"],
            "ci": funnel["candidate_volume"]["retention_ci"],
        },
        "3_classification_accuracy": _dim_or_not_supplied(classification_accuracy),
        "4_economic_identity_safety": {
            "gates": {k: gates[k]["status"] for k in ("G1", "G2", "G3", "G4", "G5", "G6", "G6b") if k in gates},
            "fdt_g6": _dim_or_not_supplied(fdt_g6),
            "r11": _dim_or_not_supplied(r11_reclassification),
        },
        "5_observation_validity_and_evidence": {
            "g4_status": gates["G4"]["status"] if "G4" in gates else None,
            "e1": _dim_or_not_supplied(e1_evidence),
            "source_reproducibility": funnel["source_reproducibility"],
            "economically_valid_observations": funnel["economically_valid_observations"],
        },
        "6_unit_and_period_accuracy": {
            "unit_accuracy": funnel["economically_valid_observations"]["unit_accuracy"],
            "period_accuracy": funnel["economically_valid_observations"]["period_accuracy"],
        },
        "7_basis_compatibility": {
            "summary": funnel["economically_valid_observations"]["basis_summary"],
            "fdt_g6": _dim_or_not_supplied(fdt_g6),
        },
        "8_historical_safety": {
            "g7_status": gates["G7"]["status"] if "G7" in gates else None,
            "g9_status": gates["G9"]["status"] if "G9" in gates else None,
            "fdt_g5": _dim_or_not_supplied(fdt_g5),
        },
        "9_reachability_and_public_key_compatibility": {
            "g8_status": gates["G8"]["status"] if "G8" in gates else None,
            "fdt_g7": _dim_or_not_supplied(fdt_g7),
            "publication_eligibility": funnel["publication_eligibility"],
        },
        "10_cluster_aware_statistics": dict(cluster_stats),
    }
