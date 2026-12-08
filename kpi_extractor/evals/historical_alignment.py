"""Bounded historical subject-ID alignment and scoring for frozen Holdouts 1–4 (`B2-C4`, `B2-F3`).

Holdouts 1–4 evolved across two reference shapes (`expected` in H1, `reference` in H2–H4), two input
label shapes (`old_label`/`new_label` vs `old.label`/`new.label` in H2), and two subject shapes
(top-level cases in H1–H2 vs `subjects` arrays with optional opaque `id_map_private.json` in H3–H4).
This module aligns predictions to their exact authoritative frozen references without modifying any
frozen artifact, explicitly distinguishes missing/duplicate/invalid outcomes from genuine abstentions,
and classifies accepted decisions against authoritative `UNCERTAIN` references as `UNSUPPORTED_ACCEPT`.
"""
from __future__ import annotations

from collections import Counter
import re
from typing import Iterable

_CONTINUITY_TYPES = frozenset(("SAME", "RENAMED"))
_SEPARATE_TYPES = frozenset(("BASIS_CHANGE", "REDEFINED", "SPLIT", "MERGED", "RECLASSIFIED", "NEW", "DISCONTINUED"))
_DECIDED_TYPES = _CONTINUITY_TYPES | _SEPARATE_TYPES
_VALID_PREDICTIONS = _DECIDED_TYPES | frozenset(("UNCERTAIN",))


def parse_frozen_reference(raw: str | None) -> str | None:
    """Parse an authoritative frozen reference token.
    Returns None when missing/blank (never fabricating UNCERTAIN), 'UNCERTAIN' for authoritative
    insufficient-evidence references, a recognized relationship type, or 'SEPARATE_NONREL'."""
    text = (raw or "").strip()
    if not text:
        return None
    for token in re.findall(r"[A-Z_]+", text):
        if token == "UNCERTAIN":
            return "UNCERTAIN"
        if token in _DECIDED_TYPES:
            return token
    return "SEPARATE_NONREL"


def normalize_holdout_inputs(cases: list[dict]) -> list[dict]:
    """Return a non-mutating copy of holdout input cases with `old_label`/`new_label` normalized."""
    out: list[dict] = []
    for case in cases:
        copied = dict(case)
        if not copied.get("old_label") and isinstance(copied.get("old"), dict):
            copied["old_label"] = copied["old"].get("label") or ""
        if not copied.get("new_label") and isinstance(copied.get("new"), dict):
            copied["new_label"] = copied["new"].get("label") or ""
        out.append(copied)
    return out


def expand_frozen_references(frozen: dict) -> tuple[list[dict], list[str]]:
    """Expand `frozen["cases"]` into subject-level authoritative references and detect duplicate IDs."""
    entries: list[dict] = []
    seen: set[str] = set()
    duplicates: list[str] = []
    for case in frozen.get("cases") or []:
        case_id = str(case.get("id") or "")
        subjects = case.get("subjects")
        if isinstance(subjects, list) and subjects:
            for idx, subject in enumerate(subjects, start=1):
                sid = f"{case_id}#{idx}"
                raw = subject.get("reference") if subject.get("reference") is not None else subject.get("expected", "")
                if sid in seen:
                    duplicates.append(sid)
                seen.add(sid)
                entries.append({
                    "subject_id": sid,
                    "case_id": case_id,
                    "subject": subject.get("subject", ""),
                    "reference": parse_frozen_reference(str(raw or "")),
                    "raw_reference": str(raw or ""),
                })
        else:
            raw = case.get("expected") if case.get("expected") is not None else case.get("reference", "")
            if case_id in seen:
                duplicates.append(case_id)
            seen.add(case_id)
            entries.append({
                "subject_id": case_id,
                "case_id": case_id,
                "subject": "",
                "reference": parse_frozen_reference(str(raw or "")),
                "raw_reference": str(raw or ""),
            })
    return entries, sorted(set(duplicates))


def canonicalize_prediction_id(pred_id: str, id_map: dict[str, str] | None) -> str:
    """Map an opaque `<case_id>` or `<case_id>#<n>` prediction key to its canonical frozen ID."""
    if not id_map:
        return pred_id
    if "#" in pred_id:
        base, suffix = pred_id.split("#", 1)
        return f"{id_map.get(base, base)}#{suffix}"
    return id_map.get(pred_id, pred_id)


def predictions_from_replay(replay_result: dict, *, field: str = "final") -> list[tuple[str, str]]:
    """Extract ordered `(case_id, predicted_type)` pairs without collapsing duplicate raw IDs."""
    out: list[tuple[str, str]] = []
    for row in replay_result.get("cases") or []:
        cid = row.get("id")
        if cid:
            out.append((str(cid), str(row.get(field) or "UNCERTAIN")))
    return out


