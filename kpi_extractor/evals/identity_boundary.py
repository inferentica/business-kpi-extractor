"""The real registry request for a model-assisted identity decision, for the local publication boundary (closure
acceptance, owner 2026-12-06, requirement C).

Validation v2's layer C is the validator's own pre-publication check; whether the registry accepts a decision is decided
only by the backend's publication boundary. For each model-accepted decision the evaluation builds the request the
extractor would send (`identity.decisions.request_sections`, the same path as a deterministic decision, with the
question's documents registered as `source_documents`, plus the subject's entities, metrics, definitions, bases and
relationship context), and the backend's local test `supabase/tests/database/l5/model_assisted_boundary_test.ts`
publishes it through `publication.publish` on a disposable local database.

Scope note: the issuer CIK, source bytes, SHA-256 hashes, disclosure dates, verbatim quotations, subject kind,
financial measure, definitions, bases and relationship semantics come from the actual evaluation case; the test
`company_id` and slug-derived series/entity keys are evaluation-harness identities because holdout issuers are outside
Quotiva's production company registry. Nothing here sends anything; no production system is involved.

    python -m kpi_extractor.evals.identity_boundary --synthetic    # the committed contract fixture (SYNTHETIC)
    python -m kpi_extractor.evals.identity_boundary --run result.json --out requests.json   # an evaluation's decisions
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys

from ..identity.decisions import request_sections
from ..identity.passages import SourceText
from ..identity.resolver import DECIDED, ENTITY_CHANGES, Question, Resolution
from ..identity.statements import Line, with_document_aliases
from ..registry import requests as build
from ..sources.documents import SourceDocument

_CROCKFORD = "0123456789abcdefghjkmnpqrstvwxyz"
GROUP_BY_MEASURE = {
    "revenue": "segments",
    "operating_income": "segment_income",
    "assets": "segment_assets",
    "users": "kpi_operating",
}
MEASURE_TYPE_BY_MEASURE = {
    "revenue": "amount",
    "operating_income": "amount",
    "assets": "amount",
    "cost_expense": "amount",
    "financial_position": "amount",
    "users": "count",
}


def company_id_of(cik: str) -> str:
    """A stable registry company id (`co_` and ten Crockford base-32 characters) for an evaluation's CIK."""
    number = int(hashlib.sha256(f"identity-eval:cik:{cik}".encode()).hexdigest(), 16)
    return "co_" + "".join(_CROCKFORD[(number >> (5 * i)) & 31] for i in range(10))


def entity_id_of(company_id: str, entity_key: str) -> str:
    """Matches PostgreSQL `registry.entity_id_of(p_company, p_key)`."""
    return "ent_" + hashlib.sha256(f"{company_id}|entity|{entity_key}".encode()).hexdigest()[:32]


def slug(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:60] or "line"


def _labels(line) -> list[str]:
    return [part[0] for part in (line.parts or ([(n,) for n in line.names[:1]])) if part and part[0]]


def _group_of(measure: str | None) -> str:
    return GROUP_BY_MEASURE.get(measure or "", "segments")


def _measure_type_of(measure: str | None) -> str:
    return MEASURE_TYPE_BY_MEASURE.get(measure or "", "unclassified")


def _series(line, group: str) -> list[tuple[str, str]]:
    return [(group, slug(label)) for label in _labels(line)]


def _evidence_for_label(label: str, side_items: list[dict], all_items: list[dict], sources: dict[str, SourceText],
                        ref_to_source: dict[str, str], fallback: list[str]) -> list[str]:
    """Select decision_evidence tokens that specifically name `label` (preserving independent entity evidence)."""
    if not side_items:
        return fallback
    line = Line.of(label)
    for pool in (side_items, all_items):
        matched: list[str] = []
        for item in pool:
            src = sources.get(ref_to_source.get(item.get("document_ref", ""), ""))
            target = with_document_aliases(src, line) if src is not None else line
            if target.found_in(item.get("quote", "")):
                matched.append(f"&{item['ref']}")
        if matched:
            return matched
    return fallback


