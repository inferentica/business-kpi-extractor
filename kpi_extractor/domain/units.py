"""Typed unit descriptor, ISO 4217 / XBRL UTR manifest (`units@1`), and compatibility rules (FDT-S1, AR08).

Validated against `tests/fixtures/units_v1/units_manifest.json` and `tests/fixtures/units_v1/cases.json` for
three-language parity with PostgreSQL SQL and TypeScript. Zero upward imports (stdlib only).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Mapping

MANIFEST_VERSION = "units@1"
SCHEMA_VERSION = 1

UNIT_CATEGORIES = frozenset({
    "monetary_currency",
    "percentage",
    "basis_points",
    "ratio_multiple",
    "discrete_count",
    "physical_quantity",
    "compound_physical",
    "per_unit_financial",
    "issuer_specific",
    "unknown",
})
UNIT_STATUSES = frozenset({"canonical", "issuer_specific", "unknown"})
CONVERSION_AUTHORITIES = frozenset({"none", "lossless_decimal_scale", "issuer_disclosed_factor"})

ISO_4217_CODES = frozenset({
    "AED", "AFN", "ALL", "AMD", "ANG", "AOA", "ARS", "AUD", "AWG", "AZN",
    "BAM", "BBD", "BDT", "BGN", "BHD", "BIF", "BMD", "BND", "BOB", "BRL", "BSD", "BTN", "BWP", "BYN", "BZD",
    "CAD", "CDF", "CHF", "CLP", "CNY", "COP", "CRC", "CUP", "CVE", "CZK",
    "DJF", "DKK", "DOP", "DZD", "EGP", "ERN", "ETB", "EUR", "FJD", "FKP",
    "GBP", "GEL", "GHS", "GIP", "GMD", "GNF", "GTQ", "GYD",
    "HKD", "HNL", "HTG", "HUF", "IDR", "ILS", "INR", "IQD", "IRR", "ISK",
    "JMD", "JOD", "JPY", "KES", "KGS", "KHR", "KMF", "KPW", "KRW", "KWD", "KYD", "KZT",
    "LAK", "LBP", "LKR", "LRD", "LSL", "LYD",
    "MAD", "MDL", "MGA", "MKD", "MMK", "MNT", "MOP", "MRU", "MUR", "MVR", "MWK", "MXN", "MYR", "MZN",
    "NAD", "NGN", "NIO", "NOK", "NPR", "NZD", "OMR",
    "PAB", "PEN", "PGK", "PHP", "PKR", "PLN", "PYG", "QAR", "RON", "RSD", "RUB", "RWF",
    "SAR", "SBD", "SCR", "SDG", "SEK", "SGD", "SHP", "SLE", "SOS", "SRD", "SSP", "STN", "SYP", "SZL",
    "THB", "TJS", "TMT", "TND", "TOP", "TRY", "TTD", "TWD", "TZS",
    "UAH", "UGX", "USD", "UYU", "UZS", "VED", "VES", "VND", "VUV", "WST",
    "XAF", "XCD", "XDR", "XOF", "XPF", "YER", "ZAR", "ZMW", "ZWL",
})

CANONICAL_UNITS: dict[str, frozenset[str]] = {
    "percentage": frozenset({"percent"}),
    "basis_points": frozenset({"bps"}),
    "ratio_multiple": frozenset({"ratio", "multiple", "times"}),
    "discrete_count": frozenset({
        "count", "shares", "memberships", "subscribers", "users", "customers",
        "accounts", "stores", "locations", "employees", "advisors", "nights",
        "rooms", "aircraft", "vehicles", "cars", "carloads", "contracts",
        "transactions", "orders", "shipments", "units", "properties", "vessels",
    }),
    "physical_quantity": frozenset({
        "W", "kW", "MW", "GW",
        "Wh", "kWh", "MWh", "GWh", "TWh",
        "gal", "gallon", "bbl", "boe", "Mcf", "MMcf", "Bcf", "MMBtu", "therm",
        "kg", "t", "tonne", "lb", "oz", "toz",
        "m", "km", "mi", "ft", "sqft", "sqm", "acre", "hectare",
        "L", "m3", "TB", "PB", "byte",
    }),
    "compound_physical": frozenset({
        "contracts_per_trading_day", "barrels_per_day", "boe_per_day",
        "Mcf_per_day", "MWh_per_day", "rpm", "asm", "passenger_miles",
        "seat_miles", "ton_miles", "miles_per_gallon",
    }),
    "per_unit_financial": frozenset({
        "USD_per_share", "USD_per_year", "USD_per_month", "USD_per_day",
        "USD_per_trading_day", "USD_per_car", "USD_per_gallon", "USD_per_bbl",
        "USD_per_boe", "USD_per_MWh", "USD_per_kWh", "USD_per_Mcf",
        "USD_per_user", "USD_per_subscriber", "USD_per_night", "USD_per_sqft",
        "USD_per_unit", "USD_per_ton", "USD_per_oz",
    }),
}

XBRL_UTR_MAP: dict[str, tuple[str, str]] = {
    "xbrli:pure": ("ratio_multiple", "ratio"),
    "xbrli:shares": ("discrete_count", "shares"),
    "utr:MW": ("physical_quantity", "MW"),
    "utr:MWh": ("physical_quantity", "MWh"),
    "utr:kW": ("physical_quantity", "kW"),
    "utr:kWh": ("physical_quantity", "kWh"),
    "utr:GW": ("physical_quantity", "GW"),
    "utr:GWh": ("physical_quantity", "GWh"),
    "utr:gal": ("physical_quantity", "gallon"),
    "utr:bbl": ("physical_quantity", "bbl"),
    "utr:boe": ("physical_quantity", "boe"),
    "utr:Mcf": ("physical_quantity", "Mcf"),
    "utr:MMBtu": ("physical_quantity", "MMBtu"),
    "utr:sqft": ("physical_quantity", "sqft"),
    "utr:sqm": ("physical_quantity", "sqm"),
    "utr:oz": ("physical_quantity", "oz"),
    "utr:T": ("physical_quantity", "tonne"),
}

INCOMPATIBLE_DIMENSION_PAIRS: frozenset[frozenset[str]] = frozenset({
    frozenset({"MW", "MWh"}),
    frozenset({"kW", "kWh"}),
    frozenset({"GW", "GWh"}),
    frozenset({"percent", "bps"}),
    frozenset({"bbl", "Mcf"}),
    frozenset({"USD_per_year", "USD"}),
})

_ISSUER_SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_PER_UNIT_CODE_RE = re.compile(r"^([A-Z]{3})_per_[A-Za-z][A-Za-z0-9_]{0,47}$")
_XBRL_SIMPLE_ISO_RE = re.compile(r"^iso4217:([A-Z]{3})$")
_XBRL_COMPOUND_RE = re.compile(r"^([A-Za-z_][\w.-]*:[A-Za-z_][\w.-]*)/([A-Za-z_][\w.-]*:[A-Za-z_][\w.-]*)$")
_CANONICAL_ONLY_NON_MONETARY = frozenset({"percentage", "basis_points", "ratio_multiple"})
_FLEX_NON_MONETARY = frozenset({"discrete_count", "physical_quantity", "compound_physical"})


@dataclass(frozen=True)
class UnitDescriptor:
    """Typed financial/physical unit descriptor (`units@1`)."""
    unit_status: str
    category: str
    unit_code: str
    currency: str | None = None
    numerator: dict | None = None
    denominator: dict | None = None
    printed_scale_exp: int = 0
    normalization_factor: int | float = 1
    original_source_representation: str = ""
    conversion_authority: str = "none"
    manifest_version: str = MANIFEST_VERSION
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict:
        out: dict = {
            "schema_version": self.schema_version,
            "unit_status": self.unit_status,
            "category": self.category,
            "unit_code": self.unit_code,
            "currency": self.currency,
            "printed_scale_exp": self.printed_scale_exp,
            "normalization_factor": self.normalization_factor,
            "original_source_representation": self.original_source_representation,
            "conversion_authority": self.conversion_authority,
            "manifest_version": self.manifest_version,
        }
        if self.numerator is not None:
            out["numerator"] = dict(self.numerator)
        if self.denominator is not None:
            out["denominator"] = dict(self.denominator)
        return out

    @classmethod
    def from_dict(cls, data: Mapping) -> "UnitDescriptor":
        return cls(
            unit_status=str(data.get("unit_status") or ""),
            category=str(data.get("category") or ""),
            unit_code=str(data.get("unit_code") or ""),
            currency=data.get("currency"),
            numerator=dict(data["numerator"]) if isinstance(data.get("numerator"), Mapping) else None,
            denominator=dict(data["denominator"]) if isinstance(data.get("denominator"), Mapping) else None,
            printed_scale_exp=data.get("printed_scale_exp", 0),
            normalization_factor=data.get("normalization_factor", 1),
            original_source_representation=str(data.get("original_source_representation") or ""),
            conversion_authority=str(data.get("conversion_authority") or "none"),
            manifest_version=str(data.get("manifest_version") or MANIFEST_VERSION),
            schema_version=data.get("schema_version", SCHEMA_VERSION),
        )


def is_iso_4217_code(code: str | None) -> bool:
    """Whether `code` is a valid 3-letter ISO 4217 alphabetic currency code in `units@1`."""
    return isinstance(code, str) and code in ISO_4217_CODES


def parse_xbrl_unit(unit_text: str | None) -> tuple[str | None, str | None, str | None]:
    """Parse XBRL OIM/UTR unit (`iso4217:USD`, `iso4217:USD/utr:gal`, `utr:MWh`) -> `(currency, numerator, denominator)`."""
    text = str(unit_text or "").strip()
    if not text:
        return None, None, None
    if match := _XBRL_SIMPLE_ISO_RE.fullmatch(text):
        code = match.group(1)
        return (code if is_iso_4217_code(code) else None), text, None
    if match := _XBRL_COMPOUND_RE.fullmatch(text):
        num, den = match.group(1), match.group(2)
        num_iso = _XBRL_SIMPLE_ISO_RE.fullmatch(num)
        den_iso = _XBRL_SIMPLE_ISO_RE.fullmatch(den)
        if num_iso and not den_iso and is_iso_4217_code(num_iso.group(1)):
            return num_iso.group(1), num, den
        return None, num, den
    return None, text, None


def xbrl_unit_to_descriptor(unit_text: str | None) -> UnitDescriptor | None:
    """Build a `UnitDescriptor` from a standard or compound XBRL unit string, or None if unrecognized."""
    text = str(unit_text or "").strip()
    if not text:
        return None
    cur, num, den = parse_xbrl_unit(text)
    if cur and den is None:
        return UnitDescriptor("canonical", "monetary_currency", cur, currency=cur, original_source_representation=text)
    if cur and den is not None:
        den_cat, den_code = XBRL_UTR_MAP.get(den, ("issuer_specific", den.split(":")[-1]))
        code = f"{cur}_per_{den_code}"
        status = "canonical" if (code in CANONICAL_UNITS["per_unit_financial"] or _PER_UNIT_CODE_RE.fullmatch(code)) else "issuer_specific"
        return UnitDescriptor(
            status, "per_unit_financial", code, currency=cur,
            numerator={"category": "monetary_currency", "code": cur},
            denominator={"category": den_cat, "code": den_code},
            original_source_representation=text,
        )
    if text in XBRL_UTR_MAP:
        cat, code = XBRL_UTR_MAP[text]
        return UnitDescriptor("canonical", cat, code, original_source_representation=text)
    return None


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_positive(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def _part_valid(part: object) -> bool:
    return (isinstance(part, Mapping)
            and isinstance(part.get("category"), str) and part["category"] in UNIT_CATEGORIES
            and isinstance(part.get("code"), str) and bool(part["code"].strip()))


def _as_dict(descriptor: UnitDescriptor | Mapping) -> Mapping:
    return descriptor.to_dict() if isinstance(descriptor, UnitDescriptor) else descriptor


def _conversion_problem(authority: object, scale_exp: object, norm_factor: object) -> str | None:
    if authority not in CONVERSION_AUTHORITIES:
        return f"unit_descriptor has invalid conversion_authority {authority!r}"
    if not _is_int(scale_exp) or not (-18 <= scale_exp <= 18):  # type: ignore[operator]
        return "unit_descriptor printed_scale_exp must be an integer in -18..18"
    if not _is_finite_positive(norm_factor):
        return "unit_descriptor normalization_factor must be a finite positive number"
    if authority == "none":
        if scale_exp != 0 or norm_factor != 1:
            return "conversion_authority 'none' requires printed_scale_exp=0 and normalization_factor=1"
    elif authority == "lossless_decimal_scale":
        expected = 10 ** scale_exp  # type: ignore[operator]
        if abs(float(norm_factor) - float(expected)) > 1e-12 * max(1.0, float(expected)):  # type: ignore[arg-type]
            return f"lossless_decimal_scale normalization_factor {norm_factor} disagrees with 10**{scale_exp}"
    return None


def unit_descriptor_problem(
    descriptor: UnitDescriptor | Mapping | None,
    obs_unit: str | None = None,
    obs_currency: str | None = None,
) -> str | None:
    """Validate a `unit_descriptor` against `units@1` and its observation's `(unit, currency)`. Returns problem or None."""
    if descriptor is None:
        return None
    if not isinstance(descriptor, (UnitDescriptor, Mapping)):
        return "unit_descriptor must be an object"
    d = _as_dict(descriptor)
    if d.get("schema_version") != SCHEMA_VERSION:
        return f"unit_descriptor schema_version must be {SCHEMA_VERSION}"
    if d.get("manifest_version") != MANIFEST_VERSION:
        return f"unit_descriptor manifest_version must be {MANIFEST_VERSION}"

    status, category, code, currency = d.get("unit_status"), d.get("category"), d.get("unit_code"), d.get("currency")
    if status not in UNIT_STATUSES:
        return f"unit_descriptor has invalid unit_status {status!r}"
    if category not in UNIT_CATEGORIES:
        return f"unit_descriptor has invalid category {category!r}"
    if obs_unit == "unknown" and category != "unknown":
        return "observation unit 'unknown' requires unknown unit_descriptor"
    if category == "unknown" or status == "unknown" or code == "unknown":
        if not (status == "unknown" and category == "unknown" and code == "unknown" and currency is None and obs_currency is None):
            return "unknown unit_descriptor requires unit_status='unknown', category='unknown', unit_code='unknown', and null currency"
        return "unit_descriptor has unknown unit status and must be held from publication"
    if not isinstance(code, str) or not code.strip():
        return "unit_descriptor lacks unit_code"
    if conv_err := _conversion_problem(d.get("conversion_authority"), d.get("printed_scale_exp"), d.get("normalization_factor")):
        return conv_err
    orig = d.get("original_source_representation")
    if not isinstance(orig, str) or not orig.strip():
        return "unit_descriptor lacks original_source_representation"

    if category == "monetary_currency":
        if status != "canonical":
            return "monetary_currency unit_descriptor requires unit_status='canonical'"
        if not currency:
            return "monetary_currency unit_descriptor requires currency"
        if not is_iso_4217_code(currency):
            return f"monetary_currency currency {currency!r} is not a valid ISO 4217 code"
        if code != currency:
            return f"monetary_currency unit_code {code!r} must match currency {currency!r}"
        if (obs_unit is not None or obs_currency is not None) and obs_currency != currency:
            return f"observation currency {obs_currency!r} disagrees with descriptor currency {currency!r}"
        return None

    if category == "per_unit_financial":
        if status not in ("canonical", "issuer_specific"):
            return f"per_unit_financial unit_descriptor requires canonical or issuer_specific status, got {status!r}"
        if not currency:
            return "per_unit_financial unit_descriptor requires currency"
        if not is_iso_4217_code(currency):
            return f"per_unit_financial currency {currency!r} is not a valid ISO 4217 code"
        if (obs_unit is not None or obs_currency is not None) and obs_currency != currency:
            return f"observation currency {obs_currency!r} disagrees with descriptor currency {currency!r}"
        if not _part_valid(d.get("numerator")):
            return "per_unit_financial unit_descriptor requires numerator"
        if not _part_valid(d.get("denominator")):
            return "per_unit_financial unit_descriptor requires denominator"
        per_match = _PER_UNIT_CODE_RE.fullmatch(code)
        per_ok = per_match is not None and per_match.group(1) == currency
        if status == "canonical":
            in_manifest = code in CANONICAL_UNITS["per_unit_financial"] and code.startswith(f"{currency}_per_")
            if not in_manifest and not per_ok:
                return f"per_unit_financial canonical unit_code {code!r} does not match currency {currency!r}"
        elif not (_ISSUER_SLUG_RE.fullmatch(code) or per_ok):
            return f"per_unit_financial issuer_specific unit_code {code!r} is not a valid slug"
        return None

    # All non-monetary categories forbid currency on both descriptor and observation
    if currency is not None:
        return f"{category} unit_descriptor must not carry currency {currency!r}"
    if obs_currency is not None:
        return f"{category} observation must not carry currency {obs_currency!r}"

    if category in _CANONICAL_ONLY_NON_MONETARY:
        if status != "canonical":
            return f"{category} unit_descriptor requires unit_status='canonical'"
        if code not in CANONICAL_UNITS[category]:
            return f"canonical unit_code {code!r} is not in units@1 category {category!r}"
    elif category in _FLEX_NON_MONETARY:
        if status == "canonical":
            if code not in CANONICAL_UNITS[category]:
                return f"canonical unit_code {code!r} is not in units@1 category {category!r}"
        elif status == "issuer_specific":
            if not _ISSUER_SLUG_RE.fullmatch(code):
                return f"issuer_specific unit_code {code!r} is not a valid slug"
        else:
            return f"{category} unit_descriptor requires canonical or issuer_specific status"
    elif category == "issuer_specific":
        if status != "issuer_specific":
            return "issuer_specific category requires unit_status='issuer_specific'"
        if not _ISSUER_SLUG_RE.fullmatch(code):
            return f"issuer_specific unit_code {code!r} is not a valid slug"
    return None


