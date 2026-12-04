"""The Docling benchmark on Modal: an ephemeral `modal run`, never a deployed app (decision D-8, hybrid compute).

    MODAL_ENVIRONMENT=<environment> modal run kpi_extractor/evals/modal_docling.py --images pages --out result.json
    DOCLING_GPU=T4 MODAL_ENVIRONMENT=<environment> modal run kpi_extractor/evals/modal_docling.py --images pages --out result-t4.json

It runs the repository's own worker (`readers/docling/worker.py`) in a container and hands back the JSON that
`docling_benchmark` assembles locally on any provider; there is no reader logic here. The Modal workspace and environment
come from the caller's Modal profile and `MODAL_ENVIRONMENT`; neither is named in this repository.

What leaves the machine: public SEC exhibit images (read from the local source cache, `--sources` or `QUOTIVA_SOURCES`) and
exactly the files in SHIPPED_FILES plus the pinned requirements lock (`evals/docling_requirements.lock`). No volumes, no secrets,
no private data, nothing is deployed. The pins: Python 3.12, `docling==2.155.0`, `rapidocr==3.10.0`, every dependency
constrained by the lock; the model files are downloaded at image build and the worker refuses any file whose SHA-256 is not
the one pinned in `readers/docling/config.py` (`evals/docling_models.lock.json`). Limits: one container, 4 CPU cores, 16 GiB,
30 minutes for the function, 25 for the worker, no retries. Cost: CPU about USD 0.0473 per core-hour, a T4 about USD 0.54 an hour
(the 13-image pass took 29 s warm on a T4).

Nothing at module level imports the repository's own modules: Modal imports this file inside the container, where only the shipped
files exist. tests/evals/test_modal_docling.py reads the constants below without importing `modal`."""
from __future__ import annotations

import json
import os
import platform
import subprocess
import tempfile
import time
from pathlib import Path

import modal

REPO = Path(__file__).resolve().parents[2]
GPU = os.environ.get("DOCLING_GPU") or None          # "T4", "L4" or unset (CPU)
KIND = "gpu" if GPU else "cpu"
PYTHON = "3.12"
DOCLING = "docling==2.155.0"
RAPIDOCR = "rapidocr==3.10.0"
FUNCTION_TIMEOUT = 1800
WORKER_TIMEOUT = 1500
CPU_CORES = 4
MEMORY_MIB = 16384
# The only repository files that leave the machine (tests/evals/test_modal_docling.py proves they are the worker's complete import
# closure and import nothing else of the repository).
SHIPPED_FILES = (
    "kpi_extractor/__init__.py",
    "kpi_extractor/evidence/__init__.py", "kpi_extractor/evidence/envelope.py", "kpi_extractor/evidence/fingerprint.py",
    "kpi_extractor/evidence/locators.py", "kpi_extractor/evidence/problems.py",
    "kpi_extractor/readers/__init__.py",
    "kpi_extractor/readers/docling/__init__.py", "kpi_extractor/readers/docling/adapter.py", "kpi_extractor/readers/docling/cache.py",
    "kpi_extractor/readers/docling/config.py", "kpi_extractor/readers/docling/evidence.py", "kpi_extractor/readers/docling/models_check.py",
    "kpi_extractor/readers/docling/structure.py", "kpi_extractor/readers/docling/types.py", "kpi_extractor/readers/docling/worker.py",
)
LOCK = "evals/docling_requirements.lock"

app = modal.App(f"docling-bench-{KIND}")
image = (modal.Image.debian_slim(python_version=PYTHON)
         .apt_install("libgl1", "libglib2.0-0")
         .add_local_file(str(REPO / LOCK), "/lock.txt", copy=True)
         .uv_pip_install(DOCLING, RAPIDOCR, extra_options="-c /lock.txt --index-strategy unsafe-best-match",
                         **({} if GPU else {"extra_index_url": "https://download.pytorch.org/whl/cpu"}))
         .run_commands("docling-tools models download layout tableformer rapidocr -o /models"))
for _file in SHIPPED_FILES:
    image = image.add_local_file(str(REPO / _file), f"/app/{_file}")


