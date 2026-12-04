"""Reproducible cell-level evaluation of Docling on six public SEC exhibit images (Phase 2, P2-15).

    python -m kpi_extractor.evals.docling_cells fetch   --sources ~/quotiva-local/sources
    python -m kpi_extractor.evals.docling_cells capture --python ~/quotiva-local/docling-venv/bin/python --out captures.json
    python -m kpi_extractor.evals.docling_cells score   --artifact ocr-probe.json --captures captures.json

`capture` runs the pinned adapter (one Docling process at a time, in a separate virtualenv); `score` is offline: it
replays the recorded OCR run (`agreed_page`) and scores the fixtures (evals/docling_cells.json), the transcriptions of
24 scalar cells and one guidance range. Reported separately, never mixed:
  * cell level: current agreement accepted n of 24; Docling read the printed amount at the known position n of 24 (and
    n of the 6 held); further figures that pass full verification; combined count;
  * a page-level diagnostic on 13 images (agreed tokens before and after Docling's located cells corroborate
    DeepSeek's readings), which can count a correct number under a wrong heading and is not cell correctness.
Fixtures are never changed to fit a result; a number that does not reproduce is reported as it came out.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import ssl
import sys
import time
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .docling_gates import CellCase, Reading, verdict
from .docling_replay import current_status, load_artifact, locate_deepseek_cell, page_diagnostic, replay_page, words_in
from .ocr_score import figures

FIXTURES = Path(__file__).resolve().parents[2] / "evals" / "docling_cells.json"
MANIFEST = Path(__file__).resolve().parents[2] / "evals" / "ocr_probe.json"
RECORDED = {"current_accepted": 18, "docling_amounts_read": 22, "held_amounts_read": 5, "additional_verified": 0, "combined": 18,
            "page_agreed": 941, "page_with_docling": 1004, "page_truth": 1442, "page_unmatched": 5}
SEC_UA = "TradeTracker admin@inferentica.com"


def load_fixtures(path: Path = FIXTURES) -> dict:
    return json.loads(Path(path).read_text())


def probe_pages() -> dict[str, dict]:
    return {page["id"]: page for page in json.loads(MANIFEST.read_text())["pages"]}


# -- fetching ----------------------------------------------------------------------------------------------------------
def fetch(page_ids: list[str], sources: Path, pause: float = 0.6) -> dict[str, Path]:
    """The probe's images into the shared public-source cache (sources/<cik>/<accession>/<file>, MANIFEST.jsonl), reusing
    what is there, one request at a time at most two a second with the repository's SEC identity."""
    manifest = sources / "MANIFEST.jsonl"
    known = {}
    if manifest.exists():
        known = {r["url"]: r for r in (json.loads(line) for line in manifest.read_text().splitlines() if line.strip())}
    pages, out = probe_pages(), {}
    for page_id in page_ids:
        page = pages[page_id]
        record = known.get(page["url"])
        if record and Path(record["path"]).exists():
            out[page_id] = Path(record["path"])
            continue
        acc = page["accession"]
        path = sources / page["url"].split("/")[-3] / f"{acc[:10]}-{acc[10:12]}-{acc[12:]}" / page["file"]
        path.parent.mkdir(parents=True, exist_ok=True)
        request = urllib.request.Request(page["url"], headers={"User-Agent": SEC_UA})
        data = urllib.request.urlopen(request, timeout=60, context=ssl.create_default_context()).read()
        path.write_bytes(data)
        with manifest.open("a") as handle:
            handle.write(json.dumps({"url": page["url"], "path": str(path), "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data),
                                     "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}) + "\n")
        out[page_id] = path
        time.sleep(pause)
    return out


def check_sources(paths: dict[str, Path], artifact: dict) -> list[str]:
    """Each file's byte length against the recorded run (the artifact records it); the problems, empty when all match."""
    return [f"{i}: {p.stat().st_size} bytes, the recorded run read {artifact[i]['bytes']}" for i, p in paths.items()
            if i in artifact and p.stat().st_size != artifact[i]["bytes"]]


# -- scoring -----------------------------------------------------------------------------------------------------------
def _inside(cells: list[dict], x: float, y: float) -> dict | None:
    hits = [c for c in cells if not c["is_header"] and c["bbox"][0] <= x <= c["bbox"][2] and c["bbox"][1] <= y <= c["bbox"][3]]
    return min(hits, key=lambda c: (c["bbox"][2] - c["bbox"][0]) * (c["bbox"][3] - c["bbox"][1])) if hits else None


def expected_units(unit: str) -> tuple[str | None, str | None, tuple[str, ...]]:
    """The currency, scale and extra unit words a fixture's unit names (BRL million, thousand tonnes, percent)."""
    words = unit.split()
    currency = words[0] if words and words[0].isupper() and len(words[0]) == 3 else None
    scale = next((w for w in words if w in ("thousand", "million", "billion")), None)
    extra = tuple(w for w in words if w in ("tonnes",))
    return currency, scale, extra


def unit_scope(cell: dict) -> str:
    """The printed words that state a cell's unit, nearest scope first: the row's own label when it carries a currency
    mark or a scale ("Net Revenue (US$ billions)", "'000 tonnes"), else its section heading, else the table's corner."""
    own = cell.get("row_label") or ""
    if re.search(r"R\$|NT\$|US\$|HK\$|\$|€|£|¥|'000|\b(thousands?|millions?|billions?)\b", own, re.I):
        return own
    return " ".join(filter(None, [*cell.get("section", ()), cell.get("corner_text")])) or own


def case_for(cell: dict, docling_cell: dict | None, page_capture: dict | None, replay, deepseek: dict | None) -> CellCase:
    readings = [Reading("deepseek", "deepseek-layout", deepseek["text"] if deepseek else None)]
    if docling_cell:
        readings.append(Reading("rapidocr", "rapidocr-x2", words_in(replay.words, tuple(docling_cell["bbox"]))))
        readings.append(Reading("docling", "docling", docling_cell["text"]))
    currency, scale, extra = expected_units(cell["unit"])
    unit_text = unit_scope(docling_cell) if docling_cell else ""
    return CellCase(readings=tuple(readings), column_header=tuple(docling_cell["column_header"]) if docling_cell else (), unit_text=unit_text,
                    context_text=tuple(page_capture["layout_text"]) if page_capture else (), expected_period=cell["period"],
                    expected_currency=currency, expected_scale=scale, extra_words=extra, scalar_cell=docling_cell["text"] if docling_cell else None)


def score_cell(cell: dict, exhibit: dict, page_capture: dict | None, replay) -> dict:
    center = cell["center"]
    docling_cell = _inside(page_capture["cells"], *center) if page_capture else None
    printed = figures(cell["printed"])
    read = figures(docling_cell["text"]) if docling_cell else []
    amount_ok = bool(docling_cell) and cell["kind"] == "scalar" and read == printed and len(read) == 1
    section = None
    deepseek = locate_deepseek_cell(replay.tables, cell["row"], cell["printed"], section)
    status, why = current_status(replay, deepseek)
    result = verdict(case_for(cell, docling_cell, page_capture, replay, deepseek))
    combined = status == "accepted" or result.verified
    return {"id": cell["id"], "kind": cell["kind"], "recorded_agreement": cell["current_agreement"], "replayed_agreement": status,
            "replayed_reason": why, "printed": cell["printed"], "docling_cell_text": docling_cell["text"] if docling_cell else None,
            "docling_cell_span": [docling_cell["row_start"], docling_cell["row_end"], docling_cell["col_start"], docling_cell["col_end"]] if docling_cell else None,
            "docling_header": docling_cell["column_header"] if docling_cell else None, "docling_unit_text": docling_cell["corner_text"] if docling_cell else None,
            "deepseek_cell": deepseek, "docling_amount_read_correctly": amount_ok,
            "full_verification": {"verified": result.verified, "reasons": list(result.reasons), "families": {k: str(v) for k, v in result.families.items()}},
            "verified_by_either": combined}


def score(fixtures: dict, captures: dict, artifact: dict, truth: dict | None = None) -> dict:
    rows = []
    replays = {}
    for cell in fixtures["cells"]:
        exhibit_id = cell["exhibit"]
        exhibit = fixtures["exhibits"][exhibit_id]
        if exhibit_id not in replays:
            replays[exhibit_id] = replay_page(artifact[exhibit_id], tuple(exhibit["pixels"]))
        rows.append(score_cell(cell, exhibit, captures.get(exhibit_id), replays[exhibit_id]))
    scalar = [r for r in rows if r["kind"] == "scalar"]
    held = [r for r in scalar if r["recorded_agreement"] == "held"]
    summary = {"scalar_cells": len(scalar),
               "current_accepted": sum(r["replayed_agreement"] == "accepted" for r in scalar),
               "docling_amounts_read": sum(r["docling_amount_read_correctly"] for r in scalar),
               "held_amounts_read": sum(r["docling_amount_read_correctly"] for r in held),
               "held_cells": len(held),
               "additional_verified": sum(r["replayed_agreement"] != "accepted" and r["full_verification"]["verified"] for r in scalar),
               "combined": sum(r["verified_by_either"] for r in scalar),
               "replay_differs_from_recorded": [r["id"] for r in scalar if r["replayed_agreement"] != r["recorded_agreement"]]}
    report = {"summary": summary, "cells": rows, "range_controls": [r for r in rows if r["kind"] != "scalar"]}
    if truth is not None:
        report["page_level_diagnostic"] = page_level(captures, artifact, truth, fixtures)
    return report


def corroborating_texts(cells: list[dict], mode: str = "body") -> list[str]:
    """The Docling cell texts allowed to corroborate a DeepSeek reading. The recorded evaluation says only "Docling's
    located table cells". The main figure counts every body cell (header cells excluded); `scalar_body` (only cells
    holding exactly one figure, so a merged cell never corroborates) and `all` (headers too) are reported beside it. The
    original definition is not recorded, and none of the three gives the recorded 1,004 exactly."""
    if mode == "all":
        return [c["text"] for c in cells]
    body = [c["text"] for c in cells if not c["is_header"]]
    return body if mode == "body" else [t for t in body if len(figures(t)) == 1]


def page_level(captures: dict, artifact: dict, truth: dict, fixtures: dict | None = None) -> dict:
    """Page-level diagnostic over every captured page (not cell correctness)."""
    totals = {mode: Counter() for mode in ("body", "scalar_body", "all")}
    per_page = {}
    for page_id, capture in captures.items():
        if page_id not in truth:
            continue
        replay = replay_page(artifact[page_id], (capture["page_size"]["width"], capture["page_size"]["height"]))
        per_page[page_id] = {mode: page_diagnostic(replay, truth[page_id]["text"], corroborating_texts(capture["cells"], mode)) for mode in totals}
        for mode in totals:
            totals[mode].update(per_page[page_id][mode])
    main = dict(totals["body"])
    return {"pages": len(per_page), **main, "variants": {mode: {"with_docling_matched": t["with_docling_matched"], "with_docling_unmatched": t["with_docling_unmatched"]}
                                                          for mode, t in totals.items()}, "per_page": per_page}


def reproduction_table(summary: dict, page: dict | None) -> list[dict]:
    rows = [("current verification accepted (of 24)", RECORDED["current_accepted"], summary["current_accepted"]),
            ("Docling amounts read at known positions (of 24)", RECORDED["docling_amounts_read"], summary["docling_amounts_read"]),
            ("held amounts Docling read (of 6)", RECORDED["held_amounts_read"], summary["held_amounts_read"]),
            ("additional fully verified with Docling", RECORDED["additional_verified"], summary["additional_verified"]),
            ("combined verified (of 24)", RECORDED["combined"], summary["combined"])]
    if page:
        rows += [("page-level diagnostic: agreed tokens", RECORDED["page_agreed"], page.get("agreed_matched")),
                 ("page-level diagnostic: agreed tokens with Docling's cells", RECORDED["page_with_docling"], page.get("with_docling_matched")),
                 ("page-level diagnostic: printed tokens", RECORDED["page_truth"], page.get("truth")),
                 ("page-level diagnostic: unmatched readings", RECORDED["page_unmatched"], page.get("with_docling_unmatched"))]
    return [{"measure": m, "recorded": a, "reproduced": b, "match": a == b} for m, a, b in rows]


# -- capture (needs the Docling virtualenv) ----------------------------------------------------------------------------
def capture(page_ids: list[str], paths: dict[str, Path], python: str, cache: Path, wall_seconds: float = 900) -> dict:
    """Runs the pinned adapter on each image, one at a time, and returns every page's result as plain data."""
    from dataclasses import asdict

    from ..readers.docling import DoclingAdapter, DoclingFailure, DoclingLimits, DoclingRequest
    from ..readers.docling.cache import ResultCache

    adapter = DoclingAdapter(limits=DoclingLimits(wall_seconds=wall_seconds), python=python, cache=ResultCache(cache))
    out = {}
    for page_id in page_ids:
        started = time.monotonic()
        result = adapter.read(DoclingRequest(paths[page_id].read_bytes(), "image", paths[page_id].name))
        if isinstance(result, DoclingFailure):
            raise SystemExit(f"{page_id}: {result.reason}: {result.detail}")
        data = asdict(result)
        data["execution"]["end_to_end_seconds"] = round(time.monotonic() - started, 3)
        out[page_id] = data
        print(f"{page_id}: {data['execution']['end_to_end_seconds']} s, {len(result.cells)} cells, cached={result.execution.cached}", flush=True)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("fetch", "capture", "score"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--sources", default=str(Path.home() / "quotiva-local" / "sources"))
        cmd.add_argument("--all-pages", action="store_true", help="the 13 pages of the page-level diagnostic, not only the six exhibits")
        if name == "capture":
            cmd.add_argument("--python", required=True)
            cmd.add_argument("--cache", default=str(Path.home() / "quotiva-local" / "docling-runs" / "cache"))
            cmd.add_argument("--out", required=True)
        if name == "score":
            cmd.add_argument("--artifact", required=True)
            cmd.add_argument("--captures", required=True)
            cmd.add_argument("--out")
    args = parser.parse_args(argv)
    fixtures = load_fixtures()
    ids = PAGE_LEVEL_IDS if args.all_pages else list(fixtures["exhibits"])
    sources = Path(args.sources)
    if args.command == "fetch":
        paths = fetch(ids, sources)
        print(json.dumps({i: str(p) for i, p in paths.items()}, indent=1))
    elif args.command == "capture":
        paths = fetch(ids, sources)
        Path(args.out).write_text(json.dumps(capture(ids, paths, args.python, Path(args.cache))))
    else:
        artifact = load_artifact(Path(args.artifact))
        captures = json.loads(Path(args.captures).read_text())
        truth = json.loads((Path(__file__).resolve().parents[2] / "evals" / "ocr_truth.json").read_text())
        report = score(fixtures, captures, artifact, truth if args.all_pages or len(captures) > len(fixtures["exhibits"]) else None)
        report["reproduction"] = reproduction_table(report["summary"], report.get("page_level_diagnostic"))
        text = json.dumps(report, indent=1, ensure_ascii=False)
        Path(args.out).write_text(text) if args.out else print(text)
        for row in report["reproduction"]:
            print(f"{row['measure']:62} recorded {row['recorded']!s:>6}  reproduced {row['reproduced']!s:>6}  {'ok' if row['match'] else 'DIFFERS'}", file=sys.stderr)
    return 0


PAGE_LEVEL_IDS = ["ABEV-004", "ABEV-007", "ASML-presentation015", "ASX-image009", "ASX-image015", "BBD-003", "BBD-007", "F-2026002",
                  "NMR-g08p11", "RIO-results024", "TSM-presentatione004", "VALE-014", "WFC-pres007"]

if __name__ == "__main__":
    raise SystemExit(main())
