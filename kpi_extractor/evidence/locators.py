"""One locator type per evidence kind (contracts 4.2, 4.6). Each holds only its own kind's fields."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field


def _clean(data: dict) -> dict:
    return {key: value for key, value in data.items() if value is not None}


@dataclass(frozen=True)
class XbrlLocator:
    concept: str                      # QName, "us-gaap:OperatingIncomeLoss"
    dimensions: dict[str, str]        # {axis QName: member QName}; {} for none
    period: dict[str, str]            # {"instant": d} or {"start": d, "end": d}
    context_ref: str
    unit_ref: str
    unit: str                         # resolved: "iso4217:USD", "shares", "pure"
    decimals: str                     # "-6", "2" or "INF"
    entity: str | None = None         # CIK
    fact_id: str | None = None        # Inline XBRL element id
    ix: dict | None = None            # {"scale", "sign", "format"} as printed

    kind = "xbrl"

    def payload(self) -> dict:
        return _clean(asdict(self))


@dataclass(frozen=True)
class TableLocator:
    table: str
    table_index: int
    heading: str
    section: tuple[str, ...]
    row_label: str
    row_index: int
    column_header: tuple[str, ...]    # every header level over the column, top first
    column_index: int
    cell_text: str
    spans: dict | None = None
    unit_scope: str | None = None     # "table" | "column" | "row"

    kind = "table"

    def payload(self) -> dict:
        data = _clean(asdict(self))
        data["section"], data["column_header"] = list(self.section), list(self.column_header)
        return data


@dataclass(frozen=True)
class TextLocator:
    block_id: str
    block_index: int
    block_sha256: str
    quote: str
    value_text: str
    value_offset: int
    unit_words: tuple[str, ...] = ()

    kind = "text"

    def payload(self) -> dict:
        data = asdict(self)
        data["unit_words"] = list(self.unit_words)
        return data


@dataclass(frozen=True)
class PageReader:
    reader: str
    version: str
    family: str


@dataclass(frozen=True)
class PageLocator:
    space: str                        # "pdf_points" | "image_pixels"
    page_size: dict                   # {"width", "height"}
    origin: str                       # "top_left" | "bottom_left"
    bbox: tuple[float, float, float, float]
    label: dict                       # {"series", "category"}
    value_source: str                 # "text_layer" | "ocr" | "printed_label"
    readers: tuple[PageReader, ...]
    page: int | None = None           # one-based PDF page
    image: str | None = None          # image file name
    rotation: int = 0
    crop: dict | None = None          # {"x", "y", "width", "height", "scale"}
    column_header: tuple[str, ...] = ()
    agreement: dict | None = None     # {"families": [...], "agreeing": n} for OCR

    kind = "page"

    def payload(self) -> dict:
        data = asdict(self)
        data["bbox"], data["column_header"] = list(self.bbox), list(self.column_header)
        data["readers"] = [asdict(reader) for reader in self.readers]
        data = {key: value for key, value in data.items() if value is not None or key == "crop"}
        return data


@dataclass(frozen=True)
class DerivationInput:
    name: str
    observation_id: str
    event_id: str                     # UUID, or "#n" for this request's n-th event
    value: str                        # exact, as text
    unit: str
    currency: str | None
    basis_ref: str
    available_at: str


@dataclass(frozen=True)
class DerivationLocator:
    rule: str
    formula: str
    calc_version: str
    inputs: tuple[DerivationInput, ...]
    basis_ref: str
    unit: str
    currency: str | None
    available_at: str
    rounding: str = "exact"

    kind = "derivation"

    def payload(self) -> dict:
        data = asdict(self)
        data["inputs"] = [asdict(item) for item in self.inputs]
        return data


@dataclass(frozen=True)
class LegacyLocator:
    """The v1 locator verbatim; only the migration writes legacy evidence."""
    raw: dict = field(default_factory=dict)

    kind = "legacy"

    def payload(self) -> dict:
        return dict(self.raw)
