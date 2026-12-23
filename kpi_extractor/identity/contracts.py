"""Shared Phase 4 temporal, subject, and canonical measure contracts (`P4-01`, hardened for C1/C3/C4).

Separates:
- nine distinct temporal concepts (`TemporalContext`) with explicit three-state disclosure eligibility
  (`ELIGIBLE` | `INELIGIBLE` | `UNKNOWN`), strict date-only vs timezone-aware vs timezone-naive handling
  (`TimestampValue`: never manufactures timezone or timestamp precision), and issuer fiscal-calendar windows
  (`FiscalWindow`: never assumes calendar-year `"1231"` when metadata is missing; supports non-calendar and
  52/53-week calendars using actual issuer period ends when available);
- entity vs metric identity questions (`SubjectContext`), without silent fallback when required context is missing;
- coarse measure-family routing (`measure_family_compatible`) vs strict economic compatibility
  (`measures_economically_compatible`), preserving `other_kpi` strictness."""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from ..domain.fiscal import _YEAR_END_SLACK, _nominal_year_end, _own_end
from ..domain.periods import FinancialPeriod, parse_fiscal_year_parts

SUBJECT_KINDS = frozenset({"entity", "metric"})

# Three-state disclosure eligibility (C1): never conflate "not proven late" with "proven available by cutoff".
ELIGIBLE = "eligible"
INELIGIBLE = "ineligible"
UNKNOWN = "unknown"

# Canonical measure families (OD-6 + FDT-S2 fdt.v1.0.0): coarse classification buckets for routing and cross-measure
# guards — never an economic identity. Legacy keys stay ordered first so existing `_wrong_measure()` diagnostics preserve
# exact wording; `other_kpi` and `unclassified` carry NO catch-all regex so they can never bypass strict validation.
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
    # Additional FDT-S2 fdt.v1.0.0 canonical families:
    "profitability": r"\b(?:operating (?:income|profit|loss)|segment (?:profit|income|operating income)|"
                     r"(?:adjusted )?EBITD?A|net income|gross profit|profit or loss)\b",
    "cost_expense": r"\b(?:cost of (?:revenue|sales|goods sold)|operating expenses?|selling,? general|"
                    r"research and development|R&D|SG&A|capex|capital expenditures?|interest expense|depreciation|"
                    r"stock-based compensation|share-based compensation)\b",
    "financial_position": r"\b(?:assets|total assets|loans?|deposits?|total liabilities|equity|goodwill|intangibles?|"
                          r"remaining performance obligation|RPO|backlog|deferred revenue|debt)\b",
    "client_assets_and_flows": r"\b(?:assets under management|AUM|client assets|assets under custody|AUC|"
                               r"assets under administration|AUA|net new assets|net inflows?|net outflows?|advisory assets)\b",
    "cash_flow_and_capital": r"\b(?:free cash flows?|operating cash flows?|cash flows? (?:from|used in) operating|"
                             r"cash provided by operating|FCF|dividends?|repurchases?|buybacks?)\b",
    "business_volume": r"\b(?:bookings?|orders?|gross bookings?|payments? volume|processed transactions?|"
                       r"TPV|GMV|deliveries|shipments?|vehicles? delivered|unit sales|units? sold|passengers?)\b",
    "operating_scale_and_activity": r"\b(?:users|subscribers|customers|accounts|DAUs?|MAUs?|memberships?|stores?|"
                                    r"rooms?|vessels?|advisors?|employees?|locations?|MW|MWh|occupancy)\b",
    "market_benchmark": r"\b(?:market share|index|benchmark|LIBOR|SOFR|fed funds|spot price)\b",
    "unclassified": "",
}
FDT_V1_MEASURE_FAMILIES = frozenset({
    "revenue", "profitability", "cost_expense", "financial_position",
    "client_assets_and_flows", "cash_flow_and_capital", "business_volume",
    "operating_scale_and_activity", "market_benchmark",
})
MEASURE_FAMILIES = frozenset(MEASURES)

# Distinct canonical metric definitions within the `operating_income` family (OD-6).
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
_FY_PERIOD = re.compile(r"^(?:FY)?(\d{4}(?:T[0-9]*)?)(?:[- ]?(Q[1-4]|FY|H[12]|9M|STUB\d*))?$", re.I)


