"""Targeted evidence recovery, evaluated offline (Phase 2, P2-16 safety and P2-X2 effectiveness).

    python -m kpi_extractor.evals.recovery --captures captures.json --recorded recorded.json --examples evals/docling_recovery_examples.json \\
        --sources "$QUOTIVA_SOURCES" --out recovery.json

When a figure is held, one failure-specific step reopens the source and gathers more evidence, never a guess:
    digits   conflicting digits          -> reopen the exact cell crop and read it again (RapidOCR, enlarged)
    period   ambiguous period            -> recover the full header hierarchy (Docling's header cells, a crop read, DeepSeek's header)
    unit     uncertain currency or scale -> reopen the table-local declaration (its crop, DeepSeek's reading of it)
    merged   merged scalar cell          -> recover the cell boundaries from the words' boxes and the header cells' columns
    row      wrong or unclear row        -> reopen the row and section labels (crop read, DeepSeek's row)
    location lost original position      -> convert crop coordinates back through the crop transform (see `location_check`)
Docling supplies structure and location; the readings are the existing deterministic readers' and the recorded DeepSeek run's.
The recovered case goes through the same `verdict` as every other figure (evals/docling_gates.py): a reading by Docling's
RapidOCR and Quotiva's RapidOCR is one family, one family's disagreement with itself is a disagreement, nothing is chosen by
plausibility or by majority within a family, and a missing unit, period or metric is never inferred.

Automatic acceptance stays disabled: `newly_verified` counts figures that would now pass the same checks, nothing is accepted
or stored. The evaluation uses no AI call and no network; its cost is local CPU time.
"""
from __future__ import annotations

from .local_paths import sources_dir

import argparse
import json
import re
import time
from collections import Counter, defaultdict
from dataclasses import replace
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable

from ..quality.review_candidates import CHECKS
from .docling_cells import _inside, case_for, load_fixtures
from .docling_gates import FAMILY_OF, CellCase, Reading, Verdict, parse_period, verdict
from .docling_replay import current_status, deepseek_tables, load_artifact, locate_deepseek_cell, replay_page, words_in
from .ocr_score import figures

AUTOMATIC_ACCEPTANCE = False       # recovery proposes evidence for the same checks; it never accepts a figure
CATEGORY_OF = {"digits_disagree": "digits", "single_family": "digits", "period_header_unreadable": "period", "period_mismatch": "period",
               "unit_unverified": "unit", "unit_conflict": "unit", "not_scalar": "merged", "row_unmatched": "row"}
Reread = Callable[[bytes, tuple], str | None]          # (image bytes, box) -> what RapidOCR reads in that box, enlarged


def rapidocr_reread(image: bytes, box: tuple, pad: float = 4.0, scale: int = 3) -> str | None:
    """The words of a crop read again by Quotiva's RapidOCR at 3x with its contrast stretched (readers/charts.ocr_words)."""
    import io

    from PIL import Image

    from ..readers.charts import ocr_words

    picture = Image.open(io.BytesIO(image)).convert("RGB")
    crop = picture.crop((max(0, int(box[0] - pad)), max(0, int(box[1] - pad)), min(picture.width, int(box[2] + pad)), min(picture.height, int(box[3] + pad))))
    buffer = io.BytesIO()
    crop.save(buffer, "PNG")
    words = sorted(ocr_words(buffer.getvalue(), (0, 0), scale), key=lambda w: (round(w.y0 / 8), w.x0))
    return " ".join(w.text for w in words) or None


# -- the failure-specific steps ----------------------------------------------------------------------------------------
def _headers_over(cells: list[dict], cell: dict) -> list[dict]:
    """Docling's header cells above a cell whose columns overlap it, nearest the table's top first."""
    return sorted((c for c in cells if c["is_header"] and c["bbox"][3] <= cell["bbox"][1] + 2 and c["bbox"][0] < cell["bbox"][2] and c["bbox"][2] > cell["bbox"][0]),
                  key=lambda c: c["bbox"][1])


def recover_digits(case: CellCase, cell: dict, image: bytes | None, reread: Reread) -> tuple[CellCase, list[str]]:
    text = reread(image, tuple(cell["bbox"])) if image else None
    if text is None:
        return case, ["the cell crop gave no reading"]
    return replace(case, readings=case.readings + (Reading("rapidocr", "rapidocr-crop-x3", text),)), [f"crop reread: {text!r}"]


