"""Real-issuer offline empirical discovery validation for FDT-S2 (auto-skipped when QUOTIVA_SOURCES cache is absent).

Compares closed-whitelist baseline (`open_discovery=False`) against FDT-S2 open discovery (`open_discovery=True`) across
5 diverse cached SEC Form 10-Q filings (zero network requests):
- RCL (884887, cruise/hospitality): 0000884887-26-000044 (rcl-20260930.htm)
- NOW (1373715, SaaS): 0001373715-26-000096 (now-20260930.htm)
- MSFT (789019, software/cloud): 0001193125-26-436133 (msft-20260930.htm)
- CMG (1058090, restaurants): 0001058090-26-000104 (cmg-20260930.htm)
- SCHW (316709, brokerage/wealth): 0000316709-26-000038 (schw-20260930.htm)
"""
from __future__ import annotations

from datetime import date

import pytest

from kpi_extractor.discovery.model import Known
from kpi_extractor.discovery.run import Filing, cached, process_filing
from kpi_extractor.discovery.xbrl import TABLE_AXES

ISSUERS = (
    ("RCL", "co_emp_rcl", "884887", "0000884887-26-000044", "rcl-20260930.htm", "10-Q", date(2026, 9, 30), "2026-10-29T16:00:00Z"),
    ("NOW", "co_emp_now", "1373715", "0001373715-26-000096", "now-20260930.htm", "10-Q", date(2026, 9, 30), "2026-10-29T16:00:00Z"),
    ("MSFT", "co_emp_msft", "789019", "0001193125-26-436133", "msft-20260930.htm", "10-Q", date(2026, 9, 30), "2026-10-28T20:00:00Z"),
    ("CMG", "co_emp_cmg", "1058090", "0001058090-26-000104", "cmg-20260930.htm", "10-Q", date(2026, 9, 30), "2026-10-29T16:00:00Z"),
    ("SCHW", "co_emp_schw", "316709", "0000316709-26-000038", "schw-20260930.htm", "10-Q", date(2026, 9, 30), "2026-10-30T16:00:00Z"),
)

MISSING = any(
    cached(cik, acc, doc) is None or cached(cik, acc, f"{acc}.txt") is None
    for _, _, cik, acc, doc, _, _, _ in ISSUERS
)
pytestmark = pytest.mark.skipif(MISSING, reason="public SEC filings not in local QUOTIVA_SOURCES cache")


def _fiscal(end: date, months: int) -> tuple[str, str]:
    if months == 12:
        return str(end.year), "FY"
    if months == 6:
        return str(end.year), "H1"
    if months == 9:
        return str(end.year), "9M"
    return str(end.year), f"Q{(end.month - 1) // 3 + 1}"


def _rev_oi_signature(discoveries) -> set[tuple[str, str, str, str]]:
    out = set()
    for d in discoveries:
        if d.measure not in ("revenue", "operating_income") or d.kind == "new_group":
            continue
        cur = next((r for r in d.readings if r.role == "current"), None)
        if cur is not None:
            out.add((d.kind, d.label, cur.period_end, str(cur.value)))
    return out


def _metrics_for(outcome) -> dict:
    discs = outcome.discoveries
    instants = sum(
        1 for d in discs if any(r.period_classification == "instant_point" for r in d.readings)
    )
    custom_axes = {
        axis
        for d in discs
        if d.signature.get("source") == "xbrl"
        for axis in (d.signature.get("members") or {})
        if axis not in TABLE_AXES
    }
    pct_bps_ratio = sum(
        1 for d in discs if any(r.unit in ("percent", "bps", "ratio") for r in d.readings)
    )
    unclassified = sum(1 for d in discs if d.classification_status == "unclassified" or d.measure is None)
    non_rev_tables = sum(
        1 for d in discs if d.kind == "new_table_metric" and d.measure not in ("revenue", "operating_income")
    )
    with_readings = [d for d in discs if d.readings]
    repro = sum(
        1 for d in with_readings if any(e.completeness == "reproducible" for r in d.readings for e in r.evidence)
    )
    return {
        "total": len(discs),
        "new_member": sum(1 for d in discs if d.kind == "new_member"),
        "new_group": sum(1 for d in discs if d.kind == "new_group"),
        "new_table_metric": sum(1 for d in discs if d.kind == "new_table_metric"),
        "new_text_metric": sum(1 for d in discs if d.kind == "new_text_metric"),
        "instants": instants,
        "custom_axes": len(custom_axes),
        "pct_bps_ratio": pct_bps_ratio,
        "non_rev_tables": non_rev_tables,
        "unclassified": unclassified,
        "bookkeeping_excluded": outcome.xbrl.excluded.get("bookkeeping_axis", 0) if outcome.xbrl else 0,
        "reproducible_candidates": repro,
        "with_readings": len(with_readings),
    }


@pytest.fixture(scope="module")
def empirical_results():
    results = {}
    for ticker, co, cik, acc, doc, form, end, accepted in ISSUERS:
        filing = Filing(co, cik, acc, doc, form, form, end, accepted, _fiscal)
        base = process_filing(filing, Known(), open_discovery=False)
        open_res = process_filing(filing, Known(), open_discovery=True)
        results[ticker] = (acc, doc, base, open_res)
    return results


def test_empirical_discovery_improves_coverage_with_zero_regression(empirical_results):
    for ticker, (acc, doc, base, open_res) in empirical_results.items():
        bm = _metrics_for(base)
        om = _metrics_for(open_res)
        print(f"\n[{ticker}] {acc}/{doc}")
        print(f"  baseline: {bm}")
        print(f"  fdt_s2:   {om}")
        custom_axes = sorted({
            axis for d in open_res.discoveries if d.signature.get("source") == "xbrl"
            for axis in (d.signature.get("members") or {}) if axis not in TABLE_AXES
        })
        sample_inst = [
            (d.signature.get("concept") or d.label, d.readings[0].value, d.readings[0].unit)
            for d in open_res.discoveries
            if any(r.period_classification == "instant_point" for r in d.readings)
        ][:4]
        sample_pct = [
            (d.label, str(r.value), r.unit)
            for d in open_res.discoveries
            for r in d.readings if r.unit in ("percent", "bps", "ratio")
        ][:4]
        print(f"  custom_axes: {custom_axes}")
        print(f"  sample_instants: {sample_inst}")
        print(f"  sample_pct_bps_ratio: {sample_pct}")

        # Open discovery must strictly expand real financial disclosure coverage.
        assert om["total"] > bm["total"], f"{ticker}: expected more discoveries in open mode"
        assert om["instants"] > 0, f"{ticker}: expected instant balance/stock disclosures"
        assert om["reproducible_candidates"] > 0, f"{ticker}: expected reopened reproducible evidence"
        assert om["reproducible_candidates"] == om["with_readings"], f"{ticker}: expected 100% reopened evidence"
        assert om["unclassified"] > 0, f"{ticker}: expected valid unclassified non-revenue disclosures"

        # Zero regression on baseline revenue / operating-income disclosures.
        base_rev_oi = _rev_oi_signature(base.discoveries)
        open_rev_oi = _rev_oi_signature(open_res.discoveries)
        missing = base_rev_oi - open_rev_oi
        assert not missing, f"{ticker}: regressed on baseline rev/OI discoveries: {sorted(missing)[:5]}"
