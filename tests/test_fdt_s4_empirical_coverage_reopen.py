"""Owner-mandated empirical financial coverage & ACTUAL source reopening audit on 5 cached 10-Q filings.

Auto-skipped when QUOTIVA_SOURCES is absent. Explicitly separates:
1. Raw candidate discovery volume (`raw_candidates` by kind & status)
2. Valid financial coverage (`valid_financial_observations`: deduplicated `(series, period)` readings with concrete
   numeric value, valid period, valid non-unknown unit/currency, passing `Observation.from_row` +
   `unit_descriptor_problem` + `PublicationRequest` printing check)
3. Held / excluded breakdown with exact reasons
4. Independent ACTUAL source reopening of EVERY `"reproducible"` evidence record against fresh raw HTML/iXBRL bytes
   (`parse_document` & `facts_in` / `reopen_xbrl` / `reopen_table` / `reopen_text`) — NEVER trusting
   `completeness == "reproducible"` alone!
"""
from __future__ import annotations

from collections import Counter
from datetime import date
from decimal import Decimal

import pytest

from kpi_extractor.discovery.model import Known
from kpi_extractor.discovery.run import Filing, cached, process_filing
from kpi_extractor.documents.document import parse_document
from kpi_extractor.domain.units import unit_descriptor_problem
from kpi_extractor.evidence.locators import TableLocator, TextLocator, XbrlLocator
from kpi_extractor.ops.publication import Observation, PublicationRequest
from kpi_extractor.readers.table_evidence import reopen_table
from kpi_extractor.readers.text_evidence import reopen_text
from kpi_extractor.xbrl.evidence import _open as open_xbrl_document, reopen_xbrl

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