def recover_period(case: CellCase, cell: dict, capture: dict, image: bytes | None, reread: Reread, deepseek_headers: tuple[str, ...]) -> tuple[CellCase, list[str]]:
    heads = _headers_over(capture["cells"], cell)
    notes, extra = [f"header levels over the column: {[h['text'] for h in heads]}"], []
    if image and heads:
        crop_levels = tuple(t for t in (reread(image, tuple(h["bbox"])) for h in heads) if t)
        if crop_levels:
            extra.append(("rapidocr-crop-x3", crop_levels))
            notes.append(f"header crop reread: {list(crop_levels)}")
    if deepseek_headers:
        extra.append(("deepseek-layout", deepseek_headers))
        notes.append(f"DeepSeek's header: {list(deepseek_headers)}")
    return replace(case, header_readings=case.header_readings + tuple(extra)), notes


def declaration_cell(capture: dict) -> dict | None:
    """The table-local unit declaration: the label cell in the first column of the header rows (where "R$ Million" is printed)."""
    cells = capture["cells"]
    last = max((c["row_start"] for c in cells if c["is_header"]), default=-1)
    found = [c for c in cells if c["col_start"] == 0 and c["row_start"] <= last and c["text"].strip() and not re.search(r"\d", c["text"])]
    return min(found, key=lambda c: c["row_start"]) if found else None


def recover_unit(case: CellCase, capture: dict, image: bytes | None, reread: Reread, deepseek_unit: str | None) -> tuple[CellCase, list[str]]:
    notes, extra = [], []
    declaration = declaration_cell(capture)
    if image and declaration:
        text = reread(image, tuple(declaration["bbox"]))
        if text:
            extra.append(("rapidocr-crop-x3", text))
            notes.append(f"declaration crop reread: {text!r}")
    if deepseek_unit:
        extra.append(("deepseek-layout", deepseek_unit))
        notes.append(f"DeepSeek's declaration: {deepseek_unit!r}")
    return replace(case, unit_readings=case.unit_readings + tuple(extra)), notes


def recover_boundaries(case: CellCase, cell: dict, capture: dict, words: list, center: tuple, deepseek: dict | None) -> tuple[CellCase, dict | None, list[str]]:
    """Splits a merged cell along RapidOCR's own word boxes: the sub-cell holding the sought point is a cell of its own, under
    the header cells that overlap its columns. Returns the case for that sub-cell, or the case unchanged when no word box says
    where the cells divide."""
    inside = [w for w in words if cell["bbox"][0] - 2 <= (w[0] + w[2]) / 2 <= cell["bbox"][2] + 2 and cell["bbox"][1] - 2 <= (w[1] + w[3]) / 2 <= cell["bbox"][3] + 2]
    pieces = [w for w in inside if len(figures(w[4])) == 1]
    if len(pieces) < 2:
        return case, None, ["no word boxes divide the cell"]
    sub = min(pieces, key=lambda w: abs((w[0] + w[2]) / 2 - center[0]))
    box = [sub[0], sub[1], sub[2], sub[3]]
    heads = [h for h in capture["cells"] if h["is_header"] and h["bbox"][0] < box[2] and h["bbox"][2] > box[0] and h["bbox"][3] <= box[1] + 2]
    narrow = [h for h in heads if (h["col_end"] - h["col_start"]) == 1] or heads
    levels = tuple(h["text"] for h in sorted(narrow, key=lambda h: h["bbox"][1]))
    new = replace(case, scalar_cell=sub[4], column_header=levels or case.column_header,
                  readings=tuple(r for r in case.readings if FAMILY_OF.get(r.family, r.family) != "rapidocr") + (Reading("rapidocr", "rapidocr-x2-subcell", sub[4]),))
    return new, {"text": sub[4], "bbox": box, "column_header": list(levels)}, [f"cell divided at {len(pieces)} word boxes; sought sub-cell {sub[4]!r} under {list(levels)}"]


def recover_row(case: CellCase, cell: dict, image: bytes | None, reread: Reread, deepseek_row: str | None) -> tuple[CellCase, list[str]]:
    notes, extra = [], [("docling", cell["row_label"])]
    if deepseek_row:
        extra.append(("deepseek-layout", deepseek_row))
    return replace(case, row_readings=case.row_readings + tuple(extra)), notes


