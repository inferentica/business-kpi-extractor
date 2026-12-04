"""A local result cache so the same input replays without running Docling again.

The key is (source SHA-256, page, Docling version, model revisions, configuration fingerprint): any change to one is
a miss. Entries are JSON files named by the key's hash; a corrupt entry is a miss.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from ...evidence import sha256_hex
from .config import DoclingConfig


def default_cache_dir() -> Path:
    return Path(os.environ.get("KPI_DOCLING_CACHE") or Path.home() / ".cache" / "kpi-extractor" / "docling")


def cache_key(source_sha256: str, pages: tuple[int, ...], config: DoclingConfig, crop: dict | None = None) -> str:
    parts = {"source_sha256": source_sha256, "pages": list(pages), "docling_version": config.docling_version,
             "models": [[m.name, m.revision] for m in config.models], "config": config.fingerprint(), "crop": crop}
    return sha256_hex(json.dumps(parts, sort_keys=True, separators=(",", ":")))


class ResultCache:
    def __init__(self, directory: Path | str | None = None):
        self.directory = Path(directory) if directory else default_cache_dir()

    def _path(self, key: str) -> Path:
        return self.directory / f"{key}.json"

    def get(self, key: str) -> dict | None:
        try:
            data = json.loads(self._path(key).read_text())
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and data.get("key") == key else None

    def put(self, key: str, value: dict) -> None:
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            self._path(key).write_text(json.dumps({"key": key, **value}))
        except OSError:
            pass                      # a cache that cannot be written is only a miss next time