def _reopen_check(ev_payload: dict, fresh_doc, fresh_xbrl_doc, raw: bytes, url: str) -> tuple[bool, str]:
    """Independently reopen serialized evidence payloads against fresh raw HTML/iXBRL bytes using real reopeners."""
    kind = ev_payload.get("kind")
    loc = ev_payload.get("locator") or {}
    printed = str(ev_payload.get("printed_text") or "").strip()
    if not printed:
        return False, "missing or empty printed_text"
    if kind == "table":
        try:
            tloc = TableLocator(
                table=str(loc["table"]),
                table_index=int(loc["table_index"]),
                heading=str(loc.get("heading") or ""),
                section=tuple(loc.get("section") or ()),
                row_label=str(loc.get("row_label") or ""),
                row_index=int(loc["row_index"]),
                column_header=tuple(loc.get("column_header") or ()),
                column_index=int(loc["column_index"]),
                cell_text=str(loc["cell_text"]),
                spans=loc.get("spans"),
                unit_scope=loc.get("unit_scope"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            return False, f"malformed TableLocator: {exc}"
        reopened = reopen_table(
            tloc, raw, url,
            unit_text=ev_payload.get("unit_text"),
            scale_text=ev_payload.get("scale_text"),
            _reopened_doc=fresh_doc,
        )
        if reopened is None:
            return False, f"reopen_table returned None for table={tloc.table} ({tloc.row_index},{tloc.column_index})"
        if reopened.strip() != printed:
            return False, f"reopen_table {reopened!r} != printed_text {printed!r}"
        return True, "ok"
    if kind == "xbrl":
        try:
            xloc = XbrlLocator(
                concept=str(loc["concept"]),
                dimensions=dict(loc.get("dimensions") or {}),
                period=dict(loc["period"]),
                context_ref=str(loc["context_ref"]),
                unit_ref=str(loc["unit_ref"]),
                unit=str(loc["unit"]),
                decimals=str(loc["decimals"]),
                entity=loc.get("entity"),
                fact_id=loc.get("fact_id"),
                ix=loc.get("ix"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            return False, f"malformed XbrlLocator: {exc}"
        reopened = reopen_xbrl(xloc, raw, _document=fresh_xbrl_doc)
        if reopened is None:
            return False, f"reopen_xbrl returned None for {xloc.concept} ctx={xloc.context_ref}"
        if reopened.strip() != printed:
            return False, f"reopen_xbrl {reopened!r} != printed_text {printed!r}"
        return True, "ok"
    if kind == "text":
        quote = str(loc.get("quote") or "").strip()
        if not quote:
            return False, "missing or empty text quote"
        try:
            txtloc = TextLocator(
                block_id=str(loc["block_id"]),
                block_index=int(loc["block_index"]),
                block_sha256=str(loc["block_sha256"]),
                quote=quote,
                value_text=str(loc["value_text"]),
                value_offset=int(loc["value_offset"]),
                unit_words=tuple(loc.get("unit_words") or ()),
            )
        except (KeyError, TypeError, ValueError) as exc:
            return False, f"malformed TextLocator: {exc}"
        reopened = reopen_text(txtloc, raw, url)
        if reopened is None:
            return False, f"reopen_text returned None for block={txtloc.block_id}"
        if reopened.strip() != printed:
            return False, f"reopen_text {reopened!r} != printed_text {printed!r}"
        return True, "ok"
    return False, f"unsupported evidence kind {kind!r}"


def _is_valid_unit(unit: str | None, currency: str | None, unit_desc: dict | None) -> tuple[bool, str]:
    if not unit or unit == "unknown":
        return False, "unknown_unit"
    if unit_desc is not None:
        if prob := unit_descriptor_problem(unit_desc):
            return False, f"invalid_unit_descriptor:{prob}"
        if unit_desc.get("status") == "unknown":
            return False, "unknown_unit_descriptor"
    if unit == "currency" and not currency:
        return False, "missing_currency"
    return True, "ok"


def _audit_issuer(ticker: str, co: str, cik: str, acc: str, doc_name: str, form: str, end: date, accepted: str) -> dict:
    filing = Filing(co, cik, acc, doc_name, form, form, end, accepted, _fiscal)
    outcome = process_filing(filing, Known(), open_discovery=True)
    raw = filing.raw
    fresh_doc = parse_document(raw, filing.url)
    fresh_doc.set_period(end)
    fresh_xbrl_doc = open_xbrl_document(raw)

    raw_by_kind = Counter(d.kind for d in outcome.discoveries)
    raw_by_status = Counter(d.status for d in outcome.discoveries)
    excluded_reasons = Counter(outcome.xbrl.excluded if outcome.xbrl else {})
    held_reasons = Counter()
    valid_series_periods: set[tuple[str, str, str, str]] = set()
    claimed_reproducible = 0
    reopened_verified = 0
    phantom_failures: list[str] = []
    partial_count = 0

    req = PublicationRequest(run_id=f"emp_{ticker}", job="s4_reopen_audit", filing=acc, filing_currencies={acc: "USD"})
    req.register(filing.registration.payload())

    for d in outcome.discoveries:
        if d.status in ("held", "unsupported"):
            for r in (d.reasons or ["held_without_reason"]):
                held_reasons[str(r).split(":")[0]] += 1
        for reading in d.readings:
            repro_evs = []
            for ev in reading.evidence:
                payload = ev.payload()
                if payload.get("completeness") == "reproducible":
                    claimed_reproducible += 1
                    ok, why = _reopen_check(payload, fresh_doc, fresh_xbrl_doc, raw, filing.url)
                    if ok:
                        reopened_verified += 1
                        repro_evs.append(ev)
                    else:
                        phantom_failures.append(f"{ticker}:{d.label}:{payload.get('kind')}:{why}")
                else:
                    partial_count += 1
            if not repro_evs:
                held_reasons["partial_evidence"] += 1
                continue
            if reading.value is None or isinstance(reading.value, bool):
                held_reasons["missing_value"] += 1
                continue
            if not reading.fiscal_year or not reading.fiscal_period or not reading.period_end:
                held_reasons["invalid_period"] += 1
                continue
            unit_val = reading.unit or d.unit
            unit_desc = reading.unit_descriptor or d.unit_descriptor
            cur_val = reading.currency or (unit_desc.get("currency") if isinstance(unit_desc, dict) else None)
            u_ok, u_why = _is_valid_unit(unit_val, cur_val, unit_desc)
            if not u_ok:
                held_reasons[u_why] += 1
                continue
            val_dec = Decimal(str(reading.value)) if not isinstance(reading.value, int) else reading.value
            row = {
                "group_key": d.group_key, "kpi_key": d.label[:60],
                "fiscal_year": reading.fiscal_year, "fiscal_period": reading.fiscal_period,
                "period_end": reading.period_end, "value": val_dec,
                "unit": unit_val, "currency": cur_val, "validation_status": "verified",
                "group_label": d.group_key, "kpi_label": d.label,
                **({"unit_descriptor": reading.unit_descriptor} if reading.unit_descriptor else {}),
            }
            obs = Observation.from_row(row, company_id=co, definition_ref=f"def:{co}:emp:1",
                                       basis_ref=f"basis:{co}:emp:1", evidence=tuple(repro_evs))
            prob = req.problem_of(obs)
            if prob:
                held_reasons[f"print_check:{str(prob).split(':')[0][:40]}"] += 1
                continue
            valid_series_periods.add((d.group_key, d.label, reading.fiscal_year, reading.fiscal_period))

    return {
        "ticker": ticker,
        "raw_candidates": len(outcome.discoveries),
        "raw_by_kind": dict(raw_by_kind),
        "raw_by_status": dict(raw_by_status),
        "valid_financial_observations": len(valid_series_periods),
        "claimed_reproducible": claimed_reproducible,
        "reopened_verified": reopened_verified,
        "phantom_reproducible": len(phantom_failures),
        "phantom_samples": phantom_failures[:5],
        "partial_evidence": partial_count,
        "excluded_xbrl": dict(excluded_reasons),
        "held_reasons": dict(held_reasons),
    }


def test_empirical_coverage_and_actual_source_reopening():
    agg = Counter()
    all_phantoms: list[str] = []
    for row in ISSUERS:
        res = _audit_issuer(*row)
        print(f"\n[{res['ticker']}]")
        print(f"  raw_candidates={res['raw_candidates']} by_kind={res['raw_by_kind']} by_status={res['raw_by_status']}")
        print(f"  valid_financial_observations={res['valid_financial_observations']}")
        print(f"  reopening: reopened_verified={res['reopened_verified']}/{res['claimed_reproducible']} "
              f"phantom={res['phantom_reproducible']} partial={res['partial_evidence']}")
        print(f"  excluded_xbrl={res['excluded_xbrl']} held_reasons={res['held_reasons']}")
        agg["raw_candidates"] += res["raw_candidates"]
        agg["valid_financial_observations"] += res["valid_financial_observations"]
        agg["claimed_reproducible"] += res["claimed_reproducible"]
        agg["reopened_verified"] += res["reopened_verified"]
        agg["phantom_reproducible"] += res["phantom_reproducible"]
        agg["partial_evidence"] += res["partial_evidence"]
        all_phantoms.extend(res["phantom_samples"])
        assert res["valid_financial_observations"] > 0, f"{res['ticker']}: expected valid financial observations"
        assert res["phantom_reproducible"] == 0, f"{res['ticker']}: phantom reproducible evidence: {res['phantom_samples']}"
        assert res["reopened_verified"] == res["claimed_reproducible"]

    print(f"\n[AGGREGATE] {dict(agg)}")
    assert agg["reopened_verified"] == agg["claimed_reproducible"]
    assert agg["phantom_reproducible"] == 0 and not all_phantoms