@dataclass(frozen=True)
class TimestampValue:
    """A date-only (`YYYY-MM-DD`), timezone-aware datetime (`datetime`), or timezone-naive datetime (`naive_datetime`)
    value without manufactured timezone or timestamp precision."""
    raw: str
    precision: str                    # "date" | "datetime" | "naive_datetime"
    day: date                         # UTC calendar day (for tz-aware) or printed calendar day (for date/naive)
    instant: datetime | None = None   # populated ONLY when precision == "datetime" (timezone-aware UTC instant)
    local_day: date | None = None     # printed local calendar day before UTC conversion (for tz-aware)

    @property
    def tz_aware(self) -> bool:
        return self.precision == "datetime" and self.instant is not None

    @classmethod
    def parse(cls, value: "TimestampValue | str | None", *, naive_tz: timezone | None = None) -> "TimestampValue | None":
        """Parse a date or ISO datetime. Timezone-naive datetimes NEVER silently become UTC unless the caller
        explicitly supplies an authoritative `naive_tz` documented by an upstream contract."""
        if value is None:
            return None
        if isinstance(value, cls):
            return value
        text = str(value).strip()
        if not text:
            return None
        if match := _DATE_ONLY.fullmatch(text):
            d = date(int(match[1]), int(match[2]), int(match[3]))
            return cls(text, "date", d, None, d)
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
                if naive_tz is not None:
                    dt_aware = dt.replace(tzinfo=naive_tz)
                    dt_utc = dt_aware.astimezone(timezone.utc)
                    return cls(text, "datetime", dt_utc.date(), dt_utc, dt_aware.date())
                return cls(text, "naive_datetime", dt.date(), None, dt.date())
            dt_utc = dt.astimezone(timezone.utc)
            return cls(text, "datetime", dt_utc.date(), dt_utc, dt.date())
        raise ValueError(f"unparseable timestamp or date: {value!r}")


def disclosure_eligibility(disclosed_at: "TimestampValue | str | None",
                           cutoff: "TimestampValue | str | None") -> str:
    """Three-state disclosure eligibility (`ELIGIBLE` | `INELIGIBLE` | `UNKNOWN`, C1).

    Calendar basis: date-only values represent filing/disclosure calendar dates without intraday time; timezone-aware
    timestamps are normalized to UTC instants while checking both UTC and printed local calendar dates across
    mixed-precision boundaries so UTC/local midnight shifts never silently leak post-cutoff disclosures.
    - Missing or invalid disclosure/cutoff -> `UNKNOWN`.
    - Precise tz-aware vs precise tz-aware -> exact UTC instant comparison (`<=` -> `ELIGIBLE`, `>` -> `INELIGIBLE`).
    - Date-only vs date-only -> calendar day comparison (`<=` -> `ELIGIBLE`, `>` -> `INELIGIBLE`).
    - Date-only disclosure vs precise tz-aware cutoff -> `ELIGIBLE` only if strictly earlier calendar day in both UTC
      and cutoff's local day; `INELIGIBLE` if strictly later in both; same calendar day -> `UNKNOWN` (could be later
      that day after the intraday cutoff).
    - Precise tz-aware disclosure vs date-only cutoff -> `ELIGIBLE` if both UTC day and disclosure local day `<=`
      cutoff day; `INELIGIBLE` if both `>` cutoff day; split across midnight boundary -> `UNKNOWN`.
    - Timezone-naive datetime on either side -> `ELIGIBLE` only if `d.day <= c.day - 2 days`, `INELIGIBLE` only if
      `d.day >= c.day + 2 days`, else `UNKNOWN` (±14h timezone offset uncertainty)."""
    try:
        d = TimestampValue.parse(disclosed_at)
        c = TimestampValue.parse(cutoff)
    except ValueError:
        return UNKNOWN
    if d is None or c is None:
        return UNKNOWN
    if d.precision == "naive_datetime" or c.precision == "naive_datetime":
        if d.day <= c.day - timedelta(days=2):
            return ELIGIBLE
        if d.day >= c.day + timedelta(days=2):
            return INELIGIBLE
        return UNKNOWN
    if d.precision == "datetime" and c.precision == "datetime" and d.instant is not None and c.instant is not None:
        return ELIGIBLE if d.instant <= c.instant else INELIGIBLE
    if d.precision == "date" and c.precision == "date":
        return ELIGIBLE if d.day <= c.day else INELIGIBLE
    if d.precision == "date" and c.precision == "datetime":
        c_days = {c.day, c.local_day or c.day}
        if d.day < min(c_days):
            return ELIGIBLE
        if d.day > max(c_days):
            return INELIGIBLE
        return UNKNOWN
    # Precise tz-aware disclosure vs date-only cutoff
    d_days = {d.day, d.local_day or d.day}
    if max(d_days) <= c.day:
        return ELIGIBLE
    if min(d_days) > c.day:
        return INELIGIBLE
    return UNKNOWN


