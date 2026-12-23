"""24-component V2/FDT capability matrix, market-cutoff precision, and leakage guards (P4-10, OD-3).

Strictly enforces:
- `exact: True` is NEVER returned solely from table/column existence; actual reconstructed native state,
  completeness/evidence metadata, pinned `system_as_of_feed_seq`, and attached manifest integrity are verified.
- Date-only market cutoffs never invent `23:59:59.999999+00:00`: they pass `(YYYY-MM-DDT00:00:00+00:00, "date")`
  to match `publication.notice_eligibility_at(..., 'date')` semantics.
- `v2_future_dates()` fails closed on naive timestamps, malformed dates, and date-only values on intraday cutoffs.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Iterable

from .state_provider import future_dates

NOT_EXACT_BY_DEFAULT = ("v1_specifications", "curations_rejections", "learned_rules", "runtime_manifest_state")

_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")

_SYSTEM_SEQ_REQUIRED_COMPONENTS: frozenset[str] = frozenset({
    "public_series_keys",
    "mapping_definitions_versions",
    "mapping_lifecycle_states",
    "owner_decisions",
    "taxonomy_versions_manifests",
    "financial_period_identities_regimes",
    "hardened_public_key_continuity",
})

_NATIVE_REGISTRY_KEYS: tuple[str, ...] = (
    "entities",
    "metrics",
    "definitions",
    "bases",
    "names",
    "links",
    "relationships",
    "mappings",
    "classification_assertions",
    "entity_hierarchy_edges",
    "entity_annotations",
    "analytical_groups",
    "analytical_group_constraints",
    "framework_parents",
    "framework_memberships",
    "analytical_defaults",
    "candidates",
)

_NATIVE_TOP_LEVEL_KEYS: tuple[str, ...] = (
    "observations",
    "source_documents",
    "disclosure_notices",
    "key_assignments",
    "financial_periods",
    "calendar_regimes",
)


@dataclass(frozen=True)
class CapabilitySpec:
    number: int
    name: str
    source: str
    origin: str  # "phase4_d1" (#1-#15) or "fdt_plan_s4" (#16-#24)
    temporal_semantics: str
    exact_when_present: bool
    note: str


# Full 24-component capability matrix:
#   #1-#15: Phase 4 System Design §3.5 D1
#   #16-#24: FDT Consumer Audit & Implementation Plan §4 P4-10
CAPABILITY_MATRIX: tuple[CapabilitySpec, ...] = (
    CapabilitySpec(1, "published_observations", "publication.observations + publication.served_at", "phase4_d1",
                   "market (source_published_at/period_end) & system (feed_seq/system_published_at)", True,
                   "Exact for native V2; partial if legacy_unknown observations lack original system_published_at."),
    CapabilitySpec(2, "registry_entities_metrics", "registry.entities, registry.metrics, registry.company_view",
                   "phase4_d1", "known_from & feed_seq", True,
                   "Append-only with reversals after P4-06 names known_from fix."),
    CapabilitySpec(3, "definitions_reporting_bases", "publication.definitions, publication.bases", "phase4_d1",
                   "known_from & feed_seq", True, "Exact for native V2; legacy metrics may lack formal definition text."),
    CapabilitySpec(4, "identity_relationships", "publication.relationships", "phase4_d1",
                   "effective_from, known_from & feed_seq", True, "Append-only with reversals."),
    CapabilitySpec(5, "memberships_aliases", "publication.memberships, registry.names", "phase4_d1",
                   "effective_from, known_from & feed_seq", True, "Append-only with reversals after P4-06."),
    CapabilitySpec(6, "public_series_keys", "publication.key_assignments", "phase4_d1", "feed_seq & known_from", True,
                   "Exact for native V2; pre-V2 orphan keys remain flagged."),
    CapabilitySpec(7, "mapping_definitions_versions", "registry.source_mappings", "phase4_d1",
                   "feed_seq & known_from", True, "Versioned V2 mappings only; V1 spec sources are unversioned."),
    CapabilitySpec(8, "mapping_lifecycle_states", "registry.mapping_states", "phase4_d1",
                   "feed_seq & known_from", True, "Append-only mapping state log."),
    CapabilitySpec(9, "owner_decisions", "publication.relationships / registry.mapping_states (owner)", "phase4_d1",
                   "feed_seq & known_from", True, "Exact for native V2 owner records; pre-V2 ad-hoc edits unrecorded."),
    CapabilitySpec(10, "v1_specifications", "public.business_kpi_specs", "phase4_d1", "latest-only in V1", False,
                   "V1 specs are overwritten in place without a historical spec ledger."),
    CapabilitySpec(11, "curations_rejections", "review_candidates / publication.publish_refusals", "phase4_d1",
                   "feed_seq / recorded_at", False,
                   "V1 curations/rejections not reconstructed; V2 refusals require P4-12 publish_refusals."),
    CapabilitySpec(12, "learned_rules", "local rule files / explicit learned_rules_sha256", "phase4_d1",
                   "manifest SHA pin only", False,
                   "No DB time-series ledger; requires explicit learned_rules_sha256 or rules_pinned in manifest."),
    CapabilitySpec(13, "filing_availability", "public.business_kpi_filings / archive MANIFEST.jsonl", "phase4_d1",
                   "market (filed_at/disclosed_at <= cutoff)", True, "Exact within cached archive coverage."),
    CapabilitySpec(14, "source_documents_evidence", "publication.source_documents, publication.evidence", "phase4_d1",
                   "disclosed_at & feed_seq", True, "Exact for native V2; legacy rows carry legacy_unknown."),
    CapabilitySpec(15, "runtime_manifest_state", "P4-11 replay manifest", "phase4_d1", "run-scoped immutable manifest",
                   False, "Exact only when a validated P4-11 replay manifest matches its canonical SHA-256."),
    CapabilitySpec(16, "classification_assertions", "registry.classification_assertions", "fdt_plan_s4",
                   "evidence_known_from, classified_at & feed_seq", True,
                   "Pre-S2 classification returns 'unknown' (never fabricated)."),
    CapabilitySpec(17, "taxonomy_versions_manifests", "registry.taxonomy_versions + taxonomy_version_states",
                   "fdt_plan_s4", "feed_seq & manifest SHA-256", True,
                   "Immutable taxonomy version manifests recorded in registry."),
    CapabilitySpec(18, "typed_unit_descriptors_registry", "observations.unit_descriptor / unit registry",
                   "fdt_plan_s4", "schema version & feed_seq", True,
                   "Standards-aligned typed unit descriptors (ISO 4217 / XBRL UTR / SI)."),
    CapabilitySpec(19, "financial_period_identities_regimes", "registry.financial_periods, registry.calendar_regimes",
                   "fdt_plan_s4", "period dates, known_from & feed_seq", True,
                   "Issuer-scoped immutable financial periods and calendar regimes."),
    CapabilitySpec(20, "structural_entity_relationships_annotations",
                   "registry.entity_hierarchy_edges, registry.entity_annotations", "fdt_plan_s4",
                   "effective_from, known_from & feed_seq", True,
                   "Versioned point-in-time entity hierarchy edges and open entity-kind annotations."),
    CapabilitySpec(21, "analytical_groups_frameworks_multiaxis",
                   "registry.analytical_groups, analytical_group_constraints, publication.memberships", "fdt_plan_s4",
                   "effective_from, known_from & feed_seq", True,
                   "Analytical group constraints and multi-axis qualified memberships."),
    CapabilitySpec(22, "parent_financial_measures_completeness", "publication.framework_parents", "fdt_plan_s4",
                   "effective_from, known_from & feed_seq", True,
                   "Framework-scoped parent financial measures and completeness scopes."),
    CapabilitySpec(23, "hardened_public_key_continuity", "publication.key_assignments + key_lookup", "fdt_plan_s4",
                   "feed_seq & relationship provenance", True,
                   "5-state key continuity semantics with positive complete-set verification."),
    CapabilitySpec(24, "disclosure_reliability_notices_resolutions",
                   "publication.disclosure_notices + reliability_by_series", "fdt_plan_s4",
                   "known_from & feed_seq", True,
                   "Append-only disclosure reliability notices and partial resolutions."),
)

CAPABILITY_BY_NAME: dict[str, CapabilitySpec] = {c.name: c for c in CAPABILITY_MATRIX}
ALL_CAPABILITY_NAMES: tuple[str, ...] = tuple(c.name for c in CAPABILITY_MATRIX)


def normalize_market_cutoff(market_cutoff: date | str) -> tuple[date, str, str]:
    """Return `(cutoff_date, cutoff_timestamptz_iso, precision)` without inventing end-of-day precision."""
    if isinstance(market_cutoff, datetime):
        if market_cutoff.tzinfo is None or market_cutoff.utcoffset() is None:
            raise ValueError("market_cutoff timestamp must include a timezone offset")
        dt_utc = market_cutoff.astimezone(timezone.utc)
        return dt_utc.date(), dt_utc.isoformat(), "timestamp"
    if isinstance(market_cutoff, date):
        return market_cutoff, f"{market_cutoff.isoformat()}T00:00:00+00:00", "date"
    text = str(market_cutoff).strip()
    if not text:
        raise ValueError("market_cutoff is required")
    if _DATE_ONLY_RE.match(text):
        d = date.fromisoformat(text)
        return d, f"{d.isoformat()}T00:00:00+00:00", "date"
    normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"market_cutoff timestamp must include a timezone offset: {text}")
    dt_utc = dt.astimezone(timezone.utc)
    return dt_utc.date(), dt_utc.isoformat(), "timestamp"


def _date_leak_reason(raw: object, cutoff_d: date, cutoff_dt: datetime | None, cutoff_precision: str) -> str | None:
    """Fail-closed comparison of a single date/timestamp value against `market_cutoff`."""
    if raw is None or raw == "":
        return None
    text = str(raw).strip()
    if not text:
        return None
    if _DATE_ONLY_RE.match(text):
        try:
            val_date = date.fromisoformat(text)
        except ValueError:
            return f"unparseable:{text[:25]}"
        if cutoff_precision == "timestamp" and cutoff_dt is not None:
            if val_date > cutoff_d:
                return f"{text} > {cutoff_dt.isoformat()}"
            if val_date == cutoff_d:
                return f"{text} (date-only on intraday cutoff {cutoff_dt.isoformat()})"
            return None
        return f"{text} > {cutoff_d.isoformat()}" if val_date > cutoff_d else None
    normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return f"unparseable:{text[:25]}"
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return f"naive_timestamp:{text[:25]}"
    val_utc = parsed.astimezone(timezone.utc)
    if cutoff_precision == "date":
        if val_utc.date() > cutoff_d:
            return f"{val_utc.isoformat()} > {cutoff_d.isoformat()}"
        return None
    if cutoff_dt is not None and val_utc > cutoff_dt:
        return f"{val_utc.isoformat()} > {cutoff_dt.isoformat()}"
    return None


# All V2 sections inspected by the leakage guard (Market As-of boundary).
_V2_DATED: dict[str, tuple[str, ...]] = {
    "observations": ("known_from", "disclosed_at", "source_published_at", "filed_at", "period_end"),
    "relationships": ("known_from", "disclosed_at", "source_published_at", "filed_at", "period_end"),
    "mappings": ("known_from", "disclosed_at", "source_published_at", "filed_at", "period_end"),
    "classification_assertions": ("known_from", "evidence_known_from", "classified_at", "disclosed_at",
                                  "source_published_at", "filed_at", "period_end"),
    "disclosure_notices": ("known_from", "disclosed_at", "source_published_at", "filed_at", "period_end"),
    "source_documents": ("known_from", "disclosed_at", "source_published_at", "filed_at", "period_end"),
    "filings": ("known_from", "disclosed_at", "source_published_at", "filed_at", "period_end"),
    "entity_hierarchy_edges": ("known_from", "disclosed_at", "source_published_at", "filed_at", "period_end"),
    "analytical_group_constraints": ("known_from", "classified_at", "disclosed_at", "source_published_at",
                                     "filed_at", "period_end"),
    "framework_parents": ("known_from", "disclosed_at", "source_published_at", "filed_at", "period_end"),
    "basis_transitions": ("known_from", "disclosed_at", "source_published_at", "filed_at", "period_end"),
    "calendar_regimes": ("known_from", "disclosed_at"),
    "financial_periods": ("period_end_date",),
}

_REGISTRY_EXTRA_DATED: dict[str, tuple[str, ...]] = {
    "entities": ("known_from", "disclosed_at"),
    "metrics": ("known_from", "disclosed_at"),
    "definitions": ("known_from", "disclosed_at"),
    "bases": ("known_from", "disclosed_at"),
    "names": ("known_from", "disclosed_at"),
    "links": ("known_from", "disclosed_at"),
    "entity_annotations": ("known_from", "disclosed_at"),
    "framework_memberships": ("known_from", "disclosed_at"),
    "analytical_groups": ("known_from", "disclosed_at"),
    "analytical_defaults": ("known_from", "disclosed_at"),
}


def _scan_rows(rows: object, label: str, fields: tuple[str, ...], cutoff_d: date, cutoff_dt: datetime | None,
               precision: str, leaks: list[str]) -> None:
    if not isinstance(rows, list):
        return
    for row in rows:
        if not isinstance(row, dict):
            continue
        for field in fields:
            reason = _date_leak_reason(row.get(field), cutoff_d, cutoff_dt, precision)
            if reason:
                leaks.append(f"{label}.{field} {reason}")


def v2_future_dates(state: dict, market_cutoff: date | str) -> list[str]:
    """Return every V2 (top-level AND registry) and V1 date/timestamp exceeding or failing `market_cutoff`."""
    cutoff_d, cutoff_ts, precision = normalize_market_cutoff(market_cutoff)
    cutoff_dt = datetime.fromisoformat(cutoff_ts) if precision == "timestamp" else None
    leaks: list[str] = []
    registry = state.get("registry") if isinstance(state.get("registry"), dict) else {}
    for section, fields in _V2_DATED.items():
        _scan_rows(state.get(section), section, fields, cutoff_d, cutoff_dt, precision, leaks)
        _scan_rows(registry.get(section), f"registry.{section}", fields, cutoff_d, cutoff_dt, precision, leaks)
    for section, fields in _REGISTRY_EXTRA_DATED.items():
        _scan_rows(registry.get(section), f"registry.{section}", fields, cutoff_d, cutoff_dt, precision, leaks)
    if state.get("spec") or state.get("values"):
        for leak in future_dates({"spec": state.get("spec"), "values": state.get("values") or [], "filings": []}, cutoff_d):
            leaks.append(leak)
    return leaks


def _has_reconstructed_native_state(state: dict) -> bool:
    company_id = state.get("company_id")
    if not isinstance(company_id, str) or not company_id.strip():
        return False
    if any(isinstance(state.get(k), list) and len(state[k]) > 0 for k in _NATIVE_TOP_LEVEL_KEYS):
        return True
    registry = state.get("registry")
    if isinstance(registry, dict):
        if any(isinstance(registry.get(k), list) and len(registry[k]) > 0 for k in _NATIVE_REGISTRY_KEYS):
            return True
    return False


def _validate_manifest(manifest: object) -> tuple[bool, str | None]:
    from .replay_manifest import REQUIRED_MANIFEST_FIELDS, ReplayManifest, compute_manifest_sha256

    if manifest is None:
        return False, "missing: no P4-11 replay manifest attached"
    if isinstance(manifest, ReplayManifest):
        data = manifest.to_dict()
    elif isinstance(manifest, dict):
        data = manifest
    else:
        return False, "invalid: manifest must be a ReplayManifest or dict"
    missing_fields = [f for f in REQUIRED_MANIFEST_FIELDS if f not in data]
    if missing_fields:
        return False, f"invalid: manifest missing required fields: {', '.join(missing_fields[:5])}"
    recorded = data.get("manifest_sha256")
    if not isinstance(recorded, str) or not _SHA256_RE.match(recorded):
        return False, "invalid: manifest_sha256 missing or not a 64-char hex digest"
    try:
        expected = compute_manifest_sha256(data)
    except Exception as exc:  # noqa: BLE001
        return False, f"invalid: manifest verification failed ({type(exc).__name__})"
    if recorded.lower() != expected.lower():
        return False, "invalid: manifest_sha256 does not match compute_manifest_sha256(manifest)"
    return True, None


def _is_learned_rules_pinned(state: dict) -> bool:
    from .replay_manifest import ReplayManifest

    if state.get("learned_rules_pinned") is True:
        return True
    top_sha = state.get("learned_rules_sha256")
    if isinstance(top_sha, str) and _SHA256_RE.match(top_sha.strip()):
        return True
    manifest = state.get("manifest")
    if isinstance(manifest, dict):
        if manifest.get("rules_pinned") is True:
            return True
        m_sha = manifest.get("learned_rules_sha256")
        if isinstance(m_sha, str) and _SHA256_RE.match(m_sha.strip()):
            return True
    elif isinstance(manifest, ReplayManifest):
        if getattr(manifest, "rules_pinned", False) is True:
            return True
        m_sha = getattr(manifest, "learned_rules_sha256", None)
        if isinstance(m_sha, str) and _SHA256_RE.match(m_sha.strip()):
            return True
    return False


def _obs_exact_problem(obs: list, *, require_unit_descriptor: bool = False) -> str | None:
    if not obs:
        return "no observations reconstructed for company"
    for row in obs:
        if not isinstance(row, dict):
            return "invalid observation entry"
        if row.get("origin") == "legacy":
            return "partial: legacy observations lack original system_published_at/evidence_status"
        ev_status = row.get("evidence_status")
        if ev_status in ("legacy_unknown", "legacy_unverified"):
            return f"partial: observation carries evidence_status={ev_status!r}"
        if not row.get("source_published_at"):
            return "partial: observation missing source_published_at"
        if require_unit_descriptor and not isinstance(row.get("unit_descriptor"), dict):
            return "partial: observation missing typed unit_descriptor"
    return None


def _key_continuity_status(state: dict, caps: dict) -> tuple[bool, str | None]:
    if not caps.get("key_assignments", False):
        return False, "unavailable: publication.key_assignments missing"
    if not caps.get("key_lookup", True):
        return False, "unavailable: registry.key_lookup function missing"
    cont_rows = state.get("key_continuity")
    if not isinstance(cont_rows, list) or not cont_rows:
        return False, "no key continuity lookup results reconstructed for company"
    keys = state.get("key_assignments")
    if isinstance(keys, list) and not keys:
        return False, "no public key assignments reconstructed for company"
    bad: list[str] = []
    checked_pairs: set[tuple[object, object]] = set()
    for entry in cont_rows:
        if not isinstance(entry, dict):
            bad.append("invalid_entry")
            continue
        lookup = entry.get("lookup") if isinstance(entry.get("lookup"), dict) else entry
        pg = entry.get("public_group") if "public_group" in entry else lookup.get("public_group")
        pl = entry.get("public_line") if "public_line" in entry else lookup.get("public_line")
        checked_pairs.add((pg, pl))
        key_state = lookup.get("key_state")
        if key_state not in ("standalone", "verified_continuity") or lookup.get("continuity_safe") is not True:
            bad.append(f"{pg}.{pl}({key_state or 'unknown'})")
    if bad:
        return False, f"unverified or invalidated public key continuity: {', '.join(bad[:5])}"
    if isinstance(keys, list):
        expected_pairs = {(k.get("public_group"), k.get("public_line")) for k in keys if isinstance(k, dict)}
        if expected_pairs - checked_pairs:
            return False, f"orphan or unchecked public keys: {len(expected_pairs - checked_pairs)}"
    return True, None


def _component_status(name: str, state: dict) -> tuple[bool, str | None]:
    spec = CAPABILITY_BY_NAME.get(name)
    if spec is None:
        return False, f"unknown capability: {name}"
    caps = state.get("schema_capabilities") if isinstance(state.get("schema_capabilities"), dict) else {}
    registry = state.get("registry") if isinstance(state.get("registry"), dict) else {}
    counts = state.get("counts") if isinstance(state.get("counts"), dict) else {}
    obs = state.get("observations") if isinstance(state.get("observations"), list) else []

    # Capabilities with exact_when_present=False (#10, #11, #12, #15) require explicit opt-in verification.
    if not spec.exact_when_present:
        if name == "v1_specifications":
            return False, "not exact: V1 specifications are overwritten in place (no historical spec ledger)"
        if name == "curations_rejections":
            if not caps.get("publish_refusals"):
                return False, "unavailable: pre-P4-12 database lacks publication.publish_refusals (and V1 curations are unavailable)"
            if state.get("v1_curations_needed", True):
                return False, "partial: publication.publish_refusals exists, but V1 curations / pre-P4-12 refusals are unavailable"
            return True, None
        if name == "learned_rules":
            if _is_learned_rules_pinned(state):
                return True, None
            return False, "not exact: learned rules have no DB time-series ledger (requires explicit learned_rules_sha256 or rules_pinned; bare git_sha is insufficient)"
        if name == "runtime_manifest_state":
            return _validate_manifest(state.get("manifest"))
        return False, f"not exact by default: {spec.note}"

    if name == "filing_availability":
        if state.get("archive_missing"):
            return False, f"partial: missing historical filings in archive ({len(state['archive_missing'])})"
        if not state.get("filings") and not _has_reconstructed_native_state(state):
            return False, "no native V2 state or filings reconstructed for company"
        return True, None

    # Every native V2 observation/registry component (#1-#9, #14, #16-#24) requires real reconstructed state.
    if not _has_reconstructed_native_state(state):
        return False, "no native V2 state reconstructed for company"

    if name in _SYSTEM_SEQ_REQUIRED_COMPONENTS and state.get("system_as_of_feed_seq") is None:
        return False, "requires system_as_of_feed_seq for exact system-state reconstruction"

    if name == "published_observations":
        if not caps.get("observations", False):
            return False, "unavailable: publication.observations table missing"
        if problem := _obs_exact_problem(obs):
            return False, problem
        if counts.get("rejected_after_cutoff") or counts.get("status_masked") or counts.get("decisions_masked"):
            return False, "partial: V1 values required post-cutoff masking or omission"
        return True, None
    if name == "source_documents_evidence":
        if not caps.get("source_documents", False):
            return False, "unavailable: publication.source_documents table missing"
        if not (isinstance(state.get("source_documents"), list) and state["source_documents"]):
            return False, "no source_documents reconstructed for company"
        if problem := _obs_exact_problem(obs):
            return False, problem
        return True, None
    if name == "classification_assertions":
        if not caps.get("classification_assertions", False):
            return False, "pre-S2: registry.classification_assertions unavailable (status='unknown')"
        assertions = state.get("classification_assertions") or registry.get("classification_assertions") or []
        if not assertions or state.get("classification_status") == "unknown":
            return False, "pre-S2: classification assertions absent (classification_status='unknown')"
        return True, None
    if name == "taxonomy_versions_manifests":
        if not caps.get("taxonomy_versions", False):
            return False, "pre-S2: registry.taxonomy_versions unavailable"
        tax = state.get("taxonomy_versions")
        if not isinstance(tax, list) or not tax:
            return False, "no taxonomy_versions reconstructed"
        if any(not isinstance(t, dict) or not t.get("manifest_sha256") for t in tax):
            return False, "taxonomy version missing manifest_sha256"
        return True, None
    if name == "typed_unit_descriptors_registry":
        if not caps.get("unit_descriptors", False):
            return False, "pre-S1: typed unit descriptors unavailable"
        if problem := _obs_exact_problem(obs, require_unit_descriptor=True):
            return False, problem
        return True, None
    if name == "financial_period_identities_regimes":
        if not (caps.get("financial_periods", False) and caps.get("calendar_regimes", False)):
            return False, "pre-S1: registry.financial_periods / calendar_regimes unavailable"
        if not (state.get("financial_periods") and state.get("calendar_regimes")):
            return False, "no financial_periods / calendar_regimes reconstructed for company"
        return True, None
    if name == "structural_entity_relationships_annotations":
        if not (caps.get("entity_hierarchy_edges", False) and caps.get("entity_annotations", False)):
            return False, "pre-S3: entity_hierarchy_edges / entity_annotations unavailable"
        if not caps.get("company_view", False):
            return False, "unavailable: registry.company_view missing"
        return True, None
    if name == "analytical_groups_frameworks_multiaxis":
        if not (caps.get("analytical_groups", False) and caps.get("analytical_group_constraints", False)):
            return False, "pre-S3: analytical_groups / constraints unavailable"
        if not caps.get("company_view", False):
            return False, "unavailable: registry.company_view missing"
        return True, None
    if name == "parent_financial_measures_completeness":
        if not caps.get("framework_parents", False):
            return False, "pre-S3: publication.framework_parents unavailable"
        if not caps.get("company_view", False):
            return False, "unavailable: registry.company_view missing"
        return True, None
    if name == "hardened_public_key_continuity":
        return _key_continuity_status(state, caps)
    if name == "disclosure_reliability_notices_resolutions":
        if not caps.get("disclosure_notices", False):
            return False, "unavailable: publication.disclosure_notices missing"
        if not isinstance(state.get("disclosure_notices"), list):
            return False, "disclosure_notices not reconstructed"
        return True, None

    # Core registry components (#2-#9).
    if not caps.get("company_view", False):
        return False, f"unavailable: registry.company_view missing for {name}"
    if name == "registry_entities_metrics" and not (registry.get("entities") or registry.get("metrics")):
        return False, "no entities or metrics reconstructed for company"
    if name == "definitions_reporting_bases" and not (registry.get("definitions") or registry.get("bases")):
        return False, "no definitions or bases reconstructed for company"
    if name == "public_series_keys" and not state.get("key_assignments"):
        return False, "no key_assignments reconstructed for company"
    return True, None


def evaluate_capabilities(state: dict, required_components: Iterable[str] | None = None) -> dict:
    """Evaluate exactness against the 24-component capability matrix.

    `exact` is True ONLY when every component in `required_components` is faithfully reconstructed and supported.
    """
    required = tuple(required_components) if required_components is not None else ALL_CAPABILITY_NAMES
    satisfied: list[str] = []
    missing: list[str] = []
    limitations: list[str] = []
    for name in required:
        ok, reason = _component_status(name, state)
        if ok:
            satisfied.append(name)
        else:
            missing.append(name)
            if reason:
                limitations.append(f"{name}: {reason}")
    return {
        "exact": len(missing) == 0,
        "capabilities_satisfied": satisfied,
        "missing_components": missing,
        "limitations": limitations,
    }
