"""Tests for P4-10 V2LocalStateProvider, 24-component capability matrix, leakage guards, and live PG17 verification."""
from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from datetime import date

import pytest

from kpi_extractor.evals.replay_manifest import build_replay_manifest
from kpi_extractor.evals.state_provider import (
    InexactState,
    LocalStateProvider,
    PlaneStateProvider,
    V1LocalStateProvider,
    provider_from_env,
)
from kpi_extractor.evals.v2_state_provider import (
    ALL_CAPABILITY_NAMES,
    CAPABILITY_BY_NAME,
    CAPABILITY_MATRIX,
    V2LocalStateProvider,
    evaluate_capabilities,
    finalize_v2,
    normalize_market_cutoff,
    v2_future_dates,
)
from kpi_extractor.steps.feature_gates import read_feature_gates

CUT = date(2025, 6, 30)

EXPECTED_24_COMPONENTS = (
    # Phase 4 System Design §3.5 D1 (#1-#15)
    "published_observations",
    "registry_entities_metrics",
    "definitions_reporting_bases",
    "identity_relationships",
    "memberships_aliases",
    "public_series_keys",
    "mapping_definitions_versions",
    "mapping_lifecycle_states",
    "owner_decisions",
    "v1_specifications",
    "curations_rejections",
    "learned_rules",
    "filing_availability",
    "source_documents_evidence",
    "runtime_manifest_state",
    # FDT Plan §4 P4-10 (#16-#24)
    "classification_assertions",
    "taxonomy_versions_manifests",
    "typed_unit_descriptors_registry",
    "financial_period_identities_regimes",
    "structural_entity_relationships_annotations",
    "analytical_groups_frameworks_multiaxis",
    "parent_financial_measures_completeness",
    "hardened_public_key_continuity",
    "disclosure_reliability_notices_resolutions",
)


def _full_caps(**overrides: bool) -> dict[str, bool]:
    base = {
        "company_view": True,
        "key_lookup": True,
        "observations": True,
        "source_documents": True,
        "taxonomy_versions": True,
        "financial_periods": True,
        "calendar_regimes": True,
        "classification_assertions": True,
        "entity_hierarchy_edges": True,
        "entity_annotations": True,
        "analytical_groups": True,
        "analytical_group_constraints": True,
        "framework_parents": True,
        "key_assignments": True,
        "disclosure_notices": True,
        "unit_descriptors": True,
        "publish_refusals": False,  # pre-P4-12 default
    }
    base.update(overrides)
    return base


def _v2_state(**overrides) -> dict:
    base = {
        "company_id": "co_synth",
        "source": "v2_local",
        "market_cutoff": "2025-06-30",
        "market_cutoff_precision": "date",
        "system_as_of_feed_seq": 10,
        "system_as_of_at": None,
        "schema_capabilities": _full_caps(),
        "registry": {
            "entities": [{"entity_id": "ent_" + "0" * 32, "known_from": "2025-04-30T12:00:00Z"}],
            "metrics": [{"metric_id": "met_" + "0" * 32, "known_from": "2025-04-30T12:00:00Z"}],
            "definitions": [{"definition_ref": "def_1", "known_from": "2025-04-30T12:00:00Z"}],
            "bases": [{"basis_ref": "bas_1", "known_from": "2025-04-30T12:00:00Z"}],
            "names": [],
            "links": [],
            "relationships": [],
            "mappings": [],
            "classification_assertions": [{"assertion_id": "a1", "evidence_known_from": "2025-05-01T00:00:00Z"}],
            "entity_hierarchy_edges": [],
            "entity_annotations": [],
            "analytical_groups": [],
            "analytical_group_constraints": [],
            "framework_parents": [],
            "framework_memberships": [],
            "analytical_defaults": [],
            "basis_transitions": [],
            "reliability_by_series": {},
        },
        "observations": [
            {
                "observation_id": "obs_1",
                "origin": "native",
                "evidence_status": "verified_v2",
                "period_end": "2025-03-31",
                "source_published_at": "2025-04-30T12:00:00Z",
                "unit_descriptor": {"scheme": "iso4217", "code": "USD", "scale": 6},
            }
        ],
        "source_documents": [{"document_ref": "d1", "disclosed_at": "2025-04-30T12:00:00Z"}],
        "taxonomy_versions": [{"taxonomy_version": "fdt.v1.0.0", "manifest_sha256": "b" * 64, "state": "active"}],
        "financial_periods": [{"financial_period_id": "fp_" + "0" * 32, "period_end_date": "2025-03-31"}],
        "calendar_regimes": [{"calendar_regime_id": "cal_" + "0" * 32, "known_from": "2025-01-01T00:00:00Z"}],
        "key_assignments": [{"public_group": "segments", "public_line": "cloud", "group_key": "seg", "kpi_key": "cloud"}],
        "key_continuity": [{
            "public_group": "segments",
            "public_line": "cloud",
            "lookup": {"key_state": "standalone", "continuity_safe": True},
        }],
        "disclosure_notices": [],
        "filings": [{"accession": "0001-25-000001", "filed_at": "2025-04-30", "period_end": "2025-03-31"}],
        "counts": {},
    }
    base.update(overrides)
    return base