def location_check(boxes: list[tuple], crop: dict, tolerance: float = 3.0) -> dict:
    """Converts boxes read in a crop back to the original page and reports how far they land from where the whole page put them."""
    out = []
    for crop_box, whole_box in boxes:
        back = (crop["x"] + crop_box[0] / crop["scale"], crop["y"] + crop_box[1] / crop["scale"], crop["x"] + crop_box[2] / crop["scale"], crop["y"] + crop_box[3] / crop["scale"])
        out.append(max(abs(a - b) for a, b in zip(back, whole_box)))
    return {"cells": len(out), "max_error_px": round(max(out), 2) if out else None, "within_tolerance": sum(e <= tolerance for e in out)}


# -- the evaluation ----------------------------------------------------------------------------------------------------
_YEAR = re.compile(r"^(19|20)\d{2}$")


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def deepseek_context(replay, fixture: dict) -> dict:
    """DeepSeek's recorded reading around the cell: the cell, its header levels, the declaration cell and the row label."""
    pointer = locate_deepseek_cell(replay.tables, fixture["row"], fixture["printed"])
    if pointer is None:
        return {"cell": None, "headers": (), "unit": None, "row": None}
    table = replay.tables[pointer["table"]]
    heads = []
    for row in table[:pointer["row"]]:
        cells = [c for c in row[1:] if c.strip()]
        data = [c for c in cells if figures(c) and not _YEAR.match(c.strip())]
        if cells and len(data) * 2 >= len(cells) and len(data) >= 2:
            break                                                     # the first row of figures ends the header rows
        heads.append(row)
    levels = []
    for row in heads:
        col = pointer["col"]
        while col > 0 and col < len(row) and not row[col].strip():
            col -= 1
        if col > 0 and col < len(row) and row[col].strip():
            levels.append(row[col])
    unit = next((row[0] for row in reversed(heads) if row and row[0].strip()), None)
    return {"cell": pointer, "headers": tuple(levels), "unit": unit, "row": pointer["row_label"]}


def _effort(reasons) -> list[str]:
    return sorted({CHECKS.get(r, r) for r in reasons})


def recover_one(fixture: dict, exhibit: dict, capture: dict | None, replay, image: bytes | None, reread: Reread) -> dict:
    """One held (or clean) figure through its failure-specific steps; the clean ones are never touched."""
    started = time.monotonic()
    center = tuple(fixture["center"])
    cell = _inside(capture["cells"], *center) if capture else None
    ds = deepseek_context(replay, fixture)
    base_case = case_for(fixture, cell, capture, replay, ds["cell"])
    gates = verdict(base_case) if cell else Verdict(False, ("not_located",))
    agreement, _why = current_status(replay, ds["cell"])
    # Production's agreement check accepted it, or the cell-level checks pass on Docling's located cell: nothing is held, recovery stays out.
    baseline = Verdict(True, ()) if agreement == "accepted" else gates
    case, sub, notes = base_case, None, []
    final_text = cell["text"] if cell else None
    if cell and not baseline.verified:
        categories = list(dict.fromkeys(CATEGORY_OF[r] for r in baseline.reasons if r in CATEGORY_OF))
        if "merged" in categories:
            case, sub, more = recover_boundaries(case, cell, capture, replay.words, center, ds["cell"])
            notes += more
            final_text = sub["text"] if sub else final_text
        if "digits" in categories and not sub:
            case, more = recover_digits(case, cell, image, reread)
            notes += more
        if "period" in categories:
            case, more = recover_period(case, sub or cell, capture, image, reread, ds["headers"])
            notes += more
        if "unit" in categories:
            case, more = recover_unit(case, capture, image, reread, ds["unit"])
            notes += more
        if cell["row_label"] and ds["row"] and "row" in categories:
            case, more = recover_row(case, cell, image, reread, ds["row"])
            notes += more
    recovered = baseline if baseline.verified else (verdict(case) if cell else baseline)
    seconds = time.monotonic() - started
    # The figure at stake: the reading production accepted (DeepSeek's, confirmed by RapidOCR) or the one recovery proposes.
    proposed = (ds["cell"]["text"] if ds["cell"] else None) if agreement == "accepted" else final_text
    truth_fig, final_fig = figures(fixture["printed"]), figures(proposed or "")
    row_text = _norm(" ".join([*(cell["section"] if cell else ()), cell["row_label"] if cell else ""]))
    truth_row = _norm(fixture["row"].replace(", ", ""))
    period_ok = bool(cell) and all(_period_ok(levels, case, fixture) for levels in (case.column_header,))
    measures = {"exact_amount": final_fig == truth_fig and len(final_fig) == 1,
                "sign_ok": bool(final_fig) and bool(truth_fig) and final_fig[0][1] == truth_fig[0][1],
                "row_ok": bool(cell) and bool(row_text) and (truth_row in row_text or _norm(fixture["row"].split(", ")[-1]) in row_text
                                                              or SequenceMatcher(None, row_text, truth_row).ratio() >= 0.85),
                "period_ok": period_ok, "unit_ok": bool(cell) and not _unit_bad(case),
                "complete_evidence": bool(cell) and not (cell["missing"] if sub is None else ()) and bool(case.column_header)}
    correct = all(measures[k] for k in ("exact_amount", "sign_ok", "row_ok", "period_ok", "unit_ok"))
    return {"id": fixture["id"], "baseline": {"verified": baseline.verified, "reasons": list(baseline.reasons), "current_agreement": agreement,
                                              "cell_level_checks": {"verified": gates.verified, "reasons": list(gates.reasons)}},
            "recovered": {"verified": recovered.verified, "reasons": list(recovered.reasons)}, "read_as": final_text, "printed": fixture["printed"],
            "categories": list(dict.fromkeys(CATEGORY_OF.get(r, "location") for r in baseline.reasons)), "measures": measures, "notes": notes,
            "newly_verified": (not baseline.verified) and recovered.verified, "incorrect_acceptance": recovered.verified and not baseline.verified and not correct,
            "baseline_wrong_amount": baseline.verified and not (measures["exact_amount"] and measures["sign_ok"]),
            "remaining_hold": not recovered.verified, "regression": baseline.verified and not recovered.verified,
            "effort_before": _effort(baseline.reasons), "effort_after": _effort(recovered.reasons), "seconds": round(seconds, 3), "ai_calls": 0, "cost_cny": 0.0}


