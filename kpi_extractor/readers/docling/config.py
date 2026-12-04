"""The pinned Docling configuration and the limits one call runs under.

The settings are the ones the 2026-12-01 evaluation used (docs/operations/quotiva-docling-handoff.md): TableFormer V1
in ACCURATE mode with cell matching, four CPU threads, OCR off for native PDFs, full-page RapidOCR (Torch backend,
`iso:en`) for images. Model revisions are pinned (Hugging Face commit hashes; RapidOCR files by SHA-256) and are part
of the configuration fingerprint, so a changed model is a changed configuration and a cache miss.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ...evidence import ModelRef, config_fingerprint

PINNED_DOCLING = "2.155.0"

# Hugging Face commit hashes and file hashes resolved on 2026-12-04 (evals/docling_models.lock.json lists every file).
LAYOUT_REPO, LAYOUT_REVISION = "docling-project/docling-layout-heron", "8f39ad3c0b4c58e9c2d2c84a38465abf757272d8"
TABLEFORMER_REPO, TABLEFORMER_REVISION = "docling-project/docling-models", "fc0f2d45e2218ea24bce5045f58a389aed16dc23"
RAPIDOCR_PACKAGE = "rapidocr==3.10.0"
# PyTorch checkpoints Docling's Torch backend loads: file -> sha256
RAPIDOCR_FILES = {"PP-OCRv6_det_small.pth": "fbdc74c97ea7b770ab22cbdc1bba01a52bdf1975efcf3442057356d622b05d54",
                  "PP-OCRv6_rec_small.pth": "0107b2ad694ccc9b1db7cf9ed3ffbc93d1795d9e08d9cf823127243a87bce516",
                  "ch_ppocr_mobile_v2.0_cls_mobile.pth": "bfe13860824b3365c0c7f7ccfcddc8ff11645c60051739ff18bc9913f60c98e1"}
TABLEFORMER_FILE = "tableformer_accurate.safetensors"
TABLEFORMER_SHA256 = "2a7d6c924b3cd12fb99a09280ca9c33a89c5d60b93253617d2e088c1a40374d9"
LAYOUT_SHA256 = "00333a43451945aaf89db8ca9c0a17e75d1537c17db60fdb91aa95f4c7929e0c"


def default_models() -> tuple[ModelRef, ...]:
    package, version = RAPIDOCR_PACKAGE.split("==")
    ocr = tuple(ModelRef(f"{package}:{name}", f"{version}+sha256:{digest[:16]}", "read") for name, digest in RAPIDOCR_FILES.items())
    return (ModelRef(LAYOUT_REPO, LAYOUT_REVISION, "locate"),
            ModelRef(f"{TABLEFORMER_REPO}:tableformer-accurate", TABLEFORMER_REVISION, "structure")) + ocr


@dataclass(frozen=True)
class DoclingConfig:
    docling_version: str = PINNED_DOCLING
    table_mode: str = "accurate"                 # TableFormer V1: "accurate" | "fast"
    table_cell_matching: bool = True
    num_threads: int = 4
    ocr: str = "rapidocr_torch"                  # "rapidocr_torch" for images, "off" for native PDFs (text layer)
    ocr_lang: tuple[str, ...] = ("iso:en",)
    full_page_ocr: bool = True
    models: tuple[ModelRef, ...] = field(default_factory=default_models)
    device: str = "cpu"                          # where it runs ("cpu", "cuda", "auto"): execution detail, not fingerprinted

    def settings(self) -> dict:
        """Everything that decides what the reader returns; the device and cache paths are execution details."""
        return {"reader": "docling", "docling_version": self.docling_version, "table_structure": "tableformer_v1",
                "table_mode": self.table_mode, "table_cell_matching": self.table_cell_matching,
                "num_threads": self.num_threads, "ocr": self.ocr, "ocr_lang": list(self.ocr_lang),
                "full_page_ocr": self.full_page_ocr,
                "models": [{"name": m.name, "revision": m.revision, "role": m.role} for m in self.models]}

    def fingerprint(self) -> str:
        return config_fingerprint(self.settings())

    def for_pdf(self) -> "DoclingConfig":
        """The native-PDF variant: the text layer is read, OCR is off."""
        return DoclingConfig(**{**self.__dict__, "ocr": "off", "full_page_ocr": False,
                                "models": tuple(m for m in self.models if not m.name.startswith("rapidocr"))})


def default_config() -> DoclingConfig:
    return DoclingConfig()


@dataclass(frozen=True)
class DoclingLimits:
    """Bounds on one call. A call over a bound fails; it never runs unbounded."""
    max_pages: int = 1
    wall_seconds: float = 300.0
    max_concurrency: int = 1
    retries: int = 0
