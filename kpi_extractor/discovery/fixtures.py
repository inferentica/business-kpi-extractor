"""Real-source L5 requests with registry sections, for the backend's integrated tests (Phase 3 Workstreams E and F).

    QUOTIVA_SOURCES=<public source cache> python -m kpi_extractor.discovery.fixtures --out tests/fixtures/discovery/registry_requests

Each file has the shape of tests/fixtures/l5_e2e/*: `description`, `company_id` (co_fixture), `run_id`, `request` (the
contract-v2 request, documents registered with the SHA-256 of the cached public bytes and their EDGAR acceptance time),
and `expect` (what the backend should find: counts, states, availability). The reader version is pinned (GITHUB_SHA) so
the files are stable across commits. Public figures only.
"""
from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from pathlib import Path

PINNED_SHA = "00000000d15c"


def _summary(request: dict) -> dict:
    states = Counter(s["state"] for s in request.get("candidate_states", []))
    return {"observations": len(request.get("observations", [])),
            "events": dict(Counter(e["reason_code"] for e in request.get("events", []))),
            "candidates": len(request.get("candidates", [])), "candidate_states": dict(sorted(states.items())),
            "metrics": sorted(m["metric_key"] for m in request.get("metrics", [])),
            "relationships": [r["type"] for r in request.get("relationships", [])],
            "documents": sorted(d["document"] for d in request.get("source_documents", []))}


def build() -> dict[str, dict]:
    os.environ["GITHUB_SHA"] = PINNED_SHA
    from ..sources.documents import reader_version
    reader_version.cache_clear()
    from . import case_googl, case_msft, case_mtch
    out = {}
    googl = case_googl.case_c()
    request = googl["result"].request
    out["case_c_googl_q2_2026.json"] = {
        "description": "Case C, autonomous discovery beside a successful refresh: Alphabet's Q2 2026 Form 10-Q "
                       "(0001652044-26-000071). Every known segment line refreshes (segments.google_cloud is published "
                       "here as the refreshed known metric, XBRL evidence); discovery establishes revenue by product "
                       "(Search & other, YouTube ads, Network, subscriptions/platforms/devices; Google advertising held as "
                       "their subtotal), revenue by geography (tagged fact joined with its table cell) and the hedging "
                       "gains (losses) rows, with the Q2 2025 comparative column as backfill; Alphabet-level activities is "
                       "held as a reconciling line. kpi_extractor/discovery/case_googl.py",
        "company_id": "co_fixture", "run_id": "p3-discovery-googl", "expect": _summary(request), "request": request}
    mtch = case_mtch.run()
    request = mtch["request"]
    out["mtch_q2_2026_establishment.json"] = {
        "description": "MTCH cold transition (Phase 3 §14.1): from the predecessor-only state of the Q1 2026 10-Q, the Q2 "
                       "2026 Form 10-Q (0000891103-26-000130) is searched without any successor template. Everyone "
                       "Everywhere is established in segments, segment_income, segment_ebitda (XBRL member joined with its "
                       "table row) and revenue_brand (Direct Revenue table row; its XBRL member kept the predecessor's name "
                       "and is held), with Q2 2026 and the recast Q2 2025 column; MERGED from E&E and MG Asia decided by "
                       "the issuer's combination statement and both definitions (Q1 and Q2 10-Qs registered); Payers and "
                       "RPP discovered and unsupported. Predecessor series named in the relationships (seg_ee, seg_mga, "
                       "...) are the pre-state's keys. kpi_extractor/discovery/case_mtch.py",
        "company_id": "co_fixture", "run_id": "p3-discovery-mtch",
        "expect": {**_summary(request), "q2_score": {k: v for k, v in mtch["q2"].items() if k != "rows"},
                   "q3_refresh_score": {k: v for k, v in mtch["q3"].items() if k != "rows"},
                   "q3_new_identities": mtch["q3_new_identities"]},
        "request": request}
    msft = case_msft.backfill()
    request = msft["request"]
    out["msft_azure_backfill.json"] = {
        "description": "Microsoft multi-period supplemental backfill (Phase 3 §10.3): Azure (FY27 definition, recast basis) "
                       "from the 2026-09-02 deck (8-K 0001193125-26-380280, EX-99.1: FY2025 72,610 and FY2026 101,938 "
                       "million, and their quarters) and the 2026-10-28 recast (8-K 0001193125-26-436149, EX-99.1: FY2024 "
                       "54,070 million, earliest verified disclosure). FY2025 and FY2026 carry both disclosures' evidence, "
                       "the deck first; FY2024 only the October record. The original structure's Server products and "
                       "cloud services stays on its own basis. kpi_extractor/discovery/case_msft.py",
        "company_id": "co_fixture", "run_id": "p3-backfill-msft",
        "expect": {**_summary(request), "availability": msft["availability"]}, "request": request}
    os.environ.pop("GITHUB_SHA", None)
    reader_version.cache_clear()
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, document in build().items():
        (out / name).write_text(json.dumps(document, indent=1, sort_keys=False, default=str) + "\n")
        print(f"{name}: {json.dumps(document['expect'])[:300]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