def registry_request(case_id: str, resolution: Resolution, question: Question, cik: str, *,
                     entity_kinds: dict[str, str] | None = None) -> dict:
    """The publication request a model-accepted decision makes: its documents, quotations, entities, metrics,
    definitions, bases, context and relationship."""
    company_id = company_id_of(cik)
    group = _group_of(question.measure)
    subject_kind = question.subject_kind or "metric"
    old_labels, new_labels = _labels(question.old), _labels(question.new)
    old_series, new_series = _series(question.old, group), _series(question.new, group)
    documents, refs = [], {}
    for key, source in question.sources.items():
        accession, _, name = key.partition("/")
        registration = SourceDocument.from_bytes(
            source.raw, company_id=company_id, cik=str(cik), document=name or key, document_type="filing_document",
            url=f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{name}", capture="download",
            accession=accession or None, form=(source.meta or {}).get("form"), disclosed_at=source.disclosed_at,
            disclosed_precision="date" if source.disclosed_at else "unknown",
            disclosed_basis="filing_date" if source.disclosed_at else "unknown")
        documents.append(registration.payload())
        refs[key] = registration.document_ref

    sections = request_sections(resolution, company_id, old_series, new_series, documents, refs,
                                effective_from=question.period)
    evidence = sections.get("decision_evidence") or []
    by_purpose: dict[str, list[dict]] = {}
    for q in evidence:
        by_purpose.setdefault(q["purpose"], []).append(q)
    tokens_of = lambda *purposes: [f"&{q['ref']}" for p in purposes for q in by_purpose.get(p, ())]  # noqa: E731
    old_q = tokens_of("old_definition")
    new_q = tokens_of("new_definition")
    rel_q = tokens_of("relationship", "continuity")
    all_q = [f"&{q['ref']}" for q in evidence]

    entity_kind = "business_unit" if subject_kind == "entity" else "segment"
    ref_to_source = {dref: key for key, dref in refs.items()}
    old_items = by_purpose.get("old_definition", [])
    new_items = by_purpose.get("new_definition", [])
    entities_by_key: dict[str, dict] = {}
    if all_q:
        for label in old_labels:
            ekey = slug(label)
            ekind = (entity_kinds or {}).get(ekey, entity_kind)
            eq = _evidence_for_label(label, old_items, evidence, question.sources, ref_to_source, old_q or rel_q or all_q)
            entities_by_key.setdefault(ekey, build.entity(company_id, ekey, ekind, eq, description=label))
        for label in new_labels:
            ekey = slug(label)
            ekind = (entity_kinds or {}).get(ekey, entity_kind)
            eq = _evidence_for_label(label, new_items, evidence, question.sources, ref_to_source, new_q or rel_q or all_q)
            entities_by_key.setdefault(ekey, build.entity(company_id, ekey, ekind, eq, description=label))
    if entities_by_key:
        sections["entities"] = list(entities_by_key.values())

    rel = (sections.get("relationships") or [None])[0]
    if rel is not None:
        decision = dict(rel.get("decision") or {})
        decision["subject"] = {"kind": subject_kind, "measure": question.measure, "group_key": group,
                               "old_labels": old_labels, "new_labels": new_labels}
        decision["boundary_scope"] = "evaluation_harness_synthetic_company_and_keys"
        rel["decision"] = decision
        if subject_kind == "entity":
            rel["from_series"], rel["to_series"] = [], []
            if rel["type"] != "NEW":
                rel["from_entities"] = [entity_id_of(company_id, slug(label)) for label in old_labels]
            if rel["type"] != "DISCONTINUED":
                rel["to_entities"] = [entity_id_of(company_id, slug(label)) for label in new_labels]
            rel["context"] = {"measure": question.measure, "subject_kind": "entity", "cutoff": question.cutoff}
        else:
            measure = question.measure or "unspecified"
            mtype = _measure_type_of(question.measure)
            metrics_by_key: dict[str, dict] = {}
            if all_q:
                for label in old_labels:
                    ekey = slug(label)
                    mkey = f"{ekey}_{slug(measure)}"
                    metrics_by_key.setdefault(mkey, build.metric(company_id, mkey, ekey, measure, mtype,
                                                                 old_q or rel_q or all_q, description=f"{label} ({measure})"))
                for label in new_labels:
                    ekey = slug(label)
                    mkey = f"{ekey}_{slug(measure)}"
                    metrics_by_key.setdefault(mkey, build.metric(company_id, mkey, ekey, measure, mtype,
                                                                 new_q or rel_q or all_q, description=f"{label} ({measure})"))
            if metrics_by_key:
                sections["metrics"] = list(metrics_by_key.values())

            definitions, bases = [], []
            old_def_ref = new_def_ref = old_basis_ref = new_basis_ref = None
            if old_q and old_series:
                g, k = old_series[0]
                old_def_ref = f"def:{company_id}:{g}:{k}:1"
                definitions.append({
                    "definition_ref": old_def_ref, "company_id": company_id, "group_key": g, "kpi_key": k,
                    "version": 1, "metric_key": f"{k}_{slug(measure)}",
                    "description": by_purpose["old_definition"][0]["quote"][:500],
                    "terms": {"measure": question.measure, "subject_kind": subject_kind, "label": old_labels[0]},
                    "evidence_ids": old_q,
                })
            if new_q and new_series:
                g, k = new_series[0]
                ver = 2 if (old_def_ref and old_series and old_series[0] == new_series[0]) else 1
                new_def_ref = f"def:{company_id}:{g}:{k}:{ver}"
                item = {
                    "definition_ref": new_def_ref, "company_id": company_id, "group_key": g, "kpi_key": k,
                    "version": ver, "metric_key": f"{k}_{slug(measure)}",
                    "description": by_purpose["new_definition"][0]["quote"][:500],
                    "terms": {"measure": question.measure, "subject_kind": subject_kind, "label": new_labels[0]},
                    "evidence_ids": new_q,
                }
                if question.period:
                    item["effective_from"] = question.period
                definitions.append(item)
            if old_q or rel_q:
                old_basis_ref = f"basis:{company_id}:{group}:1"
                bases.append({
                    "basis_ref": old_basis_ref, "company_id": company_id, "group_key": group, "label": "original",
                    "terms": {"measure": question.measure, "structure": "original"},
                    "evidence_ids": old_q or rel_q,
                })
            if resolution.type in ENTITY_CHANGES and (new_q or rel_q):
                new_basis_ref = f"basis:{company_id}:{group}:2"
                item = {
                    "basis_ref": new_basis_ref, "company_id": company_id, "group_key": group, "label": "recast",
                    "terms": {"measure": question.measure, "structure": "recast"},
                    "evidence_ids": new_q or rel_q,
                }
                if question.period:
                    item["effective_from"] = question.period
                bases.append(item)
            if definitions:
                sections["definitions"] = definitions
            if bases:
                sections["bases"] = bases
            from_ctx = {k: v for k, v in (("definition_ref", old_def_ref), ("basis_ref", old_basis_ref)) if v}
            to_ctx = {k: v for k, v in (("definition_ref", new_def_ref), ("basis_ref", new_basis_ref or old_basis_ref)) if v}
            rel["context"] = {"from": from_ctx, "to": to_ctx, "measure": question.measure,
                              "subject_kind": subject_kind, "cutoff": question.cutoff}

    return {"contract_version": 2, "operation_id": f"model-boundary:{case_id}",
            "actor": {"kind": "extractor", "ref": "identity-model-eval"}, **sections}


