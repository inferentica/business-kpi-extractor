"""Shared Phase 4 temporal, subject, and canonical measure contracts (`P4-01`).

Separates:
- nine distinct temporal concepts (`TemporalContext`) with explicit date-only vs precise-timestamp handling
  (`TimestampValue`: never manufactures timestamp precision) and issuer fiscal-calendar windows (`FiscalWindow`,
  supporting non-calendar fiscal years and 52/53-week calendars);
- entity vs metric identity questions (`SubjectContext`), without silent fallback when required context is missing;
- canonical measure families (`MEASURES` / `MEASURE_FAMILIES`) vs distinct canonical metric definitions
  (`CANONICAL_PROFIT_METRICS`, etc.): a shared measure family is never economic equivalence, and `other_kpi` never
  bypasses strict measure validation."""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from ..domain.fiscal import _YEAR_END_SLACK, _nominal_year_end, fiscal_label, fiscal_year_end_for

SUBJECT_KINDS = frozenset({"entity", "metric"})

# Canonical measure families (OD-6): coarse classification buckets for routing and cross-measure guards — never an
# economic identity. `other_kpi` intentionally carries NO catch-all regex so it can never bypass strict validation.
MEASURES: dict[str, str] = {
    "revenue": r"\b(?:revenues?|net sales|sales|turnover)\b",
    "operating_income": r"\b(?:operating (?:income|profit|loss)|segment (?:profit|income|operating income)|"
                        r"(?:adjusted )?EBITD?A|profit or loss)\b",
    "assets": r"\b(?:assets|goodwill|intangibles?)\b",
    "users": r"\b(?:users|subscribers|customers|accounts|DAUs?|MAUs?)\b",
    "cash_flow": r"\b(?:free cash flows?|operating cash flows?|cash flows? (?:from|used in) operating|"
                 r"cash provided by operating|FCF)\b",
    "margin": r"\b(?:gross margins?|operating margins?|EBITD?A margins?|net margins?|profit margins?)\b",
    "units": r"\b(?:units? sold|deliveries|shipments?|vehicles? delivered|bookings?|orders?|stores?|rooms?|"
             r"passengers?)\b",
    "other_kpi": "",
}
MEASURE_FAMILIES = frozenset(MEASURES)

# Distinct canonical metric definitions within the `operating_income` family (OD-6): sharing a measure family never
# makes these economically interchangeable.
CANONICAL_PROFIT_METRICS = frozenset({
    "operating_income",
    "adjusted_operating_income",
    "ebitda",
    "adjusted_ebitda",
    "adjusted_ebita",
    "segment_profit",
})

_DATE_ONLY = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_ISO_DATETIME = re.compile(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)(Z|[+-]\d{2}:?\d{2})?$")
_FY_PERIOD = re.compile(r"^(?:FY)?(\d{4})(?:[- ]?(Q[1-4]|FY|H[12]|9M))?$", re.I)


@dataclass(frozen=True)
class TimestampValue:
    """A date-only (`YYYY-MM-DD`) or precise timestamp (`datetime`) value without manufactured precision."""
    raw: str
    precision: str                    # "date" | "datetime"
    day: date
    instant: datetime | None = None   # populated ONLY when precision == "datetime"

    @classmethod
    def parse(cls, value: "TimestampValue | str | None") -> "TimestampValue | None":
        if value is None:
            return None
        if isinstance(value, cls):
            return value
        text = str(value).strip()
        if not text:
            return None
        if match := _DATE_ONLY.fullmatch(text):
            d = date(int(match[1]), int(match[2]), int(match[3]))
            return cls(text, "date", d, None)
        if match := _ISO_DATETIME.fullmatch(text):
            iso = f"{match[1]}T{match[2]}"
            tz = match[3]
            if tz == "Z":
                iso += "+00:00"
            elif tz and ":" not in tz:
                iso += f"{tz[:3]}:{tz[3:]}"
            elif tz:
                iso += tz
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            else:
                dt = dt.astimezone(timezone.utc)
            return cls(text, "datetime", dt.date(), dt)
        raise ValueError(f"unparseable timestamp or date: {value!r}")


def is_after_cutoff(disclosed_at: "TimestampValue | str | None", cutoff: "TimestampValue | str | None") -> bool | None:
    """Whether `disclosed_at` is strictly after `cutoff`, preserving precision without manufacturing timestamps.
    Returns None when either side is absent.
    - When both are precise datetimes: compares exact UTC instants.
    - When either side is date-only: compares calendar dates (never fabricates 00:00:00 or 23:59:59)."""
    d = TimestampValue.parse(disclosed_at)
    c = TimestampValue.parse(cutoff)
    if d is None or c is None:
        return None
    if d.precision == "datetime" and c.precision == "datetime" and d.instant is not None and c.instant is not None:
        return d.instant > c.instant
    return d.day > c.day


