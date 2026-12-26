"""The periods and records the owner-locked refresh (owner/refresh.py) works in: quarters (Q1-Q4), halves (H1, H2) and
fiscal years, and what one run plans for them."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta

from ..domain.fiscal import fiscal_year_next
from ..sources.base import FilingRef
from .resolve import Found
from .sources import LineMapping, TableSource


_SAME_PERIOD = timedelta(days=10)
_NEXT_QUARTER = (60, 125)  # days from one quarter's end to the next's
_QUARTERS = ("Q1", "Q2", "Q3", "Q4")
_HALVES = ("H1", "H2")
_NEXT_HALF = (150, 215)  # days from one half's end to the next's
_NEXT_YEAR = (350, 380)  # days from one year's end to the next's


def period_kind(fiscal_period: str) -> str:
    """What a stored period covers: "quarter" (Q1-Q4), "half" (H1, H2) or "fy"."""
    if fiscal_period == "FY":
        return "fy"
    return "half" if fiscal_period in _HALVES else "quarter"


@dataclass
class HandRead:
    """One entry in the owner's "new quarter to read by hand" queue (business_kpi_hand_reads)."""
    group_key: str
    kpi_key: str  # "" for a whole table (a basis change)
    fiscal_year: str
    fiscal_period: str
    period_end: str | None
    kind: str  # hand | unmapped | missing | basis | differs | gap
    reason: str
    accession: str | None = None
    source_url: str | None = None

    def record(self) -> dict:
        return {**asdict(self), "reason": self.reason[:500]}


@dataclass
class FilingOutcome:
    ref: FilingRef
    status: str
    notes: list[str]
    fiscal_year: str | None = None
    fiscal_period: str | None = None
    period_end: date | None = None


@dataclass
class OwnerPlan:
    rows: list[dict] = field(default_factory=list)
    hand: list[HandRead] = field(default_factory=list)
    filings: list[FilingOutcome] = field(default_factory=list)
    log: list[str] = field(default_factory=list)
    # Old lines' figures a stored reprint replaces (owner/replaced.py): {group_key, kpi_key, fiscal_year, fiscal_period, note}.
    retire: list[dict] = field(default_factory=list)
    # Each written row's evidence (owner/read_evidence.py), by the row object's id: (row, evidence, source document).
    evidence: dict = field(default_factory=dict)
    # Each written derived row's inputs with their evidence (owner/read_evidence.py), by the row object's id:
    # (row, {input name: (reading, evidence, source document or None)}).
    derived: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Period:
    fiscal_year: str
    fiscal_period: str
    end: date

    @property
    def label(self) -> str:
        return f"{self.fiscal_period} {self.fiscal_year}" if self.fiscal_period != "FY" else f"FY {self.fiscal_year}"

    def following(self, end: date) -> "Period":
        if self.fiscal_period in _HALVES:
            if self.fiscal_period == "H1":
                return Period(self.fiscal_year, "H2", end)
            next_fy = fiscal_year_next(self.fiscal_year)
            if next_fy is None:
                raise ValueError(f"cannot advance nonstandard fiscal year {self.fiscal_year!r}")
            return Period(next_fy, "H1", end)
        if self.fiscal_period not in _QUARTERS:
            raise ValueError(f"cannot advance nonstandard fiscal period {self.fiscal_period!r}")
        index = _QUARTERS.index(self.fiscal_period)
        if index == 3:
            next_fy = fiscal_year_next(self.fiscal_year)
            if next_fy is None:
                raise ValueError(f"cannot advance nonstandard fiscal year {self.fiscal_year!r}")
            return Period(next_fy, "Q1", end)
        return Period(self.fiscal_year, _QUARTERS[index + 1], end)

@dataclass
class Reading:
    found: Found
    origin: str  # release | report | derived
    ref: FilingRef | None
    where: str
    scale: float = 1.0
    source: object = None  # the XbrlSource or TableSource read, for owner/validate.py's checks
    remainder_problem: str | None = None  # a total whose release remainder could not be read (owner/remainder.py)
    # A fourth quarter read as the release prints it, where FY less nine months is within rounding of it (owner/printed_fourth.py):
    # what FY less nine months gives, for the row's note.
    fourth: str | None = None
    # Whether that printed quarter stands although FY less nine months is further from it, its line being re-based.
    rebased: bool = False
    # Whether the figure is its table's total less the other lines (owner/remainder_line.py): derived, whatever `origin`.
    worked_out: bool = False
    # A derived figure's own readings (Q4 = FY less nine months: the year's and the nine months'), for their evidence.
    inputs: tuple = ()


