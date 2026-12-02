"""Replay the archived identity baseline and score predictions against SEC evidence."""

from __future__ import annotations

import argparse
from collections import Counter
from decimal import Decimal
import json
from pathlib import Path
import re

CONTINUOUS = {"SAME", "RENAMED"}
SEPARATE = {"BASIS_CHANGE", "REDEFINED", "SPLIT", "MERGED", "RECLASSIFIED", "NEW", "DISCONTINUED"}
RELATIONSHIPS = CONTINUOUS | SEPARATE | {"UNCERTAIN"}
DEFAULT_DATASET = Path("evals/identity_transitions.json")


def load_dataset(path: Path) -> dict:
    dataset = json.loads(path.read_text(encoding="utf-8"))
    cases = dataset["cases"]
    sources = dataset["sources"]
    ids = [case["id"] for case in cases]
    if len(set(ids)) != dataset["expected_case_count"] or len(ids) != len(set(ids)):
        raise ValueError("Case IDs must be unique and match the manifest count")
    for name, source in sources.items():
        accession = source["accession"]
        if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession) or not re.fullmatch(
            rf"https://www\.sec\.gov/Archives/edgar/data/\d+/{accession.replace('-', '')}/{re.escape(source['document'])}",
            source["url"],
        ):
            raise ValueError(f"Invalid EDGAR source: {name}")
    for case in cases:
        historical = case["historical"]
        delta = Decimal(historical["max_abs_relative_delta_pct"])
        if not delta.is_finite() or delta < 0 or type(historical["reference_continuity"]) is not bool:
            raise ValueError(f"Invalid historical reference: {case['id']}")
        decision = "CONTINUE" if delta <= 5 else "SEPARATE"
        error = continuity_error(historical["reference_continuity"], decision == "CONTINUE")
        if historical["decision"] != decision or historical["error"] != error:
            raise ValueError(f"Historical result does not replay: {case['id']}")
        evidence = case["evidence"]
        if evidence is not None:
            validate_evidence(case["id"], evidence, sources)
    return dataset


def validate_evidence(case_id: str, evidence: dict, sources: dict) -> None:
    reference = evidence["reference"]
    if reference["relationship"] not in RELATIONSHIPS or not reference["rationale"].strip():
        raise ValueError(f"Missing reference decision: {case_id}")
    if not reference["locations"] or not evidence["overlaps"]:
        raise ValueError(f"Missing issuer evidence: {case_id}")
    locations = list(reference["locations"])
    for side in ("old", "new"):
        if not all(evidence[side][field].strip() for field in ("label", "definition", "reporting_basis")):
            raise ValueError(f"Missing {side} definition: {case_id}")
    overlap_keys = set()
    for pair in evidence["overlaps"]:
        key = (pair["period"], pair.get("line"))
        if key in overlap_keys or not re.fullmatch(r"[A-Z]{3}|PERCENT|COUNT", pair["unit"]):
            raise ValueError(f"Duplicate overlap or invalid unit: {case_id}")
        overlap_keys.add(key)
        for side in ("old", "new"):
            observation = pair[side]
            if observation["scale"] <= 0 or not normalized_value(observation).is_finite():
                raise ValueError(f"Invalid printed value or scale: {case_id}")
            location = observation["location"]
            if not location["row"].strip() or not location["column"].strip():
                raise ValueError(f"Missing table coordinates: {case_id}")
            locations.append(location)
    for location in locations:
        if location["source"] not in sources or not location["section"].strip():
            raise ValueError(f"Unresolved evidence location: {case_id}")


def continuity_error(expected: bool, predicted: bool) -> str | None:
    if predicted == expected:
        return None
    return "FALSE_MERGE" if predicted else "FALSE_SPLIT"


def normalized_value(observation: dict) -> Decimal:
    printed = observation["printed_value"].replace(",", "").strip()
    if printed.startswith("(") and printed.endswith(")"):
        printed = "-" + printed[1:-1]
    return Decimal(printed) * observation["scale"]


def sample_delta(pair: dict) -> Decimal | None:
    old = normalized_value(pair["old"])
    new = normalized_value(pair["new"])
    if old == new:
        return Decimal(0)
    if old == 0:
        return None
    return abs(new - old) / abs(old) * 100


