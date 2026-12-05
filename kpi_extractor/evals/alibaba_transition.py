"""Alibaba (BABA): one real-source basis transition through the Metric Registry and L5 (Phase 3 finalization §10,
Workstream G). It replaces the synthetic-only acceptance of the G-BABA golden case with the issuer's own documents.

The transition: during the quarter ended June 30, 2025 Alibaba combined Taobao and Tmall Group, Ele.me and Fliggy into
Alibaba China E-commerce Group and reclassified Cainiao, Amap and Digital Media and Entertainment into "All others"
(the June quarter 2025 results, 6-K 0001104659-25-085638, EX-99.1). The release prints the June 2024 quarter (fiscal
2025 Q1) again in the new structure; the June quarter 2024 results (6-K 0001104659-24-090102, EX-99.1) printed it in the
old one. Both print segment revenue and segment adjusted EBITA before an "Inter-segment elimination" line that reaches the
consolidated total (gross of inter-segment). The fiscal 2026 20-F (0001193125-26-231755) states the old six reportable
segments, that segment information is presented before inter-segment elimination, and that its annual comparatives were
reclassified.

Everything is code-read from the cached bytes (no model): figures are table cells with contract-v2 table evidence
reopened in the registered bytes; decision quotations are a text block's verbatim substring or a whole table row,
reopened at their place (identity.passages). The output holds the documents, quotations, the observations of both
printings of fiscal 2025 Q1 (and fiscal 2026 Q1 in the new structure), the printed totals, and the basis-transition
records built by discovery.transitions for the complete set and for an incomplete one (revenue missing "All others").
Identity decisions (relationships, metrics, links) are proposed rule decisions awaiting owner approval and live in the backend test that consumes this.

Run (sources under $QUOTIVA_SOURCES/1577552/<accession>/, default ~/quotiva-local/sources/alibaba):
    python -m kpi_extractor.evals.alibaba_transition --company co_fixture > tests/fixtures/alibaba/baba_june2025_realignment.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from decimal import Decimal
from functools import cached_property
from pathlib import Path

from ..discovery.transitions import Recast, complete, transition_records
from ..documents.cells import clean
from ..documents.document import Document, parse_document
from ..identity.passages import SourceText, find_verbatim, reopen, row_text
from ..readers.table_evidence import table_evidence
from ..registry.requests import stable_uuid
from ..sources.documents import SourceDocument

CIK = "1577552"
ZONE = "America/New_York"
CASE = "L-20261206-BABA-june2025-realignment"


@dataclass(frozen=True)
class Doc:
    key: str
    accession: str
    name: str
    document_type: str
    form: str
    filed: str            # EDGAR filing date (the filing index), New York day

    @property
    def url(self) -> str:
        return f"https://www.sec.gov/Archives/edgar/data/{CIK}/{self.accession.replace('-', '')}/{self.name}"


DOCS = (Doc("q1fy25", "0001104659-24-090102", "tm2421791d1_ex99-1.htm", "EX-99.1", "6-K", "2024-08-15"),
        Doc("q1fy26", "0001104659-25-085638", "tm2524743d1_ex99-1.htm", "EX-99.1", "6-K", "2025-08-29"),
        Doc("fy26_20f", "0001193125-26-231755", "baba-20260331.htm", "20-F", "20-F", "2026-05-20"))

ORIGINAL, RECAST = "pre_june2025", "from_june2025"

# Segment lines of each printing: (kpi_key, the row label as printed). Totals are read for the check, never served.
LINES = {
    ("seg_rev", ORIGINAL): [("taobao_tmall_group", "Total Taobao and Tmall Group"), ("cloud_intelligence_group", "Cloud Intelligence Group"),
                            ("aidc", "Total Alibaba International Digital Commerce Group"),
                            ("cainiao", "Cainiao Smart Logistics Network Limited"), ("local_services_group", "Local Services Group"),
                            ("digital_media_entertainment", "Digital Media and Entertainment Group"), ("all_others", "All others(3)"),
                            ("unallocated", "Unallocated"), ("intersegment_elimination", "Inter-segment elimination")],
    ("seg_eb", ORIGINAL): [("taobao_tmall_group", "Taobao and Tmall Group"), ("cloud_intelligence_group", "Cloud Intelligence Group"),
                           ("aidc", "Alibaba International Digital Commerce Group"),
                           ("cainiao", "Cainiao Smart Logistics Network Limited"), ("local_services_group", "Local Services Group"),
                           ("digital_media_entertainment", "Digital Media and Entertainment Group"), ("all_others", "All others(2)"),
                           ("unallocated", "Unallocated(3)"), ("intersegment_elimination", "Inter-segment elimination")],
    ("seg_rev", RECAST): [("china_ecommerce_group", "Total Alibaba China E-commerce Group"),
                          ("aidc_fy2026", "Total Alibaba International Digital Commerce Group"),
                          ("cloud_intelligence_group_fy2026", "Cloud Intelligence Group"), ("all_others_fy2026", "All others(4)"),
                          ("unallocated_fy2026", "Unallocated"), ("intersegment_elimination_fy2026", "Inter-segment elimination")],
    ("seg_eb", RECAST): [("china_ecommerce_group", "Alibaba China E-commerce Group"),
                         ("aidc_fy2026", "Alibaba International Digital Commerce Group"),
                         ("cloud_intelligence_group_fy2026", "Cloud Intelligence Group"), ("all_others_fy2026", "All others"),
                         ("unallocated_fy2026", "Unallocated(2)"), ("intersegment_elimination_fy2026", "Inter-segment elimination")],
}
TOTALS = {"seg_rev": "Consolidated revenue", "seg_eb": "Consolidated adjusted EBITA"}
# Which table of which document prints each group (found by its first and total rows), and its columns per period.
TABLES = {("seg_rev", ORIGINAL): ("q1fy25", "Total segment revenue"), ("seg_eb", ORIGINAL): ("q1fy25", "Total segment adjusted EBITA"),
          ("seg_rev", RECAST): ("q1fy26", "Total Alibaba China E-commerce Group"),
          ("seg_eb", RECAST): ("q1fy26", "Alibaba China E-commerce Group")}
PERIODS = {"2025-Q1": ("2025", "Q1", "2024-06-30", "2024"), "2026-Q1": ("2026", "Q1", "2025-06-30", "2025")}
PRINTINGS = {ORIGINAL: ["2025-Q1"], RECAST: ["2025-Q1", "2026-Q1"]}

# Decision quotations: (ref, document, purpose, kind, words). A text quotation is a verbatim substring of exactly one
# block; a table quotation is a whole row, found by (table holding `near`, row label) — `near` disambiguates the
# identical recast footnotes printed under the revenue and the EBITA tables.
QUOTES = [
    # The June quarter 2025 release: the change, the new structure and its recast (disclosed 2025-08-29).
    ("combination", "q1fy26", "relationship", "text",
     "we undertook a strategic combination of Taobao and Tmall Group, Ele.me and Fliggy into Alibaba China E-commerce Group."),
    ("combination_def", "q1fy26", "new_definition", "text",
     "we undertook a strategic combination of Taobao and Tmall Group, Ele.me and Fliggy into Alibaba China E-commerce Group."),
    ("reclassification", "q1fy26", "relationship", "text",
     "We simplified the financial reporting structure by reclassifying Cainiao, Amap and Digital Media and Entertainment Group "
     "(rebranded to Hujing Digital Media and Entertainment Group, “Hujing DME”) into “All others”."),
    ("new_structure", "q1fy26", "scope", "text",
     "(1) Alibaba China E-commerce Group, (2) Alibaba International Digital Commerce Group, (3) Cloud Intelligence Group and "
     "(4) All others."),
    ("recast_note_rev", "q1fy26", "basis", "table", ("(1)", "Total Alibaba China E-commerce Group")),
    ("recast_note_eb", "q1fy26", "basis", "table", ("(1)", "Consolidated adjusted EBITA")),
    ("aceg_rows", "q1fy26", "new_definition", "table", ("Total Alibaba China E-commerce Group", None)),
    ("quick_commerce_note", "q1fy26", "new_definition", "table", ("(3)", "Total Alibaba China E-commerce Group")),
    ("all_others_new", "q1fy26", "new_definition", "table", ("(4)", "Total Alibaba China E-commerce Group")),
    ("elim_rev_new", "q1fy26", "basis", "table", ("Inter-segment elimination", "Total Alibaba China E-commerce Group")),
    ("elim_eb_new", "q1fy26", "basis", "table", ("Inter-segment elimination", "Consolidated adjusted EBITA")),
    ("ebita_def_new", "q1fy26", "definition", "text",
     "Adjusted EBITA represents net income before interest and investment income, net, interest expense, other income (expense), "
     "net, income tax expenses, share of results of equity method investees, certain non-cash expenses, consisting of "
     "share-based compensation expense, amortization and impairment of intangible assets, impairment of goodwill, and others"),
    # The June quarter 2024 release: the original structure (disclosed 2024-08-15).
    ("ttg_rows", "q1fy25", "old_definition", "table", ("Total Taobao and Tmall Group", None)),
    ("ttg_eb_row", "q1fy25", "old_definition", "table", ("Taobao and Tmall Group", "Total segment adjusted EBITA")),
    ("all_others_old", "q1fy25", "old_definition", "table", ("(3)", "Total segment revenue")),
    ("lsg_eleme_amap", "q1fy25", "old_definition", "text",
     "an increase of 12% compared to RMB14,450 million in the same quarter of 2023, driven by the order growth of both Amap and Ele.me"),
    # The original segments' own rows (entity evidence public on 2024-08-15, so the entities are not dated by a later document).
    ("cainiao_row", "q1fy25", "entity", "table", ("Cainiao Smart Logistics Network Limited", "Total segment revenue")),
    ("dme_row", "q1fy25", "entity", "table", ("Digital Media and Entertainment Group", "Total segment revenue")),
    ("lsg_row", "q1fy25", "entity", "table", ("Local Services Group", "Total segment revenue")),
    ("total_segment_rev", "q1fy25", "basis", "table", ("Total segment revenue", None)),
    ("elim_rev_old", "q1fy25", "basis", "table", ("Inter-segment elimination", "Total segment revenue")),
    ("elim_eb_old", "q1fy25", "basis", "table", ("Inter-segment elimination", "Total segment adjusted EBITA")),
    ("ebita_def_old", "q1fy25", "definition", "text",
     "income, net, interest expense, other income, net, income tax expenses, share of results of equity method investees, "
     "certain non-cash expenses, consisting of share-based compensation expense, amortization and impairment of intangible "
     "assets, impairment of goodwill, and others (including provision in relation to matters outside the ordinary course of business)"),
    # The fiscal 2026 20-F, note 29 and note 5 (disclosed 2026-05-20): later corroboration only. No decision or entity cites
    # it: a record citing it would be known only from 2026-05-20 (registry.evidence_public_at), not from the 6-K.
    ("six_segments", "fy26_20f", "entity", "text",
     "Prior to the quarter ended June 30, 2025, the Company had six reportable segments, namely Taobao and Tmall Group, "
     "Alibaba International Digital Commerce Group, Cloud Intelligence Group, Cainiao Smart Logistics Network Limited, "
     "Local Services Group, and Hujing Digital Media and Entertainment Group."),
    ("annual_recast", "fy26_20f", "basis", "text",
     "Comparative figures for the years ended March 31, 2024 and 2025 were reclassified to conform to the segment presentation."),
    ("before_elimination", "fy26_20f", "basis", "text", "Segment information is presented before elimination of inter-segment transactions."),
    ("elimination_content", "fy26_20f", "basis", "text",
     "Inter-segment elimination consisted of revenue primarily from Cloud Intelligence Group and Cainiao."),
]


def sources_root() -> Path:
    return Path(os.environ.get("QUOTIVA_SOURCES") or Path.home() / "quotiva-local" / "sources" / "alibaba").expanduser()


class Source:
    def __init__(self, doc: Doc, company_id: str):
        self.doc = doc
        self.raw = (sources_root() / CIK / doc.accession / doc.name).read_bytes()
        self.registration = SourceDocument.from_bytes(
            self.raw, company_id=company_id, cik=CIK, document=doc.name, document_type=doc.document_type, url=doc.url,
            capture="download", accession=doc.accession, form=doc.form, disclosed_at=doc.filed, disclosed_precision="date",
            disclosed_basis="filing_date")
        self.text = SourceText(doc.key, self.raw, doc.url, self.registration.document_ref, doc.filed)

    @cached_property
    def parsed(self) -> Document:
        return parse_document(self.raw, self.doc.url)

    def payload(self) -> dict:
        return {**self.registration.payload(), "disclosed_zone": ZONE}

    def table_with(self, label: str, near: str | None):
        """The one table with a row labelled `label` (and, when given, a row labelled `near`)."""
        found = [t for t in self.parsed.tables.values()
                 if any(r and clean(r[0]) == label for r in t.rows)
                 and (near is None or any(r and clean(r[0]) == near for r in t.rows))]
        if not found and near is not None:   # footnotes are one-row tables right after the table they annotate
            tables = list(self.parsed.tables.values())
            anchors = [i for i, t in enumerate(tables) if any(r and clean(r[0]) == near for r in t.rows)]
            for i in anchors:
                for note in tables[i + 1:]:
                    if len(note.rows) != 1 or not re.fullmatch(r"\(\d+\)", clean(note.rows[0][0] or "")):
                        break
                    if clean(note.rows[0][0]) == label:
                        found.append(note)
        if len(found) != 1:
            raise SystemExit(f"{self.doc.key}: {len(found)} tables with row {label!r} near {near!r}")
        return found[0]


def quotation(ref: str, source: Source, purpose: str, kind: str, words, company_id: str) -> dict:
    if kind == "text":
        hits = find_verbatim(source.text, words)
        if len(hits) != 1:
            raise SystemExit(f"{ref}: the quotation is in {len(hits)} blocks")
        locator, quote = hits[0], words
    else:
        label, near = words
        table = source.table_with(label, near)
        rows = [i for i, r in enumerate(table.rows) if r and clean(r[0]) == label]
        if len(rows) != 1:
            raise SystemExit(f"{ref}: {len(rows)} rows labelled {label!r}")
        quote = row_text(table.rows[rows[0]])
        locator = {"table_id": table.id, "table_index": table.index, "row_index": rows[0], "row_label": label}
    if not reopen(source.text, locator, quote, kind):
        raise SystemExit(f"{ref}: the quotation is not read again at its place")
    return {"ref": ref, "company_id": company_id, "kind": kind, "purpose": purpose, "document_ref": source.registration.document_ref,
            "quote": quote, "locator": locator, "completeness": "reproducible",
            "verification": {"reopened": True, "reader": "identity.passages.reopen (alibaba_transition.py)"},
            "reader": "registry-quote", "reader_version": "p3-1"}


def printed_value(text: str) -> Decimal:
    negative = text.startswith("(") and text.endswith(")")
    number = Decimal(text.strip("()").replace(",", ""))
    return -number if negative else number


def column_of(table, row: int, year: str) -> int:
    """The RMB column of the period: the cell whose header levels are the fiscal quarter's calendar year and RMB."""
    structure = table.structure()
    found = [c for c in range(1, len(table.rows[row])) if table.cell(row, c) is not None
             and year in structure.cell(row, c).column_header and "RMB" in structure.cell(row, c).column_header]
    if len(found) != 1:
        raise SystemExit(f"{table.id} row {row}: {len(found)} RMB columns for {year}")
    return found[0]


