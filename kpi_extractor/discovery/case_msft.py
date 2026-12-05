"""Microsoft: multi-period supplemental backfill from non-routine disclosures (Phase 3 §10.3, P3-17/18).

Sources (public, local cache): the 8-K of 2026-09-02 (0001193125-26-380280, Items 7.01 and 9.01), whose EX-99.1 deck
"FY27 Segments and Investor Metrics" prints the FY2025 and FY2026 quarters and years "As Reported" (original product
lines) and "As Restated" (the FY27 product definitions: Azure 72,610 and 101,938 million); and the 8-K of 2026-10-28
(0001193125-26-436149, Items 8.01 and 9.01), whose EX-99.1 recasts the 2026 Form 10-K and prints Azure for FY2026, FY2025
and FY2024 (54,070 million) — FY2024's earliest verified disclosure. Both are selected by the non-routine rule (not
skipped because an earnings release exists for the quarter).

The backfill establishes Azure (recast definition) once; FY2025 and FY2026 carry both disclosures' evidence with the
September deck first (available 2026-09-02), FY2024 only the October recast (available 2026-10-28, never earlier); the
deck's quarters come from the deck alone. The original structure's lines stay on their own basis: no aggregate mixes
the two structures, and no period is computed.
"""
from __future__ import annotations

import json
from datetime import date

from ..domain.fiscal import fiscal_label
from ..registry.view import RegistryView
from ..sources.nonroutine import candidates
from .establish import Establisher, printing_quote
from .history import Disclosed, find_row, grid_readings, merge_disclosures, slide_grids, table_row_readings
from .model import Discovery, Known
from .run import Filing, cached
from .sentences import quotes_of, Statement

CIK = "789019"
FYE = "0630"


def fiscal(end: date, months: int) -> tuple[str, str]:
    return fiscal_label(end, FYE, annual=months == 12)


def filings(company_id: str) -> dict[str, Filing]:
    return {"deck": Filing(company_id, CIK, "0001193125-26-380280", "d291965dex991.htm", "8-K", "EX-99.1", None,
                           "2026-09-02T20:30:24Z", fiscal),
            "deck_cover": Filing(company_id, CIK, "0001193125-26-380280", "d291965d8k.htm", "8-K", "8-K", None,
                                 "2026-09-02T20:30:24Z", fiscal),
            "recast": Filing(company_id, CIK, "0001193125-26-436149", "msft-ex99_1.htm", "8-K", "EX-99.1", None,
                             "2026-10-28T20:11:03Z", fiscal),
            "recast_cover": Filing(company_id, CIK, "0001193125-26-436149", "msft-20261028.htm", "8-K", "8-K", None,
                                   "2026-10-28T20:11:03Z", fiscal)}


def selection(since: str = "2026-07-01", until: str = "2026-11-30") -> list:
    path = cached("discovery/submissions", "", "CIK0000789019.json") or cached("submissions", "", "CIK0000789019.json")
    from ..evals.local_paths import sources_dir
    path = path or sources_dir() / "discovery" / "submissions" / "CIK0000789019.json"
    return candidates(json.loads(path.read_text()), since, until)


def _statement(filing: Filing, words: str, purpose: str):
    from ..readers.text_evidence import block_text
    for block_id, block in filing.parsed.blocks.items():
        text = block_text(block.text)
        start = text.find(words)
        if start >= 0:
            end = text.find(".", start)
            return Statement(purpose, block_id, text[start:end + 1])
    return None