def _period_ok(levels: tuple, case: CellCase, fixture: dict) -> bool:
    from .docling_gates import _header_period

    period = _header_period(tuple(levels), case.context_text)
    return period is not None and period == parse_period(fixture["period"])


def _unit_bad(case: CellCase) -> bool:
    from .docling_gates import _unit_problem

    return _unit_problem(case) is not None


def summarize(rows: list[dict]) -> dict:
    """Per category and overall: the measures the brief asks for."""
    def block(items: list[dict]) -> dict:
        n = len(items)
        return {"examples": n, "exact_amount": sum(r["measures"]["exact_amount"] for r in items), "sign_ok": sum(r["measures"]["sign_ok"] for r in items),
                "row_ok": sum(r["measures"]["row_ok"] for r in items), "period_ok": sum(r["measures"]["period_ok"] for r in items),
                "unit_ok": sum(r["measures"]["unit_ok"] for r in items), "complete_evidence": sum(r["measures"]["complete_evidence"] for r in items),
                "newly_verified": sum(r["newly_verified"] for r in items), "remaining_holds": sum(r["remaining_hold"] for r in items),
                "newly_incorrect_acceptances": sum(r["incorrect_acceptance"] for r in items), "regressions_of_verified": sum(r["regression"] for r in items),
                "review_fields_before": sum(len(r["effort_before"]) for r in items), "review_fields_after": sum(len(r["effort_after"]) for r in items),
                "seconds": round(sum(r["seconds"] for r in items), 2), "ai_calls": 0, "cost_cny": 0.0}

    held = [r for r in rows if not r["baseline"]["verified"]]
    by_category = defaultdict(list)
    for r in held:
        for category in r["categories"] or ["location"]:
            by_category[category].append(r)
    return {"automatic_acceptance": AUTOMATIC_ACCEPTANCE, "held_before_recovery": block(held), "by_category": {k: block(v) for k, v in sorted(by_category.items())},
            "clean_before_recovery": {"examples": len(rows) - len(held), "untouched": True, "still_verified": sum(r["recovered"]["verified"] for r in rows if r["baseline"]["verified"]),
                                      "wrong_amount_among_verified": sum(r["baseline_wrong_amount"] for r in rows if r["baseline"]["verified"]),
                                      "context_incomplete_among_verified": sum(not all(r["measures"][k] for k in ("row_ok", "period_ok", "unit_ok", "complete_evidence")) for r in rows if r["baseline"]["verified"])}}


