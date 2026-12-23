"""Synthetic Python -> ControlPlane -> PG17 runtime harness for FDT-S4 (CRI-05).

Exercises real Extractor runtime code (`feature_gates`, `run_gated_owner_refresh` under `NoAi`,
`validate_risk_tiered_replay` + `authority.replay_validated`, `classify_refresh_outcome` +
`persist_lifecycle_states`, `RegistryView.of`, and `MappingRecord.from_view`) against a live local
control plane (`LocalControlPlane` over `scripts/l5-local/control-server.ts` + real PG17).
Zero network, zero QUOTIVA_SOURCES, zero AI/OCR calls ($0, Category A CI).

    python tests/pipeline_v2/s4_runtime_run.py \
        --control-url http://127.0.0.1:PORT/ --run-id ID --company co_syn \
        --train-doc DOC_TRAIN --target-doc DOC_Q1 --target-doc DOC_FY
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from types import SimpleNamespace

from kpi_extractor.mappings import authority
from kpi_extractor.mappings.lifecycle import (
    DictEvidenceLoader,
    ReplayExpectationProvenance,
    validate_risk_tiered_replay,
)
from kpi_extractor.mappings.owner_refresh import run_gated_owner_refresh
from kpi_extractor.mappings.record import MappingRecord
from kpi_extractor.mappings.replay import CaseResult, Filing, ReplayCase, ReplayResult
from kpi_extractor.ops.control import ControlError, LocalControlPlane
from kpi_extractor.ops.publication import publish_payload
from kpi_extractor.owner.guard import AiRefused, NoAi
from kpi_extractor.owner.resolve import Fact
from kpi_extractor.registry.view import RegistryView
from kpi_extractor.sources.base import FilingRef
from kpi_extractor.steps.feature_gates import (
    FeatureGateError,
    MAPPING_LIFECYCLE_PERSIST_FLAG,
    read_feature_gates,
)
from kpi_extractor.steps.registry_flow import FlowReport
from kpi_extractor.steps.registry_transitions import (
    classify_refresh_outcome,
    persist_lifecycle_states,
)


def _fetch_view(plane: LocalControlPlane, company_id: str) -> RegistryView:
    reply = plane.call("l5_registry")
    companies = (reply.get("result") or reply).get("companies") or []
    match = next((c for c in companies if c.get("company_id") == company_id), None)
    if match is None:
        raise RuntimeError(f"company {company_id!r} missing from l5_registry response")
    return RegistryView.of(match)


def run_synthetic(
    control_url: str,
    run_id: str,
    company_id: str,
    *,
    fiscal_year_end: str = "1231",
    train_doc_ref: str | None = None,
    target_doc_refs: list[str] | None = None,
    candidate_mapping_id: str | None = None,
) -> dict:
    # 1. Feature-gate defaults (production_v1, all OFF) & invalid combinations refused at startup.
    default_gates = read_feature_gates({}, no_ai=True)
    if default_gates.mode != "production_v1":
        raise AssertionError(f"expected production_v1 default, got {default_gates.mode}")
    invalid_refused = 0
    for bad_env in (
        {MAPPING_LIFECYCLE_PERSIST_FLAG: "1"},
        {"L5_PUBLISH_ENABLED": "true", "QUOTIVA_REGISTRY_DEV_PATH": "1", "KPI_IDENTITY_ASSIST": "1"},
    ):
        try:
            read_feature_gates(bad_env)
        except FeatureGateError:
            invalid_refused += 1
    if invalid_refused != 2:
        raise AssertionError("expected invalid feature-gate combinations to raise FeatureGateError")

    # 2. Gate-off V1 parity + NoAi enforcement (zero l5_registry/l5_slots/publish calls).
    plane_off = LocalControlPlane(control_url, run_id)
    control_off = NoAi(plane_off)
    ai_refused = False
    try:
        control_off.ai("SYN", "read", "sys", "usr", False)
    except AiRefused:
        ai_refused = True
    if not ai_refused:
        raise AssertionError("NoAi failed to refuse AI call")

    line_spec = {"report": {"kind": "xbrl", "concepts": ["Revenues"],
                            "members": {"StatementBusinessSegmentsAxis": "AlphaMember"}}}
    spec = {
        "model": "owner",
        "version": 1,
        "sources": {
            "version": 1,
            "groups": {"segments": {"fy_rows": True, "known_members": ["AlphaMember"]}},
            "lines": {"segments.alpha": line_spec},
        },
    }
    values_q1 = [{
        "group_key": "segments", "kpi_key": "alpha", "group_kind": "revenue_breakdown",
        "fiscal_year": "2025", "fiscal_period": "Q1", "period_end": "2025-03-31", "value": 100.0,
        "unit": "currency", "currency": "USD", "owner_decision": "approved", "validation_status": "verified",
    }]
    r_q2 = FilingRef("0000000000-25-000002", "10-Q", date(2025, 8, 1), "periodic_report",
                     "https://www.sec.gov/syn-q2.htm", period_end=date(2025, 6, 30))
    r_q3 = FilingRef("0000000000-25-000003", "10-Q", date(2025, 11, 1), "periodic_report",
                     "https://www.sec.gov/syn-q3.htm", period_end=date(2025, 9, 30))
    r_fy = FilingRef("0000000000-26-000004", "10-K", date(2026, 2, 15), "periodic_report",
                     "https://www.sec.gov/syn-fy.htm", period_end=date(2025, 12, 31))
    facts_by_acc = {
        r_q2.accession: [Fact(concept="Revenues", value=115.0, start=date(2025, 4, 1), end=date(2025, 6, 30),
                              dims=frozenset([("StatementBusinessSegmentsAxis", "AlphaMember")]), unit="USD")],
        r_q3.accession: [Fact(concept="Revenues", value=120.0, start=date(2025, 7, 1), end=date(2025, 9, 30),
                              dims=frozenset([("StatementBusinessSegmentsAxis", "AlphaMember")]), unit="USD"),
                         Fact(concept="Revenues", value=335.0, start=date(2025, 1, 1), end=date(2025, 9, 30),
                              dims=frozenset([("StatementBusinessSegmentsAxis", "AlphaMember")]), unit="USD")],
        r_fy.accession: [Fact(concept="Revenues", value=455.0, start=date(2025, 1, 1), end=date(2025, 12, 31),
                              dims=frozenset([("StatementBusinessSegmentsAxis", "AlphaMember")]), unit="USD")],
    }
    plan_off, ctx_off = run_gated_owner_refresh(
        control_off, company_id, "SYN", spec, values_q1, {}, [r_q2], [],
        facts=lambda r: facts_by_acc[r.accession], document=lambda _r: None,
        fiscal_year_end=fiscal_year_end, env={},
    )
    if ctx_off.enabled or list(plane_off.calls) or len(plan_off.rows) != 1:
        raise AssertionError(f"gate-off V1 parity failed: enabled={ctx_off.enabled}, calls={plane_off.calls}")

    # 3. CRI-04 gated per-period OwnerRefresh over live PG17 l5_registry (historical FY2018 non-reliance isolated).
    env_owner = {
        "L5_PUBLISH_ENABLED": "true",
        "QUOTIVA_REGISTRY_DEV_PATH": "1",
        "QUOTIVA_OWNER_REGISTRY_REFRESH": "1",
    }
    plane_on = LocalControlPlane(control_url, run_id)
    control_on = NoAi(plane_on)
    plan_no_fye, ctx_no_fye = run_gated_owner_refresh(
        control_on, company_id, "SYN", spec, values_q1, {}, [r_q2], [],
        facts=lambda r: facts_by_acc[r.accession], document=lambda _r: None,
        fiscal_year_end=None, env=env_owner,
    )
    if not ctx_no_fye.period_unavailable or plan_no_fye.rows:
        raise AssertionError("missing FYE must safe-hold with period_unavailable=True")

    plan_on, ctx_on = run_gated_owner_refresh(
        control_on, company_id, "SYN", spec, values_q1, {}, [r_q2, r_q3, r_fy], [],
        facts=lambda r: facts_by_acc[r.accession], document=lambda _r: None,
        fiscal_year_end=fiscal_year_end, env=env_owner,
    )
    values_with_q3 = values_q1 + [{
        "group_key": "segments", "kpi_key": "alpha", "group_kind": "revenue_breakdown",
        "fiscal_year": "2025", "fiscal_period": "Q3", "period_end": "2025-09-30", "value": 120.0,
        "unit": "currency", "currency": "USD", "owner_decision": "approved", "validation_status": "verified",
    }]
    plan_q4, ctx_q4 = run_gated_owner_refresh(
        control_on, company_id, "SYN", spec, values_with_q3, {}, [r_q3, r_fy], [],
        facts=lambda r: facts_by_acc[r.accession], document=lambda _r: None,
        fiscal_year_end=fiscal_year_end, env=env_owner,
    )
    got_multi = {f"{r['fiscal_year']}-{r['fiscal_period']}": float(r["value"]) for r in plan_on.rows}
    got_q4 = {f"{r['fiscal_year']}-{r['fiscal_period']}": float(r["value"]) for r in plan_q4.rows}
    if ctx_on.safe_holds or ctx_q4.safe_holds:
        raise AssertionError(f"unexpected FY2025 safe holds: {ctx_on.safe_holds} / {ctx_q4.safe_holds}")
    if "segments.alpha" in ctx_on.reliability_notes or "segments.alpha" in ctx_q4.reliability_notes:
        raise AssertionError(f"FY2018 non-reliance leaked into FY2025 reliability_notes: {ctx_on.reliability_notes}")

    # 4. CRI-03 fail-closed tiered-v2 replay & legacy_diagnostic_only refusal on BOTH v2 & v3 via control-server.
    cri03_summary: dict = {"skipped": True}
    cri02_summary: dict = {"skipped": True}
    if train_doc_ref and target_doc_refs and len(target_doc_refs) >= 2:
        plane_rw = LocalControlPlane(control_url, run_id)
        view = _fetch_view(plane_rw, company_id)
        target_item = next(
            (m for m in view.mappings if (candidate_mapping_id and m.get("mapping_id") == candidate_mapping_id)
             or (not candidate_mapping_id and m.get("state") == "candidate")),
            None,
        )
        if target_item is None:
            raise RuntimeError("expected candidate mapping in live l5_registry")
        metric_key = next((mt["metric_key"] for mt in view.metrics if mt.get("metric_id") == target_item.get("metric_id")), "alpha_rev")
        rec = MappingRecord.from_view(target_item, metric_key, company_id)

        entries = [
            (target_doc_refs[0], "10-Q", date(2025, 5, 1), "2025", "Q1", date(2025, 3, 31)),
            (target_doc_refs[1], "10-K", date(2026, 2, 20), "2025", "FY", date(2025, 12, 31)),
        ]
        cases = [CaseResult(ReplayCase(Filing(acc, form, filed), fy, fp, end), {"status": "one", "value": 100.0}, True, [], True)
                 for acc, form, filed, fy, fp, end in entries]
        res = ReplayResult(rec, date(2026, 6, 1), (train_doc_ref,), cases)
        provs = [ReplayExpectationProvenance(acc, fy, fp, "independent_filing_review", f"ev_{i}",
                                             expected_value=100.0, expected_unit="USD", expected_currency="USD")
                 for i, (acc, _, _, fy, fp, _) in enumerate(entries, 1)]
        store = {
            f"ev_{i}": {
                "company_id": company_id, "metric_key": rec.metric_key,
                "definition_ref": rec.definition_ref, "basis_ref": rec.basis_ref,
                "fiscal_year": fy, "fiscal_period": fp, "accession": acc,
                "value": 100.0, "unit": "USD", "currency": "USD",
                "disclosed_at": filed.isoformat(), "validity_status": "valid",
                "reliability_status": "no_known_non_reliance", "reliable_value_available": True,
                "generated_by_mapping_id": None,
            }
            for i, (acc, _, filed, fy, fp, _) in enumerate(entries, 1)
        }

        # legacy_diagnostic_only MUST be refused by control-server -> PG17 on BOTH contract v2 and v3!
        diag_state = authority.replay_validated(rec, res, strict=False)
        diag_refused_versions: list[int] = []
        for cv in (2, 3):
            try:
                plane_rw.call("publish", **publish_payload({
                    "contract_version": cv, "operation_id": f"cri05-py-diag-v{cv}",
                    "actor": {"kind": "extractor", "ref": "cri05-py"},
                    "mapping_states": [diag_state],
                }))
            except ControlError as err:
                if "legacy_diagnostic_only" in str(err):
                    diag_refused_versions.append(cv)
                else:
                    raise
        if diag_refused_versions != [2, 3]:
            raise AssertionError(f"legacy_diagnostic_only not refused on both v2 & v3: {diag_refused_versions}")

        # Valid tiered_v2 replay commits cleanly on contract v3!
        verdict = validate_risk_tiered_replay(rec, res, expectation_provenance=provs,
                                              evidence_loader=DictEvidenceLoader(store))
        if not verdict.passed:
            raise AssertionError(f"tiered replay unexpectedly failed: {verdict.problems}")
        rv_state = authority.replay_validated(rec, verdict)
        rv_reply = plane_rw.call("publish", **publish_payload({
            "contract_version": 3, "operation_id": "cri05-py-tiered-rv",
            "actor": {"kind": "extractor", "ref": "cri05-py"},
            "mapping_states": [rv_state],
        }))
        view_after_rv = _fetch_view(plane_rw, company_id)
        rec_after_rv = MappingRecord.from_view(
            next(m for m in view_after_rv.mappings if m["mapping_id"] == rec.mapping_id),
            metric_key, company_id,
        )
        cri03_summary = {
            "skipped": False,
            "legacy_refused_versions": diag_refused_versions,
            "tiered_outcome": (rv_reply.get("result") or {}).get("outcome"),
            "state_after_replay": rec_after_rv.state,
        }

        # 5. CRI-02 5-plane separation & QUOTIVA_MAPPING_LIFECYCLE_PERSIST gate OFF vs ON -> quarantine round-trip!
        na_act = classify_refresh_outcome("mapping not applicable: wrong period", mapping={"origin": "extractor"},
                                          document_parsed=True, reliability_context=None)
        retry_act = classify_refresh_outcome("network timeout", mapping={"origin": "extractor"},
                                             document_parsed=True, reliability_context=None)
        hold_act = classify_refresh_outcome("document unreadable", mapping={"origin": "extractor", "source_kind": "table"},
                                            document_parsed=False, reliability_context=None)
        faithful_act = classify_refresh_outcome(
            "value mismatch", mapping={"origin": "extractor"}, document_parsed=True,
            reliability_context={"reliability_status": "subject_to_non_reliance", "original_validity": "valid",
                                 "indicates_mapping_failure": False, "quarantine_recommended": False},
        )
        quar_act = classify_refresh_outcome("value mismatch", mapping={"origin": "extractor"},
                                            document_parsed=True, reliability_context=None)
        if na_act["disposition"] != "not_applicable":
            raise AssertionError(f"expected not_applicable disposition, got {na_act}")
        rep = FlowReport("0000000000-26-000505", {"fiscal_year": "2026", "fiscal_period": "Q1"})
        rep.lifecycle_actions = [
            {"mapping_id": "m_na", **na_act, "reason": "wrong period"},
            {"mapping_id": "m_retry", **retry_act, "reason": "network timeout"},
            {"mapping_id": "m_hold", **hold_act, "reason": "document unreadable"},
            {"mapping_id": "m_faithful", **faithful_act, "reason": "faithful non-reliance"},
            {"mapping_id": rec.mapping_id, **quar_act, "reason": "cri05 synthetic mismatch"},
        ]
        fake_doc = SimpleNamespace(accession="0000000000-26-000505")
        gates_off = read_feature_gates({"L5_PUBLISH_ENABLED": "true", "QUOTIVA_REGISTRY_DEV_PATH": "1"})
        gates_on = read_feature_gates({
            "L5_PUBLISH_ENABLED": "true", "QUOTIVA_REGISTRY_DEV_PATH": "1", MAPPING_LIFECYCLE_PERSIST_FLAG: "1",
        })
        calls_before_off = len(plane_rw.calls)
        persist_lifecycle_states(plane_rw, company_id, "cri05", rep, fake_doc, enabled=gates_off.mapping_lifecycle_persist)
        calls_after_off = len(plane_rw.calls)
        persist_lifecycle_states(plane_rw, company_id, "cri05", rep, fake_doc, enabled=gates_on.mapping_lifecycle_persist)
        view_after_q = _fetch_view(plane_rw, company_id)
        rec_after_q = MappingRecord.from_view(
            next(m for m in view_after_q.mappings if m["mapping_id"] == rec.mapping_id),
            metric_key, company_id,
        )
        cri02_summary = {
            "skipped": False,
            "gate_off_calls_added": calls_after_off - calls_before_off,
            "persisted_ids": [p["mapping_id"] for p in rep.lifecycle_persisted],
            "state_after_quarantine": rec_after_q.state,
            "reliability_series_keys": sorted(view_after_q.reliability_by_series.keys()),
        }

    return {
        "mode": default_gates.mode,
        "invalid_gates_refused": invalid_refused,
        "no_ai_enforced": ai_refused and ctx_off.no_ai_enforced and ctx_on.no_ai_enforced,
        "gate_off_calls": list(plane_off.calls),
        "gate_off_rows": len(plan_off.rows),
        "owner_refresh_enabled": ctx_on.enabled,
        "missing_fye_period_unavailable": ctx_no_fye.period_unavailable,
        "multi_period_values": got_multi,
        "q4_derived_values": got_q4,
        "cri03": cri03_summary,
        "cri02": cri02_summary,
        "control_calls": list(plane_on.calls),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="s4_runtime_run")
    parser.add_argument("--control-url", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--company", required=True)
    parser.add_argument("--fye", default="1231")
    parser.add_argument("--train-doc", default=None)
    parser.add_argument("--target-doc", action="append", default=[])
    parser.add_argument("--candidate-mapping-id", default=None)
    args = parser.parse_args(argv)
    print(json.dumps(run_synthetic(
        args.control_url, args.run_id, args.company,
        fiscal_year_end=args.fye,
        train_doc_ref=args.train_doc,
        target_doc_refs=args.target_doc or None,
        candidate_mapping_id=args.candidate_mapping_id,
    ), default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
