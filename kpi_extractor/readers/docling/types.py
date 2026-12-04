"""What goes into and comes out of one Docling call. Plain data: no Docling types, no financial interpretation."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class DoclingRequest:
    """Explicitly captured public source bytes and where in the document they are.

    `media` is "image" (an exhibit picture: `image` is its file name) or "pdf" (`pages` are one-based PDF pages).
    `crop` is set when `source` is a crop of the original page: `{"x", "y", "width", "height", "scale"}` places it in the
    original and says how it was resized, so every returned box converts back; `page_size` is then the original's.
    """
    source: bytes
    media: str                                   # "image" | "pdf"
    document: str                                # file name (or URL) of the document inside the filing
    pages: tuple[int, ...] = (1,)                # one-based; an image has one page
    document_ref: str | None = None
    accession: str | None = None
    archive_key: str | None = None
    page_size: dict | None = None                # original page size {"width", "height"} when `crop` is given
    crop: dict | None = None


@dataclass(frozen=True)
class CandidateCell:
    """One table cell as Docling read it, with where it sits in the original page."""
    table_index: int
    row_start: int
    row_end: int
    col_start: int
    col_end: int
    text: str                                    # the cell as printed (Docling's reading, never normalized)
    bbox: tuple[float, float, float, float]      # [x0, y0, x1, y1] in the page's space and origin
    page: int | None                             # one-based PDF page; None for an image
    row_label: str = ""
    section: tuple[str, ...] = ()
    column_header: tuple[str, ...] = ()          # every header level over the column, top first
    is_header: bool = False
    corner_text: str = ""                        # the table's top-left cell: where a unit such as "R$ Million" is printed
    missing: tuple[str, ...] = ()                # what could not be recovered: "row_label", "column_header", "unit_text"
    disagreements: tuple[dict, ...] = ()         # other readers' readings of this cell, when a caller supplies them

    @property
    def merged(self) -> bool:
        return self.col_end - self.col_start > 1 or self.row_end - self.row_start > 1


@dataclass(frozen=True)
class ExecutionInfo:
    wall_seconds: float
    pages: int
    peak_rss_bytes: int | None
    docling_version: str
    device: str
    cached: bool = False
    timings: dict = field(default_factory=dict)  # per-stage seconds Docling reported
    gpu_ops: dict = field(default_factory=dict)  # which stages ran on an accelerator, when measured


@dataclass(frozen=True)
class DoclingPage:
    """A successful read: the page's candidate cells in the original document's coordinates."""
    space: str                                   # "image_pixels" | "pdf_points"
    origin: str                                  # "top_left"
    page_size: dict                              # original page size in `space`
    page: int | None
    image: str | None
    document: str
    document_sha256: str
    config_fingerprint: str
    models: tuple
    cells: tuple[CandidateCell, ...]
    execution: ExecutionInfo
    crop: dict | None = None
    layout_text: tuple[str, ...] = ()            # headings and captions Docling found outside tables (verbatim)


def page_from_dict(data: dict) -> DoclingPage:
    """A `DoclingPage` back from `dataclasses.asdict` (a saved capture)."""
    from ...evidence import ModelRef

    def cell(c: dict) -> CandidateCell:
        return CandidateCell(**{**c, "bbox": tuple(c["bbox"]), "section": tuple(c["section"]), "column_header": tuple(c["column_header"]),
                                "missing": tuple(c["missing"]), "disagreements": tuple(c.get("disagreements") or ())})

    fields = {k: v for k, v in data["execution"].items() if k in ExecutionInfo.__dataclass_fields__}
    return DoclingPage(**{**data, "models": tuple(ModelRef(**m) for m in data["models"]), "cells": tuple(cell(c) for c in data["cells"]),
                          "execution": ExecutionInfo(**fields), "layout_text": tuple(data.get("layout_text") or ())})


@dataclass(frozen=True)
class DoclingFailure:
    """A call that produced nothing usable. The caller's own reader result stays as it was."""
    reason: str                                  # timeout | unavailable | malformed | unreadable | limit
    detail: str
    wall_seconds: float = 0.0