def _empty_company_state(**overrides) -> dict:
    base = {
        "company_id": "co_empty",
        "source": "v2_local",
        "market_cutoff": "2025-06-30",
        "market_cutoff_precision": "date",
        "system_as_of_feed_seq": 10,
        "schema_capabilities": _full_caps(publish_refusals=True),
        "registry": {k: [] for k in (
            "entities", "metrics", "definitions", "bases", "names", "links", "relationships", "mappings",
            "classification_assertions", "entity_hierarchy_edges", "entity_annotations", "analytical_groups",
            "analytical_group_constraints", "framework_parents", "framework_memberships", "analytical_defaults",
        )},
        "observations": [],
        "source_documents": [],
        "taxonomy_versions": [],
        "financial_periods": [],
        "calendar_regimes": [],
        "key_assignments": [],
        "key_continuity": [],
        "disclosure_notices": [],
        "filings": [],
        "counts": {},
    }
    base.update(overrides)
    return base


def _valid_manifest():
    return build_replay_manifest(
        feature_gates=read_feature_gates(env={}),
        market_cutoff="2025-06-30",
        market_cutoff_precision="date",
        system_as_of_feed_seq=10,
        git_sha="deadbeef" * 5,
    )


def test_capability_matrix_has_exact_24_components():
    assert len(CAPABILITY_MATRIX) == 24
    assert tuple(c.number for c in CAPABILITY_MATRIX) == tuple(range(1, 25))
    assert ALL_CAPABILITY_NAMES == EXPECTED_24_COMPONENTS
    assert all(c.origin == "phase4_d1" for c in CAPABILITY_MATRIX[:15])
    assert all(c.origin == "fdt_plan_s4" for c in CAPABILITY_MATRIX[15:])
    assert set(CAPABILITY_BY_NAME) == set(EXPECTED_24_COMPONENTS)


def test_v1_alias_is_backward_compatible():
    assert V1LocalStateProvider is LocalStateProvider
    provider = LocalStateProvider(CUT, database="quotiva_rehearsal")
    assert provider.cutoff == CUT


def test_v2_refuses_non_local_host_and_prod_database():
    with pytest.raises(ValueError, match="non-local"):
        V2LocalStateProvider(CUT, host="db.example.com")
    with pytest.raises(ValueError, match="database"):
        V2LocalStateProvider(CUT, database="quotiva_prod")
    sock = V2LocalStateProvider(CUT, host="/tmp", database="quotiva_template")
    assert sock.host == "/tmp"


def test_market_cutoff_does_not_invent_end_of_day_precision():
    d, ts, prec = normalize_market_cutoff(date(2025, 6, 30))
    assert d == date(2025, 6, 30) and prec == "date" and ts == "2025-06-30T00:00:00+00:00"
    d_str, ts_str, prec_str = normalize_market_cutoff("2025-06-30")
    assert d_str == date(2025, 6, 30) and prec_str == "date" and ts_str == "2025-06-30T00:00:00+00:00"
    d2, ts2, prec2 = normalize_market_cutoff("2025-06-30T12:00:00Z")
    assert d2 == date(2025, 6, 30) and prec2 == "timestamp" and ts2 == "2025-06-30T12:00:00+00:00"
    with pytest.raises(ValueError, match="timezone"):
        normalize_market_cutoff("2025-06-30T12:00:00")


def test_empty_company_never_reports_exact_true_from_table_existence():
    native_subset = tuple(c.name for c in CAPABILITY_MATRIX if c.exact_when_present)
    report = evaluate_capabilities(_empty_company_state(), required_components=native_subset)
    assert report["exact"] is False
    assert set(report["missing_components"]) == set(native_subset)
    assert any("no native V2 state reconstructed" in lim for lim in report["limitations"])

    # Missing company_id also refuses exact: True even if observations are non-empty.
    no_co = _v2_state(company_id="")
    assert evaluate_capabilities(no_co, required_components=("published_observations",))["exact"] is False


def test_exact_false_when_any_required_component_missing_or_unsupported():
    report = evaluate_capabilities(_v2_state())
    assert report["exact"] is False
    assert {"v1_specifications", "curations_rejections", "learned_rules", "runtime_manifest_state"} <= set(
        report["missing_components"]
    )
    assert report["limitations"]