def run_set(fixtures: dict, captures: dict, artifact: dict, images: dict[str, bytes], reread: Reread) -> list[dict]:
    rows, replays = [], {}
    for fixture in fixtures["cells"]:
        if fixture["kind"] != "scalar":
            continue
        exhibit_id = fixture["exhibit"]
        exhibit = fixtures["exhibits"][exhibit_id]
        if exhibit_id not in replays:
            replays[exhibit_id] = replay_page(artifact[exhibit_id], tuple(exhibit["pixels"]))
        row = recover_one(fixture, exhibit, captures.get(exhibit_id), replays[exhibit_id], images.get(exhibit_id), reread)
        row["set"] = fixtures.get("name", "diagnostic")
        rows.append(row)
    return rows


def location_experiment(adapter, name: str, image: bytes, full_cells: list[dict], crop: dict) -> dict:
    """Ambiguous location: the same page read as a crop (enlarged by `crop["scale"]`) and mapped back to the original with the
    crop transform; reports how many cells with the same text land within a few pixels of where the whole page put them."""
    import io

    from PIL import Image

    from ..readers.docling import DoclingFailure, DoclingRequest

    picture = Image.open(io.BytesIO(image)).convert("RGB")
    part = picture.crop((crop["x"], crop["y"], crop["x"] + crop["width"], crop["y"] + crop["height"]))
    part = part.resize((int(part.width * crop["scale"]), int(part.height * crop["scale"])))
    buffer = io.BytesIO()
    part.save(buffer, "PNG")
    result = adapter.read(DoclingRequest(buffer.getvalue(), "image", f"crop-of-{name}.png", page_size={"width": picture.width, "height": picture.height}, crop=crop))
    if isinstance(result, DoclingFailure):
        return {"failure": result.reason}
    by_text: dict[str, list[dict]] = defaultdict(list)
    for c in full_cells:
        if not c["is_header"]:
            by_text[c["text"]].append(c)
    pairs, unmatched = [], 0
    for cell in result.cells:
        near = [w for w in by_text.get(cell.text, []) if abs(w["bbox"][1] - cell.bbox[1]) < 12 and abs(w["bbox"][0] - cell.bbox[0]) < 12]
        if near and not cell.is_header:
            pairs.append((cell.bbox, near[0]["bbox"]))
        elif not cell.is_header:
            unmatched += 1
    errors = [max(abs(a - b) for a, b in zip(x, y)) for x, y in pairs]
    return {"crop": crop, "cells_in_crop": sum(not c.is_header for c in result.cells), "matched_by_text_and_place": len(pairs), "unmatched": unmatched,
            "max_error_px": round(max(errors), 2) if errors else None, "median_error_px": round(sorted(errors)[len(errors) // 2], 2) if errors else None,
            "within_3px": sum(e <= 3 for e in errors), "seconds": result.execution.wall_seconds}


def main(argv: list[str] | None = None) -> int:
    from .docling_cells import fetch

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--captures", required=True)
    parser.add_argument("--recorded", required=True)
    parser.add_argument("--examples", required=True)
    parser.add_argument("--sources", default=str(sources_dir()))
    parser.add_argument("--out", required=True)
    parser.add_argument("--docling-python", help="also run the location experiment (one Docling call on a crop) with this interpreter")
    args = parser.parse_args(argv)
    captures, artifact = json.loads(Path(args.captures).read_text()), load_artifact(Path(args.recorded))
    results = {}
    for name, path in (("diagnostic", None), ("independent", Path(args.examples))):
        fixtures = load_fixtures() if path is None else load_fixtures(path)
        fixtures["name"] = name
        paths = fetch(list(fixtures["exhibits"]), Path(args.sources))
        images = {i: p.read_bytes() for i, p in paths.items()}
        rows = run_set(fixtures, captures, artifact, images, rapidocr_reread)
        results[name] = {"summary": summarize(rows), "examples": rows}
        print(name, json.dumps(results[name]["summary"]["held_before_recovery"]))
    if args.docling_python:
        from ..readers.docling import DoclingAdapter, DoclingLimits
        from ..readers.docling.cache import ResultCache

        path = fetch(["BBD-003"], Path(args.sources))["BBD-003"]
        adapter = DoclingAdapter(limits=DoclingLimits(wall_seconds=600), python=args.docling_python, cache=ResultCache(Path(args.out).parent / "docling-location-cache"))
        results["location"] = location_experiment(adapter, "BBD-003", path.read_bytes(), captures["BBD-003"]["cells"], {"x": 0, "y": 330, "width": 824, "height": 400, "scale": 1.5})
    Path(args.out).write_text(json.dumps(results, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

