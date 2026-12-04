"""A registered document for the page-evidence tests: the fixture's bytes with the disclosure a filing record would give."""
from pathlib import Path

from kpi_extractor.documents.page_records import PageSource

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "pages"


def source_of(document: str, content: bytes, **fields) -> PageSource:
    fields = {"document_ref": "doc_" + "ab" * 32, "accession": "0000000000-26-000001", "published_at": "2026-07-30T21:05:00Z",
              "published_precision": "second", "published_confidence": "source", **fields}
    return PageSource(document=document, content=content, **fields)
