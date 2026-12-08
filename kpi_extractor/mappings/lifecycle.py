"""Governed issuer-specific mapping lifecycle (P4-08, OD-2, §19.1–19.10).

Preserves canonical state names (`candidate`, `replay_validated`, `test_active`, `active`, `quarantine`,
`incompatible`, `retired`), distinguishes operational failures (`retry`, `temporary_hold`) from economic failures,
enforces risk-tiered independent held-out replay (refusing self-validation and unresolved unreliable expectations),
binds quarantine recovery to exact mapping/version/event/predecessor/evidence, preserves `owner_spec` mappings
without silent overwrite, and allows reviewed Intelligence handoff artifacts to enter ONLY as `candidate` mappings
with zero runtime coupling.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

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
SELF_PROVENANCE = frozenset({"", "self", "mapping_output", "extractor_self", "client_asserted_only"})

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


@dataclass(frozen=True)
class ReplayExpectationProvenance:
    """Independent provenance & P4-06b reliability metadata for one replay case."""
    target_accession: str
    fiscal_year: str
    fiscal_period: str
    provenance: str                    # e.g. "independent_filing_review" | "owner_verified" | "reviewed_artifact"
    source_evidence_ref: str           # non-empty independent source reference
    reliability_status: str = "no_known_non_reliance"
    reliable_value_available: bool = True


@dataclass(frozen=True)
class TieredReplayVerdict:
    passed: bool
    tier: str
    mapping_id: str
    mapping_version: int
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
    target_state: str | None           # canonical mapping state change, or None when state stays intact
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


def validate_risk_tiered_replay(
    record: MappingRecord,
    result: ReplayResult,
    *,
    tier: str,
    expectation_provenance: list[ReplayExpectationProvenance],
    mapping_version: int | None = None,
    decided_relationship_id: str | None = None,
    cross_measure_conflicts: int = 0,
) -> TieredReplayVerdict:
    """Verify risk-tiered independent multi-filing replay bound to exact mapping, version, issuer, metric,
    definition, basis, cutoff, independent expectations, and P4-06b reliability."""
    problems: list[str] = []
    if tier not in RISK_TIERS:
        problems.append(f"unknown risk tier: {tier!r}")
        spec = RISK_TIERS["tier_3"]
    else:
        spec = RISK_TIERS[tier]

    expected_version = record.version if mapping_version is None else mapping_version
    if result.record.mapping_id != record.mapping_id:
        problems.append("replay mapping_id mismatch")
    if expected_version != record.version:
        problems.append(f"mapping_version mismatch: replay bound to v{expected_version}, record is v{record.version}")
    if result.record.company_id != record.company_id:
        problems.append("replay issuer/company_id mismatch")
    if result.record.metric_key != record.metric_key:
        problems.append("replay metric_key mismatch")
    if result.record.definition_ref != record.definition_ref or result.record.basis_ref != record.basis_ref:
        problems.append("replay definition_ref or basis_ref mismatch")
    if not result.passed:
        problems.append("underlying held-out replay did not pass")

    prov_by_key = {(p.target_accession, p.fiscal_year, p.fiscal_period): p for p in expectation_provenance}
    filings: set[str] = set()
    periods: set[tuple[str, str]] = set()
    fiscal_years: set[str] = set()
    has_annual = False
    has_interim = False

    for case_res in result.cases:
        c = case_res.case
        key = (c.target.accession, c.fiscal_year, c.fiscal_period)
        prov = prov_by_key.get(key)
        if prov is None:
            problems.append(f"missing independent expectation provenance for {c.target.accession} {c.fiscal_year} {c.fiscal_period}")
            continue
        if prov.provenance.strip().lower() in SELF_PROVENANCE or not prov.source_evidence_ref.strip():
            problems.append(f"self-validation refused for {c.target.accession}: provenance={prov.provenance!r}")
            continue
        if prov.reliability_status == "subject_to_non_reliance" and not prov.reliable_value_available:
            problems.append(
                f"unreliable expectation refused for {c.target.accession} {c.fiscal_year} {c.fiscal_period}: "
                "subject_to_non_reliance with no reliable replacement"
            )
            continue
        filings.add(c.target.accession)
        periods.add((c.fiscal_year, c.fiscal_period))
        fiscal_years.add(str(c.fiscal_year))
        if c.target.form.upper() in ANNUAL_FORMS or c.fiscal_period == "FY":
            has_annual = True
        else:
            has_interim = True

    if len(filings) < spec["min_filings"]:
        problems.append(f"{tier} requires >= {spec['min_filings']} held-out filings, got {len(filings)}")
    if len(periods) < spec["min_periods"]:
        problems.append(f"{tier} requires >= {spec['min_periods']} distinct periods, got {len(periods)}")
    if len(fiscal_years) < spec["min_fiscal_years"]:
        problems.append(f"{tier} requires >= {spec['min_fiscal_years']} fiscal years, got {len(fiscal_years)}")
    if spec["require_annual"] and not has_annual:
        problems.append(f"{tier} requires at least one annual filing (10-K/20-F/40-F)")
    if spec["require_interim"] and not has_interim:
        problems.append(f"{tier} requires both annual and interim filings")
    if spec["require_decided_relationship"] and not decided_relationship_id:
        problems.append(f"{tier} requires a DECIDED relationship_id")
    if cross_measure_conflicts > 0:
        problems.append(f"cross-measure conflicts present ({cross_measure_conflicts})")

    summary = {
        **result.summary,
        "risk_tier": tier,
        "mapping_id": record.mapping_id,
        "mapping_version": record.version,
        "company_id": record.company_id,
        "metric_key": record.metric_key,
        "definition_ref": record.definition_ref,
        "basis_ref": record.basis_ref,
        "decided_relationship_id": decided_relationship_id,
        "cross_measure_conflicts": cross_measure_conflicts,
        "independent_provenance_verified": not any("self-validation" in p or "missing independent" in p for p in problems),
        "reliability_verified": not any("unreliable expectation" in p for p in problems),
        "issuer_scope_only": True,
    }
    return TieredReplayVerdict(
        passed=not problems,
        tier=tier,
        mapping_id=record.mapping_id,
        mapping_version=record.version,
        company_id=record.company_id,
        metric_key=record.metric_key,
        definition_ref=record.definition_ref,
        basis_ref=record.basis_ref,
        cutoff=result.cutoff.isoformat(),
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
            category="operational",
            disposition="retry",
            target_state=None,
            withdraw_historical_observations=False,
            preserve_owner_spec=True,
            create_review_candidate=False,
            reason=f"transient operational failure ({code}): keep mapping intact and retry",
        )
    if code in _HOLD_REASONS:
        return FailureClassification(
            category="operational",
            disposition="temporary_hold",
            target_state=None,
            withdraw_historical_observations=False,
            preserve_owner_spec=True,
            create_review_candidate=False,
            reason=f"temporary operational hold ({code}): keep mapping intact",
        )
    # P4-06b reliability-aware safety: issuer restatement / non-reliance is NOT an extraction-mapping failure
    if reliability_context and reliability_context.get("faithful_historical_extraction"):
        status = str(reliability_context.get("reliability_status") or "")
        if status in ("subject_to_non_reliance", "restated_authoritative") or code == "issuer_restatement":
            return FailureClassification(
                category="reliability_faithful",
                disposition="keep_active",
                target_state=None,
                withdraw_historical_observations=False,
                preserve_owner_spec=True,
                create_review_candidate=False,
                reason=f"issuer restatement/non-reliance ({status}): historical extraction was faithful, do not quarantine",
            )
    if origin == "owner_spec":
        return FailureClassification(
            category="owner_spec_hold",
            disposition="owner_spec_safe_hold",
            target_state=None,
            withdraw_historical_observations=False,
            preserve_owner_spec=True,
            create_review_candidate=True,
            reason=f"owner_spec contradiction ({code}): preserve owner spec, suspend unsafe auto-refresh, open review{': ' + detail if detail else ''}",
        )
    if code in _DISCONTINUED_REASONS:
        return FailureClassification(
            category="economic",
            disposition="retired",
            target_state="retired",
            withdraw_historical_observations=False,
            preserve_owner_spec=True,
            create_review_candidate=False,
            reason=f"mapping retired ({code}): preserve historical L5 observations",
        )
    if code in _ECONOMIC_BREAK_REASONS:
        return FailureClassification(
            category="economic",
            disposition="incompatible",
            target_state="incompatible",
            withdraw_historical_observations=False,
            preserve_owner_spec=True,
            create_review_candidate=True,
            reason=f"confirmed economic incompatibility ({code}): demote non-owner mapping, preserve prior observations",
        )
    return FailureClassification(
        category="economic",
        disposition="quarantine",
        target_state="quarantine",
        withdraw_historical_observations=False,
        preserve_owner_spec=True,
        create_review_candidate=True,
        reason=f"unconfirmed mismatch ({code}): quarantine mapping pending investigation",
    )


def quarantine_recovery_decision(req: QuarantineRecoveryRequest, *, env=None) -> dict:
    """Conservative quarantine recovery bound to exact mapping, version, quarantine event, predecessor, replay, and
    corrective evidence. Refuses indirect intermediate-state bypasses and unauthorized production activation."""
    if req.via_intermediate_state is not None:
        raise AuthorityRefused(
            f"indirect quarantine recovery bypass via {req.via_intermediate_state!r} is refused"
        )
    if req.current_predecessor_event_id != req.quarantine_event_id:
        raise AuthorityRefused(
            f"stale predecessor: current predecessor {req.current_predecessor_event_id!r} "
            f"does not match quarantine event {req.quarantine_event_id!r}"
        )
    if req.replay_verdict.mapping_id != req.mapping_id or req.replay_verdict.mapping_version != req.mapping_version:
        raise AuthorityRefused("recovery replay verdict does not match exact mapping_id and mapping_version")
    if not req.replay_verdict.passed:
        raise AuthorityRefused(f"recovery requires passing independent replay: {'; '.join(req.replay_verdict.problems)}")
    if not req.corrective_evidence_ids:
        raise AuthorityRefused("recovery requires explicit corrective_evidence_ids addressing the quarantine cause")
    if req.target_state == "active":
        if req.actor_role != "owner":
            raise AuthorityRefused("production active recovery is owner-only during Phase 4 (OD-2)")
    elif req.target_state == "test_active":
        if (os.environ if env is None else env).get(TEST_FLAG) != "on":
            raise AuthorityRefused(f"test_active recovery requires {TEST_FLAG}=on in isolated local test database")
        if RISK_TIERS.get(req.replay_verdict.tier, {}).get("owner_only_test_active") and req.actor_role != "owner":
            raise AuthorityRefused("tier_3 quarantine recovery requires owner authorization")
    else:
        raise AuthorityRefused(f"invalid quarantine recovery target state: {req.target_state!r}")

    return {
        "mapping_id": req.mapping_id,
        "mapping_version": req.mapping_version,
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
    """Consume a reviewed canonical Intelligence handoff artifact ONLY as a `candidate` mapping (zero runtime
    coupling to Intelligence orchestration; must still pass Core independent evidence and replay gates)."""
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