def test_exact_true_only_when_all_required_components_are_faithfully_reconstructed():
    subset = (
        "published_observations",
        "registry_entities_metrics",
        "definitions_reporting_bases",
        "identity_relationships",
        "memberships_aliases",
        "public_series_keys",
        "mapping_definitions_versions",
        "mapping_lifecycle_states",
        "owner_decisions",
        "source_documents_evidence",
        "classification_assertions",
        "taxonomy_versions_manifests",
        "typed_unit_descriptors_registry",
        "financial_period_identities_regimes",
        "hardened_public_key_continuity",
        "disclosure_reliability_notices_resolutions",
    )
    report = evaluate_capabilities(_v2_state(), required_components=subset)
    assert report["exact"] is True, report["limitations"]
    assert report["missing_components"] == []
    assert report["limitations"] == []

    # Legacy or missing source_published_at degrades published_observations.
    for bad_obs in (
        {"observation_id": "o1", "origin": "legacy", "evidence_status": "legacy_unknown", "source_published_at": "2025-04-30T00:00:00Z"},
        {"observation_id": "o1", "origin": "native", "evidence_status": "legacy_unverified", "source_published_at": "2025-04-30T00:00:00Z"},
        {"observation_id": "o1", "origin": "native", "evidence_status": "verified_v2", "source_published_at": None},
    ):
        degraded = evaluate_capabilities(_v2_state(observations=[bad_obs]), required_components=("published_observations",))
        assert degraded["exact"] is False
        assert degraded["missing_components"] == ["published_observations"]

    # Null unit_descriptor fails typed_unit_descriptors_registry.
    no_unit = _v2_state(observations=[{
        "observation_id": "o1", "origin": "native", "evidence_status": "verified_v2",
        "period_end": "2025-03-31", "source_published_at": "2025-04-30T12:00:00Z", "unit_descriptor": None,
    }])
    u_report = evaluate_capabilities(no_unit, required_components=("typed_unit_descriptors_registry",))
    assert u_report["exact"] is False
    assert "unit_descriptor" in u_report["limitations"][0]


def test_system_only_components_require_system_as_of_feed_seq():
    state = _v2_state(system_as_of_feed_seq=None)
    sys_components = (
        "public_series_keys",
        "mapping_definitions_versions",
        "mapping_lifecycle_states",
        "owner_decisions",
        "taxonomy_versions_manifests",
        "financial_period_identities_regimes",
        "hardened_public_key_continuity",
    )
    report = evaluate_capabilities(state, required_components=sys_components)
    assert report["exact"] is False
    assert set(report["missing_components"]) == set(sys_components)
    assert all("requires system_as_of_feed_seq" in lim for lim in report["limitations"])


def test_key_continuity_manifest_learned_rules_and_refusals_strictness():
    # #23 key continuity rejects invalidated, unverified, empty, or orphan keys.
    bad_cont = _v2_state(key_continuity=[{
        "public_group": "segments", "public_line": "cloud",
        "lookup": {"key_state": "continuity_invalidated", "continuity_safe": False},
    }])
    assert evaluate_capabilities(bad_cont, required_components=("hardened_public_key_continuity",))["exact"] is False

    orphan = _v2_state(key_assignments=[
        {"public_group": "segments", "public_line": "cloud"},
        {"public_group": "segments", "public_line": "orphan"},
    ])
    assert evaluate_capabilities(orphan, required_components=("hardened_public_key_continuity",))["exact"] is False

    # #11 curations_rejections requires publish_refusals AND v1_curations_needed=False.
    with_refusals_only = _v2_state(schema_capabilities=_full_caps(publish_refusals=True))
    assert evaluate_capabilities(with_refusals_only, required_components=("curations_rejections",))["exact"] is False
    with_no_v1 = _v2_state(schema_capabilities=_full_caps(publish_refusals=True), v1_curations_needed=False)
    assert evaluate_capabilities(with_no_v1, required_components=("curations_rejections",))["exact"] is True

    # #12 learned_rules NEVER accepts bare git_sha.
    bare_git = _v2_state(manifest=_valid_manifest().to_dict())
    assert evaluate_capabilities(bare_git, required_components=("learned_rules",))["exact"] is False
    pinned_rules = _v2_state(learned_rules_sha256="f" * 64)
    assert evaluate_capabilities(pinned_rules, required_components=("learned_rules",))["exact"] is True
    pinned_in_manifest = _v2_state(manifest={**_valid_manifest().to_dict(), "rules_pinned": True})
    assert evaluate_capabilities(pinned_in_manifest, required_components=("learned_rules",))["exact"] is True

    # #15 runtime_manifest_state validates all REQUIRED_MANIFEST_FIELDS and manifest_sha256.
    valid = _valid_manifest()
    assert evaluate_capabilities(_v2_state(manifest=valid), required_components=("runtime_manifest_state",))["exact"] is True
    assert evaluate_capabilities(_v2_state(manifest=valid.to_dict()), required_components=("runtime_manifest_state",))["exact"] is True
    tampered = {**valid.to_dict(), "market_cutoff": "2099-01-01"}
    assert evaluate_capabilities(_v2_state(manifest=tampered), required_components=("runtime_manifest_state",))["exact"] is False
    partial = {"git_sha": "abc", "manifest_sha256": "0" * 64}
    assert evaluate_capabilities(_v2_state(manifest=partial), required_components=("runtime_manifest_state",))["exact"] is False


def test_strict_exact_raises_when_inexact():
    with pytest.raises(InexactState, match="strict_exact refused"):
        finalize_v2(_v2_state(), CUT, strict_exact=True)
    ok = finalize_v2(
        _v2_state(),
        CUT,
        required_components=("registry_entities_metrics", "identity_relationships"),
        strict_exact=True,
    )
    assert ok["exact"] is True