def baseline(dataset: dict) -> dict:
    outcomes = Counter()
    results = []
    for case in dataset["cases"]:
        historical = case["historical"]
        outcome = historical["error"] or (
            "CORRECT_CONTINUE" if historical["reference_continuity"] else "CORRECT_SEPARATE"
        )
        outcomes[outcome] += 1
        evidence = case["evidence"]
        deltas = [sample_delta(pair) for pair in evidence["overlaps"]] if evidence else []
        results.append({
            "id": case["id"],
            "historical_decision": historical["decision"],
            "historical_outcome": outcome,
            "source_backed_pairs": len(deltas),
            "source_backed_max_delta_pct": str(max(deltas).quantize(Decimal("0.001")))
            if deltas and None not in deltas else None,
        })
    return {"historical_outcomes": dict(outcomes), "cases": results}


def export_inputs(dataset: dict) -> dict:
    cases = []
    used_sources = set()
    for case in dataset["cases"]:
        evidence = case["evidence"]
        if evidence is None:
            continue
        locations = list(evidence["reference"]["locations"])
        locations.extend(pair[side]["location"] for pair in evidence["overlaps"] for side in ("old", "new"))
        used_sources.update(location["source"] for location in locations)
        cases.append({
            "id": case["id"], "symbol": case["symbol"],
            "old_label": evidence["old"]["label"], "new_label": evidence["new"]["label"],
            "source_ids": sorted({location["source"] for location in locations}),
            "overlaps": evidence["overlaps"],
        })
    return {
        "dataset_version": dataset["dataset_version"],
        "sources": {name: source for name, source in dataset["sources"].items() if name in used_sources},
        "cases": cases,
    }


def score(dataset: dict, payload: dict) -> dict:
    if payload["dataset_version"] != dataset["dataset_version"]:
        raise ValueError("Predictions must specify the current dataset version")
    predictions = payload["predictions"]
    expected = {case["id"]: case["evidence"]["reference"]["relationship"]
                for case in dataset["cases"] if case["evidence"] is not None}
    if set(predictions) != set(expected) or any(label not in RELATIONSHIPS for label in predictions.values()):
        raise ValueError("Provide one valid relationship per source-backed case. Use UNCERTAIN to abstain.")
    outcomes = Counter()
    exact = 0
    details = []
    for case_id, reference in expected.items():
        prediction = predictions[case_id]
        exact += prediction == reference
        if reference == "UNCERTAIN":
            outcome = "CORRECT_UNCERTAIN" if prediction == "UNCERTAIN" else "UNSUPPORTED_RESOLUTION"
        elif prediction == "UNCERTAIN":
            outcome = "ABSTAINED"
        else:
            outcome = continuity_error(reference in CONTINUOUS, prediction in CONTINUOUS) or "CORRECT_CONTINUITY"
        outcomes[outcome] += 1
        details.append({"id": case_id, "reference": reference, "prediction": prediction, "outcome": outcome})

    continuous_count = sum(label in CONTINUOUS for label in expected.values())
    separate_count = sum(label in SEPARATE for label in expected.values())
    return {
        "dataset_version": dataset["dataset_version"],
        "scored_cases": len(expected),
        "omitted_pending_cases": len(dataset["cases"]) - len(expected),
        "exact_relationship_matches": exact,
        "outcomes": dict(outcomes),
        "reference_continuous": continuous_count,
        "reference_separate": separate_count,
        "false_merge_rate": outcomes["FALSE_MERGE"] / separate_count if separate_count else None,
        "false_split_rate": outcomes["FALSE_SPLIT"] / continuous_count if continuous_count else None,
        "cases": details,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--inputs", action="store_true", help="Export source inputs without reference labels")
    mode.add_argument("--predictions", type=Path, help="Score a versioned JSON map of case IDs to labels")
    args = parser.parse_args()
    try:
        dataset = load_dataset(args.dataset)
        if args.inputs:
            result = export_inputs(dataset)
        elif args.predictions:
            result = score(dataset, json.loads(args.predictions.read_text(encoding="utf-8")))
        else:
            result = baseline(dataset)
    except (ValueError, KeyError, OSError, ArithmeticError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
