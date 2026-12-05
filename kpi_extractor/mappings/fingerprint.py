"""The backend's fingerprints, computed here exactly as PostgreSQL computes them, so a mapping keeps one identity on both
sides (quotiva-co/quotiva supabase/migrations 20261206100000_registry.sql `registry.mapping_id_of` and
20261205100800_l5_continuity_scope.sql `publication.owner_mapping_ref`).

Both hash a value as `jsonb` prints it: object keys shorter first, then bytewise; ", " and ": " separators; numbers as
the JSON text they were given (a Python float 1000000.0 is sent, stored and printed as 1000000.0)."""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal


def jsonb_text(value) -> str:
    """`value::jsonb::text` for a value sent as Python's `json` writes it."""
    if isinstance(value, dict):
        keys = sorted(value, key=lambda key: (len(key.encode()), key.encode()))
        return "{" + ", ".join(f"{json.dumps(key, ensure_ascii=False)}: {jsonb_text(value[key])}" for key in keys) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(jsonb_text(item) for item in value) + "]"
    if isinstance(value, float) and "e" in repr(value).lower():
        return format(Decimal(repr(value)), "f")    # numeric prints 1e-05 as 0.00001
    return json.dumps(value, ensure_ascii=False)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# What decides what a mapping reads and where it belongs (registry.mapping_id_of); never its evidence, origin or state.
MAPPING_ID_FIELDS = ("company_id", "group_key", "kpi_key", "definition_ref", "basis_ref", "source_kind", "locator",
                     "filing_types", "period_semantics", "unit", "scale", "effective_from", "effective_to", "version")
_TEXT_FIELDS = {"company_id", "group_key", "kpi_key", "definition_ref", "basis_ref", "source_kind", "period_semantics", "unit"}


def mapping_id_of(section: dict) -> str:
    """`map_<32 hex>`: registry.mapping_id_of over a `source_mappings` item. Text fields are taken as text (`->>`), the
    others as JSON (`->`); a missing field is null; the version defaults to 1."""
    parts = []
    for name in MAPPING_ID_FIELDS:
        value = section.get(name)
        if name == "version":
            value = int(value if value is not None else 1)
        elif name in _TEXT_FIELDS and value is not None:
            value = str(value)
        parts.append(value)
    return "map_" + sha256_hex(jsonb_text(parts))[:32]


def owner_mapping_ref(spec_version: int, line: str, stored_line) -> str:
    """`sources:spec<version>:<group>.<kpi>@<16 hex>`: publication.owner_mapping_ref of an active owner spec's line, from
    the line's JSON as stored in business_kpi_specs.sources.lines (Phase 2's mapping fingerprint, preserved)."""
    return f"sources:spec{int(spec_version)}:{line}@{sha256_hex(jsonb_text(stored_line))[:16]}"
