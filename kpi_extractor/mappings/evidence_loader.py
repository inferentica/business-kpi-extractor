"""Authoritative replay evidence loader protocol and fail-closed verification helpers (FDT-S4, CRI-03).

Replaces fail-open defaults (`"valid"`, caller reliability fallbacks, unverified corrective IDs) with strict,
source-backed verification against a callable `ReplayEvidenceLoader` (or `DictEvidenceLoader` adapter).
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Protocol, runtime_checkable

from .authority import AuthorityRefused

_UNRELIABLE_STATES = frozenset({
    "subject_to_non_reliance",
    "unknown_historical_reliability",
    "ambiguous_competing_replacements",
    "circular_replacement_chain",
    "unresolved_replacement_chain",
})


@runtime_checkable
class ReplayEvidenceLoader(Protocol):
    """Authoritative read-only loader returning the stored evidence record for `evidence_ref`, or None."""

    def __call__(self, evidence_ref: str) -> dict | None: ...


class DictEvidenceLoader:
    """In-memory adapter exposing a `dict[str, dict]` evidence store as a `ReplayEvidenceLoader`."""

    def __init__(self, store: dict[str, dict] | None):
        self._store = dict(store) if store is not None else {}

    def __call__(self, evidence_ref: str) -> dict | None:
        item = self._store.get(evidence_ref)
        return dict(item) if isinstance(item, dict) else None


def resolve_evidence_loader(
    evidence_loader: ReplayEvidenceLoader | None,
    evidence_store: dict[str, dict] | None,
) -> ReplayEvidenceLoader | None:
    if evidence_loader is not None:
        return evidence_loader
    if evidence_store is not None:
        return DictEvidenceLoader(evidence_store)
    return None


def _exact_decimal(value: object) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return dec if dec.is_finite() else None


def _values_match(actual: object, expected: object) -> bool:
    a, e = _exact_decimal(actual), _exact_decimal(expected)
    if a is None or e is None:
        return False
    tol = Decimal("0.000001") * max(Decimal(1), abs(e))
    return abs(a - e) <= tol


def _unit_matches(ev_unit: object, expected_unit: object, ev_currency: object, expected_currency: object) -> bool:
    if not isinstance(ev_unit, str) or not ev_unit.strip():
        return False
    eu, xu = ev_unit.strip(), str(expected_unit or "").strip()
    if not xu or eu == xu:
        return True
    # Allow ISO currency code vs generic "currency" when currencies agree.
    if xu == "currency" and expected_currency and eu.upper() == str(expected_currency).upper():
        return True
    if eu == "currency" and ev_currency and xu.upper() == str(ev_currency).upper():
        return True
    return False


def _is_intraday_cutoff(cutoff_str: str, cutoff_precision: str | None) -> bool:
    if cutoff_precision and cutoff_precision.strip().lower() in ("second", "minute", "intraday", "timestamp"):
        return True
    return "T" in cutoff_str or " " in cutoff_str.strip()


def _is_date_only_disclosed(ev: dict, ev_disclosed: str) -> bool:
    prec = str(ev.get("disclosed_precision") or "").strip().lower()
    if prec == "date":
        return True
    if prec in ("second", "minute", "intraday", "timestamp"):
        return False
    s = ev_disclosed.strip()
    return len(s) == 10 and "T" not in s and " " not in s


def _parse_date(raw: str) -> date | None:
    s = raw.strip()
    if len(s) != 10:
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _parse_utc_timestamp(raw: str) -> datetime | None:
    s = raw.strip()
    if not s or ("T" not in s and " " not in s):
        return None
    norm = f"{s[:-1]}+00:00" if s.endswith(("Z", "z")) else s
    try:
        dt = datetime.fromisoformat(norm)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc)


def _cutoff_problem(ev: dict, ev_disclosed: str, cutoff_str: str, cutoff_precision: str | None, ref: str) -> str | None:
    if not ev_disclosed:
        return f"post-cutoff or undated evidence refused for {ref!r}"
    if _is_intraday_cutoff(cutoff_str, cutoff_precision):
        cutoff_utc = _parse_utc_timestamp(cutoff_str)
        if cutoff_utc is None:
            return f"invalid or timezone-naive intraday cutoff {cutoff_str!r} refused for {ref!r}"
        if _is_date_only_disclosed(ev, ev_disclosed):
            ev_date = _parse_date(ev_disclosed)
            if ev_date is None:
                return f"unparseable disclosed_at {ev_disclosed!r} refused for {ref!r}"
            if ev_date > cutoff_utc.date():
                return f"post-cutoff or undated evidence refused for {ref!r}"
            if ev_date == cutoff_utc.date():
                return f"date-only evidence on same calendar day as intraday cutoff refused for {ref!r}"
            return None
        ev_utc = _parse_utc_timestamp(ev_disclosed)
        if ev_utc is None:
            return f"unparseable or timezone-naive intraday disclosed_at {ev_disclosed!r} refused for {ref!r}"
        if ev_utc > cutoff_utc:
            return f"post-cutoff intraday evidence refused for {ref!r}"
        return None

    cutoff_date = _parse_date(cutoff_str)
    if cutoff_date is None:
        return f"invalid cutoff date {cutoff_str!r} refused for {ref!r}"
    if _is_date_only_disclosed(ev, ev_disclosed):
        ev_date = _parse_date(ev_disclosed)
        if ev_date is None:
            return f"unparseable disclosed_at {ev_disclosed!r} refused for {ref!r}"
        if ev_date > cutoff_date:
            return f"post-cutoff or undated evidence refused for {ref!r}"
        return None
    ev_utc = _parse_utc_timestamp(ev_disclosed)
    if ev_utc is None:
        return f"unparseable or timezone-naive disclosed_at {ev_disclosed!r} refused for {ref!r}"
    if ev_utc.date() > cutoff_date:
        return f"post-cutoff or undated evidence refused for {ref!r}"
    return None


def verify_replay_evidence_record(
    ev: dict | None,
    *,
    ref: str,
    record,
    case,
    case_read: dict | None,
    expected_value: object | None,
    expected_unit: object | None,
    expected_currency: object | None,
    cutoff_str: str,
    cutoff_precision: str | None,
    require_value: bool = True,
) -> list[str]:
    """Fail-closed verification of one loaded evidence record against mapping, case, expectation, and cutoff."""
    if not isinstance(ev, dict):
        return [f"nonexistent or unverified evidence reference {ref!r}"]
    if ev.get("company_id") != record.company_id:
        return [f"evidence {ref!r} belongs to wrong company"]
    if ev.get("metric_key") != record.metric_key:
        return [f"evidence {ref!r} is for wrong metric"]
    if ev.get("definition_ref") != record.definition_ref or ev.get("basis_ref") != record.basis_ref:
        return [f"evidence {ref!r} has incompatible definition or basis"]
    if str(ev.get("fiscal_year")) != str(case.fiscal_year) or str(ev.get("fiscal_period")) != str(case.fiscal_period):
        return [f"evidence {ref!r} is for wrong financial period"]
    ev_acc = ev.get("accession")
    if not isinstance(ev_acc, str) or not ev_acc.strip() or ev_acc.strip() != str(case.target.accession):
        return [f"evidence {ref!r} accession {ev_acc!r} does not match target {case.target.accession!r}"]
    if ev.get("generated_by_mapping_id") == record.mapping_id or ev.get("self_generated"):
        return [f"self-generated evidence refused for {ref!r}"]

    # Cutoff & intraday precision parity (UTC-aware comparison; same-day date-only cannot satisfy intraday cutoff)
    ev_disclosed = str(ev.get("disclosed_at") or "").strip()
    if cutoff_err := _cutoff_problem(ev, ev_disclosed, cutoff_str, cutoff_precision, ref):
        return [cutoff_err]

    # CRI-03: fail-closed validity & reliability (ZERO "valid" default or caller fallback!)
    validity = ev.get("validity_status")
    if not isinstance(validity, str) or not validity.strip():
        return [f"evidence {ref!r} source validity is missing (fail-closed)"]
    if validity != "valid":
        return [f"evidence {ref!r} source validity is {validity!r}, not valid"]

    rel_status = ev.get("reliability_status")
    if not isinstance(rel_status, str) or not rel_status.strip():
        return [f"evidence {ref!r} reliability_status is missing (fail-closed)"]
    if "reliable_value_available" not in ev or not isinstance(ev.get("reliable_value_available"), bool):
        return [f"evidence {ref!r} reliable_value_available is missing (fail-closed)"]
    if not ev["reliable_value_available"] or rel_status in _UNRELIABLE_STATES:
        return [f"unavailable reliable expectation refused for {ref!r}: {rel_status}"]

    # Exact value, unit, and currency verification (always fail-closed)
    exp_val = expected_value if expected_value is not None else ((case_read or {}).get("value") if isinstance(case_read, dict) else None)
    if require_value or "value" in ev:
        if "value" not in ev or ev.get("value") is None:
            return [f"evidence {ref!r} is missing required numeric value"]
        if exp_val is None or not _values_match(ev.get("value"), exp_val):
            return [f"evidence {ref!r} value {ev.get('value')!r} does not match expected {exp_val!r}"]
    if not _unit_matches(ev.get("unit"), expected_unit or record.unit, ev.get("currency"), expected_currency):
        return [f"evidence {ref!r} unit {ev.get('unit')!r} does not match expected {(expected_unit or record.unit)!r}"]
    if expected_currency is not None:
        ev_cur = ev.get("currency")
        if not isinstance(ev_cur, str) or not ev_cur.strip() or ev_cur.strip().upper() != str(expected_currency).upper():
            return [f"evidence {ref!r} currency {ev_cur!r} does not match expected {expected_currency!r}"]
    return []


def verify_corrective_evidence(
    evidence_ids: tuple[str, ...],
    *,
    company_id: str,
    quarantine_event_id: str,
    loader: ReplayEvidenceLoader | None,
) -> None:
    """Fail-closed verification of corrective evidence IDs for quarantine recovery."""
    if loader is None:
        raise AuthorityRefused("quarantine recovery requires evidence_loader or evidence_store to verify corrective_evidence_ids")
    for ev_id in evidence_ids:
        ev = loader(ev_id)
        if not isinstance(ev, dict) or ev.get("company_id") != company_id:
            raise AuthorityRefused(f"corrective evidence {ev_id!r} missing or wrong issuer")
        if ev.get("addresses_quarantine_event_id") != quarantine_event_id:
            raise AuthorityRefused(f"corrective evidence {ev_id!r} does not address quarantine event {quarantine_event_id!r}")