def evidence_of(source: Source, table, row: int, col: int) -> dict:
    record = table_evidence(source.parsed, table.id, row, col, source.registration, source.raw).payload()
    if record["completeness"] != "reproducible":
        raise SystemExit(f"{table.id} r{row} c{col}: the cell is not reopened")
    # The currency is declared by the column's header level "RMB" over the cell (the reader's table_units knows
    # currency signs, not the ISO code; contract §8.3 needs the mark in the record): carried into unit_text from the
    # locator's own header levels, never assumed.
    if record.get("unit_text") is None:
        if "RMB" not in record["locator"]["column_header"]:
            raise SystemExit(f"{table.id} r{row} c{col}: no currency declared over the cell")
        record["unit_text"] = "RMB"
    record["source_published_zone"] = ZONE
    return record


def readings(sources: dict[str, Source], company_id: str) -> tuple[list[dict], dict]:
    observations, totals = [], {}
    for (group, structure), lines in LINES.items():
        key, anchor = TABLES[(group, structure)]
        source = sources[key]
        table = source.table_with(anchor, TOTALS[group])
        labels = [clean(r[0]) if r and r[0] else "" for r in table.rows]
        for period in PRINTINGS[structure]:
            fiscal_year, fiscal_period, period_end, calendar_year = PERIODS[period]
            members = []
            for kpi, label in lines:
                row = labels.index(label)
                col = column_of(table, row, calendar_year)
                value = printed_value(table.cell(row, col)) * 1_000_000
                members.append(value)
                observations.append({
                    "ref": f"{group}.{kpi}.{period}.{structure}", "company_id": company_id, "group_key": group, "kpi_key": kpi,
                    "fiscal_year": fiscal_year, "fiscal_period": fiscal_period, "period_end": period_end,
                    "value": str(int(value)), "unit": "currency", "currency": "CNY",
                    "definition_ref": f"def:{company_id}:{group}:{kpi}:1", "basis_ref": f"basis:{company_id}:{group}:{structure}",
                    "attributes": {"group_label": group, "kpi_label": label, "structure": structure},
                    "validity": "valid", "evidence": [evidence_of(source, table, row, col)]})
            total_row = labels.index(TOTALS[group])
            total = printed_value(table.cell(total_row, column_of(table, total_row, calendar_year))) * 1_000_000
            if sum(members) != total:
                raise SystemExit(f"{group} {structure} {period}: members add to {sum(members)}, printed {total}")
            totals[f"{group}|{structure}|{period}"] = str(int(total))
    return observations, totals


