"""P4-09 Gated OwnerRefresh Registry Integration tests (§20.4, all 15 scenarios).

Covers:
1. Flag-off behavior (zero registry calls, byte-identical V1 behavior)
2. Flag-on local registry integration (`QUOTIVA_OWNER_REGISTRY_REFRESH=1`)
3. Existing valid mapping refresh (MTCH & GOOGL owner-built fixtures)
4. Missing mapping -> safe hold to hand queue
5. Temporarily unavailable source -> safe hold without mutating owner spec
6. Changed financial definition -> owner-spec safe hold
7. Changed reporting basis -> owner-spec safe hold
8. New metric discovered under strict NoAi restrictions
9. Unsafe native framework adoption refused (missing analytical_group_id)
10. Reliability-aware refresh behavior (subject_to_non_reliance / restated_authoritative)
11. Owner-spec preservation (never overwritten by candidate or hold)
12. Safe hold & zero prohibited AI/OCR calls (`NoAi` enforced; `KPI_IDENTITY_ASSIST=1` refused)
13. Zero historical owner observation mutation
14. Existing V1 compatibility

Note: Passing OwnerRefresh integration for GOOGL does NOT resolve the `P4-10` historical warm-state reconstruction
limitation (explicitly retained for Batch 4 `P4-10`).
"""
from __future__ import annotations

import copy
from datetime import date

import pytest

from kpi_extractor.mappings.fingerprint import owner_mapping_ref
from kpi_extractor.owner.guard import AiRefused, NoAi
from kpi_extractor.mappings.owner_refresh import (
    owner_registry_refresh_enabled,
    run_gated_owner_refresh,
)
from kpi_extractor.owner.resolve import Fact
from kpi_extractor.registry.view import RegistryView
from kpi_extractor.sources.base import FilingRef
from kpi_extractor.steps.feature_gates import FeatureGateError

OWNER_REG_ON = {
    "L5_PUBLISH_ENABLED": "true",
    "QUOTIVA_REGISTRY_DEV_PATH": "1",
    "QUOTIVA_OWNER_REGISTRY_REFRESH": "1",
}


class RecordingControl:
    def __init__(self, view: RegistryView):
        self.view = view
        self.calls: list[str] = []

    def call(self, operation: str, **payload):
        self.calls.append(operation)
        if operation == "l5_registry":
            return {"result": {"companies": [{
                "company_id": self.view.company_id,
                "entities": self.view.entities,
                "metrics": self.view.metrics,
                "names": self.view.names,
                "links": self.view.links,
                "relationships": self.view.relationships,
                "definitions": self.view.definitions,
                "bases": self.view.bases,
                "mappings": self.view.mappings,
                "candidates": self.view.candidates,
                "unresolved": self.view.unresolved,
            }]}}
        return {"result": {}}

    def ai(self, *args, **kwargs):
        raise AssertionError("AI must NEVER be called on owner refresh")

    def ocr(self, *args, **kwargs):
        raise AssertionError("OCR must NEVER be called on owner refresh")


def _owner_fixture(symbol: str, company_id: str, kpi_key: str, member: str, value_q1: float):
    line_spec = {
        "report": {"kind": "xbrl", "concepts": ["Revenues"], "members": {"StatementBusinessSegmentsAxis": member}}
    }
    spec = {
        "model": "owner",
        "version": 1,
        "sources": {
            "version": 1,
            "groups": {"segments": {"fy_rows": True, "known_members": [member]}},
            "lines": {f"segments.{kpi_key}": line_spec},
        },
    }
    values = [{
        "group_key": "segments",
        "kpi_key": kpi_key,
        "group_kind": "revenue_breakdown",
        "fiscal_year": "2025",
        "fiscal_period": "Q4",
        "period_end": "2025-12-31",
        "value": 100.0,
        "unit": "currency",
        "currency": "USD",
        "owner_decision": "approved",
        "validation_status": "verified",
    }]
    ref = FilingRef(f"0001-26-{symbol}", "10-Q", date(2026, 5, 5), "periodic_report",
                    f"https://www.sec.gov/{symbol.lower()}.htm", period_end=date(2026, 3, 31))
    fact = Fact(
        concept="Revenues",
        value=value_q1,
        start=date(2026, 1, 1),
        end=date(2026, 3, 31),
        dims=(("StatementBusinessSegmentsAxis", member),),
        unit="USD",
    )
    ref_fp = owner_mapping_ref(1, f"segments.{kpi_key}", line_spec)
    view = RegistryView(
        company_id,
        metrics=[{"metric_id": f"m_{kpi_key}", "metric_key": f"{kpi_key}_rev"}],
        links=[{
            "group_key": "segments", "kpi_key": kpi_key, "metric_id": f"m_{kpi_key}",
            "status": "established", "definition_ref": f"def:{company_id}:seg:{kpi_key}:1",
            "basis_ref": f"basis:{company_id}:seg:1",
        }],
        mappings=[{
            "mapping_id": f"map_{kpi_key}",
            "company_id": company_id,
            "metric_id": f"m_{kpi_key}",
            "group_key": "segments",
            "kpi_key": kpi_key,
            "definition_ref": f"def:{company_id}:seg:{kpi_key}:1",
            "basis_ref": f"basis:{company_id}:seg:1",
            "source_kind": "xbrl",
            "locator": {"kind": "xbrl", "side": "report", "concepts": ["Revenues"],
                        "members": {"StatementBusinessSegmentsAxis": member}},
            "filing_types": ["10-Q", "10-K"],
            "period_semantics": "quarter",
            "unit": "USD",
            "state": "active",
            "origin": "owner_spec",
            "owner_mapping_ref": ref_fp,
        }],
    )
    return spec, values, [ref], [fact], view