def test_pre_s2_classification_explicitly_returns_unknown():
    state = _v2_state(schema_capabilities=_full_caps(classification_assertions=False))
    state["registry"]["classification_assertions"] = []
    out = finalize_v2(state, CUT, required_components=("classification_assertions",))
    assert out["classification_status"] == "unknown"
    assert out["exact"] is False
    assert out["missing_components"] == ["classification_assertions"]
    assert any("unknown" in lim for lim in out["limitations"])


@pytest.mark.parametrize(
    "section, field",
    [
        ("observations", "known_from"),
        ("observations", "source_published_at"),
        ("observations", "period_end"),
        ("relationships", "known_from"),
        ("mappings", "known_from"),
        ("classification_assertions", "evidence_known_from"),
        ("classification_assertions", "classified_at"),
        ("disclosure_notices", "known_from"),
        ("source_documents", "disclosed_at"),
        ("filings", "filed_at"),
        ("entity_hierarchy_edges", "known_from"),
        ("analytical_group_constraints", "known_from"),
        ("framework_parents", "known_from"),
        ("basis_transitions", "known_from"),
        ("calendar_regimes", "known_from"),
        ("financial_periods", "period_end_date"),
    ],
)
def test_v2_future_dates_refuses_leakage_across_all_sections(section: str, field: str):
    state = _v2_state()
    state[section] = [{field: "2025-07-01T00:00:00Z" if field != "period_end_date" else "2025-07-01"}]
    leaks = v2_future_dates(state, CUT)
    assert leaks and any(f"{section}.{field}" in leak for leak in leaks)
    with pytest.raises(InexactState, match="after market_cutoff"):
        finalize_v2(state, CUT)


def test_v2_future_dates_timezone_normalization_fail_closed_and_no_shadowing():
    # Offset timestamp crossing UTC midnight into 2025-07-01 must leak against date-only 2025-06-30.
    tz_state = _v2_state(source_documents=[{"document_ref": "d1", "disclosed_at": "2025-06-30T23:00:00-05:00"}])
    tz_leaks = v2_future_dates(tz_state, "2025-06-30")
    assert tz_leaks and "source_documents.disclosed_at" in tz_leaks[0]

    # Date-only value on same calendar day as intraday timestamp cutoff MUST fail closed.
    same_day_state = _v2_state(filings=[{"accession": "A1", "filed_at": "2025-06-30"}])
    assert v2_future_dates(same_day_state, "2025-06-30") == []
    sd_leaks = v2_future_dates(same_day_state, "2025-06-30T12:00:00Z")
    assert sd_leaks and "date-only" in sd_leaks[0]

    # Malformed and naive timestamps MUST fail closed.
    malformed = _v2_state(disclosure_notices=[{"known_from": "not-a-timestamp"}])
    assert any("unparseable" in x for x in v2_future_dates(malformed, CUT))
    naive = _v2_state(disclosure_notices=[{"known_from": "2025-06-30T10:00:00"}])
    assert any("naive_timestamp" in x for x in v2_future_dates(naive, CUT))

    # Shadowing bug fixed: top-level [] must NOT skip registry[section].
    shadow = _v2_state(classification_assertions=[])
    shadow["registry"]["classification_assertions"] = [{"evidence_known_from": "2025-07-02T00:00:00Z"}]
    shadow_leaks = v2_future_dates(shadow, CUT)
    assert any("registry.classification_assertions.evidence_known_from" in x for x in shadow_leaks)

    # Extra registry sections scanned.
    reg_leak = _v2_state()
    for key in ("entities", "metrics", "definitions", "bases", "names", "links",
                "entity_annotations", "framework_memberships", "analytical_groups", "analytical_defaults"):
        reg_leak["registry"][key] = [{"known_from": "2025-07-05T00:00:00Z"}]
    found = v2_future_dates(reg_leak, CUT)
    for key in ("entities", "metrics", "definitions", "bases", "names", "links",
                "entity_annotations", "framework_memberships", "analytical_groups", "analytical_defaults"):
        assert any(f"registry.{key}.known_from" in x for x in found)


def test_provider_from_env_supports_v2_local(monkeypatch):
    monkeypatch.setenv("KPI_EVAL_STATE", "v2_local")
    monkeypatch.delenv("KPI_EVAL_CUTOFF", raising=False)
    with pytest.raises(ValueError, match="KPI_EVAL_CUTOFF"):
        provider_from_env(object())

    monkeypatch.setenv("KPI_EVAL_CUTOFF", "2025-06-30")
    monkeypatch.setenv("KPI_EVAL_FEED_SEQ", "17")
    monkeypatch.setenv("KPI_EVAL_STATE_DB", "quotiva_template")
    monkeypatch.setenv("KPI_EVAL_STRICT_EXACT", "1")
    provider = provider_from_env(object())
    assert isinstance(provider, V2LocalStateProvider)
    assert provider.cutoff == date(2025, 6, 30)
    assert provider.system_as_of_feed_seq == 17
    assert provider.database == "quotiva_template"
    assert provider.strict_exact is True

    monkeypatch.delenv("KPI_EVAL_STATE", raising=False)
    assert isinstance(provider_from_env(object()), PlaneStateProvider)


