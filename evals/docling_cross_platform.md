# Docling across platforms: reference environment, differences and how to reproduce

Public facts only. The pinned workload is `docling==2.155.0` (TableFormer V1 `ACCURATE` with cell matching, four CPU threads,
full-page RapidOCR 3.10.0 with the Torch backend and `iso:en` for images), the 13 public SEC exhibit images of
`evals/ocr_probe.json`, read twice in one worker process (a cold pass, then a warm one). Model files are pinned in
`evals/docling_models.lock.json` and `kpi_extractor/readers/docling/config.py` (Hugging Face commits, RapidOCR checkpoints by SHA-256);
the resolved Python set is `evals/docling_requirements.lock`; the configuration fingerprint is
`sha256:00b81275c958fadcaff83558966c6d3b3f545e5ef3e4d101e14353b26d48445c` on every provider below.

## Environments (owner decision, 2026-12-05; not a production migration)

| Role | Environment |
|---|---|
| Reference for Docling evaluations | **Linux x86-64.** A result is "the result" when it was produced there. |
| Preferred development environment for compute-heavy Docling batch evaluation | **Modal, one T4 GPU**, an ephemeral `modal run` of `kpi_extractor/evals/modal_docling.py` (no deployed app, no volumes, no secrets). |
| CI and regression | **GitHub Actions** (ubuntu, CPU). |
| Coordination and private database work | **The Mac.** It stays usable for small Docling runs, but its output is not the reference. |

Why Linux and not the Mac: Docling's output on the Mac (arm64) differs from Linux (x86-64) in 7 cells' text and in box coordinates
(below); the four Linux runs (GitHub CPU, Modal CPU, Modal T4, and Modal CPU against GitHub) agree on every cell. Linux is the
reference because it is reproducible across providers, not because it reads better: on the one cell where a digit differs (Ford
wholesales change, Mac `(9)%`, Linux `%(6)`) the printed image says `(9)%`, so the Mac read it correctly. No Docling reading is
accepted without independent evidence either way.

## Providers and measurements (13 images, 1,304 cells, warm pass)

| Run | Hardware and OS | Python | Device | Warm pass | Peak RSS |
|---|---|---|---|---|---|
| `mac_arm64_pages_run1`, `_run2` | Apple M1, 8 cores, 8 GiB, macOS 26.2 arm64 (other processes shared it) | 3.12.14 | CPU, 4 threads | 147 s, 155 s | 2.3, 2.2 GiB |
| `github_actions_cpu_pages` | GitHub-hosted ubuntu x86-64, 4 vCPU (kernel `7.0.0-1020-azure`, glibc 2.43) | 3.14.4 | CPU, 4 threads | 217 s | 2.3 GiB |
| `modal_cpu_pages` | Modal container, 4 cores and 16 GiB requested, `debian_slim` x86-64 (the host reported 20 cores; that is the host's, not the container's) | 3.12 | CPU, 4 threads | 184 s | 3.3 GiB |
| `modal_t4_pages` | Modal container, 4 cores, 16 GiB, one Tesla T4 (CUDA wheels of PyTorch) | 3.12 | CUDA, all three stages on `cuda:0`; peak GPU memory 0.88 GiB | **28.5 s** (1.84 s median an image) | 6.1 GiB |

All runs: `docling` 2.155.0, `rapidocr` 3.10.0, the layout model `docling-project/docling-layout-heron` at
`8f39ad3c0b4c58e9c2d2c84a38465abf757272d8`, TableFormer `docling-project/docling-models` at
`fc0f2d45e2218ea24bce5045f58a389aed16dc23` (`evals/docling_models.lock.json`), device stages layout 177 / table structure 13 /
OCR 241 calls. The Modal results before 2026-12-05 did not record the container's OS release or PyTorch version (the entry point now
does: `provider.machine.os`, `.python`, `.packages`); those two runs only say Python 3.12 and the lock's pins.
Per-run timing, memory and device counts: `evals/docling_benchmark.results.json`; the classified differences:
`evals/docling_cross_platform.json` (regenerate with `docling_benchmark report`).

## Differences between providers, by class

`classify_differences` (`kpi_extractor/evals/docling_benchmark.py`) compares every cell of every image both providers ran, keyed by
table and span. Four classes, each with its tolerance:

| Class | Definition | Tolerance | Mac vs Linux (1,304 cells) | Linux vs Linux, Mac vs Mac |
|---|---|---|---|---|
| Structure | A cell (table, row and column span) present in one run only | none | **0** in 13 of 13 images | 0 |
| Text | The cell's own printed text differs | none | **7 cells** (below) | 0 |
| Context | Row label, section or column header differs while the cell's text does not; a header read differently is inherited by every cell below it | none | **87 cells**, all from three misread header cells | 0 |
| Coordinates | Largest edge difference of the cell's box, original image pixels | up to 2.0 px is the same evidence | 81 cells differ at all, 13 by more than 1 px, **1 by more than 2 px** (2.06 px, TSMC slide); largest otherwise 1.76 px | 0.00 px |

