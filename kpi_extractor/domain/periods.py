"""Issuer-scoped financial periods, calendar regimes, and economic period identity (FDT-S1, S0-C1/S0-C2).

Re-exports the eight separated financial interval/derivation operations from `kpi_extractor.domain.period_ops`.
Zero upward imports: depends only on the Python standard library.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from typing import Mapping

CALENDAR_TYPES = frozenset({"month_end", "52_53_week", "4_4_5", "4_5_4", "5_4_4", "other", "unknown"})
PERIOD_CLASSIFICATIONS = frozenset({
    "standard_quarter", "standard_half", "standard_nine_months", "standard_year",
    "53_week_quarter", "53_week_year", "transition_period", "stub_period",
    "predecessor_period", "successor_period", "instant_point", "custom_duration", "legacy_unknown",
})
REPORTING_CADENCES = frozenset({
    "quarter", "half", "nine_months", "fiscal_year", "transition_year",
    "transition_quarter", "stub_period", "point_snapshot", "custom_days", "unknown",
})
REPORTING_CONTEXTS = frozenset({"regular", "transition", "predecessor", "successor", "combined_pro_forma", "legacy_unknown"})
ORIGINS = frozenset({"native", "legacy"})
ATTACHMENT_SCOPE_KINDS = frozenset({"company_wide", "qualified"})
ATTACHMENT_STATUSES = frozenset({"structural", "evidence_verified"})

_STD_CODES = frozenset({"Q1", "Q2", "Q3", "Q4", "H1", "H2", "9M", "FY"})
_FY_PARTS_RE = re.compile(r"^(\d{4})(.*)$")
_MMDD_RE = re.compile(r"^(0[1-9]|1[0-2])(0[1-9]|[12][0-9]|3[01])$")


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _parse_date(value: date | str | None) -> date | None:
    if value is None or value == "":
        return None
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def inclusive_days(start: date, end: date) -> int:
    """Inclusive calendar day count `(end - start).days + 1`, matching PostgreSQL `period_days` and `xbrl_period_fits`."""
    return (end - start).days + 1


def parse_fiscal_year_parts(fy: str | int | None) -> tuple[int | None, str]:
    """Parse a fiscal year label into `(4-digit int year or None, suffix)` without silent truncation."""
    if fy is None:
        return None, ""
    text = str(fy).strip()
    if not text:
        return None, ""
    match = _FY_PARTS_RE.fullmatch(text)
    return (int(match.group(1)), match.group(2).strip()) if match else (None, text)


def is_standard_fiscal_label(fiscal_year: str | int | None, fiscal_period: str | None) -> bool:
    """Whether `(fiscal_year, fiscal_period)` is a standard 4-digit year + standard period code."""
    year_num, suffix = parse_fiscal_year_parts(fiscal_year)
    return year_num is not None and suffix == "" and str(fiscal_period or "") in _STD_CODES


def calendar_regime_id_of(company_id: str, regime_key: str) -> str:
    """Deterministic `cal_<32 hex>` identifier for an issuer calendar regime."""
    return "cal_" + _sha256_hex(f"{company_id}|{regime_key}")[:32]


@dataclass(frozen=True)
class CalendarRegime:
    """Issuer fiscal calendar regime (month-end, 52/53-week retail, shifted FYE)."""
    company_id: str
    regime_key: str
    calendar_type: str = "unknown"
    nominal_fye_mmdd: str | None = None
    year_naming_offset: int | None = None
    effective_start_date: date | None = None
    effective_end_date: date | None = None
    evidence_ids: tuple[str, ...] = ()
    known_from: str | None = None
    calendar_regime_id: str | None = None

    def __post_init__(self) -> None:
        if self.calendar_type not in CALENDAR_TYPES:
            raise ValueError(f"unknown calendar_type: {self.calendar_type!r}")
        if self.nominal_fye_mmdd is not None and not _MMDD_RE.fullmatch(self.nominal_fye_mmdd):
            raise ValueError(f"invalid nominal_fye_mmdd: {self.nominal_fye_mmdd!r}")
        object.__setattr__(self, "effective_start_date", _parse_date(self.effective_start_date))
        object.__setattr__(self, "effective_end_date", _parse_date(self.effective_end_date))
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids or ()))

    @property
    def regime_id(self) -> str:
        return self.calendar_regime_id or calendar_regime_id_of(self.company_id, self.regime_key)

    def to_payload(self) -> dict:
        out: dict = {
            "calendar_regime_id": self.regime_id, "company_id": self.company_id,
            "regime_key": self.regime_key, "calendar_type": self.calendar_type,
            "evidence_ids": list(self.evidence_ids),
        }
        for key in ("nominal_fye_mmdd", "year_naming_offset", "known_from"):
            if (val := getattr(self, key)) is not None:
                out[key] = val
        for key in ("effective_start_date", "effective_end_date"):
            if (val := getattr(self, key)) is not None:
                out[key] = val.isoformat()
        return out

    @classmethod
    def from_dict(cls, data: Mapping) -> "CalendarRegime":
        return cls(
            company_id=str(data["company_id"]), regime_key=str(data["regime_key"]),
            calendar_type=str(data.get("calendar_type") or "unknown"),
            nominal_fye_mmdd=data.get("nominal_fye_mmdd"), year_naming_offset=data.get("year_naming_offset"),
            effective_start_date=_parse_date(data.get("effective_start_date")),
            effective_end_date=_parse_date(data.get("effective_end_date")),
            evidence_ids=tuple(data.get("evidence_ids") or ()), known_from=data.get("known_from"),
            calendar_regime_id=data.get("calendar_regime_id"),
        )


@dataclass(frozen=True)
class FinancialPeriod:
    """Issuer-scoped financial period with immutable economic identity (`S0-C2`)."""
    company_id: str
    fiscal_year_label: str
    fiscal_period_code: str
    period_classification: str = "legacy_unknown"
    reporting_cadence: str = "unknown"
    reporting_context: str = "regular"
    period_start_date: date | None = None
    period_end_date: date | None = None
    calendar_regime_id: str | None = None
    origin: str = "native"
    evidence_ids: tuple[str, ...] = ()
    financial_period_id: str | None = None

    def __post_init__(self) -> None:
        if self.period_classification not in PERIOD_CLASSIFICATIONS:
            raise ValueError(f"unknown period_classification: {self.period_classification!r}")
        if self.reporting_cadence not in REPORTING_CADENCES:
            raise ValueError(f"unknown reporting_cadence: {self.reporting_cadence!r}")
        if self.reporting_context not in REPORTING_CONTEXTS:
            raise ValueError(f"unknown reporting_context: {self.reporting_context!r}")
        if self.origin not in ORIGINS:
            raise ValueError(f"unknown origin: {self.origin!r}")
        start, end = _parse_date(self.period_start_date), _parse_date(self.period_end_date)
        if start is not None and end is not None and start > end:
            raise ValueError(f"period_start_date {start} > period_end_date {end}")
        object.__setattr__(self, "fiscal_year_label", str(self.fiscal_year_label))
        object.__setattr__(self, "fiscal_period_code", str(self.fiscal_period_code))
        object.__setattr__(self, "period_start_date", start)
        object.__setattr__(self, "period_end_date", end)
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids or ()))

    @property
    def is_transition_or_stub(self) -> bool:
        return self.period_classification in ("transition_period", "stub_period")

    @property
    def interval_kind(self) -> str:
        return "instant" if self.period_classification == "instant_point" else "duration"

    @property
    def period_days(self) -> int | None:
        if self.period_start_date is not None and self.period_end_date is not None:
            return inclusive_days(self.period_start_date, self.period_end_date)
        return None

    @property
    def period_id(self) -> str:
        return self.financial_period_id or financial_period_id_of(self)

    def to_payload(self) -> dict:
        out: dict = {
            "financial_period_id": self.period_id, "company_id": self.company_id,
            "fiscal_year_label": self.fiscal_year_label, "fiscal_period_code": self.fiscal_period_code,
            "period_classification": self.period_classification, "reporting_cadence": self.reporting_cadence,
            "reporting_context": self.reporting_context, "is_transition_or_stub": self.is_transition_or_stub,
            "origin": self.origin, "evidence_ids": list(self.evidence_ids),
        }
        if self.calendar_regime_id is not None:
            out["calendar_regime_id"] = self.calendar_regime_id
        if self.period_start_date is not None:
            out["period_start_date"] = self.period_start_date.isoformat()
        if self.period_end_date is not None:
            out["period_end_date"] = self.period_end_date.isoformat()
        return out

    @classmethod
    def from_dict(cls, data: Mapping) -> "FinancialPeriod":
        fy = data.get("fiscal_year_label") if "fiscal_year_label" in data else data.get("fiscal_year", "")
        fp = data.get("fiscal_period_code") if "fiscal_period_code" in data else data.get("fiscal_period", "")
        start = _parse_date(data.get("period_start_date") if "period_start_date" in data else data.get("start_date"))
        end = _parse_date(data.get("period_end_date") if "period_end_date" in data else data.get("end_date") or data.get("period_end"))
        origin = str(data.get("origin") or ("native" if end is not None else "legacy"))
        return cls(
            company_id=str(data.get("company_id") or ""), fiscal_year_label=str(fy), fiscal_period_code=str(fp),
            period_classification=str(data.get("period_classification") or "legacy_unknown"),
            reporting_cadence=str(data.get("reporting_cadence") or "unknown"),
            reporting_context=str(data.get("reporting_context") or ("legacy_unknown" if origin == "legacy" else "regular")),
            period_start_date=start, period_end_date=end, calendar_regime_id=data.get("calendar_regime_id"),
            origin=origin, evidence_ids=tuple(data.get("evidence_ids") or ()),
            financial_period_id=data.get("financial_period_id"),
        )


@dataclass(frozen=True)
class LegacyPeriodAttachment:
    """Append-only attachment binding legacy `(fiscal_year, fiscal_period)` slots to a `FinancialPeriod` (`S0-C1`)."""
    company_id: str
    fiscal_year: str
    fiscal_period: str
    financial_period_id: str
    scope_kind: str = "company_wide"
    group_key: str | None = None
    kpi_key: str | None = None
    basis_ref: str | None = None
    period_end: date | None = None
    attachment_status: str = "structural"
    evidence_ids: tuple[str, ...] = ()
    supersedes_attachment_id: str | None = None
    reverses: str | None = None
    reversal_reason: str | None = None
    attachment_id: str | None = None

    def __post_init__(self) -> None:
        if self.scope_kind not in ATTACHMENT_SCOPE_KINDS:
            raise ValueError(f"unknown scope_kind: {self.scope_kind!r}")
        if self.attachment_status not in ATTACHMENT_STATUSES:
            raise ValueError(f"unknown attachment_status: {self.attachment_status!r}")
        object.__setattr__(self, "fiscal_year", str(self.fiscal_year))
        object.__setattr__(self, "fiscal_period", str(self.fiscal_period))
        object.__setattr__(self, "period_end", _parse_date(self.period_end))
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids or ()))

    def to_payload(self) -> dict:
        out: dict = {
            "company_id": self.company_id, "fiscal_year": self.fiscal_year, "fiscal_period": self.fiscal_period,
            "scope_kind": self.scope_kind, "financial_period_id": self.financial_period_id,
            "attachment_status": self.attachment_status, "evidence_ids": list(self.evidence_ids),
        }
        for key in ("attachment_id", "group_key", "kpi_key", "basis_ref", "supersedes_attachment_id", "reverses", "reversal_reason"):
            if (val := getattr(self, key)) is not None:
                out[key] = val
        if self.period_end is not None:
            out["period_end"] = self.period_end.isoformat()
        return out

    @classmethod
    def from_dict(cls, data: Mapping) -> "LegacyPeriodAttachment":
        return cls(
            company_id=str(data["company_id"]), fiscal_year=str(data["fiscal_year"]),
            fiscal_period=str(data["fiscal_period"]), financial_period_id=str(data["financial_period_id"]),
            scope_kind=str(data.get("scope_kind") or "company_wide"), group_key=data.get("group_key"),
            kpi_key=data.get("kpi_key"), basis_ref=data.get("basis_ref"), period_end=_parse_date(data.get("period_end")),
            attachment_status=str(data.get("attachment_status") or "structural"),
            evidence_ids=tuple(data.get("evidence_ids") or ()),
            supersedes_attachment_id=data.get("supersedes_attachment_id"), reverses=data.get("reverses"),
            reversal_reason=data.get("reversal_reason"), attachment_id=data.get("attachment_id"),
        )


def financial_period_id_of(period: FinancialPeriod | Mapping) -> str:
    """Deterministic economic identity (`S0-C2`): excludes mutable labels for `native`, `'fp_leg_'` for `legacy`."""
    p = period if isinstance(period, FinancialPeriod) else FinancialPeriod.from_dict(period)
    end_text = p.period_end_date.isoformat() if p.period_end_date is not None else ""
    if p.origin == "legacy":
        return "fp_leg_" + _sha256_hex(f"{p.company_id}|{p.fiscal_year_label}|{p.fiscal_period_code}|{end_text}|{p.reporting_context}")[:32]
    start_text = p.period_start_date.isoformat() if p.period_start_date is not None else ""
    raw = f"{p.company_id}|{p.reporting_context}|{p.interval_kind}|{start_text}|{end_text}|{p.calendar_regime_id or ''}"
    return "fp_" + _sha256_hex(raw)[:32]


from .period_ops import (  # noqa: E402, F401 - re-exported cohesive operations API
    derivation_period_problem,
    duration_comparability,
    is_period_equivalent,
    period_containment,
    period_overlap_state,
    period_sort_key,
    regime_compatibility,
    window_applies_to_period,
)