def is_after_cutoff(disclosed_at: "TimestampValue | str | None", cutoff: "TimestampValue | str | None") -> bool | None:
    """Boolean view over `disclosure_eligibility`: True if `INELIGIBLE`, False if `ELIGIBLE`, None if `UNKNOWN`."""
    status = disclosure_eligibility(disclosed_at, cutoff)
    if status == INELIGIBLE:
        return True
    if status == ELIGIBLE:
        return False
    return None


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


def _valid_fye(fye: str | None) -> str | None:
    if not fye:
        return None
    s = str(fye).strip()
    if len(s) != 4 or not s.isdigit():
        return None
    m, d = int(s[:2]), int(s[2:])
    if not (1 <= m <= 12 and 1 <= d <= 31):
        return None
    return s


@dataclass(frozen=True)
class FiscalWindow:
    """A fiscal period with optional calendar bounds derived from verified issuer fiscal metadata (C3)."""
    fiscal_year: int | str
    fiscal_period: str                # "FY" | "Q1" | "Q2" | "Q3" | "Q4" | "H1" | "H2" | "9M" | "STUB..."
    start_date: date | None = None
    end_date: date | None = None
    fiscal_year_end: str | None = None   # SEC "MMDD" e.g. "1231", "0831", "0331", "0131"
    year_offset: int = 0
    is_52_53_week: bool = False
    verified_calendar: bool = False
    financial_period_id: str | None = None
    reporting_context: str = "regular"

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
        if self.verified_calendar:
            out["verified_calendar"] = True
        if self.financial_period_id:
            out["financial_period_id"] = self.financial_period_id
        if self.reporting_context != "regular":
            out["reporting_context"] = self.reporting_context
        return out

    def to_financial_period(self, company_id: str = "") -> FinancialPeriod:
        """Convert this window to a `FinancialPeriod` for shared FDT-S1 interval operations."""
        _, suffix = parse_fiscal_year_parts(self.fiscal_year)
        if suffix or self.fiscal_period.startswith("STUB"):
            classification = "stub_period" if self.fiscal_period.startswith("STUB") else "transition_period"
            context = self.reporting_context if self.reporting_context != "regular" else "transition"
        else:
            classification = {
                "Q1": "standard_quarter", "Q2": "standard_quarter", "Q3": "standard_quarter", "Q4": "standard_quarter",
                "H1": "standard_half", "H2": "standard_half", "9M": "standard_nine_months", "FY": "standard_year",
            }.get(self.fiscal_period, "legacy_unknown")
            context = self.reporting_context
        origin = "native" if (self.start_date is not None and self.end_date is not None) else "legacy"
        return FinancialPeriod(
            company_id=company_id,
            fiscal_year_label=str(self.fiscal_year),
            fiscal_period_code=self.fiscal_period,
            period_classification=classification if origin == "native" else "legacy_unknown",
            reporting_context=context if origin == "native" else "legacy_unknown",
            period_start_date=self.start_date,
            period_end_date=self.end_date,
            origin=origin,
            financial_period_id=self.financial_period_id,
        )

    def contains_date(self, day: date) -> bool | None:
        """Whether `day` falls inside this fiscal window.
        For quarters on 52/53-week calendars without explicit issuer period bounds, never apply arbitrary slack that
        could create overlapping quarter assignments; slack applies only to annual `FY` windows when flagged."""
        if self.start_date is None or self.end_date is None:
            return None
        slack = _YEAR_END_SLACK if (self.is_52_53_week and self.fiscal_period == "FY") else timedelta(days=0)
        return (self.start_date - slack) <= day <= (self.end_date + slack)

    def matches_period(self, other: "FiscalWindow") -> bool:
        """Exact fiscal-period equivalence (both fiscal_year and fiscal_period identical)."""
        return str(self.fiscal_year) == str(other.fiscal_year) and self.fiscal_period == other.fiscal_period


def _parse_fy_value(raw_fy: object) -> int | str | None:
    year_num, suffix = parse_fiscal_year_parts(raw_fy)  # type: ignore[arg-type]
    if year_num is None:
        return None
    if not suffix:
        return year_num
    return f"{year_num}{suffix.upper()}"


