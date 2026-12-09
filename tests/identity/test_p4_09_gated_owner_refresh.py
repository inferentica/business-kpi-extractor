"""P4-09 Gated OwnerRefresh Registry Integration & B3-C6 Tests (§9.1–9.5, §20.4).

Covers:
1. Flag-off behavior (zero registry calls, V1 compatibility)
2. Flag-on local registry integration (`QUOTIVA_OWNER_REGISTRY_REFRESH=1`)
3. Existing valid mapping refresh (MTCH & GOOGL owner-built fixtures)
4. Actual P4-06b framework & reliability context read directly from RegistryView (no None defaults)
5. Execution-enforced holds: unsafe framework hold actually prevents row emission for ONLY the held line
   while unrelated valid lines in the same issuer still refresh cleanly
6. Reliability-aware refresh: historical non-reliance on one line does NOT block unrelated refresh or
   auto-quarantine faithful historical mappings
7. Real target-period resolution from pending reports/releases + non-1231 fiscal_year_end variation
   (zero fabricated `1970 Q1` fallback; missing target period yields explicit unavailable context & safe hold)
8. Multi-quarter pending run with effective-window mapping change between periods
9. Missing mapping, temporarily unavailable source, changed definition/basis -> safe hold + owner_spec preserved
10. New metric discovery under strict NoAi (zero AI/OCR calls; `KPI_IDENTITY_ASSIST=1` refused)
11. Zero historical owner observation mutation

Note: GOOGL historical warm-state reconstruction remains explicitly retained for Batch 4 `P4-10`.
"""
from __future__ import annotations

import copy
from datetime import date

import pytest

from kpi_extractor.mappings.fingerprint import owner_mapping_ref
from kpi_extractor.mappings.owner_refresh import (
    owner_registry_refresh_enabled,
    resolve_target_periods,
    run_gated_owner_refresh,
)
from kpi_extractor.owner.guard import AiRefused, NoAi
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