def unit_arithmetic_problem(a: UnitDescriptor | Mapping | None, b: UnitDescriptor | Mapping | None) -> str | None:
    """Check whether two typed unit descriptors may be added/subtracted without unstated conversion."""
    if a is None or b is None:
        return "unit_descriptor is required on both inputs for arithmetic compatibility"
    da, db = _as_dict(a), _as_dict(b)
    if da.get("unit_status") == "unknown" or db.get("unit_status") == "unknown":
        return "unknown unit_status blocks arithmetic"
    if da.get("category") == "unknown" or db.get("category") == "unknown":
        return "unknown unit category blocks arithmetic"
    if da.get("category") != db.get("category"):
        return f"incompatible unit categories: {da.get('category')} vs {db.get('category')}"
    if da.get("currency") != db.get("currency"):
        return f"incompatible currencies: {da.get('currency')} vs {db.get('currency')}"
    if da.get("unit_code") != db.get("unit_code"):
        return f"incompatible unit codes: {da.get('unit_code')} vs {db.get('unit_code')}"
    if da.get("numerator") != db.get("numerator") or da.get("denominator") != db.get("denominator"):
        return "incompatible compound unit numerator or denominator"
    return None


def is_temporal_summable(temporal_semantics: str | None, temporal_aggregation_rule: str | None = None) -> bool:
    """Whether a metric may be summed/subtracted across time (`FY = Q1+..+Q4`, `Q4 = FY-9M`, TTM)."""
    if temporal_semantics != "period_flow":
        return False
    return temporal_aggregation_rule in (None, "sum_disjoint_flows")
