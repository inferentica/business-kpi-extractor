"""Fixtures of the gated registry flow's acceptance (Quotiva V2 Phase 3 finalization §8), from public SEC bytes only.

`mtch_predecessor()` — the MTCH predecessor-only state, as an owner's manual onboarding proposal for the skill's
registry_v2.py (quotiva-co/quotiva .claude/skills/quotiva-manual-stock/scripts/registry_v2.py). It is built from the
public pre-transition structure (tests/fixtures/discovery/mtch_pre_transition.json: the Q1 2026 Form 10-Q's XBRL members,
row labels and table sections) and the Q1 2026 Form 10-Q's own bytes: entities, metrics, names, definitions, the
original basis, established links, the owner's spec lines as registry mappings (activated by the owner, V1 authority), and
the Q1 2026 observations with typed XBRL evidence reopened in those bytes. It holds NO Everyone Everywhere identity,
successor template, alias, mapping or Q2/Q3 result: the Q2 and Q3 filings are processed later by the pipeline itself.

Regenerate: UPDATE_PIPELINE_V2=1 QUOTIVA_SOURCES=<the shared source cache> pytest tests/pipeline_v2/test_fixtures.py
(the output is copied to quotiva-co/quotiva supabase/tests/contracts/pipeline-v2/)."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from kpi_extractor.discovery.model import normalized
from kpi_extractor.mappings.record import from_owner_line
from kpi_extractor.ops.publication import Observation, PublicationRequest
from kpi_extractor.owner.resolve import ONE, resolve_xbrl
from kpi_extractor.owner.sources import LineMapping, XbrlSource
from kpi_extractor.readers.text_evidence import block_sha256, block_text
from kpi_extractor.registry.requests import stable_uuid
from kpi_extractor.sources.filing_bytes import CachedSource, FilingDocument
from kpi_extractor.xbrl.evidence import xbrl_evidence

HERE = Path(__file__).resolve().parent
FIXTURES = HERE.parent / "fixtures"
OUT = FIXTURES / "pipeline_v2"
MTCH_COMPANY, MTCH_CIK, MTCH_OWNER = "co_mtch000001", "891103", "owner:pipeline-v2-mtch"
RUN_ID = "3f7c0a2e-9b1d-4c5e-8a6f-1234567890ab"
# What each group is, as the Q1 2026 Form 10-Q prints it (measure, entity kind, entity key prefix).
_GROUPS = {"segments": ("revenue", "segment"), "segment_income": ("operating_income", "segment"),
           "segment_ebitda": ("segment_profit", "segment"), "revenue_brand": ("revenue", "product"),
           "revenue_type": ("revenue", "channel")}


def mtch_q1(company_id: str = MTCH_COMPANY) -> FilingDocument:
    from kpi_extractor.discovery.case_mtch import fiscal
    return FilingDocument(CachedSource(), company_id, MTCH_CIK, "0000891103-26-000073", "mtch-20260331.htm", "10-Q", "10-Q",
                          date(2026, 3, 31), "2026-05-05T22:24:57Z", fiscal)


def _table_quote(doc: FilingDocument, ref: str, section: str, label: str, company_id: str) -> dict | None:
    """The row printing `label` under the section row `section` of a table of the document, as a reproducible quotation."""
    for position, (table_id, table) in enumerate(doc.parsed.tables.items()):
        rows = [normalized(row[0]) if row else "" for row in table.rows]
        if normalized(section) not in rows:
            continue
        start = rows.index(normalized(section))
        for index in range(start + 1, len(rows)):
            if rows[index] == normalized(label):
                return {"ref": ref, "company_id": company_id, "kind": "table", "purpose": "definition",
                        "document_ref": doc.registration.document_ref, "quote": " | ".join(table.rows[index]),
                        "locator": {"table_index": position, "table": table_id, "row_label": table.rows[index][0],
                                    "row_index": index},
                        "completeness": "reproducible", "verification": {"reopened": True, "reader": "html-table"},
                        "reader": "registry_v2", "reader_version": "1"}
    return None


def _text_quote(doc: FilingDocument, ref: str, purpose: str, words: str, company_id: str) -> dict:
    for index, block in enumerate(doc.parsed.blocks.values()):
        text = block_text(block.text)
        if text.count(words) == 1:
            return {"ref": ref, "company_id": company_id, "kind": "text", "purpose": purpose,
                    "document_ref": doc.registration.document_ref, "quote": words,
                    "locator": {"block_index": index, "block_sha256": block_sha256(block.text)},
                    "completeness": "reproducible", "verification": {"reopened": True, "reader": "text-anchor"},
                    "reader": "registry_v2", "reader_version": "1"}
    raise AssertionError(f"{words!r} is not printed once in one block")


def mtch_predecessor(company_id: str = MTCH_COMPANY) -> dict:
    pre = json.loads((FIXTURES / "discovery" / "mtch_pre_transition.json").read_text())
    doc = mtch_q1(company_id)
    facts = doc.inline_facts
    basis_quote = _text_quote(doc, "basis", "basis", "The following tables present", company_id) \
        if any("The following tables present" in block_text(b.text) for b in doc.parsed.blocks.values()) else None
    quotes, sections = [], {group: where.get("section", "") for group, where in pre["tables"].items()}
    spec_lines, entities, metrics, names, definitions, links, mappings, states = {}, {}, [], [], [], [], [], []
    bases = []
    request = PublicationRequest(run_id=RUN_ID, job="pipeline-v2:mtch-predecessor", filing=doc.accession)
    request.register(doc.registration.payload())
    for line, mapping in sorted(pre["lines"].items()):
        group, kpi = line.split(".", 1)
        labels = [name.strip() for name in pre["labels"][line].split(" | ")]
        measure, kind = _GROUPS.get(group, ("revenue", "business"))
        if kpi.endswith("_elim"):
            measure, kind = "revenue", "other"
        spec = {"report": {**mapping["report"], "sign": 1, "instant": False}, "balance": False}
        if sections.get(group):
            spec["release"] = {"kind": "table", "anchor": sections[group], "section": sections[group], "row": labels[-1],
                               "scale": 1000.0}
        spec_lines[line] = spec
        quote = next((q for label in labels if (q := _table_quote(doc, f"q_{group}_{kpi}", sections.get(group) or labels[0],
                                                                    label, company_id))), None)
        if quote is None and basis_quote is None:
            raise AssertionError(f"{line}: no printing found to cite")
        if quote is not None:
            quotes.append(quote)
        cite = [f"&{quote['ref']}"] if quote else ["&basis"]
        entity_key = f"{'brand' if group == 'revenue_brand' else kind}:{normalized(labels[0]).replace(' ', '_')}"
        entities.setdefault(entity_key, {"company_id": company_id, "entity_key": entity_key, "kind": kind,
                                         "description": labels[0], "evidence_ids": cite})
        metric_key = f"{group}.{kpi}"
        metrics.append({"company_id": company_id, "metric_key": metric_key, "entity_key": entity_key, "measure": measure,
                        "measure_type": "amount", "description": f"{labels[0]} {measure.replace('_', ' ')}", "evidence_ids": cite})
        for label in labels:
            names.append({"name_id": stable_uuid(company_id, "pipeline-v2", "name", line, label), "company_id": company_id,
                          "subject_kind": "metric", "metric_key": metric_key, "name": label, "evidence_ids": cite})
        definition_ref, basis_ref = f"def:{company_id}:{group}:{kpi}:1", f"basis:{company_id}:{group}:original"
        if basis_ref not in {b["basis_ref"] for b in bases}:
            bases.append({"basis_ref": basis_ref, "company_id": company_id, "group_key": group, "label": f"{group} (original)",
                          "terms": {"structure": "original", "revenue_scope": "external" if measure == "revenue" else measure},
                          "evidence_ids": cite})
        definitions.append({"definition_ref": definition_ref, "company_id": company_id, "group_key": group, "kpi_key": kpi,
                            "version": 1, "metric_key": metric_key, "description": f"{labels[0]}: {measure.replace('_', ' ')} as printed",
                            "terms": {"measure": measure, "entity": labels[0]}, "evidence_ids": cite})
        links.append({"link_id": stable_uuid(company_id, "pipeline-v2", "link", line), "company_id": company_id,
                      "group_key": group, "kpi_key": kpi, "metric_key": metric_key, "definition_ref": definition_ref,
                      "basis_ref": basis_ref, "status": "established", "decided_by": MTCH_OWNER, "evidence_ids": cite})
        prefixes = {concept: next((f.row["xbrl_fact"].concept.split(":")[0] for f in facts if f.concept == concept), "us-gaap")
                    for concept in mapping["report"]["concepts"]}
        records, skipped = from_owner_line(company_id, line, LineMapping.model_validate(spec), metric_key=metric_key,
                                           definition_ref=definition_ref, basis_ref=basis_ref, spec_version=1,
                                           stored_line=spec, currency="USD", prefixes=prefixes, evidence_ids=tuple(cite))
        assert not skipped, skipped
        for record in records:
            mappings.append(record.section())
            states.append({"mapping": len(mappings) - 1, "state": "active", "reason": "the owner's V1 spec line (owner Allow)"})
        # The Q1 2026 observation, read by the owner's XBRL line from the filing's own bytes.
        got = resolve_xbrl(facts, XbrlSource.model_validate(spec["report"]), doc.period_end, "quarter")
        if got.status != ONE:
            continue
        evidence = xbrl_evidence(got.fact.row["xbrl_fact"], doc.registration, doc.raw)
        value = int(got.value) if float(got.value).is_integer() else got.value
        row = {"group_key": group, "kpi_key": kpi, "group_label": group, "kpi_label": labels[0], "fiscal_year": "2026",
               "fiscal_period": "Q1", "period_end": "2026-03-31", "value": value, "unit": "currency", "currency": "USD",
               "validation_status": "verified"}
        request.publish(request.observe(Observation.from_row(row, company_id=company_id, definition_ref=definition_ref,
                                                             basis_ref=basis_ref, evidence=(evidence,))))
    built = request.build()
    if basis_quote is not None:
        quotes.append(basis_quote)
    return {
        "description": "MTCH predecessor-only state (owner onboarding through registry_v2.py): the Q1 2026 Form 10-Q's "
                       "structure and figures, before the Q2 2026 reorganization. No successor identity, template, alias, "
                       "mapping or Q2/Q3 result (tests/pipeline_v2/generate.py).",
        "company_id": company_id,
        "owner_spec": {"version": 1, "symbol": "MTCH", "sources": {"version": 1, "lines": spec_lines,
                                                                   "groups": {g: {} for g in sorted({k.split('.')[0] for k in spec_lines})}}},
        "source_documents": built.get("source_documents", []), "decision_evidence": quotes,
        "entities": list(entities.values()), "metrics": metrics, "names": names, "bases": bases, "definitions": definitions,
        "series_links": links, "source_mappings": mappings, "mapping_states": states,
        "public_keys": [{"company_id": company_id, "group_key": l["group_key"], "kpi_key": l["kpi_key"],
                         "public_group": l["group_key"], "public_line": l["kpi_key"]} for l in links],
        "observations": built["observations"], "events": built["events"],
    }


def write(name: str, payload: dict) -> Path:
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{name}.json"
    path.write_text(json.dumps(payload, indent=1, sort_keys=False, default=str) + "\n")
    return path


if __name__ == "__main__":
    print(write("mtch_predecessor", mtch_predecessor()))