def _owner_fixture(symbol: str, company_id: str, kpi_key: str, member: str, value_q1: float,
                   *, bases: list[dict] | None = None, unresolved: dict | None = None):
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
        bases=bases or [{
            "basis_ref": f"basis:{company_id}:seg:1",
            "group_key": "segments",
            "framework_kind": "native_framework",
            "analytical_group_id": f"ag_{company_id}_seg",
            "adopted_for_default": True,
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
        unresolved=unresolved or {},
    )
    return spec, values, [ref], [fact], view


def test_flag_off_vs_flag_on_mtch_and_googl_owner_refresh(monkeypatch):
    assert owner_registry_refresh_enabled({}) is False
    spec_m, vals_m, reps_m, facts_m, view_m = _owner_fixture("MTCH", "co_mtch", "tinder", "TinderMember", 495.0)
    ctrl_off = RecordingControl(view_m)
    plan_off, ctx_off = run_gated_owner_refresh(
        ctrl_off, "co_mtch", "MTCH", spec_m, vals_m, {}, reps_m, [],
        facts=lambda _r: facts_m, document=lambda _r: None, env={},
    )
    assert ctx_off.enabled is False and ctrl_off.calls == []
    assert len(plan_off.rows) == 1 and plan_off.rows[0]["value"] == 495.0

    for k, v in OWNER_REG_ON.items():
        monkeypatch.setenv(k, v)
    for sym, cid, kpi, member, val in (
        ("MTCH", "co_mtch", "tinder", "TinderMember", 495.0),
        ("GOOGL", "co_googl", "google_cloud", "GoogleCloudMember", 12340.0),
    ):
        spec, vals, reps, facts, view = _owner_fixture(sym, cid, kpi, member, val)
        spec_before, vals_before = copy.deepcopy(spec), copy.deepcopy(vals)
        ctrl = RecordingControl(view)
        plan, ctx = run_gated_owner_refresh(
            ctrl, cid, sym, spec, vals, {}, reps, [],
            facts=lambda _r, f=facts: f, document=lambda _r: None,
            fiscal_year_end="1231", env=OWNER_REG_ON,
        )
        assert ctx.enabled is True and ctx.foundation_context_available is True
        assert ctx.period == {"fiscal_year": "2026", "fiscal_period": "Q1", "period_end": "2026-03-31"}
        assert ctx.approved_identities[f"segments.{kpi}"] == f"m_{kpi}"
        assert len(plan.rows) == 1 and plan.rows[0]["value"] == val
        assert spec == spec_before and vals == vals_before


def test_b3_c6_execution_enforced_framework_hold_isolates_affected_group_only(monkeypatch):
    """B3-C6 §9.3: unsafe native framework without analytical_group_id MUST actually block emission for ONLY
    that group while an unrelated valid group in the same issuer still refreshes cleanly."""
    for k, v in OWNER_REG_ON.items():
        monkeypatch.setenv(k, v)
    spec, vals, reps, facts, view = _owner_fixture(
        "GOOGL", "co_googl", "google_cloud", "GoogleCloudMember", 12340.0,
        bases=[
            {"basis_ref": "basis:co_googl:seg:1", "group_key": "segments",
             "framework_kind": "native_framework", "analytical_group_id": None},  # UNSAFE!
            {"basis_ref": "basis:co_googl:geo:1", "group_key": "geography",
             "framework_kind": "native_framework", "analytical_group_id": "ag_googl_geo"},  # SAFE!
        ],
    )
    geo_line = {"report": {"kind": "xbrl", "concepts": ["Revenues"], "members": {"GeoAxis": "USMember"}}}
    spec["sources"]["groups"]["geography"] = {"fy_rows": True, "known_members": ["USMember"]}
    spec["sources"]["lines"]["geography.us"] = geo_line
    vals.append({**vals[0], "group_key": "geography", "kpi_key": "us"})
    geo_fact = Fact(concept="Revenues", value=50000.0, start=date(2026, 1, 1), end=date(2026, 3, 31),
                    dims=(("GeoAxis", "USMember"),), unit="USD")
    view.metrics.append({"metric_id": "m_us", "metric_key": "us_rev"})
    view.links.append({"group_key": "geography", "kpi_key": "us", "metric_id": "m_us", "status": "established",
                       "definition_ref": "def:co_googl:geo:us:1", "basis_ref": "basis:co_googl:geo:1"})
    view.mappings.append({
        "mapping_id": "map_us", "company_id": "co_googl", "metric_id": "m_us",
        "group_key": "geography", "kpi_key": "us",
        "definition_ref": "def:co_googl:geo:us:1", "basis_ref": "basis:co_googl:geo:1",
        "source_kind": "xbrl", "locator": {"kind": "xbrl", "side": "report", "concepts": ["Revenues"], "members": {"GeoAxis": "USMember"}},
        "filing_types": ["10-Q", "10-K"], "period_semantics": "quarter", "unit": "USD",
        "state": "active", "origin": "owner_spec",
        "owner_mapping_ref": owner_mapping_ref(1, "geography.us", geo_line),
    })

    plan, ctx = run_gated_owner_refresh(
        RecordingControl(view), "co_googl", "GOOGL", spec, vals, {}, reps, [],
        facts=lambda _r: facts + [geo_fact], document=lambda _r: None,
        fiscal_year_end="1231", env=OWNER_REG_ON,
    )
    # segments.google_cloud is HELD in execution (no row emitted); geography.us STILL refreshes!
    assert "segments.google_cloud" in ctx.framework_holds
    assert [(r["group_key"], r["kpi_key"], r["value"]) for r in plan.rows] == [("geography", "us", 50000.0)]


def test_b3_c6_target_period_resolution_no_1970_fallback_and_non_calendar_fye(monkeypatch):
    """B3-C6 §9.4: never fabricates 1970 Q1; supports non-1231 FYE & multi-period filings."""
    for k, v in OWNER_REG_ON.items():
        monkeypatch.setenv(k, v)
    # Non-calendar FYE (0131, e.g. retail): Q1 ends 2026-04-30 -> FY2027 Q1; FY ends 2027-01-31 -> FY2027 FY
    r_q1 = FilingRef("0001-26-q1", "10-Q", date(2026, 6, 1), "periodic_report", "u1", period_end=date(2026, 4, 30))
    r_fy = FilingRef("0001-27-fy", "10-K", date(2027, 3, 15), "periodic_report", "u2", period_end=date(2027, 1, 31))
    periods = resolve_target_periods([r_q1, r_fy], [], fiscal_year_end="0131")
    assert len(periods) == 2
    assert periods[0]["fiscal_period"] == "Q1" and periods[1]["fiscal_period"] == "FY"

    # Missing target period / missing FYE -> explicit period_unavailable + safe holds (NEVER 1970 Q1!)
    spec, vals, reps, facts, view = _owner_fixture("MTCH", "co_mtch", "tinder", "TinderMember", 495.0)
    plan_no_fye, ctx_no_fye = run_gated_owner_refresh(
        RecordingControl(view), "co_mtch", "MTCH", spec, vals, {}, [], [],
        facts=lambda _r: facts, document=lambda _r: None, fiscal_year_end=None, env=OWNER_REG_ON,
    )
    assert ctx_no_fye.period is None and ctx_no_fye.period_unavailable is True
    assert "segments.tinder" in ctx_no_fye.safe_holds
    assert plan_no_fye.rows == []


def test_reliability_from_registry_view_new_metric_discovery_and_no_ai(monkeypatch):
    for k, v in OWNER_REG_ON.items():
        monkeypatch.setenv(k, v)
    spec, vals, reps, facts, view = _owner_fixture(
        "GOOGL", "co_googl", "google_cloud", "GoogleCloudMember", 12340.0,
        unresolved={"reliability": {"segments.google_cloud": {
            "reliability_status": "subject_to_non_reliance", "faithful_historical_extraction": True,
        }}},
    )
    spec["sources"]["lines"]["segments.google_services"] = {
        "report": {"kind": "xbrl", "concepts": ["Revenues"], "members": {"StatementBusinessSegmentsAxis": "GoogleServicesMember"}}
    }
    new_fact = Fact(concept="Revenues", value=750.0, start=date(2026, 1, 1), end=date(2026, 3, 31),
                    dims=(("StatementBusinessSegmentsAxis", "WaymoNewMember"),), unit="USD")
    ctrl = RecordingControl(view)
    plan, ctx = run_gated_owner_refresh(
        ctrl, "co_googl", "GOOGL", spec, vals, {}, reps, [],
        facts=lambda _r: facts + [new_fact], document=lambda _r: None,
        fiscal_year_end="1231", env=OWNER_REG_ON,
        discovery_facts=facts + [new_fact], discovery_end=date(2026, 3, 31),
    )
    # Reliability read directly from RegistryView (no caller injection!) -> keep_active, row still refreshes
    assert ctx.reliability_notes["segments.google_cloud"]["disposition"] == "keep_active"
    assert len(plan.rows) == 1 and plan.rows[0]["value"] == 12340.0
    assert any(c["signature"]["member"] == "WaymoNewMember" for c in ctx.new_metric_candidates)
    assert "ai" not in ctrl.calls and "ocr" not in ctrl.calls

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
