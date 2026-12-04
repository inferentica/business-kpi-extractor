"""The same pinned Docling workload on any compute provider (Phase 2, P2-X3 and P2-X4): experimental, never a gate.

    python -m kpi_extractor.evals.docling_benchmark run --python <docling python> --artifacts <models dir> --sources <source cache> \\
        --images cells|pages --out result.json
    python -m kpi_extractor.evals.docling_benchmark compare a.json b.json
    python -m kpi_extractor.evals.docling_benchmark report --run mac=a.json --run linux=b.json --pair mac:linux --out results.json

`run` starts one worker process (readers/docling/worker.py) that loads the models once and converts every image twice:
the first pass is cold (process start, imports, model load and first inference are all in it), the second is warm. A
provider runs the same worker on its own hardware and hands back the same JSON; this module holds no provider code.
`compare` answers whether two providers returned the same evidence: the same cells, text, labels and structure, and
how far boxes differ. `report` writes the committed summary (evals/docling_benchmark.results.json): each run without its evidence,
and for each pair the classes of difference defined in `classify_differences`. The Modal provider is modal_docling.py. Output is
one JSON a provider can produce and another can read. The models folder (`--artifacts` or DOCLING_ARTIFACTS) and the public-source
cache (`--sources` or QUOTIVA_SOURCES) are named by the caller; this module assumes neither.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from ..readers.docling.config import DoclingConfig, default_config
from ..readers.docling.structure import parse_cells
from .docling_cells import PAGE_LEVEL_IDS, fetch, load_fixtures

CELL_IDS = list(load_fixtures()["exhibits"])


def build_job(paths: dict[str, Path], out_dir: Path, artifacts: Path, config: DoclingConfig, passes: int = 2, device: str | None = None) -> dict:
    items = [{"input": str(path), "output": str(out_dir / f"{name}.json"), "media": "image", "pages": [1]} for name, path in paths.items()]
    return {"batch": items, "passes": passes, "preload": True, "summary": str(out_dir / "summary.json"), "artifacts_path": str(artifacts),
            "config": {**config.settings(), "device": device or config.device}}


def semantic_cells(output: dict) -> list[dict]:
    """One image's evidence as provider-independent data: every cell's text, span, labels and header levels, and its box."""
    cells, _texts, size = parse_cells(output["document"], image_size=tuple(output["image_size"]))
    return [{"table": c.table_index, "span": [c.row_start, c.row_end, c.col_start, c.col_end], "text": c.text, "row_label": c.row_label,
             "section": list(c.section), "column_header": list(c.column_header), "bbox": list(c.bbox)} for c in cells]


def run_local(python: str, paths: dict[str, Path], artifacts: Path, config: DoclingConfig, wall_seconds: float = 1800, device: str | None = None) -> dict:
    with tempfile.TemporaryDirectory(prefix="docling-bench-") as folder:
        out_dir = Path(folder)
        job = build_job(paths, out_dir, artifacts, config, device=device)
        (out_dir / "job.json").write_text(json.dumps(job))
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2]), "HF_HUB_OFFLINE": "1", "TOKENIZERS_PARALLELISM": "false"}
        started = time.monotonic()
        done = subprocess.run([python, "-m", "kpi_extractor.readers.docling.worker", str(out_dir / "job.json")], env=env, cwd=folder,
                              capture_output=True, text=True, timeout=wall_seconds)
        wall = time.monotonic() - started
        if done.returncode != 0:
            raise SystemExit(f"worker failed ({done.returncode}): {done.stderr[-800:]}")
        summary = json.loads((out_dir / "summary.json").read_text())
        outputs = {name: json.loads((out_dir / f"{name}.json").read_text()) for name in paths}
    return assemble(summary, outputs, wall, provider_info(python, config, summary))


def provider_info(python: str, config: DoclingConfig, summary: dict) -> dict:
    return {"platform": platform.platform(), "machine": platform.machine(), "python": sys.version.split()[0],
            "cpu_count": os.cpu_count(), "num_threads": config.num_threads, "device_requested": summary.get("device_requested"),
            "devices": summary.get("devices"), "docling_version": summary.get("docling_version"), "config_fingerprint": config.fingerprint()}


def assemble(summary: dict, outputs: dict[str, dict], wall: float, provider: dict) -> dict:
    items = summary["items"]
    first = [i for i in items if i["pass"] == 0]
    warm = [i for i in items if i["pass"] == 1]
    names = list(outputs)
    per_image = {names[n]: {"cold_seconds": first[n]["convert_seconds"], "warm_seconds": warm[n]["convert_seconds"] if n < len(warm) else None,
                            "cells": len(semantic_cells(outputs[names[n]])) } for n in range(len(names))}
    warm_times = [i["convert_seconds"] for i in warm]
    return {"provider": provider, "workload": {"images": names, "passes": 2, "images_count": len(names)},
            "timing": {"process_total_seconds": round(wall, 2), "setup_seconds": summary.get("setup_seconds"), "model_load_seconds": summary.get("model_load_seconds"),
                       "cold_pass_seconds": round(sum(i["convert_seconds"] for i in first), 2), "warm_pass_seconds": round(sum(warm_times), 2),
                       "warm_median_per_image": round(statistics.median(warm_times), 2) if warm_times else None,
                       "warm_throughput_images_per_min": round(60 * len(warm_times) / sum(warm_times), 2) if warm_times else None},
            "peak_rss_bytes": summary.get("peak_rss_bytes"), "gpu": {"stages": (summary.get("devices") or {}).get("stages"),
                                                                       "cuda_peak_bytes": (summary.get("devices") or {}).get("cuda_peak_bytes"),
                                                                       "cuda_device": (summary.get("devices") or {}).get("cuda_device")},
            "per_image": per_image, "evidence": {name: semantic_cells(outputs[name]) for name in names}}


def compare(a: dict, b: dict, tolerance_px: float = 2.0) -> dict:
    """Whether two runs returned the same evidence (P2-X4): per image, identical cell structure and text, and the largest
    box difference. Boxes can differ by rounding between hardware; text and structure may not."""
    result = {"images": 0, "identical_text_and_structure": 0, "identical_within_tolerance": 0, "max_bbox_diff_px": 0.0, "differences": []}
    for name in sorted(set(a["evidence"]) & set(b["evidence"])):
        result["images"] += 1
        left = {(c["table"], tuple(c["span"])): c for c in a["evidence"][name]}
        right = {(c["table"], tuple(c["span"])): c for c in b["evidence"][name]}
        same = set(left) == set(right)
        worst = 0.0
        diffs = []
        for key in set(left) | set(right):
            x, y = left.get(key), right.get(key)
            if not x or not y:
                diffs.append({"cell": list(key), "reason": "present in only one run"})
                continue
            diff = max(abs(p - q) for p, q in zip(x["bbox"], y["bbox"]))
            worst = max(worst, diff)
            for field in ("text", "row_label", "section", "column_header"):
                if x[field] != y[field]:
                    diffs.append({"cell": list(key), "field": field, "a": x[field], "b": y[field]})
        result["max_bbox_diff_px"] = max(result["max_bbox_diff_px"], round(worst, 2))
        result["identical_text_and_structure"] += int(same and not diffs)
        result["identical_within_tolerance"] += int(same and not diffs and worst <= tolerance_px)
        result["differences"] += [{"image": name, **d} for d in diffs]
    return result


def classify_differences(a: dict, b: dict, tolerance_px: float = 2.0) -> dict:
    """The classes of difference between two providers' evidence, over every cell of every image both ran. A cell is keyed by its
    table and span, so an image's cells are the same set only if the layout and table structure came out alike.
      structure    cells present in one run only: any is a difference (tolerance 0)
      text         the cell's own printed text differs: any is a difference (tolerance 0)
      context      row label, section or column header differs while the cell's text does not: a header cell read differently is
                   inherited by every cell below it, so one header misread makes many context cells (tolerance 0)
      coordinates  the largest box edge difference, in original image pixels: up to `tolerance_px` is the same evidence
    `differing_cells` counts the cells with a text or context difference (the broader comparison); `text_cells` only the first."""
    out = {"images": 0, "cells": 0, "structure": [], "text": [], "context_cells": 0, "context_headers": set(), "coordinates": {"cells_off": 0, "over_1px": 0, "over_tolerance": 0, "max_px": 0.0}}
    differing = set()
    for name in sorted(set(a["evidence"]) & set(b["evidence"])):
        out["images"] += 1
        left = {(c["table"], tuple(c["span"])): c for c in a["evidence"][name]}
        right = {(c["table"], tuple(c["span"])): c for c in b["evidence"][name]}
        out["cells"] += len(set(left) | set(right))
        out["structure"] += [{"image": name, "cell": list(k[1]), "only_in": "a" if k in left else "b"} for k in sorted(set(left) ^ set(right))]
        for key in sorted(set(left) & set(right)):
            x, y = left[key], right[key]
            if x["text"] != y["text"]:
                out["text"].append({"image": name, "cell": [key[0], list(key[1])], "a": x["text"], "b": y["text"]})
                differing.add((name, key))
            elif any(x[f] != y[f] for f in ("row_label", "section", "column_header")):
                out["context_cells"] += 1
                out["context_headers"].add((name, tuple(x["column_header"]), tuple(y["column_header"])))
                differing.add((name, key))
            gap = max(abs(p - q) for p, q in zip(x["bbox"], y["bbox"]))
            out["coordinates"]["cells_off"] += gap > 0
            out["coordinates"]["over_1px"] += gap > 1
            out["coordinates"]["over_tolerance"] += gap > tolerance_px
            out["coordinates"]["max_px"] = max(out["coordinates"]["max_px"], round(gap, 2))
    out["context_headers"] = [{"image": n, "a": list(x), "b": list(y)} for n, x, y in sorted(out["context_headers"])]
    return {**out, "differing_cells": len(differing), "text_cells": len(out["text"]), "tolerance_px": tolerance_px}


def report(runs: dict[str, dict], pairs: list[tuple[str, str]]) -> dict:
    """The committed summary: each run without its evidence, and `classify_differences` for each named pair."""
    slim = {name: {k: v for k, v in run.items() if k != "evidence"} for name, run in runs.items()}
    return {"runs": slim, "consistency": {f"{a} vs {b}": classify_differences(runs[a], runs[b]) for a, b in pairs}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--python", required=True)
    run.add_argument("--images", choices=("cells", "pages"), default="cells")
    run.add_argument("--artifacts", default=os.environ.get("DOCLING_ARTIFACTS"), help="folder of the pinned models (or DOCLING_ARTIFACTS)")
    run.add_argument("--sources", default=os.environ.get("QUOTIVA_SOURCES"), help="public-source cache (or QUOTIVA_SOURCES)")
    run.add_argument("--device")
    run.add_argument("--out", required=True)
    cmp_ = sub.add_parser("compare")
    cmp_.add_argument("a")
    cmp_.add_argument("b")
    rep = sub.add_parser("report")
    rep.add_argument("--run", action="append", required=True, metavar="NAME=PATH")
    rep.add_argument("--pair", action="append", default=[], metavar="A:B")
    rep.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    if args.command == "report":
        runs = {name: json.loads(Path(path).read_text()) for name, path in (item.split("=", 1) for item in args.run)}
        Path(args.out).write_text(json.dumps(report(runs, [tuple(p.split(":", 1)) for p in args.pair]), indent=1))
        return 0
    if args.command == "run":
        if not args.artifacts or not args.sources:
            parser.error("run needs --artifacts and --sources (or DOCLING_ARTIFACTS and QUOTIVA_SOURCES)")
        ids = CELL_IDS if args.images == "cells" else PAGE_LEVEL_IDS
        paths = fetch(ids, Path(args.sources))
        result = run_local(args.python, paths, Path(args.artifacts), default_config(), device=args.device)
        Path(args.out).write_text(json.dumps(result))
        print(json.dumps({k: result[k] for k in ("provider", "timing", "peak_rss_bytes", "gpu")}, indent=1))
    else:
        print(json.dumps(compare(json.loads(Path(args.a).read_text()), json.loads(Path(args.b).read_text())), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
