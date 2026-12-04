"""A Docling cell as contract-version-2 `page` evidence: always `partial`, reader `docling`, never reproducible.

Partial evidence is kept and shown but is never enough by itself to publish (contract section 5). Docling's own OCR is
one RapidOCR reading, so no agreement between OCR families is claimed here; whatever else read the same cell is the
review record's business (quality/review_candidates.py).
"""
from __future__ import annotations

from ...evidence import Evidence, PageLocator, PageReader
from .types import CandidateCell, DoclingPage

ADAPTER_VERSION = "docling-adapter/1"


def cell_evidence(page: DoclingPage, cell: CandidateCell, *, source_published_at: str | None = None,
                  source_published_precision: str = "unknown", disclosure_role: str = "direct",
                  document_ref: str | None = None, accession: str | None = None, archive_key: str | None = None) -> Evidence:
    pdf = page.space == "pdf_points"
    reader = PageReader("docling", page.execution.docling_version, "pdf-text-layer" if pdf else "rapidocr")
    locator = PageLocator(
        space=page.space, page_size=dict(page.page_size), origin=page.origin, bbox=cell.bbox,
        label={"series": cell.row_label, "category": " / ".join(cell.column_header)},
        value_source="text_layer" if pdf else "ocr", readers=(reader,), page=cell.page if pdf else None,
        image=None if pdf else page.image, crop=dict(page.crop) if page.crop else None, column_header=cell.column_header)
    return Evidence(locator=locator, printed_text=cell.text, reader="docling",
                    reader_version=f"{ADAPTER_VERSION}+docling-{page.execution.docling_version}",
                    reader_config=page.config_fingerprint, source_published_at=source_published_at,
                    source_published_precision=source_published_precision, completeness="partial",
                    disclosure_role=disclosure_role, document_ref=document_ref, accession=accession, document=page.document,
                    document_sha256=page.document_sha256, archive_key=archive_key, unit_text=cell.corner_text or None,
                    models=tuple(page.models))
