"""Shared leaf primitives for FDT-S2/S3 registry request builders (avoids circular imports)."""
from __future__ import annotations

import re
import uuid

_NAMESPACE = uuid.UUID("6f0e3a52-4b49-4c5f-9a3e-7d2f1a0c3b11")
_OPEN_SLUG = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

REVERSAL_KINDS = frozenset({"quotiva_correction", "interval_split", "issuer_retraction"})
EVIDENCE_PRECISIONS = frozenset({"date", "minute", "second", "unknown"})
FDT_V1_FAMILIES = frozenset({
    "revenue", "profitability", "cost_expense", "financial_position",
    "client_assets_and_flows", "cash_flow_and_capital", "business_volume",
    "operating_scale_and_activity", "market_benchmark",
})


def is_valid_open_slug(value: str | None) -> bool:
    return isinstance(value, str) and bool(_OPEN_SLUG.fullmatch(value))


def stable_uuid(*parts: str) -> str:
    """A deterministic UUID for a record, so a retried operation sends the same request (I-1)."""
    return str(uuid.uuid5(_NAMESPACE, "|".join(parts)))


def _check_paired_precision(known_from: str | None, precision: str | None, zone: str | None, label: str) -> None:
    if precision is not None and precision not in EVIDENCE_PRECISIONS:
        raise ValueError(f"{label} precision must be one of {sorted(EVIDENCE_PRECISIONS)}, got {precision!r}")
    is_unknown = (precision or "unknown") == "unknown"
    if is_unknown != (known_from is None):
        raise ValueError(f"{label}: precision='unknown' (or None) requires known_from=None, and vice versa")
    if precision == "date" and not (zone and zone.strip()):
        raise ValueError(f"{label}: precision='date' requires non-empty timezone")
