"""Page evidence records (contract v2, `page` locator): reopening a locator in the document's bytes, and the one place
that decides whether a page reading is `reproducible` or `partial`.

Readers of native PDFs, image-only pages and chart labels each find the value and its place; this module reopens the
place in the original bytes and assembles the record, so no reader can claim a reproducibility it did not check:
`reproducible` only when the document is registered (reference, bytes' hash), the printed text is found again at the
locator, the label has its series and category, an OCR reading has two agreeing families and a unit in context, and
`kpi_extractor.evidence.evidence_problem` finds nothing wrong. Anything less is `partial`, kept and shown."""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..evidence import Evidence, ModelRef, PageLocator, Verification, config_fingerprint, evidence_problem, sha256_hex

_UNIT_MARKS = re.compile(r"[%$€£¥]|\d\s?(?:bps|bp|x|k|m|mm|bn|b)\b|\b(?:bps|bp)\b", re.I)


@dataclass(frozen=True)
class PageSource:
    """The registered document a page reading came from: its exact bytes and what the backend knows of it. Disclosure and
    registration fields come from the caller (the filing's record); nothing here invents them."""
    document: str                                  # the file's name inside the filing, or its URL
    content: bytes                                 # the exact bytes the reader read
    document_ref: str | None = None
    accession: str | None = None
    archive_key: str | None = None
    published_at: str | None = None
    published_precision: str = "unknown"
    published_confidence: str = "unknown"
    published_zone: str | None = None
    disclosure_role: str = "direct"
    ingested_at: str | None = None
    ingested_precision: str = "unknown"
    ingested_confidence: str = "unknown"

    @property
    def sha256(self) -> str:
        return sha256_hex(self.content)


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def same_printed(reopened: str | None, printed: str) -> bool:
    """The reopened text is the printed value: the same characters, spaces aside (a text layer or an OCR model sets a
    bracket or a sign apart from its figure without it being another figure)."""
    return reopened is not None and _squash(reopened) == _squash(printed)


def reopen_page(locator: PageLocator | dict, raw_bytes: bytes) -> str | None:
    """The printed text found again at a page locator in the document's bytes, or None when it is not there.

    A PDF page: the text layer's words inside the box (pdfplumber, the box in stored page points). A picture (an image
    page or a chart): the box cut out of the original picture and read again by the local OCR model (RapidOCR), its
    words inside the box. A chart label is a picture or a PDF page by where it is, so it reopens as either."""
    data = locator.payload() if isinstance(locator, PageLocator) else locator
    box = tuple(float(value) for value in data["bbox"])
    if data.get("page") is not None:
        from .pdf_pages import reopen_pdf

        return reopen_pdf(raw_bytes, int(data["page"]), box)
    if data.get("image") is not None:
        try:
            from .local_ocr import read_region

            pad = 4.0
            words = read_region(raw_bytes, box, pad=pad)
        except Exception:  # noqa: BLE001 - bytes that are no picture: nothing to reopen
            return None
        inside = [word for word in sorted(words, key=lambda w: (round((w[1] + w[3]) / 2 / 6), w[0]))
                  if box[0] - pad <= (word[0] + word[2]) / 2 <= box[2] + pad and box[1] - pad <= (word[1] + word[3]) / 2 <= box[3] + pad]
        text = " ".join(word[4].strip() for word in inside).strip()
        return text or None
    return None


def agreement_of(runs: list[str]) -> dict:
    """The agreement of OCR readings: the distinct families among the runs, in order, and how many of them there are. Two
    runs of one family (RapidOCR at two scales) are one reading; only another family is independent support."""
    families = list(dict.fromkeys(runs))
    return {"families": families, "agreeing": len(families)}


def has_unit_context(printed_text: str, unit_text: str | None, scale_text: str | None) -> bool:
    """A unit is in scope: printed words (unit or scale), or a mark on the figure itself ("%", "$", "bps")."""
    return bool(unit_text or scale_text or _UNIT_MARKS.search(printed_text))


def page_evidence(source: PageSource, locator: PageLocator, printed_text: str, *, reader: str, reader_version: str,
                  config: dict, models: tuple[ModelRef, ...] = (), unit_text: str | None = None,
                  scale_text: str | None = None, require_printed: bool = False) -> Evidence | None:
    """The evidence record of one page reading, `reproducible` only when everything the contract needs is there and the
    locator reopens to the printed text in `source.content`; `partial` otherwise. With `require_printed`, a printed text
    that does not reopen gives no record at all (None)."""
    found = reopen_page(locator, source.content)
    if require_printed and not same_printed(found, printed_text):
        return None
    label = locator.label or {}
    ocr = locator.value_source == "ocr"
    families = set((locator.agreement or {}).get("families") or [])
    complete = (same_printed(found, printed_text) and bool(label.get("series") and label.get("category"))
                and bool(source.document_ref and source.published_at)
                and (not ocr or (len(families) >= 2 and has_unit_context(printed_text, unit_text, scale_text))))
    evidence = _record(source, locator, printed_text, reader, reader_version, config, models, unit_text, scale_text,
                       reproducible=complete, reopened_text=printed_text)
    if complete and evidence_problem(evidence.payload()) is not None:
        evidence = _record(source, locator, printed_text, reader, reader_version, config, models, unit_text, scale_text,
                           reproducible=False, reopened_text=printed_text)
    return evidence


def _record(source: PageSource, locator: PageLocator, printed_text: str, reader: str, reader_version: str, config: dict,
            models: tuple[ModelRef, ...], unit_text: str | None, scale_text: str | None, *, reproducible: bool,
            reopened_text: str) -> Evidence:
    return Evidence(
        locator=locator, printed_text=printed_text, reader=reader, reader_version=reader_version,
        reader_config=config_fingerprint(config), source_published_at=source.published_at,
        source_published_precision=source.published_precision, source_published_confidence=source.published_confidence,
        source_published_zone=source.published_zone, completeness="reproducible" if reproducible else "partial",
        disclosure_role=source.disclosure_role, document_ref=source.document_ref, accession=source.accession,
        document=source.document, document_sha256=source.sha256, archive_key=source.archive_key, unit_text=unit_text,
        scale_text=scale_text, ingested_at=source.ingested_at, ingested_precision=source.ingested_precision,
        ingested_confidence=source.ingested_confidence, models=models,
        verification=Verification(reopened_text=reopened_text, reader_version=reader_version) if reproducible else None)