def fiscal_window_for(period: "FiscalWindow | dict | str | None", fiscal_year_end: str | None = None, *,
                      year_offset: int = 0, is_52_53_week: bool = False,
                      own_ends: tuple[date, ...] | list[date] = ()) -> FiscalWindow | None:
    """Build a `FiscalWindow` from a dict/string/window and verified issuer fiscal calendar (`MMDD`).
    Never assumes `"1231"` when `fiscal_year_end` is unavailable. Preserves nonstandard fiscal years (e.g. `"2026T"`)."""
    if period is None:
        return None
    if isinstance(period, FiscalWindow):
        if period.start_date is not None or not fiscal_year_end or not isinstance(period.fiscal_year, int):
            return period
        return fiscal_window_for(period.to_dict(), fiscal_year_end,
                                 year_offset=period.year_offset or year_offset,
                                 is_52_53_week=period.is_52_53_week or is_52_53_week,
                                 own_ends=own_ends)
    if isinstance(period, str):
        m = _FY_PERIOD.fullmatch(period.strip())
        if not m:
            return None
        fy = _parse_fy_value(m[1])
        if fy is None:
            return None
        fp = (m[2] or "FY").upper()
        data: dict = {"fiscal_year": fy, "fiscal_period": fp}
    elif isinstance(period, dict):
        data = period
        fy = _parse_fy_value(data.get("fiscal_year") if "fiscal_year" in data else data.get("fiscal_year_label"))
        if fy is None:
            return None
        fp = str(data.get("fiscal_period") or data.get("fiscal_period_code") or "FY").strip().upper()
    else:
        return None

    fye = _valid_fye(fiscal_year_end or data.get("fiscal_year_end"))
    offset = int(data.get("year_offset", year_offset) or 0)
    w52 = bool(data.get("is_52_53_week", is_52_53_week))
    raw_start = data.get("start_date") or data.get("period_start_date")
    raw_end = data.get("end_date") or data.get("period_end_date")
    start = date.fromisoformat(str(raw_start)[:10]) if raw_start else None
    end = date.fromisoformat(str(raw_end)[:10]) if raw_end else None
    verified = (bool(fye) and isinstance(fy, int)) or (start is not None and end is not None)

    if (start is None or end is None) and fye is not None and isinstance(fy, int):
        cal_end_year = fy - offset
        nom_fy_end = _nominal_year_end(cal_end_year, fye)
        nom_prev_end = _nominal_year_end(cal_end_year - 1, fye)
        fy_end = _own_end(nom_fy_end, own_ends) if own_ends else nom_fy_end
        prev_end = _own_end(nom_prev_end, own_ends) if own_ends else nom_prev_end
        q1_end = _own_end(_month_shift(nom_fy_end, 9), own_ends) if own_ends else _month_shift(nom_fy_end, 9)
        q2_end = _own_end(_month_shift(nom_fy_end, 6), own_ends) if own_ends else _month_shift(nom_fy_end, 6)
        q3_end = _own_end(_month_shift(nom_fy_end, 3), own_ends) if own_ends else _month_shift(nom_fy_end, 3)
        fy_start = prev_end + timedelta(days=1)
        bounds = {
            "FY": (fy_start, fy_end),
            "Q1": (fy_start, q1_end),
            "Q2": (q1_end + timedelta(days=1), q2_end),
            "Q3": (q2_end + timedelta(days=1), q3_end),
            "Q4": (q3_end + timedelta(days=1), fy_end),
            "H1": (fy_start, q2_end),
            "H2": (q2_end + timedelta(days=1), fy_end),
            "9M": (fy_start, q3_end),
        }
        if fp in bounds:
            start, end = start or bounds[fp][0], end or bounds[fp][1]
    return FiscalWindow(fy, fp, start, end, fye, offset, w52, verified,
                        data.get("financial_period_id"), str(data.get("reporting_context") or "regular"))