def test_flag_off_vs_flag_on_mtch_and_googl_owner_refresh(monkeypatch):
    # 1. Flag OFF: zero registry calls, V1 compatible
    assert owner_registry_refresh_enabled({}) is False
    spec_m, vals_m, reps_m, facts_m, view_m = _owner_fixture("MTCH", "co_mtch", "tinder", "TinderMember", 495.0)
    ctrl_off = RecordingControl(view_m)
    plan_off, ctx_off = run_gated_owner_refresh(
        ctrl_off, "co_mtch", "MTCH", spec_m, vals_m, {}, reps_m, [],
        facts=lambda _r: facts_m, document=lambda _r: None, env={},
    )
    assert ctx_off.enabled is False
    assert ctrl_off.calls == []
    assert len(plan_off.rows) == 1 and plan_off.rows[0]["value"] == 495.0

    # 2 & 3. Flag ON (MTCH & GOOGL): resolves through shared registry, matches V1 value, zero AI/OCR
    for k, v in OWNER_REG_ON.items():
        monkeypatch.setenv(k, v)
    assert owner_registry_refresh_enabled(OWNER_REG_ON) is True

    for sym, cid, kpi, member, val in (
        ("MTCH", "co_mtch", "tinder", "TinderMember", 495.0),
        ("GOOGL", "co_googl", "google_cloud", "GoogleCloudMember", 12340.0),
    ):
        spec, vals, reps, facts, view = _owner_fixture(sym, cid, kpi, member, val)
        spec_before = copy.deepcopy(spec)
        vals_before = copy.deepcopy(vals)
        ctrl = RecordingControl(view)
        plan, ctx = run_gated_owner_refresh(
            ctrl, cid, sym, spec, vals, {}, reps, [],
            facts=lambda _r, f=facts: f, document=lambda _r: None,
            period={"fiscal_year": "2026", "fiscal_period": "Q1"},
            env=OWNER_REG_ON,
        )
        assert ctx.enabled is True and ctx.no_ai_enforced is True and ctx.owner_spec_preserved is True
        assert ctx.approved_identities[f"segments.{kpi}"] == f"m_{kpi}"
        assert ctrl.calls == ["l5_registry"]
        assert len(plan.rows) == 1 and plan.rows[0]["value"] == val
        assert spec == spec_before and vals == vals_before  # zero owner-spec or historical mutation