def reconcile_company_entity_kinds(cases: list, inputs: dict | None = None) -> None:
    """Keep `entity.kind` consistent when the same company publishes both `entity` and `metric` subjects touching
    the same entity_key (a reported metric entity is always established as `segment` across sibling requests)."""
    metric_entities: set[tuple[str, str]] = set()
    for case in (inputs or {}).get("cases") or []:
        if case.get("subject_kind") != "metric":
            continue
        cik = str(case.get("company_id") or "").removeprefix("cik:") or str(case.get("cik") or "")
        if not cik:
            continue
        cid = company_id_of(cik)
        for field in ("old_label", "new_label"):
            for piece in re.split(r"\s*(?:/|;)\s*", case.get(field) or ""):
                if piece.strip():
                    metric_entities.add((cid, slug(piece.strip())))
    for item in cases:
        req = item.get("registry_request") if isinstance(item, dict) else getattr(item, "registry_request", None)
        if not isinstance(req, dict):
            continue
        for ent in req.get("entities") or []:
            if ent.get("kind") == "segment":
                metric_entities.add((ent.get("company_id", ""), ent.get("entity_key", "")))
    for item in cases:
        req = item.get("registry_request") if isinstance(item, dict) else getattr(item, "registry_request", None)
        if not isinstance(req, dict):
            continue
        for ent in req.get("entities") or []:
            if (ent.get("company_id", ""), ent.get("entity_key", "")) in metric_entities:
                ent["kind"] = "segment"
    # Deduplicate colliding same-company basis_ref / definition_ref / relationship_id keys across sibling requests.
    import uuid
    seen_basis: set[str] = set()
    seen_def: set[str] = set()
    seen_rel: set[str] = set()
    for item in cases:
        req = item.get("registry_request") if isinstance(item, dict) else getattr(item, "registry_request", None)
        if not isinstance(req, dict):
            continue
        b_map, d_map = {}, {}
        for b in req.get("bases") or []:
            ref = b.get("basis_ref") or ""
            if ref in seen_basis:
                prefix, _, _ = ref.rpartition(":")
                n = 1
                while f"{prefix}:{n}" in seen_basis:
                    n += 1
                new_ref = f"{prefix}:{n}"
                b_map[ref] = new_ref
                b["basis_ref"] = new_ref
                ref = new_ref
            if ref:
                seen_basis.add(ref)
        for d in req.get("definitions") or []:
            ref = d.get("definition_ref") or ""
            if ref in seen_def:
                prefix, _, _ = ref.rpartition(":")
                n = 1
                while f"{prefix}:{n}" in seen_def:
                    n += 1
                new_ref = f"{prefix}:{n}"
                d_map[ref] = new_ref
                d["definition_ref"] = new_ref
                d["version"] = n
                ref = new_ref
            if ref:
                seen_def.add(ref)
        for rel in req.get("relationships") or []:
            rid = rel.get("relationship_id") or ""
            if rid and rid in seen_rel:
                rid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"quotiva:rel:{rid}:{req.get('operation_id', '')}"))
                rel["relationship_id"] = rid
            if rid:
                seen_rel.add(rid)
            if b_map or d_map:
                ctx = rel.get("context")
                if isinstance(ctx, dict):
                    for side in ("from", "to"):
                        sc = ctx.get(side)
                        if isinstance(sc, dict):
                            if sc.get("basis_ref") in b_map:
                                sc["basis_ref"] = b_map[sc["basis_ref"]]
                            if sc.get("definition_ref") in d_map:
                                sc["definition_ref"] = d_map[sc["definition_ref"]]