def table_read(reading: Reading, document) -> dict:
    """What a refresh-written row's locator adds for a table cell read by code: `release_table` (a release's table) or
    `quarter_table` (its report's), the table's anchor, with the row's label and its printed line (`document`'s, when
    read) as the quote. Without one, Quotiva's API (methodOf, quotiva-api figures.ts) serves the figure as model-read
    (DG, MDB, OKTA, RBRK and SNOW rows, 2026-12)."""
    if reading.origin == "derived" or not isinstance(reading.source, TableSource):
        return {}
    locator = reading.found.locator
    where = {("release_table" if reading.origin == "release" else "quarter_table"):
             re.sub(r"\\(.)", r"\1", reading.source.anchor)}
    if locator.get("row_label"):
        where["row_label"] = locator["row_label"]
    table = document.tables.get(locator.get("table")) if document is not None and locator.get("table") else None
    row = locator.get("row")
    if table is not None and isinstance(row, int) and 0 <= row < len(table.rows):
        where["quote"] = " ".join(cell.strip() for cell in table.rows[row] if cell and cell.strip())[:300]
    return where


@dataclass
class _Docs:
    """The filings one period is read from."""
    release: FilingRef | None = None
    report: FilingRef | None = None
    nine_months: FilingRef | None = None  # the year's Q3 report, for Q4 = FY less nine months
    # The fourth quarter's earnings release when an earlier run already processed it (so it is not in this cluster): a
    # fourth quarter and its year are read from it as from `release`.
    printed: FilingRef | None = None
    # Whether the period's report is still to come when only its release is here: a U.S. filer's 10-Q or 10-K, a
    # foreign filer's 20-F after its fourth quarter or its interim 6-K report; not a foreign filer's other quarters.
    report_expected: bool = True

    @property
    def annual(self) -> bool:
        return self.report is not None and self.report.form.upper().startswith(("10-K", "20-F", "40-F"))

    def newest(self) -> FilingRef:
        return self.report or self.release  # type: ignore[return-value]

    @property
    def release_of_year(self) -> FilingRef | None:
        """The release the fourth quarter and the year are printed in: this cluster's, else the one read earlier."""
        return self.release or self.printed


def _day(text) -> date:
    return date.fromisoformat(str(text)[:10])


def is_interim(ref: FilingRef | None) -> bool:
    """A foreign filer's interim report: a 6-K read as its quarter's report (owner/foreign.py)."""
    return ref is not None and ref.role == "periodic_report" and ref.form.upper() == "6-K"


def report_source(mapping: LineMapping, ref: FilingRef | None):
    """The line's source in this report: its `interim` one in an interim 6-K report, where it has one."""
    return mapping.interim if is_interim(ref) and mapping.interim is not None else mapping.report


def differs(a: float, b: float) -> bool:
    magnitude = max(abs(a), abs(b))
    if magnitude < 1.0 or (min(abs(a), abs(b)) == 0 and magnitude <= 1.0):
        return abs(a - b) > 1e-4 * magnitude
    return abs(a - b) > max(1.0, 1e-4 * magnitude)


_PRINTED_FIGURE = re.compile(r"\(?-?\$?\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?")


def printed_step(row: dict) -> float:
    """What a stored figure's printed text is rounded to, in the stored unit: Ciena's release prints 92.4 for
    $92,400,000, a step of $100,000; a cents cell prints 17.72 for $0.1772, a step of $0.0001. Read from the locator's
    printed cell (`value_text`), else the figures of its quoted row, whichever printed figure scales to the stored value
    by a power of ten; 1 for ordinary amounts (>= 1) or 0 for sub-dollar/zero values when none does."""
    value = abs(float(row.get("value") or 0))
    locator = row.get("locator") or {}
    fallback = 1.0 if value >= 1.0 else 0.0
    if not value or not isinstance(locator, dict):
        return fallback
    scales = (1.0, 0.01) if value < 1.0 else (1.0, 1e3, 1e6, 1e9)
    for text in (locator.get("value_text"), locator.get("quote")):
        for match in _PRINTED_FIGURE.finditer(str(text or "")):
            printed = float(match.group(1).replace(",", "") + (f".{match.group(2)}" if match.group(2) else ""))
            for scale in scales:
                if printed and abs(printed * scale - value) < 1e-6 * value:
                    return scale * 10 ** -len(match.group(2) or "")
    return fallback


def differs_from_printed(reading: float, stored: dict) -> bool:
    """A reading that differs from a stored printed figure by more than the figure's own rounding: an exact 10-K figure
    ($92,452,000 as the year less nine months) is no other figure than the release's printed 92.4 ($ millions)."""
    return differs(reading, float(stored["value"])) and abs(reading - float(stored["value"])) > printed_step(stored)


def derived_inputs(fiscal_year: str, year: "Reading", nine: "Reading", docs: "_Docs") -> list[dict]:
    """What a Q4 worked out as the year less nine months came from, each input with its filing, as domain/derive.py's
    worked-out rows record it: Review links them and the hand-build checks find the nine months' 10-Q (CIEN's Q4 2026
    rows named only their XBRL concepts)."""
    return [{"period": f"{fiscal_year} {label}", "method": "table" if reading.source.__class__.__name__ == "TableSource" else "xbrl",
             "accession": ref.accession, "filing": ref.accession, "form": ref.form}
            for label, reading, ref in (("FY", year, docs.report), ("9M", nine, docs.nine_months))]