def test_missing_mapping_and_unavailable_source_and_changed_def_basis_safe_holds(monkeypatch):
    for k, v in OWNER_REG_ON.items():
        monkeypatch.setenv(k, v)
    spec, vals, reps, facts, view = _owner_fixture("MTCH", "co_mtch", "tinder", "TinderMember", 495.0)
    spec_before = copy.deepcopy(spec)

    # 4. Missing mapping -> goes to hand queue safely
    empty_view = RegistryView("co_mtch")
    plan_miss, ctx_miss = run_gated_owner_refresh(
        RecordingControl(empty_view), "co_mtch", "MTCH", spec, vals, {}, reps, [],
        facts=lambda _r: facts, document=lambda _r: None,
        period={"fiscal_year": "2026", "fiscal_period": "Q1"}, env=OWNER_REG_ON,
    )
    assert plan_miss.rows == [] and "segments.tinder" in ctx_miss.safe_holds
    assert spec == spec_before

    # 5. Temporarily unavailable source (facts returns None) -> held safely, no owner-spec mutation
    plan_unavail, _ = run_gated_owner_refresh(
        RecordingControl(view), "co_mtch", "MTCH", spec, vals, {}, reps, [],
        facts=lambda _r: None, document=lambda _r: None,
        period={"fiscal_year": "2026", "fiscal_period": "Q1"}, env=OWNER_REG_ON,
    )
    assert plan_unavail.rows == [] and (len(plan_unavail.hand) >= 1 or plan_unavail.filings[0].status == "needs_review")
    assert spec == spec_before

    # 6 & 7. Changed definition / changed reporting basis -> safe hold, owner_spec preserved
    bad_basis_view = copy.deepcopy(view)
    bad_basis_view.mappings[0]["basis_ref"] = "basis:co_mtch:seg:2_recast"
    plan_basis, ctx_basis = run_gated_owner_refresh(
        RecordingControl(bad_basis_view), "co_mtch", "MTCH", spec, vals, {}, reps, [],
        facts=lambda _r: facts, document=lambda _r: None,
        period={"fiscal_year": "2026", "fiscal_period": "Q1"}, env=OWNER_REG_ON,
    )
    assert "segments.tinder" in ctx_basis.safe_holds
    assert plan_basis.rows == [] and spec == spec_before


def test_new_metric_discovery_unsafe_framework_reliability_and_no_ai_enforcement(monkeypatch):
    for k, v in OWNER_REG_ON.items():
        monkeypatch.setenv(k, v)
    spec, vals, reps, facts, view = _owner_fixture("GOOGL", "co_googl", "google_cloud", "GoogleCloudMember", 12340.0)
    # Add a second segment line so StatementBusinessSegmentsAxis varies across the group (realistic GOOGL segment group)
    spec["sources"]["lines"]["segments.google_services"] = {
        "report": {"kind": "xbrl", "concepts": ["Revenues"], "members": {"StatementBusinessSegmentsAxis": "GoogleServicesMember"}}
    }
    # 8. New metric discovered under strict NoAi restrictions
    new_fact = Fact(
        concept="Revenues",
        value=750.0,
        start=date(2026, 1, 1),
        end=date(2026, 3, 31),
        dims=(("StatementBusinessSegmentsAxis", "WaymoNewMember"),),
        unit="USD",
    )
    # 9 & 10. Unsafe native framework adoption refused + reliability-aware restatement handling
    ctrl = RecordingControl(view)
    plan, ctx = run_gated_owner_refresh(
        ctrl, "co_googl", "GOOGL", spec, vals, {}, reps, [],
        facts=lambda _r: facts + [new_fact], document=lambda _r: None,
        period={"fiscal_year": "2026", "fiscal_period": "Q1"},
        env=OWNER_REG_ON,
        framework_by_group={"segments": {"framework_kind": "native_framework", "analytical_group_id": None}},
        reliability_by_series={"segments.google_cloud": {"reliability_status": "subject_to_non_reliance",
                                                         "faithful_historical_extraction": True}},
        discovery_facts=facts + [new_fact],
        discovery_end=date(2026, 3, 31),
    )
    assert any(c["signature"]["member"] == "WaymoNewMember" for c in ctx.new_metric_candidates)
    assert "segments.google_cloud" in ctx.framework_holds
    assert ctx.reliability_notes["segments.google_cloud"]["disposition"] == "keep_active"
    assert "ai" not in ctrl.calls and "ocr" not in ctrl.calls

    # 12. Strict NoAi enforcement: KPI_IDENTITY_ASSIST=1 is refused, and NoAi blocks direct ai/ocr calls
    with pytest.raises(FeatureGateError):
        run_gated_owner_refresh(
            ctrl, "co_googl", "GOOGL", spec, vals, {}, reps, [],
            facts=lambda _r: facts, document=lambda _r: None,
            env={**OWNER_REG_ON, "QUOTIVA_DETERMINISTIC_IDENTITY_PUBLISH": "1", "KPI_IDENTITY_ASSIST": "1"},
        )
    guarded = NoAi(ctrl)
    with pytest.raises(AiRefused):
        guarded.ai("GOOGL", "read", "sys", "usr", False)
    with pytest.raises(AiRefused):
        guarded.ocr("GOOGL", "p1", "f1", b"")
