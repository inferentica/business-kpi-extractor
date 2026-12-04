"""The backend's owner-mapping fingerprint, as `l5_slots` returns it in `owner_mappings` (TEST STAND-IN: the backend
computes it in SQL from the active owner spec's stored line JSON; the Main Lane regenerates fixtures once both land).

`sources:spec<version>:<group>.<kpi>@<first 16 hex of sha256(line JSON as PostgreSQL jsonb prints it)>`. jsonb prints
object keys shorter first, then bytewise, with ", " and ": " separators."""
import hashlib
import json


def jsonb_text(value) -> str:
    if isinstance(value, dict):
        keys = sorted(value, key=lambda key: (len(key.encode()), key.encode()))
        return "{" + ", ".join(f"{json.dumps(key, ensure_ascii=False)}: {jsonb_text(value[key])}" for key in keys) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(jsonb_text(item) for item in value) + "]"
    return json.dumps(value, ensure_ascii=False)


def owner_mappings(company_id: str, spec: dict) -> list[dict]:
    """`l5_slots`' `owner_mappings` for an owner spec: one per line of `sources.lines`."""
    return [{"company_id": company_id, "line": line,
             "mapping_ref": f"sources:spec{spec['version']}:{line}@"
                            f"{hashlib.sha256(jsonb_text(stored).encode()).hexdigest()[:16]}"}
            for line, stored in (spec.get("sources") or {}).get("lines", {}).items()]


def by_line(mappings: list[dict]) -> dict:
    return {m["line"]: m["mapping_ref"] for m in mappings}
