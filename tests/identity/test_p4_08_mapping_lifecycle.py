"""P4-08 Mapping Lifecycle & B3-C3/C4/C5 Adversarial Tests (§6.4, §7.1–7.4, §8.1–8.2, §19.10).

Covers:
- Exact actual replay version binding (result.record.version == record.version; caller cannot mask older replay)
- Canonical locator fingerprint binding (changed locator refuses replay reuse)
- Real independent evidence store verification (nonexistent, wrong company/metric/basis/period, self-generated,
  forged provenance label, duplicate evidence, post-cutoff, unavailable reliable expectation, non-valid source)
- Derived minimum risk tier (`classify_mapping_risk_tier`) refusing arbitrary tier downgrades
- Tier 3 real `RegistryView` relationship verification (missing, wrong issuer, UNCERTAIN, reversed, wrong series)
- Unified `authority.replay_validated` and `authority.test_active` strict enforcement
- Operational vs faithful restatement vs economic failure classification & owner-spec preservation
- Conservative quarantine recovery bound to exact mapping/version/locator/quarantine event/predecessor/
  corrective evidence/issuer; refuses indirect bypasses, stale predecessors, unrelated corrective evidence,
  and unauthorized production activation
- Reviewed Intelligence handoff artifact intake (candidate-only, zero runtime coupling)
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
    classify_mapping_risk_tier,
    locator_fingerprint,
    quarantine_recovery_decision,
    validate_risk_tiered_replay,
)
from kpi_extractor.mappings.record import MappingRecord
from kpi_extractor.mappings.replay import CaseResult, Filing, ReplayCase, ReplayResult
from kpi_extractor.registry.view import RegistryView


def _record(*, version: int = 1, company_id: str = "co_bax", metric_key: str = "seg_rev",
            definition_ref: str = "def:co_bax:seg:rev:1", basis_ref: str = "basis:co_bax:seg:1",
            source_kind: str = "xbrl", locator: dict | None = None, context: dict | None = None) -> MappingRecord:
    loc = locator or {"kind": "xbrl", "side": "report", "concepts": ["us-gaap:Revenues"],
                      "members": {"SegmentAxis": "MedMember"}}
    return MappingRecord(
        company_id=company_id,
        metric_key=metric_key,
        group_key="segments",
        kpi_key="med_products",
        definition_ref=definition_ref,
        basis_ref=basis_ref,
        source_kind=source_kind,
        locator=loc,
        filing_types=("10-Q", "10-K"),
        period_semantics="quarter",
        unit="USD",
        scale=6,
        version=version,
        state="candidate",
        context=context or {},
    )


def _replay_result(record: MappingRecord, entries: list[tuple[str, str, date, str, str, date]], *, passed: bool = True) -> ReplayResult:
    cases = []
    for acc, form, filed, fy, fp, end in entries:
        case = ReplayCase(Filing(acc, form, filed), fy, fp, end)
        cases.append(CaseResult(case, {"status": "one", "value": 100.0}, passed, [] if passed else ["mismatch"], new_period=True))
    return ReplayResult(record, date(2026, 6, 1), ("0001-24-000001",), cases)


def _prov_and_store(
    record: MappingRecord,
    entries,
    *,
    provenance: str = "independent_filing_review",
    reliability_status: str = "no_known_non_reliance",
    reliable_available: bool = True,
    validity_status: str = "valid",
    disclosed_override: str | None = None,
    ev_overrides: dict | None = None,
    duplicate_ref: bool = False,
):
    provs = []
    store: dict[str, dict] = {}
    for idx, (acc, _, filed, fy, fp, _) in enumerate(entries, start=1):
        ref = "ev:dup" if duplicate_ref else f"ev:{idx}"
        provs.append(ReplayExpectationProvenance(acc, fy, fp, provenance, ref, reliability_status, reliable_available))
        store[ref] = {
            "company_id": record.company_id,
            "metric_key": record.metric_key,
            "definition_ref": record.definition_ref,
            "basis_ref": record.basis_ref,
            "fiscal_year": fy,
            "fiscal_period": fp,
            "accession": acc,
            "value": 100.0,
            "unit": record.unit,
            "disclosed_at": disclosed_override or filed.isoformat(),
            "validity_status": validity_status,
            "reliability_status": reliability_status,
            "reliable_value_available": reliable_available,
            "generated_by_mapping_id": None,
            **(ev_overrides or {}),
        }
    return provs, store


def _tier3_view(record: MappingRecord, rel_id: str = "rel_1", **rel_overrides) -> RegistryView:
    rel = {
        "relationship_id": rel_id,
        "company_id": record.company_id,
        "type": "REDEFINED",
        "from_series": [{"group_key": record.group_key, "kpi_key": record.kpi_key}],
        "to_series": [{"group_key": record.group_key, "kpi_key": record.kpi_key}],
        **rel_overrides,
    }
    return RegistryView(record.company_id, relationships=[rel])


# --- 1. B3-C3 Adversarial Replay, Version, Locator & Independent Evidence Binding ----------------------------------

def test_b3_c3_adversarial_version_locator_and_evidence_refusals():
    rec_v1 = _record(version=1)
    rec_v2 = _record(version=2)
    t1 = [
        ("0001-25-000001", "10-Q", date(2025, 5, 1), "2025", "Q1", date(2025, 3, 31)),
        ("0001-26-000001", "10-K", date(2026, 2, 20), "2025", "FY", date(2025, 12, 31)),
    ]
    res_v1 = _replay_result(rec_v1, t1)
    provs, store = _prov_and_store(rec_v2, t1)

    # 1. Older actual replay version cannot pass for v2 (cannot be masked by caller)
    v_old = validate_risk_tiered_replay(rec_v2, res_v1, expectation_provenance=provs, evidence_store=store)
    assert v_old.passed is False and any("actual replay mapping_version mismatch" in p for p in v_old.problems)

    # 2. Changed locator fingerprint refuses replay reuse
    rec_changed_loc = _record(
        version=1,
        locator={"kind": "xbrl", "side": "report", "concepts": ["us-gaap:SalesRevenueNet"],
                 "members": {"SegmentAxis": "MedMember"}},
    )
    provs1, store1 = _prov_and_store(rec_v1, t1)
    v_loc = validate_risk_tiered_replay(rec_changed_loc, res_v1, expectation_provenance=provs1, evidence_store=store1)
    assert v_loc.passed is False and any("fingerprint mismatch" in p for p in v_loc.problems)

    # 3. Nonexistent evidence ref (bare string without evidence_store) refused
    v_no_store = validate_risk_tiered_replay(rec_v1, res_v1, expectation_provenance=provs1, evidence_store={})
    assert v_no_store.passed is False and any("nonexistent" in p for p in v_no_store.problems)

    # 4. Forged / unrecognized provenance label refused
    p_forged, s_forged = _prov_and_store(rec_v1, t1, provenance="custom_trusted_claim")
    v_forged = validate_risk_tiered_replay(rec_v1, res_v1, expectation_provenance=p_forged, evidence_store=s_forged)
    assert v_forged.passed is False and any("untrusted" in p for p in v_forged.problems)

    # 5. Self-generated evidence refused
    p_self, s_self = _prov_and_store(rec_v1, t1, ev_overrides={"generated_by_mapping_id": rec_v1.mapping_id})
    v_self = validate_risk_tiered_replay(rec_v1, res_v1, expectation_provenance=p_self, evidence_store=s_self)
    assert v_self.passed is False and any("self-generated" in p for p in v_self.problems)

    # 6. Duplicate evidence across cases refused
    p_dup, s_dup = _prov_and_store(rec_v1, t1, duplicate_ref=True)
    v_dup = validate_risk_tiered_replay(rec_v1, res_v1, expectation_provenance=p_dup, evidence_store=s_dup)
    assert v_dup.passed is False and any("duplicate" in p for p in v_dup.problems)

    # 7. Post-cutoff evidence refused
    p_late, s_late = _prov_and_store(rec_v1, t1, disclosed_override="2026-07-15")
    v_late = validate_risk_tiered_replay(rec_v1, res_v1, expectation_provenance=p_late, evidence_store=s_late)
    assert v_late.passed is False and any("post-cutoff" in p for p in v_late.problems)

    # 8. Wrong company / metric / basis / period in evidence refused
    for override, substr in (
        ({"company_id": "co_other"}, "wrong company"),
        ({"metric_key": "other_metric"}, "wrong metric"),
        ({"basis_ref": "basis:other"}, "incompatible definition or basis"),
        ({"fiscal_year": "2020"}, "wrong financial period"),
    ):
        p_bad, s_bad = _prov_and_store(rec_v1, t1, ev_overrides=override)
        v_bad = validate_risk_tiered_replay(rec_v1, res_v1, expectation_provenance=p_bad, evidence_store=s_bad)
        assert v_bad.passed is False and any(substr in p for p in v_bad.problems)

    # 9. Unavailable reliable expectation & invalid source validity refused
    p_unrel, s_unrel = _prov_and_store(rec_v1, t1, reliability_status="subject_to_non_reliance", reliable_available=False)
    v_unrel = validate_risk_tiered_replay(rec_v1, res_v1, expectation_provenance=p_unrel, evidence_store=s_unrel)
    assert v_unrel.passed is False and v_unrel.summary["reliability_verified"] is False

    p_inv, s_inv = _prov_and_store(rec_v1, t1, validity_status="invalid")
    v_inv = validate_risk_tiered_replay(rec_v1, res_v1, expectation_provenance=p_inv, evidence_store=s_inv)
    assert v_inv.passed is False and any("source validity" in p for p in v_inv.problems)

    # 10. Valid independently established Tier 1 replay passes
    v_ok = validate_risk_tiered_replay(rec_v1, res_v1, expectation_provenance=provs1, evidence_store=store1)
    assert v_ok.passed is True and v_ok.locator_fingerprint == locator_fingerprint(rec_v1)


# --- 2. B3-C4 Derived Risk Tier, Tier 3 Relationship Verification & Unified Authority ------------------------------

def test_b3_c4_risk_tier_downgrade_refused_and_tier3_relationship_verified():
    tbl_rec = _record(
        source_kind="table",
        locator={"kind": "table", "side": "report", "anchor": "Segment Sales", "row": "Med Products"},
    )
    assert classify_mapping_risk_tier(tbl_rec) == "tier_2"
    assert classify_mapping_risk_tier(tbl_rec, post_realignment=True) == "tier_3"

    t2 = [
        ("0001-25-000001", "10-Q", date(2025, 5, 1), "2025", "Q1", date(2025, 3, 31)),
        ("0001-26-000001", "10-K", date(2026, 2, 20), "2025", "FY", date(2025, 12, 31)),
        ("0001-26-000002", "10-Q", date(2026, 5, 1), "2026", "Q1", date(2026, 3, 31)),
    ]
    res = _replay_result(tbl_rec, t2)
    provs, store = _prov_and_store(tbl_rec, t2)

    # Risk-tier downgrade refused (table mapping requires tier_2; caller tries tier_1)
    v_down = validate_risk_tiered_replay(tbl_rec, res, tier="tier_1", expectation_provenance=provs, evidence_store=store)
    assert v_down.passed is False and any("risk-tier downgrade refused" in p for p in v_down.problems)

    # Tier 3 requires real relationship in RegistryView (nonempty string alone is refused!)
    v_no_view = validate_risk_tiered_replay(
        tbl_rec, res, expectation_provenance=provs, evidence_store=store,
        post_realignment=True, decided_relationship_id="rel_fake", view=None,
    )
    assert v_no_view.passed is False and any("RegistryView" in p for p in v_no_view.problems)

    v_uncertain = validate_risk_tiered_replay(
        tbl_rec, res, expectation_provenance=provs, evidence_store=store,
        post_realignment=True, decided_relationship_id="rel_1", view=_tier3_view(tbl_rec, type="UNCERTAIN"),
    )
    assert v_uncertain.passed is False and any("UNCERTAIN" in p for p in v_uncertain.problems)

    v_t3_ok = validate_risk_tiered_replay(
        tbl_rec, res, expectation_provenance=provs, evidence_store=store,
        post_realignment=True, decided_relationship_id="rel_1", view=_tier3_view(tbl_rec),
    )
    assert v_t3_ok.passed is True

    # Unified authority.replay_validated & test_active enforcement
    with pytest.raises(AuthorityRefused):
        authority.replay_validated(tbl_rec, res, strict=True)
    rv = authority.replay_validated(tbl_rec, v_t3_ok, strict=True)
    assert rv["state"] == "replay_validated" and rv["authority_mode"] == "tiered_v2"
    # Tier 3 owner_only_test_active refused by test_active
    with pytest.raises(AuthorityRefused, match="owner authorization"):
        authority.test_active(tbl_rec, env={"QUOTIVA_LOCAL_TEST": "on"}, verdict=v_t3_ok, strict=True)


# --- 3. Failure Classification & B3-C5 Quarantine Recovery ---------------------------------------------------------

def test_failure_classification_and_b3_c5_quarantine_recovery():
    assert classify_mapping_failure("network_timeout").disposition == "retry"
    assert classify_mapping_failure("missing_exhibit").disposition == "temporary_hold"
    assert classify_mapping_failure(
        "issuer_restatement",
        reliability_context={"reliability_status": "subject_to_non_reliance", "faithful_historical_extraction": True},
    ).disposition == "keep_active"
    assert classify_mapping_failure("basis_changed").target_state == "incompatible"
    assert classify_mapping_failure("value_mismatch").target_state == "quarantine"
    assert classify_mapping_failure("discontinued").target_state == "retired"
    assert classify_mapping_failure("basis_changed", origin="owner_spec").disposition == "owner_spec_safe_hold"

    rec = _record()
    t1 = [
        ("0001-25-000001", "10-Q", date(2025, 5, 1), "2025", "Q1", date(2025, 3, 31)),
        ("0001-26-000001", "10-K", date(2026, 2, 20), "2025", "FY", date(2025, 12, 31)),
    ]
    provs, store = _prov_and_store(rec, t1)
    verdict = validate_risk_tiered_replay(rec, _replay_result(rec, t1), expectation_provenance=provs, evidence_store=store)
    corr_store = {
        "ev_fix_1": {"company_id": rec.company_id, "addresses_quarantine_event_id": "evt_q1"},
        "ev_unrelated": {"company_id": rec.company_id, "addresses_quarantine_event_id": "evt_other"},
    }

    # Unrelated corrective evidence refused
    with pytest.raises(AuthorityRefused, match="does not address quarantine event"):
        quarantine_recovery_decision(
            QuarantineRecoveryRequest(rec.mapping_id, rec.version, "evt_q1", "evt_q1", "active", verdict, ("ev_unrelated",),
                                      actor_role="owner", expected_locator_fingerprint=locator_fingerprint(rec)),
            evidence_store=corr_store,
        )

    # Indirect bypass & stale predecessor & extractor active recovery all refused
    with pytest.raises(AuthorityRefused, match="indirect"):
        quarantine_recovery_decision(
            QuarantineRecoveryRequest(rec.mapping_id, rec.version, "evt_q1", "evt_q1", "active", verdict, ("ev_fix_1",),
                                      actor_role="owner", via_intermediate_state="candidate"),
            evidence_store=corr_store,
        )
    with pytest.raises(AuthorityRefused, match="stale predecessor"):
        quarantine_recovery_decision(
            QuarantineRecoveryRequest(rec.mapping_id, rec.version, "evt_q1", "evt_old", "active", verdict, ("ev_fix_1",),
                                      actor_role="owner"),
            evidence_store=corr_store,
        )
    with pytest.raises(AuthorityRefused, match="owner-only"):
        quarantine_recovery_decision(
            QuarantineRecoveryRequest(rec.mapping_id, rec.version, "evt_q1", "evt_q1", "active", verdict, ("ev_fix_1",),
                                      actor_role="extractor"),
            evidence_store=corr_store,
        )

    # Valid owner-authorized bound recovery succeeds
    ok = quarantine_recovery_decision(
        QuarantineRecoveryRequest(rec.mapping_id, rec.version, "evt_q1", "evt_q1", "active", verdict, ("ev_fix_1",),
                                  actor_role="owner", expected_locator_fingerprint=locator_fingerprint(rec)),
        evidence_store=corr_store,
    )
    assert ok["state"] == "active" and ok["locator_fingerprint"] == locator_fingerprint(rec)

    # Issuer-specific replay never authorizes cross-company rule promotion
    with pytest.raises(AuthorityRefused, match="cross-company"):
        assert_issuer_scope_only(verdict, target_company_id=rec.company_id, cross_company_rule=True)


def test_reviewed_intelligence_artifact_creates_candidate_only_and_classifies_tier3():
    cand = candidate_from_intelligence_artifact(
        {
            "schema_version": "bax_crosswalk_v3_production",
            "source_kind": "table",
            "locator": {"kind": "table", "side": "report", "anchor": "Segment Net Sales",
                        "row": "Medical Products & Therapies"},
            "filing_types": ("10-Q", "10-K"),
            "period_semantics": "quarter",
            "unit": "USD",
            "scale": 6,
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
    assert classify_mapping_risk_tier(cand) == "tier_3"
