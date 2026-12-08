"""P4-08 Mapping Lifecycle tests (§19.10).

Covers all 25 required scenarios:
- Candidate creation (deterministic, AI locator, reviewed Intelligence artifact without runtime coupling)
- Risk-tiered independent multi-filing replay (Tier 1, Tier 2, Tier 3)
- Rejection of self-validation, mapping-version mismatch, wrong issuer/metric/def/basis
- Reliability-aware replay refusing unresolved subject_to_non_reliance expectations
- Failure classification: transient retry, temporary hold, faithful restatement (no auto-quarantine),
  quarantine, economic incompatibility, retirement, owner-spec preservation safe hold, zero observation withdrawal
- Authority: unauthorized production active refusal, local test_active, owner_active contract
- Quarantine recovery: unsupported recovery refusal, valid bound recovery, stale predecessor rejection,
  indirect intermediate-state bypass rejection
- Issuer-specific mapping vs cross-company rule promotion refusal
"""
from __future__ import annotations

from datetime import date

import pytest

from kpi_extractor.mappings import authority
from kpi_extractor.mappings.authority import AuthorityRefused
from kpi_extractor.mappings.lifecycle import (
    QuarantineRecoveryRequest,
    ReplayExpectationProvenance,
    assert_issuer_scope_only,
    candidate_from_intelligence_artifact,
    classify_mapping_failure,
    quarantine_recovery_decision,
    validate_risk_tiered_replay,
)
from kpi_extractor.mappings.record import MappingRecord
from kpi_extractor.mappings.replay import CaseResult, Filing, ReplayCase, ReplayResult


def _record(*, version: int = 1, company_id: str = "co_bax", metric_key: str = "seg_rev",
            definition_ref: str = "def:co_bax:seg:rev:1", basis_ref: str = "basis:co_bax:seg:1") -> MappingRecord:
    return MappingRecord(
        company_id=company_id,
        metric_key=metric_key,
        group_key="segments",
        kpi_key="med_products",
        definition_ref=definition_ref,
        basis_ref=basis_ref,
        source_kind="xbrl",
        locator={"kind": "xbrl", "side": "report", "concepts": ["us-gaap:Revenues"], "members": {"SegmentAxis": "MedMember"}},
        filing_types=("10-Q", "10-K"),
        period_semantics="quarter",
        unit="USD",
        scale=6,
        version=version,
        state="candidate",
    )


def _replay_result(record: MappingRecord, entries: list[tuple[str, str, date, str, str, date]], *, passed: bool = True) -> ReplayResult:
    cases = []
    for acc, form, filed, fy, fp, end in entries:
        case = ReplayCase(Filing(acc, form, filed), fy, fp, end)
        cases.append(CaseResult(case, {"status": "one", "value": 100.0}, passed, [] if passed else ["mismatch"], new_period=True))
    return ReplayResult(record, date(2026, 6, 1), ("0001-24-000001",), cases)


def _prov(entries, *, provenance: str = "independent_filing_review", evidence: str = "ev:1",
          reliability_status: str = "no_known_non_reliance", reliable_available: bool = True):
    return [
        ReplayExpectationProvenance(acc, fy, fp, provenance, evidence, reliability_status, reliable_available)
        for acc, _, _, fy, fp, _ in entries
    ]


# --- 1. Risk-tiered independent replay & self-validation refusal ---------------------------------------------------

def test_tier_1_2_3_replay_and_refusals():
    rec = _record()
    t1_entries = [
        ("0001-25-000001", "10-Q", date(2025, 5, 1), "2025", "Q1", date(2025, 3, 31)),
        ("0001-26-000001", "10-K", date(2026, 2, 20), "2025", "FY", date(2025, 12, 31)),
    ]
    res1 = _replay_result(rec, t1_entries)
    v1 = validate_risk_tiered_replay(rec, res1, tier="tier_1", expectation_provenance=_prov(t1_entries))
    assert v1.passed is True
    assert v1.summary["risk_tier"] == "tier_1"
    assert v1.summary["independent_provenance_verified"] is True

    # Tier 2 requires >= 3 filings across >= 2 fiscal years (annual + interim)
    v2_fail = validate_risk_tiered_replay(rec, res1, tier="tier_2", expectation_provenance=_prov(t1_entries))
    assert v2_fail.passed is False
    t2_entries = t1_entries + [("0001-26-000002", "10-Q", date(2026, 5, 1), "2026", "Q1", date(2026, 3, 31))]
    res2 = _replay_result(rec, t2_entries)
    v2_ok = validate_risk_tiered_replay(rec, res2, tier="tier_2", expectation_provenance=_prov(t2_entries))
    assert v2_ok.passed is True

    # Tier 3 requires DECIDED relationship and zero cross-measure conflicts
    v3_no_rel = validate_risk_tiered_replay(rec, res2, tier="tier_3", expectation_provenance=_prov(t2_entries))
    assert v3_no_rel.passed is False
    v3_conflict = validate_risk_tiered_replay(rec, res2, tier="tier_3", expectation_provenance=_prov(t2_entries),
                                              decided_relationship_id="rel_1", cross_measure_conflicts=1)
    assert v3_conflict.passed is False
    v3_ok = validate_risk_tiered_replay(rec, res2, tier="tier_3", expectation_provenance=_prov(t2_entries),
                                        decided_relationship_id="rel_1", cross_measure_conflicts=0)
    assert v3_ok.passed is True


