"""Alphabet: discovery beside a refresh that succeeds (P3-12, Case C), and the five golden lines (Phase 3 §14.2).

Known structure: revenue and operating income by segment (Google Services, Google Cloud, Other Bets), as Alphabet's
10-Qs tag them — every known line refreshes from the Q2 2026 Form 10-Q (0001652044-26-000071). Discovery, run beside
it, finds what the known structure does not carry: revenue by product (Search & other, YouTube ads, Network,
subscriptions, platforms and devices; Google advertising held apart as their subtotal), revenue by geography, and the
hedging gains (losses) row of the segment revenue table.

The five golden lines are then checked against what the refresh and discovery read from the two 10-Qs (Q2 2026 and
Q2 2025, 0001652044-25-000062): this replays the deterministic readers offline over the public bytes; it is not a live
evaluation and calls no model.
"""
from __future__ import annotations

from datetime import date

from ..domain.fiscal import fiscal_label
from ..registry.view import RegistryView
from .establish import Establisher, printing_quote
from .model import Known, Reading, normalized
from .run import Filing, process_filing

CIK = "1652044"
R = "RevenueFromContractWithCustomerExcludingAssessedTax"
SEGMENTS = (("google_services", "GoogleServicesMember", "Google Services"), ("google_cloud", "GoogleCloudMember", "Google Cloud"),
            ("other_bets", "AllOtherSegmentsMember", "Other Bets"))
GOLDEN = (  # evals/golden.json, GOOGL: (period end, label pattern words, value)
    ("2026-06-30", "youtube ads", 11055000000), ("2026-06-30", "google cloud", 24768000000),
    ("2026-06-30", "search", 63271000000), ("2025-06-30", "subscriptions platforms and devices", 11203000000),
    ("2025-06-30", "hedging gains losses", -112000000))


def fiscal(end: date, months: int) -> tuple[str, str]:
    return fiscal_label(end, "1231", annual=months == 12)


def known() -> Known:
    lines, labels = {}, {}
    for group, concept in (("segments", R), ("segment_income", "OperatingIncomeLoss")):
        for key, member, label in SEGMENTS:
            lines[f"{group}.{key}"] = {"report": {"kind": "xbrl", "concepts": [concept],
                                                  "members": {"StatementBusinessSegmentsAxis": member},
                                                  "ignore": ["OperatingSegmentsMember"]}}
            labels[f"{group}.{key}"] = label
    return Known.from_sources(lines, labels)


def filings(company_id: str) -> dict[str, Filing]:
    return {"q2_2026": Filing(company_id, CIK, "0001652044-26-000071", "goog-20260630.htm", "10-Q", "10-Q", date(2026, 6, 30),
                              "2026-07-23T01:15:54Z", fiscal),
            "q2_2025": Filing(company_id, CIK, "0001652044-25-000062", "goog-20250630.htm", "10-Q", "10-Q", date(2025, 6, 30),
                              "2025-07-23T23:44:01Z", fiscal)}


def case_c(company_id: str = "co_fixture") -> dict:
    """Refresh and discovery over the Q2 2026 10-Q, and the request establishing what was found (with the refreshed
    known line published beside it)."""
    base = known()
    filing = filings(company_id)["q2_2026"]
    outcome = process_filing(filing, base)
    definition_quotes = {d.candidate_id: q for d in outcome.discoveries if (q := printing_quote(d, company_id))}
    # The XBRL members' printing: the joined table row of the same line, or none (then the candidate is held).
    refreshed = []
    cloud = outcome.xbrl.carried.get(("segments", "google_cloud"))
    if cloud is not None:
        evidence, documents = filing.fact_evidence(cloud)
        refreshed.append(("segments", "google_cloud", "Google Cloud",
                          Reading("2026", "Q2", "2026-06-30", int(cloud.value), evidence, documents, "current",
                                  filing.disclosed_at)))
    result = Establisher(company_id, RegistryView(company_id), base).establish(
        outcome.discoveries, run_id="p3-discovery-googl", job="discover", filing=filing.accession,
        documents=[filing.registration.payload()], definition_quotes=definition_quotes,
        filing_currencies={filing.accession: "USD"}, refreshed=refreshed)
    return {"outcome": outcome, "result": result, "known": base}


def golden(company_id: str = "co_fixture") -> list[dict]:
    """Each golden line: what the offline replay reads (refresh or discovery) for its period."""
    base, docs, read = known(), filings(company_id), []
    for filing in docs.values():
        outcome = process_filing(filing, base, sentences=False)
        for (group, kpi), value in outcome.refreshed.items():
            line = base.line(group, kpi)
            read.append((filing.period_end.isoformat(), normalized(line.labels[0]), value, f"refresh {group}.{kpi}"))
        for d in outcome.discoveries:
            for r in d.readings:
                read.append((r.period_end, normalized(d.label), r.value, f"{d.kind} {d.group_key[:40]} ({d.status})"))
    out = []
    for end, words, value in GOLDEN:
        hits = [(v, how) for e, label, v, how in read if e == end and all(word in label for word in words.split())]
        out.append({"period_end": end, "label": words, "expected": value,
                    "found": sorted({str(v) for v, _ in hits}), "how": sorted({how for _, how in hits})[:3],
                    "outcome": "verified" if any(v == value for v, _ in hits) else "wrong" if hits else "missing"})
    return out
