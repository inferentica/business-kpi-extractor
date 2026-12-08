"""Multi-period disclosures in the registry flow (Quotiva V2 Phase 3 finalization §9): an investor deck's grids and a
recast annual report furnished on Form 8-K print several periods of many lines at once and have no period of their own.

Both read the disclosure through the generic multi-period reader (discovery/supplemental_grid.py), which knows no issuer or
line; which line continues which series is the registry's (its established series and their labels), never this code's.
- `grid_discoveries`: every row of the disclosure's text grids (the tables a deck prints in running text) as a table-metric
  candidate, one group per grid title, the title its structure (As Reported: original; As Restated: recast), so the two
  structures never share a basis; a total line is no line. Printed tables are discovered by discovery's table readers;
- `backfill_known`: the periods a later disclosure prints for a series the registry already established, read from the
  one multi-period row printed under the series' own label: the same figure is attached to the observation already served (no event), a
  newly disclosed period is published, another figure is held. Continuity is one exact decision — SAME, decided by rule
  from the issuer's own recast statement in the filing and the row's printing, both quoted from the filing's documents;
  the backend checks every record against it. A recast continues only a recast basis. Nothing is computed or guessed."""
from __future__ import annotations

import json

from ..discovery.establish import printing_quote
from ..discovery.model import normalized
from ..discovery.sentences import quotes_of
from ..ops.control import ControlError
from ..ops.publication import operation_id, publish_payload
from ..registry.view import RegistryView


def _sentences(text: str) -> list[str]:
    import re
    return [part.strip() for part in re.split(r"(?<=[.!?])\s+", text) if part.strip()]


def _as_discovery(company_id: str, label: str, readings: list):
    """A known line's printed row as the discovery shape `printing_quote` reads (its first reproducible record)."""
    from ..discovery.model import Discovery
    return Discovery("new_table_metric", company_id, {"source": "table", "row": normalized(label)}, label,
                     readings=[*readings])