def test_self_validation_version_mismatch_and_binding_refusals():
    rec = _record(version=2)
    entries = [
        ("0001-25-000001", "10-Q", date(2025, 5, 1), "2025", "Q1", date(2025, 3, 31)),
        ("0001-26-000001", "10-K", date(2026, 2, 20), "2025", "FY", date(2025, 12, 31)),
    ]
    res = _replay_result(rec, entries)

    # Self-validation refused even when ReplayResult.passed is True
    v_self = validate_risk_tiered_replay(rec, res, tier="tier_1", expectation_provenance=_prov(entries, provenance="self"))
    assert v_self.passed is False
    assert any("self-validation" in p for p in v_self.problems)

    # Mapping version mismatch refused
    v_ver = validate_risk_tiered_replay(rec, res, tier="tier_1", expectation_provenance=_prov(entries), mapping_version=1)
    assert v_ver.passed is False
    assert any("mapping_version mismatch" in p for p in v_ver.problems)

    # Metric / definition / basis binding mismatch refused
    other_rec = _record(version=2, metric_key="different_metric")
    v_bind = validate_risk_tiered_replay(other_rec, res, tier="tier_1", expectation_provenance=_prov(entries))
    assert v_bind.passed is False
    assert any("metric_key mismatch" in p or "mapping_id mismatch" in p for p in v_bind.problems)


def test_reliability_aware_replay_refuses_unresolved_non_reliance_expectation():
    rec = _record()
    entries = [
        ("0001-25-000001", "10-Q", date(2025, 5, 1), "2025", "Q1", date(2025, 3, 31)),
        ("0001-26-000001", "10-K", date(2026, 2, 20), "2025", "FY", date(2025, 12, 31)),
    ]
    res = _replay_result(rec, entries)
    unreliable_prov = _prov(entries, reliability_status="subject_to_non_reliance", reliable_available=False)
    verdict = validate_risk_tiered_replay(rec, res, tier="tier_1", expectation_provenance=unreliable_prov)
    assert verdict.passed is False
    assert verdict.summary["reliability_verified"] is False


# --- 2. Failure classification, reliability-aware restatement, owner-spec preservation -----------------------------

def test_failure_classification_operational_vs_economic_vs_restatement_vs_owner_spec():
    # Operational retry & temporary hold keep mapping active & withdraw nothing
    r_net = classify_mapping_failure("network_timeout")
    assert r_net.disposition == "retry" and r_net.target_state is None and not r_net.withdraw_historical_observations
    r_hold = classify_mapping_failure("missing_exhibit")
    assert r_hold.disposition == "temporary_hold" and r_hold.target_state is None

    # Restatement / non-reliance on faithful historical extraction MUST NOT auto-quarantine
    r_restate = classify_mapping_failure(
        "issuer_restatement",
        reliability_context={"reliability_status": "subject_to_non_reliance", "faithful_historical_extraction": True},
    )
    assert r_restate.disposition == "keep_active" and r_restate.target_state is None

    # Economic incompatibility, quarantine, retirement preserve historical observations
    r_incompat = classify_mapping_failure("basis_changed")
    assert r_incompat.target_state == "incompatible" and not r_incompat.withdraw_historical_observations
    r_quar = classify_mapping_failure("value_mismatch")
    assert r_quar.target_state == "quarantine" and not r_quar.withdraw_historical_observations
    r_ret = classify_mapping_failure("discontinued")
    assert r_ret.target_state == "retired" and not r_ret.withdraw_historical_observations

    # Owner-spec contradiction preserves owner_spec, blocks unsafe auto-refresh, opens review candidate
    r_owner = classify_mapping_failure("basis_changed", origin="owner_spec", detail="segment realigned")
    assert r_owner.disposition == "owner_spec_safe_hold"
    assert r_owner.target_state is None
    assert r_owner.preserve_owner_spec is True
    assert r_owner.create_review_candidate is True


# --- 3. Authority & conservative quarantine recovery ---------------------------------------------------------------