def backfill(company_id: str = "co_fixture", with_recast: bool = True) -> dict:
    """The backfill request (both disclosures, or the deck alone with `with_recast=False`) and its per-figure
    availability."""
    docs = filings(company_id)
    deck, recast = docs["deck"], docs["recast"]
    grids = slide_grids(deck.parsed)
    recast_basis, original_basis = f"basis:{company_id}:products:recast_fy27", f"basis:{company_id}:products:original"
    disclosed = []
    restated = find_row(grids, "Azure", "recast")
    deck_readings = grid_readings(deck.parsed, *restated, FYE, deck.registration, deck.raw, (deck.registration.payload(),))
    disclosed += [Disclosed(("products", "azure"), recast_basis, r) for r in deck_readings]
    if with_recast:
        recast_readings = table_row_readings(recast.parsed, "Azure", fiscal, recast.registration, recast.raw,
                                             (recast.registration.payload(),))
        disclosed += [Disclosed(("products", "azure"), recast_basis, r) for r in recast_readings]
    merged, held = merge_disclosures(disclosed)
    azure = Discovery("new_table_metric", company_id, {"source": "table", "group": "products", "section": "as restated",
                                                       "row": "azure"}, "Azure", "products", "revenue", "product",
                      deck.registration.document_ref, [m.reading for m in merged],
                      detail={"structure": "recast", "section": "As Restated"})
    original = find_row(grids, "Server products and cloud services", "original")
    server = Discovery("new_table_metric", company_id, {"source": "table", "group": "products", "section": "as reported",
                                                        "row": "server products and cloud services"},
                       "Server products and cloud services", "products", "revenue", "product", deck.registration.document_ref,
                       grid_readings(deck.parsed, *original, FYE, deck.registration, deck.raw, (deck.registration.payload(),)),
                       detail={"structure": "original", "section": "As Reported"})
    statements = [s for s in (_statement(docs["deck_cover"], "announcing a change in reportable segments", "basis"),
                              _statement(docs["recast_cover"], "is filing this Current Report on Form 8-K to recast", "continuity")
                              if with_recast else None) if s]
    quotes = []
    for statement in statements:
        cover = docs["deck_cover"] if statement.purpose == "basis" else docs["recast_cover"]
        quotes += quotes_of([statement], cover.parsed, company_id, cover.registration.document_ref, cover.raw)
    documents = [deck.registration.payload(), docs["deck_cover"].registration.payload()]
    if with_recast:
        documents += [recast.registration.payload(), docs["recast_cover"].registration.payload()]
    results = {}
    for discovery, basis, structure in ((azure, recast_basis, "recast_fy27"), (server, original_basis, "original")):
        establisher = Establisher(company_id, RegistryView(company_id), Known(),
                                  basis_of=lambda group, s, b=basis: b)
        results[structure] = establisher.establish(
            [discovery], run_id="p3-backfill-msft", job="backfill", filing=deck.accession, documents=documents,
            quotes=quotes, definition_quotes={discovery.candidate_id: printing_quote(discovery, company_id)},
            filing_currencies={deck.accession: "USD", recast.accession: "USD"}, structure=structure,
            basis_terms={"products": "FY27 product and service definitions" if structure != "original"
                         else "product and service definitions before FY27"})
    # One request: both structures, each on its own basis.
    request = _combine(results["recast_fy27"].request, results["original"].request)
    availability = {f"{o['fiscal_year']}-{o['fiscal_period']}": min(e["source_published_at"] for e in o["evidence"])
                    for o in request.get("observations", []) if o["kpi_key"].endswith("azure")}
    return {"request": request, "availability": availability, "held": held,
            "plans": results["recast_fy27"].plans + results["original"].plans,
            "problems": results["recast_fy27"].problems + results["original"].problems,
            "mappings": results["recast_fy27"].mappings + results["original"].mappings}


def _combine(first: dict, second: dict) -> dict:
    """Two establishment requests of one batch as one: the second's sections appended, documents and quotes once,
    observation refs and event numbers renumbered."""
    from ..ops.publication import operation_id
    out = json.loads(json.dumps(first))
    offset = len(out.get("observations", []))
    for observation in second.get("observations", []):
        out.setdefault("observations", []).append({**observation, "ref": f"o{int(observation['ref'][1:]) + offset}"})
    for event in second.get("events", []):
        out.setdefault("events", []).append({**event, "observation": f"o{int(event['observation'][1:]) + offset}"})
    for name in ("source_documents", "decision_evidence"):
        key = "document_ref" if name == "source_documents" else "ref"
        have = {item[key] for item in out.get(name, [])}
        out.setdefault(name, []).extend(item for item in second.get(name, []) if item[key] not in have)
    count = len(out.get("candidates", []))
    for candidate in second.get("candidates", []):
        out.setdefault("candidates", []).append({**candidate, "ref": f"c{int(candidate['ref'][1:]) + count}"})
    for state in second.get("candidate_states", []):
        out.setdefault("candidate_states", []).append({**state, "candidate": f"c{int(state['candidate'][1:]) + count}"})
    for name in ("entities", "metrics", "definitions", "bases", "series_links"):
        out.setdefault(name, []).extend(second.get(name, []))
    out["operation_id"] = operation_id("p3-backfill-msft", "backfill", "0001193125-26-380280",
                                       "|".join(sorted(f"{o['group_key']}.{o['kpi_key']}.{o['fiscal_year']}{o['fiscal_period']}"
                                                       f"/{o['basis_ref']}" for o in out.get("observations", []))))
    return out