_SEED_POPULATED_SQL = """
BEGIN;
INSERT INTO public.companies (company_id, cik, name) VALUES ('co_v2test0001', 9990001, 'V2 Live Test Corp');

-- Batch 1: market-disclosed 2025-04-30, published in system 2025-05-01
INSERT INTO publication.batches (batch_id, feed_seq, system_published_at, operation_id, actor_kind, actor_ref, kind, customer_visible, companies) VALUES
  ('00000000-0000-0000-0000-000000000001', 1, '2025-05-01T00:00:00Z', 'op_1', 'extractor', 'test', 'publication', true, ARRAY['co_v2test0001']),
  ('00000000-0000-0000-0000-000000000002', 2, '2026-02-01T00:00:00Z', 'op_2', 'extractor', 'test', 'publication', true, ARRAY['co_v2test0001']),
  ('00000000-0000-0000-0000-000000000003', 3, '2026-05-01T00:00:00Z', 'op_3', 'extractor', 'test', 'publication', true, ARRAY['co_v2test0001']);

-- Source documents (batch 1 = 2025, batch 3 = 2026)
INSERT INTO publication.source_documents (document_ref, company_id, cik, accession, document, document_type, form, content_sha256, capture, disclosed_at, disclosed_precision, disclosed_zone, disclosed_basis, batch_id) VALUES
  (publication.document_ref_of('co_v2test0001', '0009990001-25-000001', 'q1_2025.htm', repeat('1', 64)), 'co_v2test0001', '9990001', '0009990001-25-000001', 'q1_2025.htm', '10-Q', '10-Q', repeat('1', 64), 'fixture', '2025-04-30T12:00:00Z', 'second', 'UTC', 'edgar_acceptance', '00000000-0000-0000-0000-000000000001'),
  (publication.document_ref_of('co_v2test0001', '0009990001-26-000001', 'q1_2026.htm', repeat('2', 64)), 'co_v2test0001', '9990001', '0009990001-26-000001', 'q1_2026.htm', '10-Q', '10-Q', repeat('2', 64), 'fixture', '2026-04-30T12:00:00Z', 'second', 'UTC', 'edgar_acceptance', '00000000-0000-0000-0000-000000000003');

INSERT INTO registry.taxonomy_versions (taxonomy_version, manifest_sha256, manifest_json, approved_by, batch_id) VALUES
  ('fdt.v1.0.0', repeat('a', 64), '{"version":"fdt.v1.0.0"}'::jsonb, 'owner:test', '00000000-0000-0000-0000-000000000001');
INSERT INTO registry.taxonomy_version_states (record_id, taxonomy_version, state, authority, batch_id) VALUES
  ('00000000-0000-0000-0000-000000000010', 'fdt.v1.0.0', 'active', 'owner:test', '00000000-0000-0000-0000-000000000001');

INSERT INTO registry.entities (entity_id, company_id, entity_key, kind, known_from, batch_id) VALUES
  ('ent_' || repeat('1', 32), 'co_v2test0001', 'cloud', 'segment', '2025-04-30T12:00:00Z', '00000000-0000-0000-0000-000000000001');
INSERT INTO registry.metrics (metric_id, company_id, metric_key, entity_id, measure, measure_type, known_from, batch_id) VALUES
  ('met_' || repeat('1', 32), 'co_v2test0001', 'cloud_rev', 'ent_' || repeat('1', 32), 'revenue', 'amount', '2025-04-30T12:00:00Z', '00000000-0000-0000-0000-000000000001');
INSERT INTO publication.bases (basis_ref, company_id, group_key, label, known_from, batch_id) VALUES
  ('bas_v2_live_1', 'co_v2test0001', 'segments', 'GAAP', '2025-04-30T12:00:00Z', '00000000-0000-0000-0000-000000000001');
INSERT INTO publication.definitions (definition_ref, company_id, group_key, kpi_key, version, metric_id, description, known_from, batch_id) VALUES
  ('def_v2_live_1', 'co_v2test0001', 'segments', 'cloud', 1, 'met_' || repeat('1', 32), 'Cloud segment revenue', '2025-04-30T12:00:00Z', '00000000-0000-0000-0000-000000000001');
INSERT INTO registry.series_links (link_id, company_id, group_key, kpi_key, metric_id, definition_ref, basis_ref, status, known_from, decided_by, batch_id) VALUES
  ('00000000-0000-0000-0000-000000000020', 'co_v2test0001', 'segments', 'cloud', 'met_' || repeat('1', 32), 'def_v2_live_1', 'bas_v2_live_1', 'established', '2025-04-30T12:00:00Z', 'owner:test', '00000000-0000-0000-0000-000000000001');

INSERT INTO registry.calendar_regimes (calendar_regime_id, company_id, regime_key, calendar_type, nominal_fye_mmdd, year_naming_offset, effective_start_date, known_from, batch_id) VALUES
  ('cal_' || repeat('1', 32), 'co_v2test0001', 'cal_main', 'month_end', '1231', 0, '2020-01-01', '2025-01-01T00:00:00Z', '00000000-0000-0000-0000-000000000001');
INSERT INTO registry.financial_periods (financial_period_id, company_id, calendar_regime_id, fiscal_year_label, fiscal_period_code, period_classification, reporting_cadence, reporting_context, period_start_date, period_end_date, is_transition_or_stub, origin, batch_id) VALUES
  ('fp_' || repeat('1', 32), 'co_v2test0001', 'cal_' || repeat('1', 32), '2025', 'Q1', 'standard_quarter', 'quarter', 'regular', '2025-01-01', '2025-03-31', false, 'native', '00000000-0000-0000-0000-000000000001'),
  ('fp_' || repeat('2', 32), 'co_v2test0001', 'cal_' || repeat('1', 32), '2025', 'Q3', 'standard_quarter', 'quarter', 'regular', '2025-07-01', '2025-09-30', false, 'native', '00000000-0000-0000-0000-000000000002'),
  ('fp_' || repeat('3', 32), 'co_v2test0001', 'cal_' || repeat('1', 32), '2026', 'Q1', 'standard_quarter', 'quarter', 'regular', '2026-01-01', '2026-03-31', false, 'native', '00000000-0000-0000-0000-000000000003');

-- Observations across 3 batches + 1 observation with NULL source_published_at evidence (must NOT leak!)
INSERT INTO publication.observations (observation_id, company_id, group_key, kpi_key, fiscal_year, fiscal_period, period_end, value, unit, currency, definition_ref, basis_ref, origin, financial_period_id, unit_descriptor, batch_id) VALUES
  ('obs_2025_q1', 'co_v2test0001', 'segments', 'cloud', '2025', 'Q1', '2025-03-31', 100, 'currency', 'USD', 'def_v2_live_1', 'bas_v2_live_1', 'native', 'fp_' || repeat('1', 32), '{"scheme":"iso4217","code":"USD","scale":6}'::jsonb, '00000000-0000-0000-0000-000000000001'),
  ('obs_2025_q3_late', 'co_v2test0001', 'segments', 'cloud', '2025', 'Q3', '2025-09-30', 120, 'currency', 'USD', 'def_v2_live_1', 'bas_v2_live_1', 'native', 'fp_' || repeat('2', 32), '{"scheme":"iso4217","code":"USD","scale":6}'::jsonb, '00000000-0000-0000-0000-000000000002'),
  ('obs_2025_q1_null_pub', 'co_v2test0001', 'segments', 'cloud_null', '2025', 'Q1', '2025-03-31', 99, 'currency', 'USD', 'def_v2_live_1', 'bas_v2_live_1', 'native', 'fp_' || repeat('1', 32), '{"scheme":"iso4217","code":"USD","scale":6}'::jsonb, '00000000-0000-0000-0000-000000000001'),
  ('obs_2026_q1', 'co_v2test0001', 'segments', 'cloud', '2026', 'Q1', '2026-03-31', 150, 'currency', 'USD', 'def_v2_live_1', 'bas_v2_live_1', 'native', 'fp_' || repeat('3', 32), '{"scheme":"iso4217","code":"USD","scale":6}'::jsonb, '00000000-0000-0000-0000-000000000003');

INSERT INTO publication.evidence (evidence_id, observation_id, kind, source_published_at, source_published_precision, source_published_zone, source_published_confidence, ingested_precision, completeness, locator, contract_version, document_ref, batch_id) VALUES
  ('ev_2025_q1', 'obs_2025_q1', 'table', '2025-04-30T12:00:00Z', 'second', 'UTC', 'source', 'unknown', 'partial', '{"table":"seg"}'::jsonb, 2, publication.document_ref_of('co_v2test0001', '0009990001-25-000001', 'q1_2025.htm', repeat('1', 64)), '00000000-0000-0000-0000-000000000001'),
  ('ev_2025_q3_late', 'obs_2025_q3_late', 'table', '2025-10-30T00:00:00Z', 'date', 'UTC', 'source', 'unknown', 'partial', '{"table":"seg"}'::jsonb, 2, publication.document_ref_of('co_v2test0001', '0009990001-25-000001', 'q1_2025.htm', repeat('1', 64)), '00000000-0000-0000-0000-000000000002'),
  ('ev_2025_q1_null_pub', 'obs_2025_q1_null_pub', 'table', NULL, 'unknown', 'UTC', 'unknown', 'unknown', 'partial', '{"table":"seg"}'::jsonb, 2, publication.document_ref_of('co_v2test0001', '0009990001-25-000001', 'q1_2025.htm', repeat('1', 64)), '00000000-0000-0000-0000-000000000001'),
  ('ev_2026_q1', 'obs_2026_q1', 'table', '2026-04-30T12:00:00Z', 'second', 'UTC', 'source', 'unknown', 'partial', '{"table":"seg"}'::jsonb, 2, publication.document_ref_of('co_v2test0001', '0009990001-26-000001', 'q1_2026.htm', repeat('2', 64)), '00000000-0000-0000-0000-000000000003');

INSERT INTO publication.events (event_id, batch_id, event_index, event_type, observation_id, company_id, group_key, kpi_key, fiscal_year, fiscal_period, basis_ref, definition_ref, period_end, value, unit, currency, evidence_ids, reason_code, financial_period_id, slot_period_key) VALUES
  ('00000000-0000-0000-0000-000000000101', '00000000-0000-0000-0000-000000000001', 1, 'PUBLISH', 'obs_2025_q1', 'co_v2test0001', 'segments', 'cloud', '2025', 'Q1', 'bas_v2_live_1', 'def_v2_live_1', '2025-03-31', 100, 'currency', 'USD', ARRAY['ev_2025_q1'], 'first_disclosure', 'fp_' || repeat('1', 32), 'fp_' || repeat('1', 32)),
  ('00000000-0000-0000-0000-000000000102', '00000000-0000-0000-0000-000000000002', 1, 'PUBLISH', 'obs_2025_q3_late', 'co_v2test0001', 'segments', 'cloud', '2025', 'Q3', 'bas_v2_live_1', 'def_v2_live_1', '2025-09-30', 120, 'currency', 'USD', ARRAY['ev_2025_q3_late'], 'first_disclosure', 'fp_' || repeat('2', 32), 'fp_' || repeat('2', 32)),
  ('00000000-0000-0000-0000-000000000103', '00000000-0000-0000-0000-000000000003', 1, 'PUBLISH', 'obs_2026_q1', 'co_v2test0001', 'segments', 'cloud', '2026', 'Q1', 'bas_v2_live_1', 'def_v2_live_1', '2026-03-31', 150, 'currency', 'USD', ARRAY['ev_2026_q1'], 'first_disclosure', 'fp_' || repeat('3', 32), 'fp_' || repeat('3', 32));

INSERT INTO publication.key_assignments (company_id, group_key, kpi_key, public_group, public_line, batch_id) VALUES
  ('co_v2test0001', 'segments', 'cloud', 'segments', 'cloud', '00000000-0000-0000-0000-000000000001');

INSERT INTO publication.disclosure_notices (notice_id, company_id, notice_kind, source_form, document_ref, known_from, known_from_precision, known_from_zone, scope_clauses, batch_id, record_index) VALUES
  ('00000000-0000-0000-0000-000000000201', 'co_v2test0001', 'non_reliance', '8-K', publication.document_ref_of('co_v2test0001', '0009990001-25-000001', 'q1_2025.htm', repeat('1', 64)), '2025-06-15T10:00:00Z', 'second', 'UTC', '[{"scope":"all"}]'::jsonb, '00000000-0000-0000-0000-000000000001', 1),
  ('00000000-0000-0000-0000-000000000202', 'co_v2test0001', 'non_reliance', '8-K', publication.document_ref_of('co_v2test0001', '0009990001-26-000001', 'q1_2026.htm', repeat('2', 64)), '2026-02-15T10:00:00Z', 'second', 'UTC', '[{"scope":"all"}]'::jsonb, '00000000-0000-0000-0000-000000000003', 1);

INSERT INTO registry.classification_assertions (assertion_id, company_id, metric_id, taxonomy_version, classification_status, classification_confidence, primary_measure_family, evidence_ids, evidence_tier, decided_by, classified_at, evidence_known_from, evidence_known_from_precision, evidence_known_from_zone, batch_id) VALUES
  ('00000000-0000-0000-0000-000000000301', 'co_v2test0001', 'met_' || repeat('1', 32), 'fdt.v1.0.0', 'classified', 'verified_l1', 'revenue', ARRAY['ev_2025_q1'], 'L1_filing_prose_or_table', 'owner:test', '2025-05-01T00:00:00Z', '2025-04-30T12:00:00Z', 'second', 'UTC', '00000000-0000-0000-0000-000000000001'),
  ('00000000-0000-0000-0000-000000000302', 'co_v2test0001', 'met_' || repeat('1', 32), 'fdt.v1.0.0', 'classified', 'verified_l1', 'revenue', ARRAY['ev_2026_q1'], 'L1_filing_prose_or_table', 'owner:test', '2026-05-01T00:00:00Z', '2026-04-30T12:00:00Z', 'second', 'UTC', '00000000-0000-0000-0000-000000000003');
COMMIT;
"""


