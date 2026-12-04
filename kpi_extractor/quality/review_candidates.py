"""Review candidates: what a reviewer sees when a figure is held (Phase 2, P2-18).

A candidate is an evidence-compatible record kept apart from served observations and L5 publication events: it has no
observation or event identity, imports no publication or storage code, and `published` is always False. It carries the
source crop (document hash, page, box, coordinate space and origin, page size, any crop transform), the row and section
labels, the full period header, the printed unit and scale text, the raw candidate amount, every reader's reading of the
cell and why it was held, with the evidence fields needed to reopen it. It is a record, not a decision: the Phase 4
Review lifecycle (accept, reject, edit) is not here.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..evidence import sha256_hex

PUBLISHED = False                # a review candidate is never an observation and never published from here

HOLD_REASONS = {
    "digits_disagree": "Readers disagree on the printed digits",
    "single_family": "Only one OCR family read the figure",
    "period_header_unreadable": "The column's period heading could not be read",
    "period_mismatch": "The column's period is not the period sought",
    "unit_unverified": "The printed unit or scale of the table could not be verified",
    "unit_conflict": "The printed unit conflicts with the unit sought",
    "not_scalar": "The cell holds more than one figure (merged or a range)",
    "row_unmatched": "The row label could not be matched",
}
# What a reviewer must look at for each reason (the review effort of one candidate).
CHECKS = {"digits_disagree": "amount digits", "single_family": "amount digits", "period_header_unreadable": "period heading",
          "period_mismatch": "period heading", "unit_unverified": "unit and scale", "unit_conflict": "unit and scale",
          "not_scalar": "cell boundaries", "row_unmatched": "row label"}


@dataclass(frozen=True)
class ReaderReading:
    reader: str                 # "docling", "deepseek-layout", "rapidocr-x2"
    family: str                 # OCR family: Docling's and Quotiva's RapidOCR are both "rapidocr"
    text: str | None            # the cell as that reader printed it, None when it read nothing there


@dataclass(frozen=True)
class SourceCrop:
    document: str
    document_sha256: str
    space: str                  # "image_pixels" | "pdf_points"
    origin: str                 # "top_left" | "bottom_left"
    page_size: dict
    bbox: tuple[float, float, float, float]        # the cell, in the original page
    region: dict                # {"x", "y", "width", "height"}: the area of the original to show the reviewer
    header_bbox: tuple[float, float, float, float] | None = None   # where the column's period heading sits
    page: int | None = None
    image: str | None = None
    crop_transform: dict | None = None             # the transform of any crop a reader read (None: the whole page)
    crop_png: str | None = None                    # a local file with the cropped region, when written


@dataclass(frozen=True)
class ReviewCandidate:
    candidate_id: str
    case: str
    source: SourceCrop
    row_label: str
    section: tuple[str, ...]
    column_header: tuple[str, ...]                 # every header level, as read
    period_sought: str | None
    unit_text: str | None
    scale_text: str | None
    raw_amount: str                                # the candidate as printed, never normalized
    readings: tuple[ReaderReading, ...]
    hold_reasons: tuple[str, ...]
    reviewer_checks: tuple[str, ...]
    provenance: dict                               # reader, version, configuration fingerprint, models
    evidence: dict                                 # the partial page evidence (contract v2) to reopen the cell
    missing: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    published: bool = field(default=PUBLISHED, init=False)

    def payload(self) -> dict:
        return {"candidate_id": self.candidate_id, "case": self.case, "published": self.published,
                "source": {**{k: v for k, v in self.source.__dict__.items() if k != "bbox"}, "bbox": list(self.source.bbox),
                           "header_bbox": list(self.source.header_bbox) if self.source.header_bbox else None},
                "row_label": self.row_label, "section": list(self.section), "column_header": list(self.column_header),
                "period_sought": self.period_sought, "unit_text": self.unit_text, "scale_text": self.scale_text,
                "raw_amount": self.raw_amount, "readings": [r.__dict__ for r in self.readings],
                "hold_reasons": [{"code": c, "text": HOLD_REASONS.get(c, c)} for c in self.hold_reasons],
                "reviewer_checks": list(self.reviewer_checks), "provenance": self.provenance, "evidence": self.evidence,
                "missing": list(self.missing), "notes": list(self.notes)}


def review_region(bbox: tuple, page_size: dict, pad_x: float = 120.0, pad_y: float = 40.0) -> dict:
    """The area of the original page to show around a cell, kept inside the page."""
    x0, y0 = max(0.0, bbox[0] - pad_x), max(0.0, bbox[1] - pad_y)
    x1, y1 = min(float(page_size["width"]), bbox[2] + pad_x), min(float(page_size["height"]), bbox[3] + pad_y)
    return {"x": round(x0, 1), "y": round(y0, 1), "width": round(x1 - x0, 1), "height": round(y1 - y0, 1)}


def build_candidate(*, case: str, evidence: dict, readings: list[ReaderReading], hold_reasons: list[str], period_sought: str | None,
                    header_bbox: tuple | None = None, row_label: str = "", section: tuple = (), missing: tuple = (),
                    notes: tuple = (), scale_text: str | None = None) -> ReviewCandidate:
    """A candidate from a Docling cell's partial evidence record (`Evidence.payload()`), the other readers' readings and the
    reasons the figure is held. A field the reader could not recover stays missing; nothing is filled in."""
    loc = evidence["locator"]
    bbox = tuple(loc["bbox"])
    source = SourceCrop(document=evidence.get("document") or "", document_sha256=evidence.get("document_sha256") or "",
                        space=loc["space"], origin=loc["origin"], page_size=loc["page_size"], bbox=bbox,
                        region=review_region(bbox, loc["page_size"]), header_bbox=header_bbox, page=loc.get("page"),
                        image=loc.get("image"), crop_transform=loc.get("crop"))
    key = sha256_hex(f"{case}|{source.document_sha256}|{bbox}|{evidence.get('printed_text')}")[:16]
    reasons = tuple(dict.fromkeys(hold_reasons))
    checks = tuple(dict.fromkeys(CHECKS.get(r, r) for r in reasons))
    provenance = {"reader": evidence["reader"], "reader_version": evidence["reader_version"], "reader_config": evidence["reader_config"],
                  "models": evidence.get("models") or []}
    return ReviewCandidate(candidate_id=f"rc_{key}", case=case, source=source, row_label=row_label or loc["label"].get("series", ""),
                           section=section, column_header=tuple(loc.get("column_header") or ()), period_sought=period_sought,
                           unit_text=evidence.get("unit_text"), scale_text=scale_text or evidence.get("scale_text"),
                           raw_amount=evidence.get("printed_text") or "", readings=tuple(readings), hold_reasons=reasons,
                           reviewer_checks=checks, provenance=provenance, evidence=evidence, missing=missing, notes=notes)
