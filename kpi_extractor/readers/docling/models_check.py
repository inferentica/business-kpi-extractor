"""Checks that the local model cache holds exactly the pinned model revisions before Docling loads them."""
from __future__ import annotations

import hashlib
from pathlib import Path

from .config import (LAYOUT_REPO, LAYOUT_REVISION, LAYOUT_SHA256, RAPIDOCR_FILES, TABLEFORMER_FILE, TABLEFORMER_REPO,
                     TABLEFORMER_REVISION, TABLEFORMER_SHA256, DoclingConfig)


def _folder(repo: str) -> str:
    return repo.replace("/", "--")


def _commit(folder: Path, relative: str) -> str | None:
    meta = folder / ".cache" / "huggingface" / "download" / f"{relative}.metadata"
    try:
        return meta.read_text().splitlines()[0].strip()
    except (OSError, IndexError):
        return None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def model_problems(artifacts: Path, config: DoclingConfig) -> list[str]:
    """What differs between the pinned models and the cache at `artifacts` (empty when they match). The Hugging Face
    download metadata gives each repository's commit; every file that carries weights is also hashed."""
    problems: list[str] = []
    pinned = {m.name: m.revision for m in config.models}
    layout = artifacts / _folder(LAYOUT_REPO)
    if pinned.get(LAYOUT_REPO) != LAYOUT_REVISION:
        problems.append("the configuration pins another layout revision than this reader knows")
    elif _commit(layout, "model.safetensors") != LAYOUT_REVISION:
        problems.append(f"layout model revision differs from the pinned {LAYOUT_REVISION}")
    elif not (layout / "model.safetensors").exists() or sha256_file(layout / "model.safetensors") != LAYOUT_SHA256:
        problems.append("layout model weights differ from the pinned hash")
    table = artifacts / _folder(TABLEFORMER_REPO)
    weights = table / "model_artifacts" / "tableformer" / "accurate" / TABLEFORMER_FILE
    if config.table_mode != "accurate":
        problems.append("only the accurate TableFormer weights are pinned")
    elif _commit(table, f"model_artifacts/tableformer/accurate/{TABLEFORMER_FILE}") != TABLEFORMER_REVISION:
        problems.append(f"TableFormer revision differs from the pinned {TABLEFORMER_REVISION}")
    elif not weights.exists() or sha256_file(weights) != TABLEFORMER_SHA256:
        problems.append("TableFormer weights differ from the pinned hash")
    if config.ocr != "off":
        for name, digest in RAPIDOCR_FILES.items():
            path = artifacts / "RapidOcr" / name
            if not path.exists() or sha256_file(path) != digest:
                problems.append(f"RapidOCR file {name} is missing or differs from the pinned hash")
    return problems