def test_v2_local_provider_live_pg17_quotiva_template():
    if os.environ.get("KPI_STATE_TEST_PG") != "1" or not shutil.which("psql"):
        pytest.skip("local-only: set KPI_STATE_TEST_PG=1 with PostgreSQL on 127.0.0.1:54329")
    conn = ["-h", "127.0.0.1", "-p", "54329", "-U", "postgres", "-X", "-v", "ON_ERROR_STOP=1"]
    probe = subprocess.run([*["psql"], *conn, "-At", "-d", "quotiva_template", "-c", "SELECT 1"],
                           capture_output=True, text=True, check=False)
    if probe.returncode != 0:
        pytest.skip(f"quotiva_template not reachable: {probe.stderr.strip()}")

    scratch_db = f"kpi_v2_state_test_{uuid.uuid4().hex[:8]}"
    subprocess.run(["createdb", "-h", "127.0.0.1", "-p", "54329", "-U", "postgres", "-T", "quotiva_template", scratch_db], check=True)
    try:
        subprocess.run(["psql", *conn, "-q", "-d", scratch_db], input=_SEED_POPULATED_SQL, text=True, check=True, capture_output=True)

        native_subset = (
            "published_observations",
            "registry_entities_metrics",
            "definitions_reporting_bases",
            "identity_relationships",
            "memberships_aliases",
            "public_series_keys",
            "mapping_definitions_versions",
            "mapping_lifecycle_states",
            "owner_decisions",
            "source_documents_evidence",
            "classification_assertions",
            "taxonomy_versions_manifests",
            "typed_unit_descriptors_registry",
            "financial_period_identities_regimes",
            "hardened_public_key_continuity",
            "disclosure_reliability_notices_resolutions",
        )

        # 1. Empty company MUST return exact: False (never exact: True from table existence alone).
        empty = V2LocalStateProvider(
            "2025-12-31", system_as_of_feed_seq=2, database=scratch_db, required_components=native_subset,
        ).state("co_probe_empty")
        assert empty["exact"] is False
        assert set(empty["missing_components"]) == set(native_subset)
        assert empty["classification_status"] == "unknown"

        # 2. Populated company at Market As-of 2025-12-31 + System As-of feed_seq=2:
        #    Includes 2025 batch 1 & 2, excludes 2026 batch 3 and NULL source_published_at obs, passes exact: True!
        as_of_2025_seq2 = V2LocalStateProvider(
            "2025-12-31",
            system_as_of_feed_seq=2,
            database=scratch_db,
            required_components=native_subset,
            strict_exact=True,
        ).state("co_v2test0001")
        assert as_of_2025_seq2["exact"] is True, as_of_2025_seq2["limitations"]
        assert as_of_2025_seq2["missing_components"] == []
        assert v2_future_dates(as_of_2025_seq2, "2025-12-31") == []
        assert [o["observation_id"] for o in as_of_2025_seq2["observations"]] == ["obs_2025_q1", "obs_2025_q3_late"]
        assert len(as_of_2025_seq2["disclosure_notices"]) == 1
        assert len(as_of_2025_seq2["source_documents"]) == 1
        assert len(as_of_2025_seq2["classification_assertions"]) == 1
        assert as_of_2025_seq2["key_continuity"][0]["lookup"]["key_state"] == "standalone"

        # 3. System As-of feed_seq=1 isolates batch 1 from batch 2 (even though batch 2 was market-disclosed in 2025).
        as_of_2025_seq1 = V2LocalStateProvider(
            "2025-12-31", system_as_of_feed_seq=1, database=scratch_db, required_components=native_subset,
        ).state("co_v2test0001")
        assert [o["observation_id"] for o in as_of_2025_seq1["observations"]] == ["obs_2025_q1"]

        # 4. Date-precision evidence on 2025-10-30 works for 2025-10-30 date cutoff, fails closed for intraday cutoff.
        date_ok = V2LocalStateProvider("2025-10-30", system_as_of_feed_seq=2, database=scratch_db).state("co_v2test0001")
        assert [o["observation_id"] for o in date_ok["observations"]] == ["obs_2025_q1", "obs_2025_q3_late"]
        intraday_fail_closed = V2LocalStateProvider(
            "2025-10-30T12:00:00Z", system_as_of_feed_seq=2, database=scratch_db,
        ).state("co_v2test0001")
        assert [o["observation_id"] for o in intraday_fail_closed["observations"]] == ["obs_2025_q1"]

        # 5. system_served_observations is strictly System As-of (NO period_end <= cutoff_date filter!).
        mixed_check = V2LocalStateProvider(
            "2025-06-30", system_as_of_feed_seq=3, database=scratch_db,
        ).state("co_v2test0001")
        assert [o["observation_id"] for o in mixed_check["observations"]] == ["obs_2025_q1"]
        served_ids = {s["observation_id"] for s in mixed_check["system_served_observations"]}
        assert "obs_2026_q1" in served_ids  # System As-of seq=3 sees 2026 observation regardless of market cutoff!

        # 6. p_seq=None filters by system_published_at <= cutoff_ts and marks system-seq components inexact.
        no_seq = V2LocalStateProvider(
            "2025-12-31", database=scratch_db, required_components=native_subset,
        ).state("co_v2test0001")
        assert [o["observation_id"] for o in no_seq["observations"]] == ["obs_2025_q1"]
        assert no_seq["exact"] is False
        assert "public_series_keys" in no_seq["missing_components"]
        assert "taxonomy_versions_manifests" in no_seq["missing_components"]
        assert v2_future_dates(no_seq, "2025-12-31") == []
    finally:
        subprocess.run(["dropdb", "--if-exists", "-h", "127.0.0.1", "-p", "54329", "-U", "postgres", scratch_db], check=False)
