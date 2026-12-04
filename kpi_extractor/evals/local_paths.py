"""Where on-demand evaluations find local inputs and write local reports: environment variables, with neutral
per-user cache defaults. Nothing here names a particular machine's layout.

- `QUOTIVA_SOURCES`: the public-source cache (`<cik>/<accession>/<file>`, `web/<host>/<file>`, MANIFEST.jsonl);
  default `~/.cache/kpi-extractor/sources`.
- `DOCLING_ARTIFACTS`: Docling run outputs and caches; default `~/.cache/kpi-extractor/docling`.
- `QUOTIVA_REPORTS`: reports that may hold production-derived identifiers (kept outside the repository);
  default `~/.cache/kpi-extractor/reports`.
"""
from __future__ import annotations

import os
from pathlib import Path

_BASE = Path.home() / ".cache" / "kpi-extractor"


def sources_dir() -> Path:
    return Path(os.environ.get("QUOTIVA_SOURCES") or _BASE / "sources").expanduser()


def docling_artifacts_dir() -> Path:
    return Path(os.environ.get("DOCLING_ARTIFACTS") or _BASE / "docling").expanduser()


def reports_dir() -> Path:
    return Path(os.environ.get("QUOTIVA_REPORTS") or _BASE / "reports").expanduser()