def _month_shift(end: date, months_back: int) -> date:
    month = end.month - months_back
    year = end.year
    while month <= 0:
        month += 12
        year -= 1
    last_day = calendar.monthrange(year, month)[1]
    if end.day == calendar.monthrange(end.year, end.month)[1]:
        return date(year, month, last_day)
    return date(year, month, min(end.day, last_day))


@dataclass(frozen=True)
class FiscalWindow:
    """A fiscal period with optional calendar bounds derived from the issuer's fiscal calendar."""
    fiscal_year: int
    fiscal_period: str                # "FY" | "Q1" | "Q2" | "Q3" | "Q4" | "H1" | "H2" | "9M"
    start_date: date | None = None
    end_date: date | None = None
    fiscal_year_end: str | None = None   # SEC "MMDD" e.g. "1231", "0831", "0331", "0131"
    year_offset: int = 0
    is_52_53_week: bool = False

    def to_dict(self) -> dict:
        out: dict = {"fiscal_year": str(self.fiscal_year), "fiscal_period": self.fiscal_period}
        if self.start_date is not None:
            out["start_date"] = self.start_date.isoformat()
        if self.end_date is not None:
            out["end_date"] = self.end_date.isoformat()
        if self.fiscal_year_end:
            out["fiscal_year_end"] = self.fiscal_year_end
        if self.year_offset:
            out["year_offset"] = self.year_offset
        if self.is_52_53_week:
            out["is_52_53_week"] = True
        return out

    def contains_date(self, day: date) -> bool | None:
        """Whether `day` falls inside this fiscal window (allowing 52/53-week slack when flagged). None if unbounded."""
        if self.start_date is None or self.end_date is None:
            return None
        slack = _YEAR_END_SLACK if self.is_52_53_week else timedelta(days=0)
        return (self.start_date - slack) <= day <= (self.end_date + slack)

    def matches_period(self, other: "FiscalWindow") -> bool:
        """Exact fiscal-period match: FY matches any quarter of the same fiscal year only when comparing annual scope;
        otherwise fiscal_year and fiscal_period must match identically."""
        if self.fiscal_year != other.fiscal_year:
            return False
        if self.fiscal_period == other.fiscal_period:
            return True
        return False


def fiscal_window_for(period: "FiscalWindow | dict | str | None", fiscal_year_end: str | None = None, *,
                      year_offset: int = 0, is_52_53_week: bool = False) -> FiscalWindow | None:
    """Build a `FiscalWindow` from a dict/string/window and optional issuer fiscal calendar (`MMDD`)."""
    if period is None:
        return None
    if isinstance(period, FiscalWindow):
        if period.start_date is not None or not fiscal_year_end:
            return period
        return fiscal_window_for(period.to_dict(), fiscal_year_end,
                                 year_offset=period.year_offset or year_offset,
                                 is_52_53_week=period.is_52_53_week or is_52_53_week)
    if isinstance(period, str):
        m = _FY_PERIOD.fullmatch(period.strip())
        if not m:
            return None
        fy, fp = int(m[1]), (m[2] or "FY").upper()
        data = {"fiscal_year": fy, "fiscal_period": fp}
    elif isinstance(period, dict):
        data = period
        raw_fy = data.get("fiscal_year")
        if raw_fy is None or not str(raw_fy).strip().isdigit():
            return None
        fy = int(str(raw_fy).strip())
        fp = str(data.get("fiscal_period") or "FY").strip().upper()
    else:
        return None

    fye = fiscal_year_end or data.get("fiscal_year_end")
    offset = int(data.get("year_offset", year_offset) or 0)
    w52 = bool(data.get("is_52_53_week", is_52_53_week))
    start = date.fromisoformat(data["start_date"]) if data.get("start_date") else None
    end = date.fromisoformat(data["end_date"]) if data.get("end_date") else None

    if (start is None or end is None) and fye and len(str(fye)) == 4 and str(fye).isdigit():
        cal_end_year = fy - offset
        fy_end = _nominal_year_end(cal_end_year, str(fye))
        prev_fy_end = _nominal_year_end(cal_end_year - 1, str(fye))
        fy_start = prev_fy_end + timedelta(days=1)
        bounds = {
            "FY": (fy_start, fy_end),
            "Q1": (fy_start, _month_shift(fy_end, 9)),
            "Q2": (_month_shift(fy_end, 9) + timedelta(days=1), _month_shift(fy_end, 6)),
            "Q3": (_month_shift(fy_end, 6) + timedelta(days=1), _month_shift(fy_end, 3)),
            "Q4": (_month_shift(fy_end, 3) + timedelta(days=1), fy_end),
            "H1": (fy_start, _month_shift(fy_end, 6)),
            "H2": (_month_shift(fy_end, 6) + timedelta(days=1), fy_end),
            "9M": (fy_start, _month_shift(fy_end, 3)),
        }
        if fp in bounds:
            start, end = start or bounds[fp][0], end or bounds[fp][1]
    return FiscalWindow(fy, fp, start, end, str(fye) if fye else None, offset, w52)