def generate(company_id: str) -> dict:
    sources = {d.key: Source(d, company_id) for d in DOCS}
    quotes = [quotation(ref, sources[key], purpose, kind, words, company_id) for ref, key, purpose, kind, words in QUOTES]
    observations, totals = readings(sources, company_id)
    known_from = "2025-08-29T04:00:00Z"        # the recast release's New York filing day (00:00 America/New_York)
    evidence = ["&combination", "&new_structure", "&recast_note_rev", "&recast_note_eb", "&elim_rev_new", "&elim_eb_new"]
    terms = {"seg_rev": {"revenue_scope": "gross_of_intersegment", "structure": "recast",
                         "segments": "Alibaba China E-commerce Group, AIDC, Cloud Intelligence Group, All others"},
             "seg_eb": {"measure_scope": "segment adjusted EBITA before inter-segment elimination", "structure": "recast",
                        "segments": "Alibaba China E-commerce Group, AIDC, Cloud Intelligence Group, All others"}}

    def recasts(drop: set[str]) -> list[Recast]:
        out = []
        for group in ("seg_rev", "seg_eb"):
            members = {o["kpi_key"]: Decimal(o["value"]) for o in observations
                       if (o["group_key"], o["attributes"]["structure"], o["fiscal_year"], o["fiscal_period"]) == (group, RECAST, "2025", "Q1")
                       and (group, o["kpi_key"]) not in drop}
            out.append(Recast(group, f"basis:{company_id}:{group}:{ORIGINAL}", f"basis:{company_id}:{group}:{RECAST}", "2025", "Q1",
                              members, Decimal(totals[f"{group}|{RECAST}|2025-Q1"]), "currency", "CNY", terms[group]))
        return out

    full, full_notes = transition_records(company_id, recasts(set()), known_from=known_from, evidence_ids=evidence,
                                          linked=[{"seg_rev", "seg_eb"}])
    # The incomplete set: the recast revenue read without "All others" (a reader that missed one row). The linked rule
    # keeps EBITA's complete set from moving the default alone.
    partial, partial_notes = transition_records(company_id, recasts({("seg_rev", "all_others_fy2026")}), known_from=known_from,
                                                evidence_ids=evidence, linked=[{"seg_rev", "seg_eb"}])
    for name, part in (("full", full), ("partial", partial)):
        for base in part["bases"]:
            base["label"] = {"seg_rev": "Segment revenue, structure from the June 2025 quarter (recast)",
                             "seg_eb": "Segment adjusted EBITA, structure from the June 2025 quarter (recast)"}[base["group_key"]]
    original_bases = [{"basis_ref": f"basis:{company_id}:{group}:{ORIGINAL}", "company_id": company_id, "group_key": group,
                       "label": label, "evidence_ids": ev, "terms": t, "effective_to": {"fiscal_year": "2025", "fiscal_period": "Q4"}}
                      for group, label, ev, t in (
                          ("seg_rev", "Segment revenue, six reportable segments and All others (original)",
                           ["&total_segment_rev", "&elim_rev_old"],
                           {"revenue_scope": "gross_of_intersegment", "structure": "original",
                            "segments": "Taobao and Tmall Group, Cloud Intelligence Group, AIDC, Cainiao, Local Services Group, "
                                        "Digital Media and Entertainment Group, All others"}),
                          ("seg_eb", "Segment adjusted EBITA, six reportable segments and All others (original)",
                           ["&elim_eb_old", "&ttg_eb_row"],
                           {"measure_scope": "segment adjusted EBITA before inter-segment elimination", "structure": "original",
                            "segments": "Taobao and Tmall Group, Cloud Intelligence Group, AIDC, Cainiao, Local Services Group, "
                                        "Digital Media and Entertainment Group, All others"}))]
    original_memberships = [{"record_id": stable_uuid(company_id, "membership", o["basis_ref"], o["kpi_key"], "2025", "Q1"),
                             "basis_ref": o["basis_ref"], "company_id": company_id, "group_key": o["group_key"], "kpi_key": o["kpi_key"],
                             "action": "member", "effective_from": {"fiscal_year": "2025", "fiscal_period": "Q1"},
                             "known_from": "2024-08-15T04:00:00Z",
                             "evidence_ids": ["&total_segment_rev"] if o["group_key"] == "seg_rev" else ["&elim_eb_old"]}
                            for o in observations if o["attributes"]["structure"] == ORIGINAL]
    return {"case": f"Alibaba June 2025 segment re-alignment, fiscal 2025 Q1 printed in both structures ({CASE})",
            "generator": "kpi_extractor/evals/alibaba_transition.py",
            "company_id": company_id,
            "source_documents": [s.payload() for s in sources.values()],
            "decision_evidence": quotes,
            "observations": observations,
            "printed_totals": totals,
            "original": {"bases": original_bases, "memberships": original_memberships},
            "recast_complete": {**full, "notes": full_notes},
            "recast_incomplete": {**partial, "notes": partial_notes},
            "complete_check": {r.group_key: complete(r)[0] for r in recasts(set())}}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--company", default="co_fixture")
    args = parser.parse_args(argv)
    json.dump(generate(args.company), sys.stdout, indent=1, ensure_ascii=False)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