@app.function(image=image, cpu=CPU_CORES, memory=MEMORY_MIB, timeout=FUNCTION_TIMEOUT, max_containers=1, retries=0, gpu=GPU)
def bench(files: dict, passes: int, device: str) -> dict:
    """Converts every image `passes` times in one worker process; returns its summary, outputs and where it ran."""
    import importlib.metadata as metadata
    import sys
    started = time.monotonic()
    sys.path.insert(0, "/app")
    from kpi_extractor.readers.docling.config import default_config
    config = default_config()
    out = Path(tempfile.mkdtemp())
    items = []
    for name, data in files.items():
        (out / name).write_bytes(data)
        items.append({"input": str(out / name), "output": str(out / f"{name}.json"), "media": "image", "pages": [1]})
    job = {"batch": items, "passes": passes, "preload": True, "summary": str(out / "summary.json"), "artifacts_path": "/models",
           "config": {**config.settings(), "device": device}}
    (out / "job.json").write_text(json.dumps(job))
    env = {**os.environ, "PYTHONPATH": "/app", "HF_HUB_OFFLINE": "1", "TOKENIZERS_PARALLELISM": "false"}
    worker_started = time.monotonic()
    done = subprocess.run(["python", "-m", "kpi_extractor.readers.docling.worker", str(out / "job.json")], env=env, cwd=str(out),
                          capture_output=True, text=True, timeout=WORKER_TIMEOUT)
    wall = time.monotonic() - worker_started
    if done.returncode != 0:
        return {"error": done.stderr[-1500:], "rc": done.returncode}
    os_release = dict(line.split("=", 1) for line in Path("/etc/os-release").read_text().splitlines() if "=" in line)
    machine = {"os": os_release.get("PRETTY_NAME", "").strip('"'), "kernel": platform.release(), "machine": platform.machine(),
               "python": platform.python_version(), "cores_requested": CPU_CORES, "memory_mib_requested": MEMORY_MIB,
               "host_nproc": os.cpu_count(),       # the host's, not the container's
               "cpu_model": next((l.split(":", 1)[1].strip() for l in open("/proc/cpuinfo") if l.startswith("model name")), None),
               "packages": {p: metadata.version(p) for p in ("torch", "docling", "docling-ibm-models", "rapidocr", "numpy", "pillow", "transformers")}}
    if GPU:
        smi = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"], capture_output=True, text=True)
        machine["nvidia_smi"] = smi.stdout.strip()
    return {"summary": json.loads((out / "summary.json").read_text()),
            "outputs": {n: json.loads((out / f"{n}.json").read_text()) for n in files},
            "wall": wall, "in_container_total": time.monotonic() - started, "machine": machine}


@app.local_entrypoint()
def main(images: str = "cells", passes: int = 2, out: str = "result.json", sources: str = "", only: str = ""):
    import sys
    sys.path.insert(0, str(REPO))
    from kpi_extractor.evals import docling_benchmark as db
    from kpi_extractor.evals.docling_cells import fetch
    from kpi_extractor.readers.docling.config import default_config
    root = sources or os.environ.get("QUOTIVA_SOURCES")
    if not root:
        raise SystemExit("name the public-source cache: --sources <dir> or QUOTIVA_SOURCES")
    ids = only.split(",") if only else (db.CELL_IDS if images == "cells" else db.PAGE_LEVEL_IDS)
    paths = fetch(ids, Path(root))
    files = {p.name: p.read_bytes() for p in paths.values()}
    started = time.monotonic()
    device = "cuda" if GPU else "cpu"
    reply = bench.remote(files, passes, device)
    elapsed = time.monotonic() - started
    if "error" in reply:
        raise SystemExit(f"worker failed ({reply['rc']}): {reply['error']}")
    names = {p.name: i for i, p in paths.items()}
    outputs = {names[n]: o for n, o in reply["outputs"].items()}
    summary = reply["summary"]
    for item in summary["items"]:
        item["input"] = names.get(Path(item["input"]).name, item["input"])
    provider = {"provider": f"modal-{KIND}", "gpu": GPU, "environment": os.environ.get("MODAL_ENVIRONMENT") or "default profile environment",
                "machine": reply["machine"], "docling_version": summary.get("docling_version"), "device_requested": device,
                "devices": summary.get("devices"), "config_fingerprint": default_config().fingerprint(), "num_threads": default_config().num_threads}
    result = db.assemble(summary, outputs, reply["wall"], provider)
    result["timing"]["modal_end_to_end_seconds"] = round(elapsed, 2)
    result["timing"]["in_container_total_seconds"] = round(reply["in_container_total"], 2)
    Path(out).write_text(json.dumps(result))
    print(json.dumps({k: result[k] for k in ("provider", "timing", "peak_rss_bytes", "gpu")}, indent=1))