def score_aligned_holdout(
    frozen: dict,
    predictions: dict[str, str] | Iterable[tuple[str, str]],
    *,
    id_map: dict[str, str] | None = None,
    subset_only: bool = False,
) -> dict:
    """Align `predictions` against `frozen` and return explicit alignment diagnostics and accuracy metrics.
    Accepts either a `{id: pred}` dict or an ordered iterable of `(id, pred)` pairs (preserving raw duplicates)."""
    refs, dup_refs = expand_frozen_references(frozen)
    ref_by_id = {r["subject_id"]: r for r in refs}

    pred_pairs = list(predictions.items()) if isinstance(predictions, dict) else list(predictions)
    raw_seen: set[str] = set()
    dup_raw_ids: list[str] = []
    canonical_preds: dict[str, str] = {}
    dup_canonical: list[str] = []
    for raw_id, pred in pred_pairs:
        rid = str(raw_id)
        if rid in raw_seen:
            dup_raw_ids.append(rid)
        raw_seen.add(rid)
        cid = canonicalize_prediction_id(rid, id_map)
        if cid in canonical_preds:
            dup_canonical.append(cid)
        else:
            canonical_preds[cid] = str(pred) if pred is not None else ""

    dup_all = sorted(set(dup_refs) | set(dup_canonical))
    dup_set = set(dup_all)
    unmatched_predictions = sorted(cid for cid in canonical_preds if cid not in ref_by_id)
    missing_predictions = sorted(r["subject_id"] for r in refs if r["subject_id"] not in canonical_preds)
    missing_references = sorted(r["subject_id"] for r in refs if r["reference"] is None)

    outcomes: Counter[str] = Counter()
    for _ in unmatched_predictions:
        outcomes["UNMATCHED_PREDICTION"] += 1

    rows: list[list[str]] = []
    aligned = 0
    for entry in refs:
        sid = entry["subject_id"]
        reference = entry["reference"]
        if sid in dup_set:
            outcomes["DUPLICATE_MAPPING"] += 1
            rows.append([sid, reference or "", canonical_preds.get(sid, ""), "DUPLICATE_MAPPING"])
            continue
        if reference is None:
            outcomes["MISSING_REFERENCE"] += 1
            rows.append([sid, "", canonical_preds.get(sid, ""), "MISSING_REFERENCE"])
            continue
        if sid not in canonical_preds:
            if subset_only:
                continue
            outcomes["MISSING_PREDICTION"] += 1
            rows.append([sid, reference, "", "MISSING_PREDICTION"])
            continue

        aligned += 1
        predicted = canonical_preds[sid]
        if predicted not in _VALID_PREDICTIONS:
            outcome = "INVALID_PREDICTION"
        elif predicted == "UNCERTAIN":
            outcome = "ABSTAINED"
        elif reference == "UNCERTAIN":
            outcome = "UNSUPPORTED_ACCEPT"
        elif predicted == reference:
            outcome = "CORRECT_TYPE"
        elif (predicted in _CONTINUITY_TYPES) != (reference in _CONTINUITY_TYPES):
            outcome = "FALSE_MERGE" if predicted in _CONTINUITY_TYPES else "FALSE_SPLIT"
        else:
            outcome = "CORRECT_CONTINUITY_OTHER_TYPE"
        outcomes[outcome] += 1
        rows.append([sid, reference, predicted, outcome])

    scored_total = aligned if subset_only else len(refs)
    genuine_abstentions = outcomes["ABSTAINED"]
    unsupported_accepts = outcomes["UNSUPPORTED_ACCEPT"]
    decided = (
        outcomes["CORRECT_TYPE"]
        + outcomes["CORRECT_CONTINUITY_OTHER_TYPE"]
        + outcomes["FALSE_MERGE"]
        + outcomes["FALSE_SPLIT"]
        + unsupported_accepts
    )
    correct_exact = outcomes["CORRECT_TYPE"]
    selective_accuracy = round(correct_exact / decided, 4) if decided > 0 else None
    end_to_end_accuracy = round(correct_exact / scored_total, 4) if scored_total > 0 else None
    coverage = round(decided / scored_total, 4) if scored_total > 0 else None
    alignment_valid = (
        not dup_all
        and not dup_raw_ids
        and not unmatched_predictions
        and not missing_references
        and (subset_only or not missing_predictions)
    )

    return {
        "frozen_cases": len(frozen.get("cases") or []),
        "expanded_subjects": len(refs),
        "label_count": sum(1 for r in refs if r["reference"] is not None),
        "prediction_count": len(pred_pairs),
        "aligned_subjects": aligned,
        "alignment_valid": alignment_valid,
        "unmatched_predictions": unmatched_predictions,
        "missing_predictions": missing_predictions,
        "missing_references": missing_references,
        "duplicate_raw_prediction_ids": sorted(set(dup_raw_ids)),
        "duplicate_mappings": dup_all,
        "genuine_abstentions": genuine_abstentions,
        "unsupported_accepts": unsupported_accepts,
        "decided": decided,
        "correct_exact": correct_exact,
        "correct_continuity_other_type": outcomes["CORRECT_CONTINUITY_OTHER_TYPE"],
        "false_merges": outcomes["FALSE_MERGE"],
        "false_splits": outcomes["FALSE_SPLIT"],
        "selective_accuracy": selective_accuracy,
        "selective_accuracy_denominator": decided,
        "end_to_end_accuracy": end_to_end_accuracy,
        "end_to_end_denominator": scored_total,
        "coverage": coverage,
        "outcomes": dict(outcomes),
        "cases": rows,
    }