def fiscal_period_of_date(day: date, fiscal_year_end: str | None, *, year_offset: int = 0,
                          annual: bool = False, own_ends: tuple[date, ...] | list[date] = ()) -> tuple[int, str] | None:
    """Map an exact calendar date to `(fiscal_year, fiscal_period)` using verified issuer fiscal metadata.
    Returns None when `fiscal_year_end` is missing or invalid (never assumes `"1231"`).
    Prefers actual issuer quarter ends (`own_ends`) when provided for 52/53-week calendars."""
    fye = _valid_fye(fiscal_year_end)
    if fye is None:
        return None
    nom_end = _nominal_year_end(day.year, fye)
    end = _own_end(nom_end, own_ends) if own_ends else nom_end
    if day > end:
        nom_end = _nominal_year_end(day.year + 1, fye)
        end = _own_end(nom_end, own_ends) if own_ends else nom_end
    nom_prev = _nominal_year_end(nom_end.year - 1, fye)
    prev_end = _own_end(nom_prev, own_ends) if own_ends else nom_prev
    if day <= prev_end:
        nom_end = nom_prev
        end = prev_end
        prev_end = _own_end(_nominal_year_end(nom_end.year - 1, fye), own_ends) if own_ends else _nominal_year_end(nom_end.year - 1, fye)
    fy = nom_end.year + year_offset
    if annual:
        return fy, "FY"
    q1_end = _own_end(_month_shift(nom_end, 9), own_ends) if own_ends else _month_shift(nom_end, 9)
    q2_end = _own_end(_month_shift(nom_end, 6), own_ends) if own_ends else _month_shift(nom_end, 6)
    q3_end = _own_end(_month_shift(nom_end, 3), own_ends) if own_ends else _month_shift(nom_end, 3)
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
    """Explicit subject-aware context distinguishing entity, metric, series, definition, unit, and reporting basis."""
    subject_kind: str | None = None            # "entity" | "metric" (never silently defaulted)
    entity_id: str | None = None
    metric_id: str | None = None
    series_key: tuple[str, str] | None = None
    measure_family: str | None = None          # one of MEASURE_FAMILIES
    canonical_metric: str | None = None        # e.g. "operating_income" vs "adjusted_ebitda"
    definition_ref: str | None = None
    basis_ref: str | None = None
    unit: str | None = None

    @property
    def valid_subject_kind(self) -> bool:
        return self.subject_kind in SUBJECT_KINDS

    @property
    def valid_measure(self) -> bool:
        if not self.measure_family or self.measure_family not in MEASURE_FAMILIES:
            return False
        if self.measure_family in ("other_kpi", "unclassified"):
            return bool((self.canonical_metric and self.canonical_metric.strip()) or self.definition_ref)
        return True


def measure_family_compatible(left: SubjectContext, right: SubjectContext) -> bool | None:
    """Coarse classification check for routing/candidate generation ONLY — never establishes economic identity (C4)."""
    if not left.measure_family or not right.measure_family:
        return None
    if left.measure_family not in MEASURE_FAMILIES or right.measure_family not in MEASURE_FAMILIES:
        return None
    if left.measure_family != right.measure_family:
        return False
    if left.measure_family in ("other_kpi", "unclassified"):
        return None
    return True


def measures_economically_compatible(left: SubjectContext, right: SubjectContext) -> bool | None:
    """Strict economic compatibility across exact issuer meaning (`canonical_metric`, `definition_ref`, `unit`,
    `basis_ref`) decoupled from closed measure-family labels (C4, F2, FDT-S2).
    - Entity-level questions do not require metric units: mixed entity vs metric -> False; two pure entity contexts
      without metric measures -> None (entity identity is not established by metric measure compatibility).
    - Different known measure families (neither `unclassified` nor `other_kpi`) -> False.
    - Same family (including `profitability` or `unclassified`), different canonical metrics (e.g. `adjusted_ebitda`
      vs `operating_income`) -> False.
    - Incompatible unit, definition_ref, or basis_ref -> False.
    - Missing measure_family, canonical_metric, unit, definition_ref, or basis_ref -> None (unresolved;
      never returns True when any economically material metric field is missing)."""
    if left.subject_kind == "entity" or right.subject_kind == "entity":
        if left.subject_kind != right.subject_kind:
            return False
        if not left.measure_family and not right.measure_family:
            return None
    if not left.measure_family or not right.measure_family:
        return None
    if left.measure_family not in MEASURE_FAMILIES or right.measure_family not in MEASURE_FAMILIES:
        return None
    open_family = left.measure_family in ("unclassified", "other_kpi") or right.measure_family in ("unclassified", "other_kpi")
    if not open_family and left.measure_family != right.measure_family:
        return False
    if not left.canonical_metric or not right.canonical_metric:
        return None
    if left.canonical_metric.strip().lower() != right.canonical_metric.strip().lower():
        return False
    if left.unit and right.unit and left.unit.strip().lower() != right.unit.strip().lower():
        return False
    if left.basis_ref and right.basis_ref and left.basis_ref != right.basis_ref:
        return False
    if left.definition_ref and right.definition_ref and left.definition_ref != right.definition_ref:
        return False
    if not (left.unit and left.unit.strip() and right.unit and right.unit.strip()
            and left.definition_ref and right.definition_ref and left.basis_ref and right.basis_ref):
        return None
    return True
