"""Synthetic Python -> ControlPlane -> PG17 runtime harness for FDT-S4 (CRI-05).

Exercises `RegistryFlow` and `run_gated_owner_refresh` (`NoAi`) against a local control plane
(`LocalControlPlane` over `scripts/l5-local/control-server.ts` + PG17, zero network, zero AI/OCR).

    python tests/pipeline_v2/s4_runtime_run.py --control-url http://127.0.0.1:PORT/ --run-id ID --company co_syn
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date

from kpi_extractor.mappings.owner_refresh import run_gated_owner_refresh
from kpi_extractor.ops.control import LocalControlPlane
from kpi_extractor.owner.guard import NoAi
from kpi_extractor.owner.resolve import Fact
from kpi_extractor.sources.base import FilingRef
from kpi_extractor.steps.feature_gates import read_feature_gates


def run_synthetic(control_url: str, run_id: str, company_id: str, *, fiscal_year_end: str = "1231") -> dict:
    gates = read_feature_gates(no_ai=True)
    control = NoAi(LocalControlPlane(control_url, run_id))
    spec = {
        "model": "owner",
        "version": 1,
        "sources": {
            "version": 1,
            "groups": {"segments": {"fy_rows": True, "known_members": ["AlphaMember"]}},
            "lines": {"segments.alpha": {"report": {"kind": "xbrl", "concepts": ["Revenues"],
                                                    "members": {"StatementBusinessSegmentsAxis": "AlphaMember"}}}},
        },
    }
    values = [{
        "group_key": "segments", "kpi_key": "alpha", "group_kind": "revenue_breakdown",
        "fiscal_year": "2025", "fiscal_period": "Q1", "period_end": "2025-03-31", "value": 100.0,
        "unit": "currency", "currency": "USD", "owner_decision": "approved", "validation_status": "verified",
    }]
    r_q2 = FilingRef("0000000000-25-000002", "10-Q", date(2025, 8, 1), "periodic_report",
                     "https://www.sec.gov/syn-q2.htm", period_end=date(2025, 6, 30))
    facts = [Fact(concept="Revenues", value=115.0, start=date(2025, 4, 1), end=date(2025, 6, 30),
                  dims=frozenset([("StatementBusinessSegmentsAxis", "AlphaMember")]), unit="USD")]
    plan, ctx = run_gated_owner_refresh(
        control, company_id, "SYN", spec, values, {}, [r_q2], [],
        facts=lambda _r: facts, document=lambda _r: None, fiscal_year_end=fiscal_year_end,
    )
    return {
        "mode": gates.mode,
        "owner_refresh_enabled": ctx.enabled,
        "rows_emitted": len(plan.rows),
        "safe_holds": ctx.safe_holds,
        "framework_holds": ctx.framework_holds,
        "no_ai_enforced": ctx.no_ai_enforced,
        "control_calls": list(getattr(control.control, "calls", [])),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="s4_runtime_run")
    parser.add_argument("--control-url", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--company", required=True)
    parser.add_argument("--fye", default="1231")
    args = parser.parse_args(argv)
    print(json.dumps(run_synthetic(args.control_url, args.run_id, args.company, fiscal_year_end=args.fye), default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
