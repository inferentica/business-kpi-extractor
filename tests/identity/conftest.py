"""Shared builders for identity tests: SYNTHETIC issuer documents (short HTML written here, never a real filing) and the
cached public SEC disclosures of the identity benchmark (skipped when the local source cache does not hold them)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from kpi_extractor.identity.passages import SourceText

ROOT = Path(__file__).resolve().parents[2]


def synthetic(key: str, *paragraphs: str, rows: tuple[tuple[str, ...], ...] = ()) -> SourceText:
    """A SYNTHETIC document: paragraphs, then one table of rows."""
    body = "".join(f"<p>{p}</p>" for p in paragraphs)
    if rows:
        body += "<table>" + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + "</table>"
    return SourceText(key, f"<html><body>{body}</body></html>".encode(), f"https://example.test/{key}.htm")


def benchmark_sources() -> dict:
    dataset = json.loads((ROOT / "evals" / "identity_transitions.json").read_text())
    return dataset["sources"]


def cached(key: str) -> SourceText:
    """A benchmark source document from the public-source cache, or the test is skipped."""
    source = benchmark_sources()[key]
    root = Path(os.environ.get("QUOTIVA_SOURCES") or Path.home() / ".cache" / "kpi-extractor" / "sources").expanduser()
    cik = source["url"].split("/")[6]
    for base in (root, root / "identity"):
        path = base / cik / source["accession"] / source["document"]
        if path.exists():
            return SourceText(key, path.read_bytes(), source["url"], meta=dict(source))
    pytest.skip(f"{key} is not in the local source cache")
