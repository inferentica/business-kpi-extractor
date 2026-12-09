"""Governed issuer-specific mapping lifecycle (P4-08, B3-C3, B3-C4, B3-C5, OD-2).

- Exact replay identity, version, and canonical locator fingerprint binding (`locator_fingerprint`).
- Independent evidence verification against an actual evidence store (issuer, metric, definition, basis, period,
  cutoff, non-self generation, non-duplicate evidence, and P4-06b validity/reliability).
- Derived minimum risk tier (`classify_mapping_risk_tier`) preventing arbitrary tier downgrades, plus real
  `RegistryView` relationship verification for Tier 3.
- Operational (`retry`, `temporary_hold`) vs faithful restatement (`keep_active`) vs economic failure classification
  preserving `owner_spec` and historical L5 observations.
- Conservative quarantine recovery bound to exact mapping/version/locator/quarantine event/predecessor/replay/
  corrective evidence (preserving Batch 1 backend owner-only quarantine safeguards).
- Reviewed Intelligence handoff artifact intake as `candidate` only with zero runtime coupling.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass

from ..registry.view import RegistryView
from .authority import TEST_FLAG, AuthorityRefused
from .record import MappingRecord
from .replay import ReplayResult

CANONICAL_STATES = (
    "candidate",
    "replay_validated",
    "test_active",
    "active",
    "quarantine",
    "incompatible",
    "retired",
)
OPERATIONAL_DISPOSITIONS = ("retry", "temporary_hold")
ANNUAL_FORMS = frozenset({"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"})
TRUSTED_INDEPENDENT_PROVENANCE = frozenset({
    "independent_filing_review",
    "owner_verified",
    "reviewed_artifact",
    "l5_verified_observation",
})
_UNRELIABLE_STATES = frozenset({
    "subject_to_non_reliance",
    "unknown_historical_reliability",
    "ambiguous_competing_replacements",
    "circular_replacement_chain",
    "unresolved_replacement_chain",
})
_TIER_RANK = {"tier_1": 1, "tier_2": 2, "tier_3": 3}

RISK_TIERS = {
    "tier_1": {
        "min_filings": 2,
        "min_periods": 2,
        "min_fiscal_years": 1,
        "require_annual": True,
        "require_interim": False,
        "require_decided_relationship": False,
        "owner_only_test_active": False,
    },
    "tier_2": {
        "min_filings": 3,
        "min_periods": 3,
        "min_fiscal_years": 2,
        "require_annual": True,
        "require_interim": True,
        "require_decided_relationship": False,
        "owner_only_test_active": False,
    },
    "tier_3": {
        "min_filings": 3,
        "min_periods": 3,
        "min_fiscal_years": 2,
        "require_annual": True,
        "require_interim": True,
        "require_decided_relationship": True,
        "owner_only_test_active": True,
    },
}

_TRANSIENT_REASONS = frozenset({"network_timeout", "rate_limited", "edgar_unavailable", "http_5xx"})
_HOLD_REASONS = frozenset({"missing_exhibit", "parser_error", "incomplete_filing", "document_unreadable"})
_ECONOMIC_BREAK_REASONS = frozenset({"definition_changed", "basis_changed", "scope_changed", "unit_changed"})
_DISCONTINUED_REASONS = frozenset({"discontinued", "superseded_by_recast"})


def locator_fingerprint(record: MappingRecord) -> str:
    """Canonical SHA-256 fingerprint of a mapping's versioned extraction content (B3-C3 §6.1)."""
    payload = {
        "source_kind": record.source_kind,
        "locator": record.locator,
        "unit": record.unit,
        "scale": record.scale,
        "period_semantics": record.period_semantics,
        "filing_types": list(record.filing_types),
        "effective_from": record.effective_from,
        "effective_to": record.effective_to,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def classify_mapping_risk_tier(
    record: MappingRecord,
    *,
    post_realignment: bool = False,
    complex_non_gaap: bool = False,
    semantic_locator: bool = False,
    derived: bool = False,
) -> str:
    """Derive the minimum required risk tier from trusted mapping characteristics (B3-C4 §7.1).

    Never defaults an unrecognized or high-risk mapping to tier_1.
    """
    origin = str((record.context or {}).get("origin") or "")
    if (
        post_realignment
        or complex_non_gaap
        or semantic_locator
        or origin == "intelligence_artifact"
        or bool((record.context or {}).get("proposal"))
    ):
        return "tier_3"
    if record.source_kind == "xbrl" and not derived:
        return "tier_1"
    if record.source_kind in ("table", "text") or derived:
        return "tier_2"
    return "tier_3"


@dataclass(frozen=True)
class ReplayExpectationProvenance:
    """Independent provenance & P4-06b reliability reference for one replay case."""
    target_accession: str
    fiscal_year: str
    fiscal_period: str
    provenance: str
    source_evidence_ref: str
    reliability_status: str = "no_known_non_reliance"
    reliable_value_available: bool = True


@dataclass(frozen=True)
class TieredReplayVerdict:
    passed: bool
    tier: str
    required_tier: str
    mapping_id: str
    mapping_version: int
    locator_fingerprint: str
    company_id: str
    metric_key: str
    definition_ref: str
    basis_ref: str
    cutoff: str
    summary: dict
    problems: tuple[str, ...] = ()


@dataclass(frozen=True)
class FailureClassification:
    category: str                      # operational | reliability_faithful | economic | owner_spec_hold
    disposition: str                   # retry | temporary_hold | keep_active | quarantine | incompatible | retired | owner_spec_safe_hold
    target_state: str | None
    withdraw_historical_observations: bool
    preserve_owner_spec: bool
    create_review_candidate: bool
    reason: str


@dataclass(frozen=True)
class QuarantineRecoveryRequest:
    mapping_id: str
    mapping_version: int
    quarantine_event_id: str
    current_predecessor_event_id: str
    target_state: str                  # "test_active" | "active"
    replay_verdict: TieredReplayVerdict
    corrective_evidence_ids: tuple[str, ...]
    actor_role: str = "extractor"      # "extractor" | "owner"
    via_intermediate_state: str | None = None
    expected_locator_fingerprint: str | None = None


def _verify_tier3_relationship(
    record: MappingRecord,
    view: RegistryView | None,
    decided_relationship_id: str | None,
) -> list[str]:
    if not decided_relationship_id:
        return ["tier_3 requires a DECIDED relationship_id"]
    if view is None:
        return ["tier_3 requires RegistryView to verify decided_relationship_id exists and applies"]
    rel = next((r for r in view.relationships if r.get("relationship_id") == decided_relationship_id), None)
    if rel is None:
        return [f"tier_3 relationship {decided_relationship_id!r} not found in RegistryView"]
    errs: list[str] = []
    if rel.get("company_id") and rel["company_id"] != record.company_id:
        errs.append("tier_3 relationship belongs to a different issuer")
    if rel.get("type") == "UNCERTAIN":
        errs.append("tier_3 relationship is UNCERTAIN, not DECIDED")
    if rel.get("reversed") or rel.get("reverses"):
        errs.append("tier_3 relationship is reversed/inactive")
    series = {"group_key": record.group_key, "kpi_key": record.kpi_key}
    covered = list(rel.get("from_series") or ()) + list(rel.get("to_series") or ())
    if covered and series not in covered:
        errs.append(f"tier_3 relationship does not cover series {record.group_key}.{record.kpi_key}")
    return errs


def validate_risk_tiered_replay(
    record: MappingRecord,
    result: ReplayResult,
    *,
    tier: str | None = None,
    expectation_provenance: list[ReplayExpectationProvenance],
    evidence_store: dict[str, dict] | None = None,
    view: RegistryView | None = None,
    decided_relationship_id: str | None = None,
    cross_measure_conflicts: int = 0,
    post_realignment: bool = False,
    complex_non_gaap: bool = False,
    semantic_locator: bool = False,
    derived: bool = False,
) -> TieredReplayVerdict:
    """Verify risk-tiered independent multi-filing replay bound to exact mapping ID, actual replay version,
    canonical locator fingerprint, independent evidence store, P4-06b reliability, and derived risk tier."""
    problems: list[str] = []
    required_tier = classify_mapping_risk_tier(
        record,
        post_realignment=post_realignment,
        complex_non_gaap=complex_non_gaap,
        semantic_locator=semantic_locator,
        derived=derived,
    )
    chosen_tier = tier or required_tier
    if chosen_tier not in RISK_TIERS:
        problems.append(f"unknown risk tier: {chosen_tier!r}")
        spec = RISK_TIERS["tier_3"]
    else:
        if _TIER_RANK[chosen_tier] < _TIER_RANK[required_tier]:
            problems.append(f"risk-tier downgrade refused: mapping requires {required_tier}, caller supplied {chosen_tier}")
        spec = RISK_TIERS[required_tier if _TIER_RANK.get(chosen_tier, 0) < _TIER_RANK[required_tier] else chosen_tier]

    target_fp = locator_fingerprint(record)
    replay_fp = locator_fingerprint(result.record)

    # B3-C3 §6.1: exact binding to actual replay record (never masked by caller-supplied version).
    if result.record.mapping_id != record.mapping_id:
        problems.append("replay mapping_id mismatch")
    if result.record.version != record.version:
        problems.append(
            f"actual replay mapping_version mismatch: replay ran on v{result.record.version}, target record is v{record.version}"
        )
    if replay_fp != target_fp:
        problems.append("canonical locator/content fingerprint mismatch: mapping changed since replay")
    if result.record.company_id != record.company_id:
        problems.append("replay issuer/company_id mismatch")
    if result.record.metric_key != record.metric_key:
        problems.append("replay metric_key mismatch")
    if (result.record.group_key, result.record.kpi_key) != (record.group_key, record.kpi_key):
        problems.append("replay physical series mismatch")
    if result.record.definition_ref != record.definition_ref or result.record.basis_ref != record.basis_ref:
        problems.append("replay definition_ref or basis_ref mismatch")
    if not result.passed:
        problems.append("underlying held-out replay did not pass")

    prov_by_key = {(p.target_accession, p.fiscal_year, p.fiscal_period): p for p in expectation_provenance}
    seen_evidence_refs: set[str] = set()
    filings: set[str] = set()
    periods: set[tuple[str, str]] = set()
    fiscal_years: set[str] = set()
    has_annual = False
    has_interim = False
    cutoff_iso = result.cutoff.isoformat()

    for case_res in result.cases:
        c = case_res.case
        key = (c.target.accession, c.fiscal_year, c.fiscal_period)
        prov = prov_by_key.get(key)
        if prov is None:
            problems.append(f"missing independent expectation provenance for {c.target.accession} {c.fiscal_year} {c.fiscal_period}")
            continue
        if prov.provenance.strip().lower() not in TRUSTED_INDEPENDENT_PROVENANCE or not prov.source_evidence_ref.strip():
            problems.append(f"untrusted or self-generated provenance refused for {c.target.accession}: {prov.provenance!r}")
            continue
        if prov.source_evidence_ref in seen_evidence_refs:
            problems.append(f"duplicate evidence reference {prov.source_evidence_ref!r} cannot count as independent verification")
            continue
        seen_evidence_refs.add(prov.source_evidence_ref)

        # B3-C3 §6.2 & §6.3: verify actual evidence record in evidence_store (never trust bare strings).
        if evidence_store is None or prov.source_evidence_ref not in evidence_store:
            problems.append(f"nonexistent or unverified evidence reference {prov.source_evidence_ref!r}")
            continue
        ev = evidence_store[prov.source_evidence_ref]
        if ev.get("company_id") != record.company_id:
            problems.append(f"evidence {prov.source_evidence_ref!r} belongs to wrong company")
            continue
        if ev.get("metric_key") != record.metric_key:
            problems.append(f"evidence {prov.source_evidence_ref!r} is for wrong metric")
            continue
        if ev.get("definition_ref") != record.definition_ref or ev.get("basis_ref") != record.basis_ref:
            problems.append(f"evidence {prov.source_evidence_ref!r} has incompatible definition or basis")
            continue
        if str(ev.get("fiscal_year")) != str(c.fiscal_year) or str(ev.get("fiscal_period")) != str(c.fiscal_period):
            problems.append(f"evidence {prov.source_evidence_ref!r} is for wrong financial period")
            continue
        if ev.get("generated_by_mapping_id") == record.mapping_id or ev.get("self_generated"):
            problems.append(f"self-generated evidence refused for {prov.source_evidence_ref!r}")
            continue
        ev_disclosed = str(ev.get("disclosed_at") or "")
        if not ev_disclosed or ev_disclosed[:10] > cutoff_iso:
            problems.append(f"post-cutoff or undated evidence refused for {prov.source_evidence_ref!r}")
            continue
        # P4-06b reliability & validity binding
        ev_validity = str(ev.get("validity_status") or "valid")
        ev_rel_status = str(ev.get("reliability_status") or prov.reliability_status)
        ev_rel_avail = ev.get("reliable_value_available", prov.reliable_value_available)
        if ev_validity != "valid":
            problems.append(f"evidence {prov.source_evidence_ref!r} source validity is {ev_validity!r}, not valid")
            continue
        if not ev_rel_avail or ev_rel_status in _UNRELIABLE_STATES:
            problems.append(f"unavailable reliable expectation refused for {prov.source_evidence_ref!r}: {ev_rel_status}")
            continue

        filings.add(c.target.accession)
        periods.add((c.fiscal_year, c.fiscal_period))
        fiscal_years.add(str(c.fiscal_year))
        if c.target.form.upper() in ANNUAL_FORMS or c.fiscal_period == "FY":
            has_annual = True
        else:
            has_interim = True

    if len(filings) < spec["min_filings"]:
        problems.append(f"{chosen_tier} requires >= {spec['min_filings']} held-out filings, got {len(filings)}")
    if len(periods) < spec["min_periods"]:
        problems.append(f"{chosen_tier} requires >= {spec['min_periods']} distinct periods, got {len(periods)}")
    if len(fiscal_years) < spec["min_fiscal_years"]:
        problems.append(f"{chosen_tier} requires >= {spec['min_fiscal_years']} fiscal years, got {len(fiscal_years)}")
    if spec["require_annual"] and not has_annual:
        problems.append(f"{chosen_tier} requires at least one annual filing (10-K/20-F/40-F)")
    if spec["require_interim"] and not has_interim:
        problems.append(f"{chosen_tier} requires both annual and interim filings")
    if spec["require_decided_relationship"]:
        problems.extend(_verify_tier3_relationship(record, view, decided_relationship_id))
    if cross_measure_conflicts > 0:
        problems.append(f"cross-measure conflicts present ({cross_measure_conflicts})")

    summary = {
        **result.summary,
        "risk_tier": chosen_tier,
        "required_risk_tier": required_tier,
        "mapping_id": record.mapping_id,
        "mapping_version": record.version,
        "locator_fingerprint": target_fp,
        "company_id": record.company_id,
        "metric_key": record.metric_key,
        "definition_ref": record.definition_ref,
        "basis_ref": record.basis_ref,
        "decided_relationship_id": decided_relationship_id,
        "cross_measure_conflicts": cross_measure_conflicts,
        "independent_provenance_verified": not any(
            tok in p for p in problems for tok in ("untrusted", "nonexistent", "self-generated", "duplicate", "missing independent")
        ),
        "reliability_verified": not any("unavailable reliable" in p or "source validity" in p for p in problems),
        "issuer_scope_only": True,
    }
    return TieredReplayVerdict(
        passed=not problems,
        tier=chosen_tier,
        required_tier=required_tier,
        mapping_id=record.mapping_id,
        mapping_version=record.version,
        locator_fingerprint=target_fp,
        company_id=record.company_id,
        metric_key=record.metric_key,
        definition_ref=record.definition_ref,
        basis_ref=record.basis_ref,
        cutoff=cutoff_iso,
        summary=summary,
        problems=tuple(problems),
    )


def classify_mapping_failure(
    reason_code: str,
    *,
    origin: str = "extractor",
    reliability_context: dict | None = None,
    detail: str = "",
) -> FailureClassification:
    """Classify mapping execution outcomes: operational vs faithful historical restatement vs economic break."""
    code = reason_code.strip().lower()
    if code in _TRANSIENT_REASONS:
        return FailureClassification(
            "operational", "retry", None, False, True, False,
            f"transient operational failure ({code}): keep mapping intact and retry",
        )
    if code in _HOLD_REASONS:
        return FailureClassification(
            "operational", "temporary_hold", None, False, True, False,
            f"temporary operational hold ({code}): keep mapping intact",
        )
    if reliability_context and reliability_context.get("faithful_historical_extraction"):
        status = str(reliability_context.get("reliability_status") or "")
        if status in ("subject_to_non_reliance", "restated_authoritative") or code == "issuer_restatement":
            return FailureClassification(
                "reliability_faithful", "keep_active", None, False, True, False,
                f"issuer restatement/non-reliance ({status}): historical extraction was faithful, do not quarantine",
            )
    if origin == "owner_spec":
        return FailureClassification(
            "owner_spec_hold", "owner_spec_safe_hold", None, False, True, True,
            f"owner_spec contradiction ({code}): preserve owner spec, suspend unsafe auto-refresh, open review{': ' + detail if detail else ''}",
        )
    if code in _DISCONTINUED_REASONS:
        return FailureClassification(
            "economic", "retired", "retired", False, True, False,
            f"mapping retired ({code}): preserve historical L5 observations",
        )
    if code in _ECONOMIC_BREAK_REASONS:
        return FailureClassification(
            "economic", "incompatible", "incompatible", False, True, True,
            f"confirmed economic incompatibility ({code}): demote non-owner mapping, preserve prior observations",
        )
    return FailureClassification(
        "economic", "quarantine", "quarantine", False, True, True,
        f"unconfirmed mismatch ({code}): quarantine mapping pending investigation",
    )


def quarantine_recovery_decision(
    req: QuarantineRecoveryRequest,
    *,
    env=None,
    evidence_store: dict[str, dict] | None = None,
) -> dict:
    """Conservative quarantine recovery bound to exact mapping, version, locator fingerprint, quarantine event,
    predecessor, independent replay, and corrective evidence. Preserves Batch 1 backend owner-only safeguards."""
    if req.via_intermediate_state is not None:
        raise AuthorityRefused(f"indirect quarantine recovery bypass via {req.via_intermediate_state!r} is refused")
    if req.current_predecessor_event_id != req.quarantine_event_id:
        raise AuthorityRefused(
            f"stale predecessor: current predecessor {req.current_predecessor_event_id!r} "
            f"does not match quarantine event {req.quarantine_event_id!r}"
        )
    if req.replay_verdict.mapping_id != req.mapping_id or req.replay_verdict.mapping_version != req.mapping_version:
        raise AuthorityRefused("recovery replay verdict does not match exact mapping_id and mapping_version")
    if req.expected_locator_fingerprint and req.replay_verdict.locator_fingerprint != req.expected_locator_fingerprint:
        raise AuthorityRefused("recovery replay locator_fingerprint does not match current mapping content")
    if not req.replay_verdict.passed:
        raise AuthorityRefused(f"recovery requires passing independent replay: {'; '.join(req.replay_verdict.problems)}")
    if not req.corrective_evidence_ids:
        raise AuthorityRefused("recovery requires explicit corrective_evidence_ids addressing the quarantine cause")
    if evidence_store is not None:
        for ev_id in req.corrective_evidence_ids:
            ev = evidence_store.get(ev_id)
            if ev is None or ev.get("company_id") != req.replay_verdict.company_id:
                raise AuthorityRefused(f"corrective evidence {ev_id!r} missing or wrong issuer")
            if ev.get("addresses_quarantine_event_id") != req.quarantine_event_id:
                raise AuthorityRefused(f"corrective evidence {ev_id!r} does not address quarantine event {req.quarantine_event_id!r}")
    if req.target_state == "active":
        if req.actor_role != "owner":
            raise AuthorityRefused("production active recovery is owner-only during Phase 4 (OD-2)")
    elif req.target_state == "test_active":
        if (os.environ if env is None else env).get(TEST_FLAG) != "on":
            raise AuthorityRefused(f"test_active recovery requires {TEST_FLAG}=on in isolated local test database")
        if RISK_TIERS.get(req.replay_verdict.required_tier, {}).get("owner_only_test_active") and req.actor_role != "owner":
            raise AuthorityRefused("tier_3 quarantine recovery requires owner authorization")
    else:
        raise AuthorityRefused(f"invalid quarantine recovery target state: {req.target_state!r}")

    return {
        "mapping_id": req.mapping_id,
        "mapping_version": req.mapping_version,
        "locator_fingerprint": req.replay_verdict.locator_fingerprint,
        "state": req.target_state,
        "predecessor_event_id": req.current_predecessor_event_id,
        "quarantine_event_id": req.quarantine_event_id,
        "corrective_evidence_ids": list(req.corrective_evidence_ids),
        "replay": req.replay_verdict.summary,
        "authorized_by": req.actor_role,
    }


def candidate_from_intelligence_artifact(
    artifact_record: dict,
    *,
    company_id: str,
    metric_key: str,
    group_key: str,
    kpi_key: str,
    definition_ref: str,
    basis_ref: str,
    artifact_sha256: str,
) -> MappingRecord:
    """Consume a reviewed canonical Intelligence handoff artifact ONLY as a `candidate` mapping."""
    if not artifact_sha256 or not artifact_record.get("locator"):
        raise ValueError("reviewed Intelligence artifact candidate requires artifact_sha256 and bounded locator")
    return MappingRecord(
        company_id=company_id,
        metric_key=metric_key,
        group_key=group_key,
        kpi_key=kpi_key,
        definition_ref=definition_ref,
        basis_ref=basis_ref,
        source_kind=str(artifact_record.get("source_kind") or "table"),
        locator=dict(artifact_record["locator"]),
        filing_types=tuple(artifact_record.get("filing_types") or ("10-Q", "10-K")),
        period_semantics=str(artifact_record.get("period_semantics") or "quarter"),
        unit=str(artifact_record.get("unit") or "USD"),
        scale=artifact_record.get("scale", artifact_record.get("scale_exponent")),
        state="candidate",
        context={
            "origin": "intelligence_artifact",
            "artifact_sha256": artifact_sha256,
            "artifact_schema": artifact_record.get("schema_version"),
            "requires_core_independent_replay": True,
        },
    )


def assert_issuer_scope_only(verdict: TieredReplayVerdict, *, target_company_id: str, cross_company_rule: bool = False) -> None:
    """Prevent issuer-specific replay passes from auto-promoting cross-company reusable rules (§19.9)."""
    if cross_company_rule:
        raise AuthorityRefused("issuer-specific replay never authorizes cross-company rule promotion")
    if verdict.company_id != target_company_id:
        raise AuthorityRefused(f"mapping replay for {verdict.company_id} cannot apply to {target_company_id}")
