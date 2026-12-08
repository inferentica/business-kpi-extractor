"""Subject-aware identity scoring beside the original-label scoring (owner ruling 2026-12-05), for the dev benchmark and
the private holdouts. Nothing here edits a reference: the original references are read from their own frozen files and
scored as they are; the subject-aware references come from a separate versioned expectations file
(`evals/identity_transitions_subjects.json` 0.3.0 for dev; `frozen_subjects_v2.json` beside each holdout).

    python -m kpi_extractor.evals.identity_subjects --dev [--out scores.json]
    python -m kpi_extractor.evals.identity_subjects --holdout ~/quotiva-local/phase3/holdout2 --inputs inputs_shape.json \
        --sources ~/quotiva-local/sources/holdout2

A subject with `question: case` is the case's own question (labels and printings exactly as the original run reads them);
any other subject is asked with its own labels over the case's documents, every document read as printing both sides,
with its kind (`entity` or `metric`). Outcomes follow the holdout METHOD: EXACT, CONTINUITY_OTHER_TYPE, FALSE_MERGE,
FALSE_SPLIT, ABSTAINED, CORRECT_UNCERTAIN, UNSUPPORTED_RESOLUTION. No model is called."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from ..identity.resolver import DECIDED, resolve
from .identity_resolve import frozen_reference, holdout_inputs, load_sources, question_of
from .identity_transitions import export_inputs, load_dataset
from .local_paths import sources_dir

CONTINUOUS = ("SAME", "RENAMED")
DEV_DATASET = Path("evals/identity_transitions.json")
DEV_SUBJECTS = Path("evals/identity_transitions_subjects.json")


def outcome(reference: str, predicted: str) -> str:
    if reference == "UNCERTAIN":
        return "CORRECT_UNCERTAIN" if predicted == "UNCERTAIN" else "UNSUPPORTED_RESOLUTION"
    if predicted == "UNCERTAIN":
        return "ABSTAINED"
    if predicted == reference:
        return "EXACT"
    if (predicted in CONTINUOUS) != (reference in CONTINUOUS):
        return "FALSE_MERGE" if predicted in CONTINUOUS else "FALSE_SPLIT"
    return "CONTINUITY_OTHER_TYPE"


def summarize(rows: list[list[str]]) -> dict:
    """rows: [key, reference, predicted, outcome]."""
    counts = Counter(row[3] for row in rows)
    decided = sum(row[2] != "UNCERTAIN" for row in rows)
    exact = counts["EXACT"]
    return {"scored": len(rows), "decided": decided, "exact": exact,
            "exact_of_decided": round(exact / decided, 4) if decided else None,
            "false_merges": counts["FALSE_MERGE"], "false_splits": counts["FALSE_SPLIT"],
            "unsupported": counts["UNSUPPORTED_RESOLUTION"], "outcomes": dict(counts), "rows": rows}


def strict(resolution) -> str:
    return resolution.type if resolution.outcome == DECIDED else "UNCERTAIN"


def run(inputs: dict, sources: dict, original: dict[str, str], expectations: dict) -> dict:
    """Both scorings over one set: `original` maps case id -> the original reference type."""
    cases = {case["id"]: case for case in inputs["cases"]}
    primary = {cid: strict(resolve(question_of(case, sources))) for cid, case in cases.items() if cid in original}
    original_rows = [[cid, ref, primary.get(cid, "UNCERTAIN"), outcome(ref, primary.get(cid, "UNCERTAIN"))]
                     for cid, ref in original.items()]
    subject_rows = []
    for cid, ref in original.items():
        listed = (expectations.get("cases") or {}).get(cid, {})
        subjects = listed if isinstance(listed, list) else listed.get("subjects", []) if listed else []
        if not subjects:
            subject_rows.append([f"{cid}#1", ref, primary.get(cid, "UNCERTAIN"), outcome(ref, primary.get(cid, "UNCERTAIN"))])
            continue
        for index, subject in enumerate(subjects, start=1):
            if subject.get("question") == "case":
                predicted = primary.get(cid, "UNCERTAIN")
            elif cid not in cases:
                predicted = "UNCERTAIN"
            else:
                labels = {k: " / ".join(p.strip() for p in (subject[k] or "").split(";")) for k in ("old_label", "new_label")}
                question = question_of({**cases[cid], **labels, "overlaps": []}, sources)
                question.subject_kind = subject.get("subject_kind")
                predicted = strict(resolve(question))
            subject_rows.append([f"{cid}#{index}", subject["reference"], predicted, outcome(subject["reference"], predicted)])
    return {"original_label": summarize(original_rows), "subject_aware": summarize(subject_rows)}


def table(result: dict) -> str:
    """The two scorings side by side (markdown)."""
    a, b = result["original_label"], result["subject_aware"]
    lines = ["| Measure | Original label | Subject-aware |", "|---|---|---|"]
    for name in ("scored", "decided", "exact", "exact_of_decided", "false_merges", "false_splits", "unsupported"):
        lines.append(f"| {name} | {a[name]} | {b[name]} |")
    for name in sorted(set(a["outcomes"]) | set(b["outcomes"])):
        lines.append(f"| {name} | {a['outcomes'].get(name, 0)} | {b['outcomes'].get(name, 0)} |")
    return "\n".join(lines)


def dev(sources_root: Path) -> dict:
    dataset = load_dataset(DEV_DATASET)
    inputs = export_inputs(dataset)
    sources, _, _ = load_sources(inputs, sources_root)
    original = {c["id"]: c["evidence"]["reference"]["relationship"] for c in dataset["cases"] if c["evidence"]}
    return run(inputs, sources, original, json.loads(DEV_SUBJECTS.read_text(encoding="utf-8")))


def holdout(folder: Path, inputs_name: str, sources_root: Path, subjects_name: str = "frozen_subjects_v2.json") -> dict:
    frozen = json.loads((folder / "frozen.json").read_text(encoding="utf-8"))
    raw = json.loads((folder / inputs_name).read_text(encoding="utf-8"))
    inputs, sources, _ = holdout_inputs(raw["cases"], sources_root)
    original = {c["id"]: c["reference"] if "reference" in c else frozen_reference(c.get("expected", ""))
                for c in frozen["cases"]}
    return run(inputs, sources, original, json.loads((folder / subjects_name).read_text(encoding="utf-8")))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--dev", action="store_true")
    which.add_argument("--holdout", type=Path, help="a private holdout folder (frozen.json, frozen_subjects_v2.json)")
    parser.add_argument("--inputs", default="inputs.json", help="the holdout's inputs file name")
    parser.add_argument("--sources", type=Path, default=None)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    root = args.sources or sources_dir()
    result = dev(root) if args.dev else holdout(args.holdout.expanduser(), args.inputs, root)
    if args.out:
        args.out.write_text(json.dumps(result, indent=2))
    print(table(result))


if __name__ == "__main__":
    main()