class MultiPeriod:
    """A mixin of RegistryFlow (needs `control`, `company_id`, `currency`, `job`, `fiscal_year_end`)."""

    def grid_discoveries(self, document) -> list:
        """Every row of the text grids the disclosure prints (discovery/supplemental_grid.py), as table-metric candidates:
        one group per grid title, the title its structure (as reported: original; as restated: recast); a total line is
        no line; a row whose cells the reader cannot read (no printed scale, no period) is none."""
        from ..discovery.model import Discovery, slug
        from ..discovery.supplemental_grid import readings as grid_readings, text_grids
        if not self.fiscal_year_end:
            return []
        out = []
        for grid in text_grids(document.parsed):
            group = f"table:grid_{slug(grid.title or 'untitled')}"
            for row in grid.rows:
                if normalized(row.label) in ("total", ""):
                    continue
                readings = grid_readings(document.parsed, grid, row, self.fiscal_year_end, document.registration,
                                         document.raw, (document.registration.payload(),))
                if not readings:
                    continue
                out.append(Discovery("new_table_metric", self.company_id,
                                     {"source": "grid", "group": group, "section": normalized(grid.title), "row": normalized(row.label)},
                                     row.label, group, "revenue", "", document.registration.document_ref, readings,
                                     detail={"structure": grid.structure, "section": grid.title}))
        return out

    def backfill_known(self, view: RegistryView, book, document, companions, report) -> None:
        """The periods a later disclosure prints for a series the registry already established (its table row under the
        series' own label, every dated column). Each is attached to the served observation when it prints the same figure,
        published as a newly disclosed period otherwise, and held when it prints another figure — on one continuity
        decision: SAME, decided by rule from the issuer's own recast statement in the filing and the row's printing, both
        quoted from the filing's documents (the backend checks each record against it). No statement: nothing continues."""
        from ..ops.publication import Observation, PublicationRequest
        from ..discovery.supplemental_grid import readings as grid_readings, rows_labelled, supplemental_grids
        from ..registry.requests import relationship, with_quotes
        statements = []
        for other in [document, *companions]:
            for block_id, block in other.parsed.blocks.items():
                from ..readers.text_evidence import block_text
                text = block_text(block.text)
                for sentence in _sentences(text):
                    if " recast" in f" {sentence.lower()}" and text.count(sentence) == 1:
                        from ..discovery.sentences import Statement
                        statements.append((other, Statement("continuity", block_id, sentence)))
        quotes = [q for other, st in statements
                  for q in quotes_of([st], other.parsed, self.company_id, other.registration.document_ref, other.raw) if q.reopened]
        documents = {d.registration.document_ref: d.registration.payload() for d in [document, *companions]}
        relationships, rel_quotes, pending = [], [], []
        grids = supplemental_grids(document.parsed)
        for link in view.links:
            if link.get("status") != "established":
                continue
            series = (link["group_key"], link["kpi_key"])
            metric = view.metric(link["metric_id"]) or {}
            label = (view.entity(metric.get("entity_id")) or {}).get("description") or next(iter(view.aliases(link["metric_id"])), None)
            if not label:
                continue
            # The one multi-period row printed under the series' label (none, or more than one: nothing to backfill).
            printed = rows_labelled(grids, label)
            if len(printed) != 1:
                continue
            readings = grid_readings(document.parsed, *printed[0], self.fiscal_year_end, document.registration,
                                     document.raw, (document.registration.payload(),), role="recast", fiscal=document.fiscal)
            if not readings:
                continue
            # A recast continues only the recast structure: a line of the original structure printing the same label is
            # another series (original and recast stay apart), held here.
            basis = next((b for b in view.bases if b.get("basis_ref") == link.get("basis_ref")), {})
            if (basis.get("terms") or {}).get("structure") != "recast":
                for r in readings:
                    report.held.append({"slot": f"{'.'.join(series)}.{r.fiscal_year}.{r.fiscal_period}",
                                        "reason": "structure_differs", "detail": "a recast continues only a recast basis"})
                continue
            if not quotes:
                for r in readings:
                    report.held.append({"slot": f"{'.'.join(series)}.{r.fiscal_year}.{r.fiscal_period}",
                                        "reason": "continuity_unestablished", "detail": "no issuer statement of continuity"})
                continue
            row_quote = printing_quote(_as_discovery(self.company_id, label, readings), self.company_id, purpose="continuity")
            if row_quote is None:
                continue
            earliest = min(readings, key=lambda r: r.period_end)
            rel = relationship(self.company_id, "SAME", [series], [series], [q.token for q in [*quotes, row_quote]],
                               effective_from={"fiscal_year": earliest.fiscal_year, "fiscal_period": earliest.fiscal_period},
                               decided_by="rule:issuer-recast-statement",
                               decision={"method": "deterministic", "rationale": "the issuer states it recasts the filing's "
                                         "figures, and the recast prints the series' own line under its label"},
                               context={"to": {"definition_ref": link.get("definition_ref"), "basis_ref": link.get("basis_ref")}})
            relationships.append(rel)
            rel_quotes.append(row_quote)
            pending.append((series, link, label, readings, rel["relationship_id"]))
        if not relationships:
            return
        decision = {"contract_version": 2, "actor": {"kind": "extractor", "ref": self.job}, "relationships": relationships}
        decision = with_quotes(decision, list({q.ref: q for q in [*quotes, *rel_quotes]}.values()), list(documents.values()))
        decision["operation_id"] = operation_id(self.control.run_id or "", f"{self.job}:continuity", document.accession,
                                                json.dumps(relationships, sort_keys=True, default=str))
        try:
            answer = self.control.call("publish", **publish_payload(decision))
            report.publications.append({"what": "continuity", "status": "sent",
                                        "outcome": (answer.get("result") or {}).get("outcome")})
        except ControlError as error:
            report.publications.append({"what": "continuity", "status": "refused", "reason": str(error)[:600]})
            return
        report.relationships += [{"type": r["type"], "from": r["from_series"], "to": r["to_series"]} for r in relationships]
        request = PublicationRequest(run_id=self.control.run_id or "", job=f"{self.job}:backfill", filing=document.accession,
                                     filing_currencies={document.accession: self.currency})
        sent = False
        for series, link, label, readings, rel_id in pending:
            for reading in readings:
                row = {"group_key": series[0], "kpi_key": series[1], "group_label": series[0], "kpi_label": label,
                       "fiscal_year": reading.fiscal_year, "fiscal_period": reading.fiscal_period,
                       "period_end": reading.period_end, "value": reading.value, "unit": "currency",
                       "currency": self.currency, "validation_status": "verified"}
                slot = f"{'.'.join(series)}.{reading.fiscal_year}.{reading.fiscal_period}"
                head = book.head(self.company_id, row, link["basis_ref"])
                request.register(document.registration.payload())
                if head is not None and head.get("observation_id"):
                    from ..ops.slots import same_figure
                    if not same_figure(head, row):
                        report.held.append({"slot": slot, "reason": "served_figure_differs",
                                            "detail": f"served {head.get('value')}, printed {reading.value}"})
                        continue
                    for evidence in reading.evidence:
                        request.add_evidence(head["observation_id"], evidence, {"basis": "relationship", "ref": rel_id})
                    report.attached.append({"slot": slot, "observation_id": head["observation_id"]})
                else:
                    ref = request.observe(Observation.from_row(row, company_id=self.company_id,
                                                               definition_ref=link["definition_ref"],
                                                               basis_ref=link["basis_ref"], evidence=tuple(reading.evidence)))
                    request.publish(ref, reason_code="backfill", continuity={"kind": "relationship", "ref": rel_id})
                    report.backfilled.append({"slot": slot, "value": str(reading.value)})
                sent = True
        if not sent:
            return
        try:
            built = request.build()
            answer = self.control.call("publish", **publish_payload(built))
            result = answer.get("result") or {}
            report.publications.append({"what": "backfill", "status": "sent", "outcome": result.get("outcome"),
                                        "events": len(result.get("events") or [])})
            book.record(built, answer, {})
        except Exception as error:  # noqa: BLE001 - refused here or by the backend: reported, never retried otherwise
            report.publications.append({"what": "backfill", "status": "refused", "reason": str(error)[:600]})