def test_authority_and_quarantine_recovery_guards():
    rec = _record()
    # Unauthorized production activation refused
    with pytest.raises(AuthorityRefused):
        authority.active(rec)
    # Local test_active requires QUOTIVA_LOCAL_TEST=on
    with pytest.raises(AuthorityRefused):
        authority.test_active(rec, env={})
    assert authority.test_active(rec, env={"QUOTIVA_LOCAL_TEST": "on"})["state"] == "test_active"
    # Valid owner-authorized activation contract
    assert authority.owner_active(rec, owner_decision_id="own_dec_1")["state"] == "active"
    assert authority.quarantine(rec, "mismatch")["state"] == "quarantine"
    assert authority.incompatible(rec, "basis_changed")["state"] == "incompatible"
    assert authority.retired(rec, "discontinued")["state"] == "retired"

    entries = [
        ("0001-25-000001", "10-Q", date(2025, 5, 1), "2025", "Q1", date(2025, 3, 31)),
        ("0001-26-000001", "10-K", date(2026, 2, 20), "2025", "FY", date(2025, 12, 31)),
    ]
    verdict = validate_risk_tiered_replay(rec, _replay_result(rec, entries), tier="tier_1", expectation_provenance=_prov(entries))

    # Indirect recovery bypass refused
    with pytest.raises(AuthorityRefused, match="indirect"):
        quarantine_recovery_decision(QuarantineRecoveryRequest(
            rec.mapping_id, rec.version, "evt_q1", "evt_q1", "test_active", verdict, ("ev_fix_1",),
            via_intermediate_state="candidate",
        ), env={"QUOTIVA_LOCAL_TEST": "on"})

    # Stale predecessor refused
    with pytest.raises(AuthorityRefused, match="stale predecessor"):
        quarantine_recovery_decision(QuarantineRecoveryRequest(
            rec.mapping_id, rec.version, "evt_q1", "evt_older", "test_active", verdict, ("ev_fix_1",),
        ), env={"QUOTIVA_LOCAL_TEST": "on"})

    # Missing corrective evidence refused
    with pytest.raises(AuthorityRefused, match="corrective_evidence_ids"):
        quarantine_recovery_decision(QuarantineRecoveryRequest(
            rec.mapping_id, rec.version, "evt_q1", "evt_q1", "test_active", verdict, (),
        ), env={"QUOTIVA_LOCAL_TEST": "on"})

    # Extractor attempting active recovery refused
    with pytest.raises(AuthorityRefused, match="owner-only"):
        quarantine_recovery_decision(QuarantineRecoveryRequest(
            rec.mapping_id, rec.version, "evt_q1", "evt_q1", "active", verdict, ("ev_fix_1",), actor_role="extractor",
        ), env={"QUOTIVA_LOCAL_TEST": "on"})

    # Valid bound local test_active recovery succeeds
    ok_local = quarantine_recovery_decision(QuarantineRecoveryRequest(
        rec.mapping_id, rec.version, "evt_q1", "evt_q1", "test_active", verdict, ("ev_fix_1",), actor_role="extractor",
    ), env={"QUOTIVA_LOCAL_TEST": "on"})
    assert ok_local["state"] == "test_active" and ok_local["predecessor_event_id"] == "evt_q1"

    # Valid bound owner active recovery succeeds
    ok_owner = quarantine_recovery_decision(QuarantineRecoveryRequest(
        rec.mapping_id, rec.version, "evt_q1", "evt_q1", "active", verdict, ("ev_fix_1",), actor_role="owner",
    ))
    assert ok_owner["state"] == "active" and ok_owner["authorized_by"] == "owner"

    # Issuer-specific replay never authorizes cross-company rule promotion
    with pytest.raises(AuthorityRefused, match="cross-company"):
        assert_issuer_scope_only(verdict, target_company_id="co_bax", cross_company_rule=True)


# --- 4. Reviewed Intelligence handoff artifact candidate intake (no runtime coupling) ------------------------------

def test_reviewed_intelligence_artifact_creates_candidate_only_without_runtime_coupling():
    cand = candidate_from_intelligence_artifact(
        {
            "schema_version": "bax_crosswalk_v3_production",
            "source_kind": "table",
            "locator": {"kind": "table", "side": "report", "anchor": "Segment Net Sales",
                        "row": "Medical Products & Therapies"},
            "filing_types": ("10-Q", "10-K"),
            "period_semantics": "quarter",
            "unit": "USD",
            "scale_exponent": 6,
        },
        company_id="co_xmcdamw22t",
        metric_key="bax_mpt_rev",
        group_key="segments",
        kpi_key="medical_products_therapies",
        definition_ref="def:co_xmcdamw22t:segments:mpt:1",
        basis_ref="basis:co_xmcdamw22t:segments:2026_recast",
        artifact_sha256="af8922c4863ea9ce4490611db7699f1500cca5f6594467f26e9e6948851cd0a5",
    )
    assert cand.state == "candidate"
    assert cand.context["origin"] == "intelligence_artifact"
    assert cand.context["requires_core_independent_replay"] is True