def requests_of_run(result: dict) -> list[dict]:
    """The stored requests of an evaluation run's model-accepted decisions."""
    reconcile_company_entity_kinds(result.get("cases") or [])
    return [{"case": c["id"], "type": c["final"], "request": c["registry_request"]}
            for c in result["cases"] if c.get("registry_request") and c.get("final_by") == "model_assisted"]


def synthetic_cases() -> list[dict]:
    """SYNTHETIC model-accepted decisions (validation v2 with a scripted verifier), for the committed contract fixture:
    one metric-level REDEFINED (with metric, definitions, bases and context) and one entity-level RECLASSIFIED."""
    from ..identity.proposals import parse_proposal
    from ..identity.statements import Line
    from ..identity.validation import VerifierAnswer, validate_v2

    def doc(key: str, day: str, role: str, *paragraphs: str) -> SourceText:
        body = "".join(f"<p>{p}</p>" for p in paragraphs)
        return SourceText(key, f"<html><body>{body}</body></html>".encode(), f"https://example.test/{key}", disclosed_at=day,
                          meta={"company_id": "co_fixture", "role": role, "form": "10-Q"})

    old_def = "The Widgets segment includes our widget hardware and repair services."
    new_def = "The Widgets segment includes our widget hardware, repair services and Gadgets accessories."
    folded = "Beginning this quarter, the Gadgets accessories business was folded into Widgets."
    old = doc("0000000000-25-000101/w-20250331.htm", "2025-05-01", "old", old_def)
    new = doc("0000000000-26-000102/w-20260331.htm", "2026-05-01", "new", folded, new_def)
    new = SourceText(new.key, new.raw, new.url, disclosed_at=new.disclosed_at, meta=new.meta,
                     reporting_period={"fiscal_year": "2026", "fiscal_period": "Q1"}, fiscal_year_end="1231")
    q_metric = Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {s.key: s for s in (old, new)},
                        (new.key,), (old.key,), measure="revenue", subject_kind="metric",
                        period={"fiscal_year": "2026", "fiscal_period": "Q1"}, cutoff="2026-06-30", fiscal_year_end="1231")
    p_metric = parse_proposal({"proposal_id": "synthetic-boundary-1", "provenance": "synthetic", "type": "REDEFINED",
                               "quotations": [{"document": new.key, "text": folded, "purpose": "relationship"},
                                              {"document": old.key, "text": old_def, "purpose": "old_definition"},
                                              {"document": new.key, "text": new_def, "purpose": "new_definition"}]})

    class Yes:
        def __init__(self, span: str):
            self.span = span

        def verify(self, request):
            return VerifierAnswer("yes", request.passages[0].id, self.span, requirement=request.requirement)

    res_m, _ = validate_v2(p_metric, q_metric, Yes(folded))
    assert res_m.outcome == DECIDED, res_m.rationale

    move_stmt = "Gadgets accessories was previously included in Legacy Tools and is now reported within Widgets."
    move_new = "Gadgets accessories comprises consumer add-ons reported within Widgets."
    move_doc = doc("0000000000-26-000103/w-20260630.htm", "2026-08-01", "both", move_stmt, move_new)
    move_doc = SourceText(move_doc.key, move_doc.raw, move_doc.url, disclosed_at=move_doc.disclosed_at,
                          meta={**(move_doc.meta or {}), "section_period": {"fiscal_year": "2026", "fiscal_period": "Q2"}},
                          reporting_period={"fiscal_year": "2026", "fiscal_period": "Q2"}, fiscal_year_end="1231")
    q_entity = Question("co_fixture", Line.of("Gadgets accessories"), Line.of("Gadgets accessories"), [],
                        {move_doc.key: move_doc}, (move_doc.key,), (move_doc.key,), measure="revenue",
                        subject_kind="entity", period={"fiscal_year": "2026", "fiscal_period": "Q2"}, cutoff="2026-09-30")
    p_entity = parse_proposal({"proposal_id": "synthetic-boundary-2", "provenance": "synthetic", "type": "RECLASSIFIED",
                               "quotations": [{"document": move_doc.key, "text": move_stmt, "purpose": "relationship"},
                                              {"document": move_doc.key, "text": move_new, "purpose": "new_definition"}]})
    res_e, _ = validate_v2(p_entity, q_entity)
    assert res_e.outcome == DECIDED, res_e.rationale

    return [
        {"case": "synthetic-redefined", "type": res_m.type,
         "request": registry_request("synthetic-redefined", res_m, q_metric, "9999999")},
        {"case": "synthetic-reclassified-entity", "type": res_e.type,
         "request": registry_request("synthetic-reclassified-entity", res_e, q_entity, "9999998")},
    ]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--synthetic", action="store_true")
    group.add_argument("--run", help="an evaluation result (identity_model_eval --out)")
    parser.add_argument("--out", help="write here instead of stdout")
    args = parser.parse_args(argv)
    cases = synthetic_cases() if args.synthetic else requests_of_run(json.loads(open(args.run, encoding="utf-8").read()))
    text = json.dumps({"cases": cases}, indent=1, ensure_ascii=False) + "\n"
    (open(args.out, "w", encoding="utf-8").write(text) if args.out else sys.stdout.write(text))


if __name__ == "__main__":
    main()
