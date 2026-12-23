"""Comprehensive offline CI suite for FDT-S4 Runtime Safety Adoption (CRI-01 through CRI-04 + V1 Parity).

Zero network, zero QUOTIVA_SOURCES required, all production flags default OFF.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from kpi_extractor.discovery.establish import Establisher
from kpi_extractor.discovery.model import Discovery, Known, KnownLine, Reading
from kpi_extractor.discovery.sentences import Statement
from kpi_extractor.mappings import authority
from kpi_extractor.mappings.authority import AuthorityRefused
from kpi_extractor.mappings.fingerprint import owner_mapping_ref
from kpi_extractor.mappings.lifecycle import (
    DictEvidenceLoader,
    QuarantineRecoveryRequest,
    ReplayExpectationProvenance,
    locator_fingerprint,
    quarantine_recovery_decision,
    validate_risk_tiered_replay,
)
from kpi_extractor.mappings.owner_refresh import (
    RegistryPeriodResolver,
    build_owner_registry_resolution,
    run_gated_owner_refresh,
)
from kpi_extractor.mappings.record import MappingRecord
from kpi_extractor.mappings.replay import CaseResult, Filing, PriorState, ReplayCase, ReplayResult
from kpi_extractor.owner.guard import AiRefused, NoAi
from kpi_extractor.owner.resolve import Fact
from kpi_extractor.registry.requests import Quote
from kpi_extractor.registry.view import RegistryView
from kpi_extractor.sources.base import FilingRef
from kpi_extractor.steps import feature_gates
from kpi_extractor.steps.feature_gates import (
    ALL_FLAGS,
    MAPPING_LIFECYCLE_PERSIST_FLAG,
    FeatureGateError,
    read_feature_gates,
)
from kpi_extractor.steps.registry_eligibility import eligibility
from kpi_extractor.steps.registry_flow import FlowReport, RegistryFlow
from kpi_extractor.steps.registry_stage import RegistryStage, stage_enabled
from kpi_extractor.steps.registry_transitions import (
    build_transition_candidates,
    candidate_unit_fields,
    classify_refresh_outcome,
    persist_lifecycle_states,
)


def _rec(*, company_id="co_syn", group_key="segments", kpi_key="alpha", version=1, state="candidate",
         source_kind="xbrl", period_semantics="quarter", unit="USD", locator=None,
         effective_from=None, effective_to=None) -> MappingRecord:
    loc = locator or {"kind": "xbrl", "side": "report", "concepts": ["us-gaap:Revenues"],
                      "members": {"StatementBusinessSegmentsAxis": "AlphaMember"}}
    return MappingRecord(
        company_id=company_id, metric_key=f"{kpi_key}_rev", group_key=group_key, kpi_key=kpi_key,
        definition_ref=f"def:{company_id}:{group_key}:{kpi_key}:1", basis_ref=f"basis:{company_id}:{group_key}:1",
        source_kind=source_kind, locator=loc, filing_types=("10-Q", "10-K"), period_semantics=period_semantics,
        unit=unit, version=version, state=state, effective_from=effective_from, effective_to=effective_to,
    )


def _replay_res(rec: MappingRecord, entries, *, val=100.0) -> ReplayResult:
    cases = [
        CaseResult(ReplayCase(Filing(acc, form, filed), fy, fp, end), {"status": "one", "value": val}, True, [], True)
        for acc, form, filed, fy, fp, end in entries
    ]
    return ReplayResult(rec, date(2026, 6, 1), ("0001-24-000001",), cases)


def _fake_doc(accession="0001-26-000001", form="10-Q", period_end=date(2026, 3, 31), accepted="2026-05-01T16:00:00Z"):
    return SimpleNamespace(
        accession=accession, form=form, period_end=period_end, accepted=accepted,
        raw=b"<html></html>", parsed=SimpleNamespace(blocks={}, tables={}), inline_facts=[],
        registration=SimpleNamespace(document_ref=f"doc_{accession}", payload=lambda: {"document_ref": f"doc_{accession}"}),
    )


def _ev_for(rec: MappingRecord, acc, fy, fp, *, val=100.0, unit="USD", currency="USD",
            disclosed_at="2025-05-01", disclosed_precision=None, **overrides) -> dict:
    ev = {
        "company_id": rec.company_id, "metric_key": rec.metric_key,
        "definition_ref": rec.definition_ref, "basis_ref": rec.basis_ref,
        "fiscal_year": fy, "fiscal_period": fp, "accession": acc,
        "value": val, "unit": unit, "currency": currency,
        "disclosed_at": disclosed_at,
        "validity_status": "valid", "reliability_status": "no_known_non_reliance", "reliable_value_available": True,
        "generated_by_mapping_id": None,
    }
    if disclosed_precision is not None:
        ev["disclosed_precision"] = disclosed_precision
    ev.update(overrides)
    return ev


class _FakeControl:
    def __init__(self, view: RegistryView, *, fail_publish: bool = False):
        self.view = view
        self.run_id = "run_s4_test"
        self.calls: list[tuple[str, dict]] = []
        self.fail_publish = fail_publish

    def call(self, op: str, **payload):
        self.calls.append((op, payload))
        if op == "l5_registry":
            return {"result": {"companies": [{
                "company_id": self.view.company_id,
                "entities": self.view.entities, "metrics": self.view.metrics, "names": self.view.names,
                "links": self.view.links, "relationships": self.view.relationships,
                "definitions": self.view.definitions, "bases": self.view.bases,
                "mappings": self.view.mappings, "candidates": self.view.candidates,
                "unresolved": self.view.unresolved,
                "reliability_by_series": self.view.reliability_by_series,
                "analytical_defaults": self.view.analytical_defaults,
            }]}}
        if op == "l5_slots":
            return {"result": {"companies": [{"company_id": self.view.company_id, "cik": "123456"}],
                               "slots": [], "basis_defaults": [], "owner_mappings": []}}
        if op == "publish" and self.fail_publish:
            from kpi_extractor.ops.control import ControlError
            raise ControlError("simulated out-of-tx refusal")
        return {"result": {"outcome": "applied", "events": []}}


# --- CRI-01: General transition-candidate builder, non-quarter mappings, real unit propagation --------------------

def test_cri01_all_nine_transition_types_and_held_discoveries_without_silent_defaults():
    company = "co_tr"
    known = Known([
        KnownLine("segments", "alpha", label="Alpha"),
        KnownLine("segments", "beta", label="Beta"),
        KnownLine("segments", "gamma", label="Gamma"),
        KnownLine("segments", "delta", label="Delta"),
        KnownLine("segments", "epsilon", label="Epsilon"),
        KnownLine("segments", "zeta", label="Zeta"),
        KnownLine("segments", "eta", label="Eta"),
        KnownLine("segments", "theta", label="Theta"),
    ])
    view = RegistryView(
        company,
        links=[
            {"group_key": "segments", "kpi_key": line.kpi_key, "metric_id": f"m_{line.kpi_key}",
             "status": "established", "definition_ref": f"def:{company}:{line.kpi_key}:1",
             "basis_ref": f"basis:{company}:segments:1"}
            for line in known.lines
        ],
        metrics=[{"metric_id": f"m_{line.kpi_key}", "entity_id": f"e_{line.kpi_key}"} for line in known.lines],
    )
    ev = SimpleNamespace(completeness="reproducible", payload=lambda: {"completeness": "reproducible"})

    def disc(label, *, measure=None, entity_kind="segment", status="open", reason=None):
        return Discovery(
            "new_member", company, {"source": "xbrl", "concept": "us-gaap:Revenues", "members": {"Axis": label}},
            label, "segments", measure, entity_kind, status=status, reasons=[reason] if reason else [],
            readings=[Reading("2026", "Q1", "2026-03-31", 10, (ev,), (), "current", unit="count")],
        )

    discoveries = [
        disc("AlphaBeta", measure="bookings"),
        disc("GammaOne", measure=None),
        disc("GammaTwo", measure=None),
        disc("DeltaNew", measure="operating_income"),
        disc("EpsilonMoved", measure="client_assets_and_flows"),
        disc("FreshLine", measure="operating_statistic"),
        disc("HeldOne", measure=None, status="held", reason="ambiguous mapping"),
        Discovery("reporting_change", company, {"change": "structure"}, "struct", "segments",
                  detail={"ended": ["alpha", "beta", "theta"]}),
    ]
    statements = [
        Statement("relationship", "b1", "Alpha and Beta were combined into a new segment called “AlphaBeta”.", "AlphaBeta"),
        Statement("relationship", "b2", "Gamma was split into GammaOne and GammaTwo."),
        Statement("relationship", "b3", "Delta was renamed DeltaNew."),
        Statement("relationship", "b4", "Epsilon was reclassified and moved from legacy to EpsilonMoved."),
        Statement("definition", "b5", "Zeta was redefined and now includes fees."),
        Statement("basis", "b6", "Eta was retrospectively recast on the new reporting basis."),
        Statement("continuity", "b7", "Gamma remains unchanged from prior periods."),
    ]
    quotes = [Quote(f"q{i}", company, s.purpose if s.purpose in ("relationship", "basis", "continuity") else "definition",
                    "doc_1", s.quote, reopened=True) for i, s in enumerate(statements)]
    est = Establisher(company, view, known)
    rels, _, _, held_disc = build_transition_candidates(
        company, view, est, discoveries, known, statements, quotes, _fake_doc(), [], {"fiscal_year": "2026", "fiscal_period": "Q1"},
    )
    types = {r["type"] for r in rels}
    assert {"MERGED", "SPLIT", "RENAMED", "RECLASSIFIED", "REDEFINED", "BASIS_CHANGE", "SAME", "DISCONTINUED", "NEW"} <= types
    # Missing metadata MUST NEVER default to "revenue" or "entity"!
    split_rel = next(r for r in rels if r["type"] == "SPLIT")
    assert split_rel["decision"]["measure"] is None
    assert split_rel["decision"]["from_context"]["group_key"] == "segments"
    assert split_rel["decision"]["to_context"]["group_key"] == "segments"
    assert "from" in split_rel["decision"]["subject_refs"] and "to" in split_rel["decision"]["subject_refs"]
    assert any(h["label"] == "HeldOne" and h["measure"] is None for h in held_disc)


@pytest.mark.parametrize("sem,fy,fp,expected_ok", [
    ("quarter", "2026", "Q1", True),
    ("half", "2026", "H1", True),
    ("nine_months", "2026", "9M", True),
    ("year", "2026", "FY", True),
    ("instant", "2026", "Q3", True),
    ("ytd", "2026", "9M", True),
    ("transition_stub", "2026T", "7M", True),
    ("custom_duration", "2026T", "5M", True),
    ("half", "2026", "Q1", False),
])
def test_cri01_refresh_uses_mapping_applies_not_months_filter(sem, fy, fp, expected_ok, monkeypatch):
    rec = _rec(period_semantics=sem, unit="count")
    item = {**rec.with_state("active").view_item(), "metric_id": "m_alpha"}
    view = RegistryView(
        "co_syn",
        metrics=[{"metric_id": "m_alpha", "metric_key": "alpha_rev"}],
        links=[{"group_key": "segments", "kpi_key": "alpha", "metric_id": "m_alpha", "status": "established",
                "definition_ref": rec.definition_ref, "basis_ref": rec.basis_ref}],
        mappings=[item],
    )
    env = {"L5_PUBLISH_ENABLED": "true", "QUOTIVA_REGISTRY_DEV_PATH": "1"}
    flow = RegistryFlow(_FakeControl(view), "co_syn", env=env)
    report = FlowReport("0001-26-000001", {"fiscal_year": fy, "fiscal_period": fp})
    # Stub read_later to confirm applicability gate reached read_later for every supported semantics.
    called = []

    def fake_read_later(*_a, **_kw):
        called.append((fy, fp))
        return SimpleNamespace(status="held", reason="missing_exhibit", evidence=(), locator={})

    monkeypatch.setattr("kpi_extractor.steps.registry_flow.read_later", fake_read_later)
    flow.refresh(view, _fake_doc(), fy, fp, {}, report)
    if expected_ok:
        assert called == [(fy, fp)]
        assert not report.refresh_skipped
    else:
        assert called == []
        assert len(report.refresh_skipped) == 1 and report.refresh_skipped[0]["disposition"] == "not_applicable"


def test_cri01_candidate_unit_fields_propagates_real_unit_and_period_semantics():
    desc = {"schema_version": 1, "status": "canonical", "category": "percentage", "unit_code": "percent",
            "currency": None, "original_source_representation": "%"}
    d = Discovery("new_table_metric", "co_syn", {"source": "table"}, "Gross Margin", "margins", "margin", "segment",
                  unit="percent", unit_descriptor=desc)
    r = Reading("2026T", "7M", "2026-12-31", Decimal("64.2"), (), (), "current",
                unit="percent", unit_descriptor=desc, period_classification="transition_stub")
    fields = candidate_unit_fields(d, r, "USD")
    assert fields["unit"] == "percent"
    assert fields["currency"] is None
    assert fields["unit_descriptor"] == desc
    assert fields["period_semantics"] == "transition_stub"


# --- CRI-02: Feature gate, quarantine round-trip, 5 dispositions, 5-plane separation ------------------------------

def test_cri02_gates_default_off_and_quarantine_round_trips():
    assert MAPPING_LIFECYCLE_PERSIST_FLAG in ALL_FLAGS
    g_off = read_feature_gates({})
    assert all(not getattr(g_off, attr) for attr in (
        "l5_publish", "registry_dev", "deterministic_identity_publish", "identity_assist",
        "owner_registry_refresh", "mapping_lifecycle_persist", "auto_promote_mappings",
    ))
    with pytest.raises(FeatureGateError):
        read_feature_gates({MAPPING_LIFECYCLE_PERSIST_FLAG: "1"})
    g_on = read_feature_gates({"L5_PUBLISH_ENABLED": "true", "QUOTIVA_REGISTRY_DEV_PATH": "1",
                               MAPPING_LIFECYCLE_PERSIST_FLAG: "1"})
    assert g_on.mapping_lifecycle_persist is True
    # Quarantine state round-trips cleanly via MappingRecord.from_view()
    rec = _rec(state="quarantine")
    view_item = rec.view_item()
    assert view_item["state"] == "quarantine"
    round_tripped = MappingRecord.from_view(view_item, rec.metric_key, rec.company_id)
    assert round_tripped.state == "quarantine"


def test_cri02_five_dispositions_and_five_plane_separation():
    assert classify_refresh_outcome("mapping not applicable: wrong period", mapping={"origin": "extractor"},
                                    document_parsed=True, reliability_context=None)["category"] == "not_applicable"
    assert classify_refresh_outcome("network timeout calling EDGAR", mapping={"origin": "extractor"},
                                    document_parsed=True, reliability_context=None)["disposition"] == "retry"
    assert classify_refresh_outcome("document unreadable", mapping={"origin": "extractor", "source_kind": "table"},
                                    document_parsed=False, reliability_context=None)["disposition"] == "temporary_hold"
    assert classify_refresh_outcome(
        "value mismatch", mapping={"origin": "extractor"}, document_parsed=True,
        reliability_context={"reliability_status": "subject_to_non_reliance", "original_validity": "valid",
                             "indicates_mapping_failure": False, "quarantine_recommended": False},
    )["disposition"] == "keep_active"
    # Fail-closed: missing original_validity/faithful flag or SQL indicates_mapping_failure/quarantine_recommended MUST NOT mask as keep_active!
    assert classify_refresh_outcome(
        "value mismatch", mapping={"origin": "extractor"}, document_parsed=True,
        reliability_context={"reliability_status": "subject_to_non_reliance"},
    )["disposition"] == "quarantine"
    assert classify_refresh_outcome(
        "value mismatch", mapping={"origin": "extractor"}, document_parsed=True,
        reliability_context={"reliability_status": "subject_to_non_reliance", "original_validity": "invalid",
                             "indicates_mapping_failure": True, "quarantine_recommended": True},
    )["disposition"] == "quarantine"
    owner_out = classify_refresh_outcome("value mismatch", mapping={"origin": "owner_spec"},
                                         document_parsed=True, reliability_context=None)
    assert owner_out["disposition"] == "owner_spec_safe_hold" and owner_out["preserve_owner_spec"] is True
    ext_out = classify_refresh_outcome("value mismatch", mapping={"origin": "extractor"},
                                       document_parsed=True, reliability_context=None)
    assert ext_out["target_state"] == "quarantine" and ext_out["persist_mapping_state"] is True

    # Gate OFF: never sends mapping_states publish even when quarantine candidate exists
    ctrl_off = _FakeControl(RegistryView("co_syn"))
    rep = FlowReport("0001-26-000001", {"fiscal_year": "2026", "fiscal_period": "Q1"})
    rep.lifecycle_actions = [
        {"mapping_id": "m_retry", "target_state": None, "disposition": "retry", "reason": "timeout"},
        {"mapping_id": "m_q", "target_state": "quarantine", "disposition": "quarantine", "reason": "mismatch"},
    ]
    persist_lifecycle_states(ctrl_off, "co_syn", "reg", rep, _fake_doc(), enabled=False)
    assert ctrl_off.calls == [] and rep.lifecycle_persisted == []

    # Gate ON: persists ONLY valid persistent states (filters out retry/temporary_hold/keep_active!)
    ctrl_on = _FakeControl(RegistryView("co_syn"))
    persist_lifecycle_states(ctrl_on, "co_syn", "reg", rep, _fake_doc(), enabled=True)
    pub_calls = [p for op, p in ctrl_on.calls if op == "publish"]
    assert len(pub_calls) == 1
    sent_states = pub_calls[0]["request"]["mapping_states"]
    assert [s["mapping_id"] for s in sent_states] == ["m_q"]
    assert sent_states[0]["state"] == "quarantine"


# --- CRI-03: Fail-closed evidence loader, strict=True default, intraday precision, eligibility --------------------

def test_cri03_fail_closed_loader_precision_parity_and_strict_defaults():
    rec = _rec()
    entries = [
        ("0001-25-000001", "10-Q", date(2025, 5, 1), "2025", "Q1", date(2025, 3, 31)),
        ("0001-26-000001", "10-K", date(2026, 2, 20), "2025", "FY", date(2025, 12, 31)),
    ]
    res = _replay_res(rec, entries, val=100.0)
    provs = [ReplayExpectationProvenance(acc, fy, fp, "independent_filing_review", f"ev_{i}", expected_value=100.0,
                                         expected_unit="USD", expected_currency="USD")
             for i, (acc, _, _, fy, fp, _) in enumerate(entries, 1)]
    good_store = {f"ev_{i}": _ev_for(rec, acc, fy, fp) for i, (acc, _, _, fy, fp, _) in enumerate(entries, 1)}

    # Passing with authoritative DictEvidenceLoader sets authority_mode == "tiered_v2"
    v_ok = validate_risk_tiered_replay(rec, res, expectation_provenance=provs, evidence_loader=DictEvidenceLoader(good_store))
    assert v_ok.passed and v_ok.summary["authority_mode"] == "tiered_v2"

    # Missing validity_status / reliability_status / reliable_value_available / value / accession / unit / currency all fail closed
    # for BOTH evidence_loader AND evidence_store!
    for bad_key in ("validity_status", "reliability_status", "reliable_value_available", "value", "accession", "unit", "currency"):
        bad = {k: dict(v) for k, v in good_store.items()}
        del bad["ev_1"][bad_key]
        v_ldr = validate_risk_tiered_replay(rec, res, expectation_provenance=provs, evidence_loader=DictEvidenceLoader(bad))
        v_st = validate_risk_tiered_replay(rec, res, expectation_provenance=provs, evidence_store=bad)
        assert not v_ldr.passed, f"expected fail-closed (loader) when {bad_key} missing"
        assert not v_st.passed, f"expected fail-closed (store) when {bad_key} missing"

    # Wrong value / unit / currency / accession / self-generation all fail closed!
    for override in (
        {"value": 101.0}, {"unit": "EUR"}, {"currency": "EUR"},
        {"accession": "9999-99-999999"}, {"self_generated": True},
    ):
        bad = {k: dict(v) for k, v in good_store.items()}
        bad["ev_1"].update(override)
        v = validate_risk_tiered_replay(rec, res, expectation_provenance=provs, evidence_loader=DictEvidenceLoader(bad))
        assert not v.passed, f"expected fail-closed for {override}"

    # Intraday cutoff precision parity: date-only evidence on same calendar day as precise intraday cutoff fails closed!
    same_day = {k: dict(v) for k, v in good_store.items()}
    same_day["ev_1"].update({"disclosed_at": "2026-06-01", "disclosed_precision": "date"})
    v_day = validate_risk_tiered_replay(
        rec, res, expectation_provenance=provs, evidence_loader=DictEvidenceLoader(same_day),
        cutoff_timestamp="2026-06-01T14:00:00Z", cutoff_precision="second",
    )
    assert not v_day.passed and any("date-only" in p for p in v_day.problems)

    # Timezone-aware UTC comparison: 12:00-04:00 (= 16:00Z) MUST be refused against 14:00Z cutoff (string compare would wrongly pass!)
    tz_late = {k: dict(v) for k, v in good_store.items()}
    tz_late["ev_1"].update({"disclosed_at": "2026-06-01T12:00:00-04:00", "disclosed_precision": "second"})
    v_tz_late = validate_risk_tiered_replay(
        rec, res, expectation_provenance=provs, evidence_loader=DictEvidenceLoader(tz_late),
        cutoff_timestamp="2026-06-01T14:00:00Z", cutoff_precision="second",
    )
    assert not v_tz_late.passed and any("post-cutoff intraday" in p for p in v_tz_late.problems)
    # Timezone-naive intraday timestamp MUST fail closed!
    tz_naive = {k: dict(v) for k, v in good_store.items()}
    tz_naive["ev_1"].update({"disclosed_at": "2026-06-01T10:00:00", "disclosed_precision": "second"})
    v_tz_naive = validate_risk_tiered_replay(
        rec, res, expectation_provenance=provs, evidence_loader=DictEvidenceLoader(tz_naive),
        cutoff_timestamp="2026-06-01T14:00:00Z", cutoff_precision="second",
    )
    assert not v_tz_naive.passed and any("timezone-naive" in p for p in v_tz_naive.problems)

    # strict=True is now the DEFAULT on authority.replay_validated() and authority.test_active()
    with pytest.raises(AuthorityRefused):
        authority.replay_validated(rec, res)
    with pytest.raises(AuthorityRefused):
        authority.test_active(rec, env={"QUOTIVA_LOCAL_TEST": "on"})
    # strict=False diagnostic payload embeds authority_mode inside replay so backend SQL unconditionally refuses it even on v2!
    diag = authority.replay_validated(rec, res, strict=False)
    assert diag["authority_mode"] == "legacy_diagnostic_only"
    assert diag["replay"]["authority_mode"] == "legacy_diagnostic_only"
    assert authority.replay_validated(rec, v_ok)["authority_mode"] == "tiered_v2"
    assert authority.test_active(rec, env={"QUOTIVA_LOCAL_TEST": "on"}, verdict=v_ok)["state"] == "test_active"

    # quarantine_recovery_decision fails closed when neither evidence_loader nor evidence_store is supplied
    with pytest.raises(AuthorityRefused, match="evidence_loader"):
        quarantine_recovery_decision(
            QuarantineRecoveryRequest(rec.mapping_id, rec.version, "evt_q1", "evt_q1", "active", v_ok, ("ev_fix",),
                                      actor_role="owner", expected_locator_fingerprint=locator_fingerprint(rec))
        )

    # eligibility() refuses by default when evidence_loader / expectation_provenance is absent
    view = RegistryView("co_syn", metrics=[{"metric_id": "m_a", "metric_key": rec.metric_key}],
                        mappings=[{**rec.view_item(), "metric_id": "m_a"}])
    elig_refused = eligibility(_FakeControl(view), "co_syn", [_fake_doc()], [], [], date(2026, 6, 1))
    assert len(elig_refused["refused"]) == 1 and "evidence_loader" in elig_refused["refused"][0]["why"]


# --- CRI-04: Multi-period RegistryPeriodResolver, historical non-reliance, out-of-window incompatible -------------

def test_cri04_per_period_resolver_isolation_and_no_fye_default(monkeypatch):
    env = {"L5_PUBLISH_ENABLED": "true", "QUOTIVA_REGISTRY_DEV_PATH": "1", "QUOTIVA_OWNER_REGISTRY_REFRESH": "1"}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    line_spec = {"report": {"kind": "xbrl", "concepts": ["Revenues"], "members": {"StatementBusinessSegmentsAxis": "AlphaMember"}}}
    spec = {
        "model": "owner", "version": 1,
        "sources": {"version": 1, "groups": {"segments": {"fy_rows": True, "known_members": ["AlphaMember"]}},
                    "lines": {"segments.alpha": line_spec}},
    }
    values = [
        {"group_key": "segments", "kpi_key": "alpha", "group_kind": "revenue_breakdown",
         "fiscal_year": "2025", "fiscal_period": "Q1", "period_end": "2025-03-31", "value": 100.0,
         "unit": "currency", "currency": "USD", "owner_decision": "approved", "validation_status": "verified"},
    ]
    ref_fp = owner_mapping_ref(1, "segments.alpha", line_spec)
    # Historical FY2018 non-reliance + historical FY2018 incompatible mapping MUST NOT block FY2025 Q2/Q3/Q4/FY!
    view = RegistryView(
        "co_syn",
        metrics=[{"metric_id": "m_alpha", "metric_key": "alpha_rev"}],
        links=[{"group_key": "segments", "kpi_key": "alpha", "metric_id": "m_alpha", "status": "established",
                "definition_ref": "def:co_syn:seg:a:1", "basis_ref": "basis:co_syn:seg:1"}],
        bases=[{"basis_ref": "basis:co_syn:seg:1", "group_key": "segments",
                "framework_kind": "native_framework", "analytical_group_id": "ag_seg"}],
        mappings=[
            {"mapping_id": "map_old_bad", "company_id": "co_syn", "metric_id": "m_alpha",
             "group_key": "segments", "kpi_key": "alpha", "definition_ref": "def:co_syn:seg:a:1",
             "basis_ref": "basis:co_syn:seg:1", "source_kind": "xbrl",
             "locator": {"kind": "xbrl", "side": "report", "concepts": ["Revenues"],
                         "members": {"StatementBusinessSegmentsAxis": "AlphaMember"}},
             "filing_types": ["10-Q", "10-K"], "period_semantics": "quarter", "unit": "USD",
             "state": "incompatible", "origin": "owner_spec", "owner_mapping_ref": ref_fp,
             "effective_from": {"fiscal_year": "2018", "fiscal_period": "Q1"},
             "effective_to": {"fiscal_year": "2018", "fiscal_period": "FY"}},
            {"mapping_id": "map_cur_ok", "company_id": "co_syn", "metric_id": "m_alpha",
             "group_key": "segments", "kpi_key": "alpha", "definition_ref": "def:co_syn:seg:a:1",
             "basis_ref": "basis:co_syn:seg:1", "source_kind": "xbrl",
             "locator": {"kind": "xbrl", "side": "report", "concepts": ["Revenues"],
                         "members": {"StatementBusinessSegmentsAxis": "AlphaMember"}},
             "filing_types": ["10-Q", "10-K"], "period_semantics": "quarter", "unit": "USD",
             "state": "active", "origin": "owner_spec", "owner_mapping_ref": ref_fp,
             "effective_from": {"fiscal_year": "2025", "fiscal_period": "Q1"}},
            {"mapping_id": "map_cur_fy", "company_id": "co_syn", "metric_id": "m_alpha",
             "group_key": "segments", "kpi_key": "alpha", "definition_ref": "def:co_syn:seg:a:1",
             "basis_ref": "basis:co_syn:seg:1", "source_kind": "xbrl",
             "locator": {"kind": "xbrl", "side": "report", "concepts": ["Revenues"],
                         "members": {"StatementBusinessSegmentsAxis": "AlphaMember"}},
             "filing_types": ["10-K"], "period_semantics": "year", "unit": "USD",
             "state": "active", "origin": "owner_spec", "owner_mapping_ref": ref_fp,
             "effective_from": {"fiscal_year": "2025", "fiscal_period": "FY"}},
        ],
        reliability_by_series={"segments.alpha": [
            {"fiscal_year": "2018", "fiscal_period": "FY", "reliability_status": "subject_to_non_reliance"},
        ]},
    )
    assert view.reliability_for("segments", "alpha", {"fiscal_year": "2018", "fiscal_period": "FY"}) is not None
    assert view.reliability_for("segments", "alpha", {"fiscal_year": "2025", "fiscal_period": "Q2"}) is None

    r_q2 = FilingRef("acc_q2", "10-Q", date(2025, 8, 1), "periodic_report", "u2", period_end=date(2025, 6, 30))
    r_q3 = FilingRef("acc_q3", "10-Q", date(2025, 11, 1), "periodic_report", "u3", period_end=date(2025, 9, 30))
    r_fy = FilingRef("acc_fy", "10-K", date(2026, 2, 15), "periodic_report", "u4", period_end=date(2025, 12, 31))
    facts_by_acc = {
        "acc_q2": [Fact(concept="Revenues", value=110.0, start=date(2025, 4, 1), end=date(2025, 6, 30),
                        dims=frozenset([("StatementBusinessSegmentsAxis", "AlphaMember")]), unit="USD")],
        "acc_q3": [Fact(concept="Revenues", value=120.0, start=date(2025, 7, 1), end=date(2025, 9, 30),
                        dims=frozenset([("StatementBusinessSegmentsAxis", "AlphaMember")]), unit="USD"),
                   Fact(concept="Revenues", value=330.0, start=date(2025, 1, 1), end=date(2025, 9, 30),
                        dims=frozenset([("StatementBusinessSegmentsAxis", "AlphaMember")]), unit="USD")],
        "acc_fy": [Fact(concept="Revenues", value=450.0, start=date(2025, 1, 1), end=date(2025, 12, 31),
                        dims=frozenset([("StatementBusinessSegmentsAxis", "AlphaMember")]), unit="USD")],
    }
    ctrl = _FakeControl(view)
    resolver, ctx = build_owner_registry_resolution(
        ctrl, "co_syn", spec, values, reports=[r_q2, r_q3, r_fy], fiscal_year_end="1231", env=env,
    )
    assert isinstance(resolver, RegistryPeriodResolver)
    assert len(ctx.target_periods) == 3

    # Missing FYE default produces period_unavailable=True safe hold (NO silent "1231" default!)
    plan_no_fye, ctx_no_fye = run_gated_owner_refresh(
        ctrl, "co_syn", "SYN", spec, values, {}, [r_q2, r_q3, r_fy], [],
        facts=lambda r: facts_by_acc[r.accession], document=lambda _r: None, env=env,
    )
    assert ctx_no_fye.period_unavailable is True and plan_no_fye.rows == []

    # Full multi-period run (Q2 + Q3 + FY) + Q4 derivation (with Q3 stored) resolve cleanly per period under NoAi!
    plan, ctx_ok = run_gated_owner_refresh(
        ctrl, "co_syn", "SYN", spec, values, {}, [r_q2, r_q3, r_fy], [],
        facts=lambda r: facts_by_acc[r.accession], document=lambda _r: None, fiscal_year_end="1231", env=env,
    )
    got = {(r["fiscal_year"], r["fiscal_period"]): r["value"] for r in plan.rows}
    assert got[("2025", "Q2")] == 110.0
    assert got[("2025", "Q3")] == 120.0
    assert got[("2025", "FY")] == 450.0
    # Run Q4+FY with Q3 stored so OwnerRefresh derives Q4 = FY (450) - 9M (330) = 120
    values_with_q3 = values + [
        {"group_key": "segments", "kpi_key": "alpha", "group_kind": "revenue_breakdown",
         "fiscal_year": "2025", "fiscal_period": "Q3", "period_end": "2025-09-30", "value": 120.0,
         "unit": "currency", "currency": "USD", "owner_decision": "approved", "validation_status": "verified"},
    ]
    plan_q4, ctx_q4 = run_gated_owner_refresh(
        ctrl, "co_syn", "SYN", spec, values_with_q3, {}, [r_q3, r_fy], [],
        facts=lambda r: facts_by_acc[r.accession], document=lambda _r: None, fiscal_year_end="1231", env=env,
    )
    got_q4 = {(r["fiscal_year"], r["fiscal_period"]): r["value"] for r in plan_q4.rows}
    assert got_q4[("2025", "Q4")] == 120.0
    assert got_q4[("2025", "FY")] == 450.0
    assert not ctx_ok.safe_holds and not ctx_q4.safe_holds
    with pytest.raises(AiRefused):
        NoAi(ctrl).ai("SYN", "read", "s", "u", False)


# --- Gate-off V1 parity -------------------------------------------------------------------------------------------

def test_gate_off_v1_parity(monkeypatch):
    for flag in ALL_FLAGS:
        monkeypatch.delenv(flag, raising=False)
    assert stage_enabled({}) is False
    fake_self = SimpleNamespace(control=_FakeControl(RegistryView("co_syn")), profile=SimpleNamespace(cik="123456", fiscal_year_end="1231"), log=lambda *_: None)
    assert RegistryStage._owner_registry_resolution(fake_self, {}, []) == (None, None)
    assert feature_gates.read_feature_gates({}).mode == "production_v1"
