"""The bounded, optional Docling adapter: captured public bytes in, candidate cells (or a failure) out.

One call runs Docling in a separate worker process, so the wall-time bound is enforceable (the process is killed), the
model memory is freed afterwards, and nothing of Docling is imported into the caller. The adapter never publishes,
writes data or judges figures; a timeout, an unavailable model, malformed output or an unreadable page returns a
`DoclingFailure` and leaves the original reader's result where it was. It holds no compute-provider code: the worker
runs wherever the interpreter given to it runs.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from ...evidence import sha256_hex
from .cache import ResultCache, cache_key
from .config import DoclingConfig, DoclingLimits, default_config
from .structure import MalformedOutput, parse_cells
from .types import DoclingFailure, DoclingPage, DoclingRequest, ExecutionInfo

DEFAULT_MODELS_DIR = Path(os.environ.get("DOCLING_MODELS_DIR") or Path.home() / ".cache" / "kpi-extractor" / "docling" / "models")
_REQUEST_MEDIA = ("image", "pdf")


def _models_dir() -> Path:
    return Path(os.environ.get("KPI_DOCLING_MODELS") or DEFAULT_MODELS_DIR)


class DoclingAdapter:
    def __init__(self, config: DoclingConfig | None = None, limits: DoclingLimits | None = None, *,
                 python: str | None = None, artifacts_path: Path | str | None = None, cache: ResultCache | None = None,
                 runner=None):
        self.config = config or default_config()
        self.limits = limits or DoclingLimits()
        self.python = python or os.environ.get("KPI_DOCLING_PYTHON") or sys.executable
        self.artifacts_path = Path(artifacts_path) if artifacts_path else _models_dir()
        self.cache = cache if cache is not None else ResultCache()
        self._runner = runner or self._run_worker              # tests give a fake; a runner returns (raw output dict | failure)
        self._slots = threading.BoundedSemaphore(max(1, self.limits.max_concurrency))

    def read(self, request: DoclingRequest) -> DoclingPage | DoclingFailure:
        started = time.monotonic()
        problem = self._request_problem(request)
        if problem:
            return DoclingFailure("limit" if "limit" in problem else "unreadable", problem)
        config = self.config.for_pdf() if request.media == "pdf" and self.config.ocr != "off" else self.config
        digest = sha256_hex(request.source)
        key = cache_key(digest, request.pages, config, request.crop)
        raw, cached = self.cache.get(key), True
        if raw is None:
            raw, cached = self._attempts(request, config), False
            if isinstance(raw, DoclingFailure):
                return raw
        try:
            page = self._page(request, config, digest, raw, cached, time.monotonic() - started)
        except (MalformedOutput, KeyError, TypeError, ValueError) as error:
            return DoclingFailure("malformed", f"{type(error).__name__}: {error}"[:300], time.monotonic() - started)
        if not cached:
            self.cache.put(key, {"output": raw["output"], "meta": raw["meta"], "worker_wall_seconds": raw["wall_seconds"]})
        return page

    # -- bounds ---------------------------------------------------------------------------------------------------
    def _request_problem(self, request: DoclingRequest) -> str | None:
        if request.media not in _REQUEST_MEDIA:
            return f"media {request.media!r} is not image or pdf"
        if not request.source:
            return "the source has no bytes"
        if not request.pages or len(set(request.pages)) > self.limits.max_pages or any(p < 1 for p in request.pages):
            return f"{len(set(request.pages))} pages asked, limit {self.limits.max_pages} (pages are one-based)"
        if request.media == "image" and request.pages != (1,):
            return "an image has one page"
        if request.crop and not request.page_size:
            return "a crop needs the original page size"
        return None

    def _attempts(self, request: DoclingRequest, config: DoclingConfig) -> dict | DoclingFailure:
        outcome: dict | DoclingFailure = DoclingFailure("unavailable", "no attempt made")
        for _attempt in range(1 + max(0, self.limits.retries)):
            with self._slots:
                outcome = self._runner(request, config, self.limits)
            if not isinstance(outcome, DoclingFailure):
                return outcome
        return outcome

    def _run_worker(self, request: DoclingRequest, config: DoclingConfig, limits: DoclingLimits) -> dict | DoclingFailure:
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="docling-job-") as folder:
            suffix = ".pdf" if request.media == "pdf" else Path(request.document).suffix or ".png"
            source, output, job = Path(folder, f"source{suffix}"), Path(folder, "out.json"), Path(folder, "job.json")
            source.write_bytes(request.source)
            job.write_text(json.dumps({"input": str(source), "output": str(output), "media": request.media, "pages": list(request.pages),
                                       "config": {**config.settings(), "device": config.device}, "artifacts_path": str(self.artifacts_path)}))
            env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[3]), "HF_HUB_OFFLINE": "1",
                   "TOKENIZERS_PARALLELISM": "false"}
            try:
                done = subprocess.run([self.python, "-m", "kpi_extractor.readers.docling.worker", str(job)], env=env, cwd=folder,
                                      capture_output=True, text=True, timeout=limits.wall_seconds)
            except subprocess.TimeoutExpired:
                return DoclingFailure("timeout", f"no result within {limits.wall_seconds:g} s", time.monotonic() - started)
            except OSError as error:
                return DoclingFailure("unavailable", f"the interpreter could not start: {error}", time.monotonic() - started)
            wall = time.monotonic() - started
            if done.returncode == 3:
                return DoclingFailure("unavailable", (done.stderr or "").strip()[:300] or "model or library unavailable", wall)
            if done.returncode != 0 or not output.exists():
                return DoclingFailure("unreadable", f"worker exit {done.returncode}: {(done.stderr or '').strip()[-300:]}", wall)
            try:
                data = json.loads(output.read_text())
                summary = json.loads(Path(str(output) + ".summary").read_text())
            except (ValueError, OSError) as error:
                return DoclingFailure("malformed", f"worker output is not JSON: {error}", wall)
        meta = {**data.get("meta", {}), "peak_rss_bytes": summary.get("peak_rss_bytes"), "devices": summary.get("devices"),
                "setup_seconds": summary.get("setup_seconds"), "model_load_seconds": summary.get("model_load_seconds")}
        return {"output": {"document": data["document"], "image_size": data.get("image_size")}, "meta": meta, "wall_seconds": wall}

    # -- result ---------------------------------------------------------------------------------------------------
    def _page(self, request: DoclingRequest, config: DoclingConfig, digest: str, raw: dict, cached: bool, elapsed: float) -> DoclingPage:
        output, meta = raw["output"], raw.get("meta") or {}
        size = tuple(output["image_size"]) if output.get("image_size") else None
        cells, texts, page_size = parse_cells(output["document"], image_size=size, page_numbers=request.pages if request.media == "pdf" else None,
                                              crop=request.crop, pdf=request.media == "pdf")
        if request.page_size:
            page_size = dict(request.page_size)
        wall = float(raw.get("wall_seconds", raw.get("worker_wall_seconds", 0.0))) if not cached else elapsed
        devices = meta.get("devices") or {}
        info = ExecutionInfo(wall_seconds=round(wall, 3), pages=len(set(request.pages)), peak_rss_bytes=meta.get("peak_rss_bytes"),
                             docling_version=str(meta.get("docling_version") or config.docling_version),
                             device=str(meta.get("device_requested") or config.device), cached=cached,
                             timings=meta.get("timings") or {}, gpu_ops=dict(devices))
        return DoclingPage(space="pdf_points" if request.media == "pdf" else "image_pixels", origin="top_left", page_size=page_size,
                           page=request.pages[0] if request.media == "pdf" else None,
                           image=None if request.media == "pdf" else request.document, document=request.document,
                           document_sha256=digest, config_fingerprint=config.fingerprint(), models=config.models,
                           cells=tuple(cells), execution=info, crop=request.crop, layout_text=tuple(texts))
