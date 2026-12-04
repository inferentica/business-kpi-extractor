"""The one process that imports Docling: run by the adapter as `python -m kpi_extractor.readers.docling.worker`.

Reads a job (JSON path) with the source file, the pinned settings and the local model cache, converts the pages asked
for and writes Docling's exported document plus run measurements to the job's output path. Exit code 0 is a
conversion; 3 means a model or the library is unavailable; any other failure is the process dying (the adapter reads
that as a failure and leaves the caller's reader result alone). No network use: models come from the local cache.
"""
from __future__ import annotations

import json
import os
import resource
import sys
import time
from pathlib import Path

from .config import DoclingConfig
from .models_check import model_problems

UNAVAILABLE = 3


def _config(settings: dict) -> DoclingConfig:
    from ...evidence import ModelRef

    return DoclingConfig(docling_version=settings["docling_version"], table_mode=settings["table_mode"],
                         table_cell_matching=settings["table_cell_matching"], num_threads=settings["num_threads"],
                         ocr=settings["ocr"], ocr_lang=tuple(settings["ocr_lang"]), full_page_ocr=settings["full_page_ocr"],
                         models=tuple(ModelRef(m["name"], m["revision"], m["role"]) for m in settings["models"]),
                         device=settings.get("device", "cpu"))


def _peak_rss_bytes() -> int:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(peak if sys.platform == "darwin" else peak * 1024)


_STAGES = {"transformers": "layout", "docling_ibm_models": "table_structure", "rapidocr": "ocr", "docling": "other"}


def _device_report() -> dict:
    """Where the torch modules the run loaded live, counted per stage and device, to show which stages used an
    accelerator ({"layout": {"cpu": 12}, "ocr": {"cpu": 30}}), and the accelerator's peak memory when there is one."""
    try:
        import gc

        import torch
    except ImportError:
        return {}
    stages: dict[str, dict[str, int]] = {}
    for obj in gc.get_objects():
        try:
            stage = _STAGES.get(type(obj).__module__.split(".")[0])
            if stage and isinstance(obj, torch.nn.Module):
                params = next(obj.parameters(), None)
                if params is not None:
                    counts = stages.setdefault(stage, {})
                    counts[str(params.device)] = counts.get(str(params.device), 0) + 1
        except Exception:  # noqa: BLE001 - a measurement, never a reason to fail the run
            continue
    report: dict = {"stages": stages, "cuda_available": bool(torch.cuda.is_available())}
    if torch.cuda.is_available():
        report["cuda_peak_bytes"] = int(torch.cuda.max_memory_allocated())
        report["cuda_device"] = torch.cuda.get_device_name(0)
    return report


def run(job: dict) -> int:
    started = time.monotonic()
    config = _config(job["config"])
    artifacts = Path(job["artifacts_path"])
    problems = model_problems(artifacts, config)
    if problems:
        print("unavailable: " + "; ".join(problems), file=sys.stderr)
        return UNAVAILABLE
    try:
        import importlib.metadata as metadata

        from docling.datamodel.accelerator_options import AcceleratorOptions
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import (PdfPipelineOptions, RapidOcrOptions, TableFormerMode,
                                                         TableStructureOptions)
        from docling.document_converter import DocumentConverter, ImageFormatOption, PdfFormatOption
    except ImportError as error:
        print(f"unavailable: {error}", file=sys.stderr)
        return UNAVAILABLE
    version = metadata.version("docling")
    if version != config.docling_version:
        print(f"unavailable: docling {version} installed, {config.docling_version} pinned", file=sys.stderr)
        return UNAVAILABLE
    ocr = config.ocr != "off"
    options = PdfPipelineOptions(
        artifacts_path=str(artifacts), do_ocr=ocr, do_table_structure=True,
        table_structure_options=TableStructureOptions(do_cell_matching=config.table_cell_matching, mode=TableFormerMode(config.table_mode)),
        accelerator_options=AcceleratorOptions(num_threads=config.num_threads, device=config.device))
    if ocr:
        options.ocr_options = RapidOcrOptions(backend="torch", lang=list(config.ocr_lang), force_full_page_ocr=config.full_page_ocr)
    converter = DocumentConverter(format_options={InputFormat.IMAGE: ImageFormatOption(pipeline_options=options),
                                                  InputFormat.PDF: PdfFormatOption(pipeline_options=options)})
    items = job.get("batch") or [{k: job[k] for k in ("input", "output", "media", "pages") if k in job}]
    loading = time.monotonic()
    if job.get("preload"):                       # a benchmark asks for model loading apart from the first inference
        converter.initialize_pipeline(InputFormat.PDF if items[0]["media"] == "pdf" else InputFormat.IMAGE)
    loaded = time.monotonic()
    done = []
    for pass_no, item in [(n, i) for n in range(max(1, int(job.get("passes") or 1))) for i in items]:
        began = time.monotonic()
        pages = item.get("pages") or [1]
        kwargs = {"page_range": (min(pages), max(pages))} if item["media"] == "pdf" else {}
        result = converter.convert(item["input"], **kwargs)
        seconds = time.monotonic() - began
        image_size = None
        if item["media"] == "image":
            from PIL import Image

            with Image.open(item["input"]) as picture:
                image_size = list(picture.size)
        timings = {name: round(sum(entry.times), 3) for name, entry in (result.timings or {}).items()}
        Path(item["output"]).write_text(json.dumps({"document": result.document.export_to_dict(), "image_size": image_size,
                                                    "meta": {"docling_version": version, "convert_seconds": round(seconds, 3), "timings": timings,
                                                             "peak_rss_bytes": _peak_rss_bytes(), "device_requested": config.device}}))
        done.append({"input": item["input"], "pass": pass_no, "convert_seconds": round(seconds, 3), "peak_rss_bytes": _peak_rss_bytes()})
    Path(job.get("summary") or items[0]["output"] + ".summary").write_text(json.dumps({
        "docling_version": version, "setup_seconds": round(loading - started, 3), "model_load_seconds": round(loaded - loading, 3),
        "items": done, "peak_rss_bytes": _peak_rss_bytes(), "devices": _device_report(), "device_requested": config.device, "pid": os.getpid()}))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    return run(json.loads(Path(args[0]).read_text()))


if __name__ == "__main__":
    raise SystemExit(main())