def fiscal_period_of_date(day: date, fiscal_year_end: str, *, year_offset: int = 0,
                          annual: bool = False) -> tuple[int, str]:
    """Map an exact calendar date (e.g. a transition effective date) to `(fiscal_year, fiscal_period)` using the
    issuer's fiscal calendar without conflating Day 1 of a new fiscal year with a 52/53-week prior year end."""
    end = _nominal_year_end(day.year, fiscal_year_end)
    if day > end:
        end = _nominal_year_end(day.year + 1, fiscal_year_end)
    prev_end = _nominal_year_end(end.year - 1, fiscal_year_end)
    fy = end.year + year_offset
    if annual:
        return fy, "FY"
    q1_end = _month_shift(end, 9)
    q2_end = _month_shift(end, 6)
    q3_end = _month_shift(end, 3)
    if day <= prev_end:
        return fy - 1, "Q4"
    if day <= q1_end:
        return fy, "Q1"
    if day <= q2_end:
        return fy, "Q2"
    if day <= q3_end:
        return fy, "Q3"
    return fy, "Q4"


@dataclass(frozen=True)
class TemporalContext:
    """Explicit separation of all nine Phase 4 temporal concepts (`P4-01`)."""
    observation_period: FiscalWindow | None = None        # 1. Target observation period (e.g. recast FY2024)
    target_period: FiscalWindow | None = None             # 2. Target identity-transition period (e.g. FY2025 Q1)
    effective_period: FiscalWindow | None = None          # 3. Economic transition effective period
    recast_coverage_from: FiscalWindow | None = None      # 4a. Earliest comparative period covered by recast
    recast_coverage_to: FiscalWindow | None = None        # 4b. Latest comparative period covered by recast
    source_reporting_period: FiscalWindow | None = None   # 5. Source document reporting period
    referenced_period: FiscalWindow | None = None         # 6. Period referenced by the evidence passage
    disclosed_at: TimestampValue | None = None            # 7. Source disclosure date or precise timestamp
    cutoff: TimestampValue | None = None                  # 8. Evaluation / Market As-of cutoff
    known_from: TimestampValue | None = None              # 9a. Market knowledge boundary (never conflated with feed_seq)
    feed_seq: int | None = None                           # 9b. System publication order (System As-of)
    system_published_at: TimestampValue | None = None     # 9c. System publication time (System As-of)


@dataclass(frozen=True)
class SubjectContext:
    """Explicit subject-aware context distinguishing entity, metric, series, definition, and reporting basis."""
    subject_kind: str | None = None            # "entity" | "metric" (never silently defaulted)
    entity_id: str | None = None
    metric_id: str | None = None
    series_key: tuple[str, str] | None = None
    measure_family: str | None = None          # one of MEASURE_FAMILIES
    canonical_metric: str | None = None        # e.g. "operating_income" vs "adjusted_ebitda"
    definition_ref: str | None = None
    basis_ref: str | None = None

    @property
    def valid_subject_kind(self) -> bool:
        return self.subject_kind in SUBJECT_KINDS

    @property
    def valid_measure(self) -> bool:
        if not self.measure_family or self.measure_family not in MEASURE_FAMILIES:
            return False
        if self.measure_family == "other_kpi":
            # `other_kpi` never acts as a catch-all bypassing strict validation: requires explicit canonical_metric.
            return bool(self.canonical_metric and self.canonical_metric.strip())
        return True


def measures_economically_compatible(left: SubjectContext, right: SubjectContext) -> bool | None:
    """Whether two subjects can share economic measurement identity.
    - Different measure families -> False.
    - Same measure family but different canonical metrics (e.g. operating_income vs adjusted_ebitda) -> False.
    - Missing family, or `other_kpi` without explicit matching canonical_metric -> None (unresolved, never True)."""
    if not left.measure_family or not right.measure_family:
        return None
    if left.measure_family not in MEASURE_FAMILIES or right.measure_family not in MEASURE_FAMILIES:
        return None
    if left.measure_family != right.measure_family:
        return False
    if left.measure_family == "other_kpi":
        if not left.canonical_metric or not right.canonical_metric:
            return None
        return left.canonical_metric.strip().lower() == right.canonical_metric.strip().lower()
    if left.canonical_metric and right.canonical_metric:
        return left.canonical_metric.strip().lower() == right.canonical_metric.strip().lower()
    if left.canonical_metric or right.canonical_metric:
        return None
    return True