The broader comparison rule (any text or context difference) therefore counts **94 differing cells** (7 text + 87 context), not 7.
The earlier statement that Mac and Linux "differ on 7 of 1,304 cells" counted only the text class.

The seven text cells, Mac then Linux: ASE `Q1/2026 122` / `Q1/2026 142`, `Q1/2025 112` / `Q1/2025 152`, `FY/2025 12` / `FY/2025 142`
(three header cells of one table; they produce all 87 context cells); Bradesco `(48.930)` / `(48,930)` and `(7.8)` / `(7,8)`
(separators); Ford `(9)%` / `%(6)` (a digit; the Mac reading is the printed one); Rio Tinto `50 %` / `%%`. Differences concentrate
in image-only pages read by RapidOCR; native PDF pages were not part of this comparison. Linux against Linux (Python 3.12 and 3.14,
CPU and T4) and Mac against Mac were identical on all 1,304 cells and every box coordinate.

What this means for evaluations: P2-15's cell numbers (18/24, 22/24, 5/6, 0, 18/24) were captured on the Mac
(`evals/docling_cells.captures.json`). None of the seven text cells is among the 24 scalar fixtures, but the fixtures have not been
re-captured on Linux; do that on the reference environment before relying on them across providers. Equality of Docling evidence across
hardware is not guaranteed and is never assumed.

## Reproducing

Local source cache (public SEC images; fetched once, paced, hashed; any folder outside the repository):

```bash
python -m kpi_extractor.evals.docling_cells fetch --sources "$QUOTIVA_SOURCES"      # the probe's images (needs SEC identity)
python -m kpi_extractor.evals.source_cache verify --root "$QUOTIVA_SOURCES" --list sources.json   # any cache against a hash list
```

Benchmark on a machine with the Docling environment (`pip install -r evals/docling_requirements.lock` in a separate virtualenv;
`docling-tools models download layout tableformer rapidocr -o "$DOCLING_ARTIFACTS"`; the worker refuses any file whose SHA-256 is not the pinned one):

```bash
python -m kpi_extractor.evals.docling_benchmark run --python <docling-venv>/bin/python --artifacts "$DOCLING_ARTIFACTS" \
    --sources "$QUOTIVA_SOURCES" --images pages --out result-<name>.json
python -m kpi_extractor.evals.docling_benchmark report --run a=result-a.json --run b=result-b.json --pair a:b --out report.json
```

On Modal (T4; an ephemeral run that ships only the files listed in `modal_docling.SHIPPED_FILES`, which a test proves are the worker's
whole import closure; the Modal environment comes from `MODAL_ENVIRONMENT`):

```bash
DOCLING_GPU=T4 MODAL_ENVIRONMENT=<environment> modal run kpi_extractor/evals/modal_docling.py --images pages --sources "$QUOTIVA_SOURCES" --out result-t4.json
```

Expected: 1,304 cells, `config_fingerprint` as above, `devices.stages` all on `cuda:0`, warm pass about 25 to 35 s, zero differences
against `modal_cpu_pages` and `github_actions_cpu_pages` in `docling_benchmark report`.
The offline cell evaluation, review demonstration and recovery evaluation (no Docling needed; the recorded captures are committed):

```bash
python -m kpi_extractor.evals.docling_cells score --sources "$QUOTIVA_SOURCES" --artifact <ocr-probe.json> --captures evals/docling_cells.captures.json
python -m kpi_extractor.evals.review_demo --captures evals/docling_cells.captures.json --recorded evals/docling_cells.recorded.json --out review-candidates.json --html review.html --sources "$QUOTIVA_SOURCES"
python -m kpi_extractor.evals.recovery --captures evals/docling_cells.captures.json --recorded evals/docling_cells.recorded.json --examples evals/docling_recovery_examples.json --sources "$QUOTIVA_SOURCES" --out recovery.json
```

Expected: the cell counts above (18 / 22 / 5 / 0 / 18 on the six exhibits); `review_demo` writes the same `review-candidates.json` as
`evals/docling_review_candidates.json`; `recovery` reports 0 newly verified and 0 newly incorrect on both sets. The page-level diagnostic
(941 / 1,004 of 1,442) needs the 13-page capture set; the committed captures cover the ten exhibits the cell and recovery evaluations
use, and replay 916 / 981 of 1,257 on those (regenerate the 13-page set with `docling_cells capture --all-pages`).
