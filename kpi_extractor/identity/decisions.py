"""A resolution as the registry sections of an L5 publication request (`registry.requests` builders): the issuer
quotations it cites, the relationship it decides (or UNCERTAIN), the identity candidate that stays open, and the
provisional link that keeps the reading without asserting continuity. The backend re-checks every record.

- decided: the typed relationship citing its reopened quotations (`&q<n>` tokens), decided_by `resolver:<v>` (or the
  validated proposal's `model:<id>`), with the decision's method, rationale, conflicts, missing evidence and questions.
- anything else: an UNCERTAIN relationship (quotations kept when any were found, so re-evaluation starts from them) and
  an open `identity` candidate naming the series and its proposed predecessor; a provisional link when a metric is named.
- an entity-level change: an `identity` candidate for every measure of the entity (`entity_review`), so none continues
  as SAME or RENAMED across it unexamined."""
from __future__ import annotations

from ..registry import requests as build
from ..registry.view import RegistryView
from .resolver import DECIDED, ENTITY_CHANGES, ESTABLISHED, Resolution, measures_under_review


def quotes_of(resolution: Resolution, company_id: str, document_refs: dict[str, str], prefix: str = "q") -> list[build.Quote]:
    """The resolution's passages as quotations; a passage of a document without a registered ref is left out."""
    out = []
    for index, (purpose, passage) in enumerate(resolution.quotes, start=1):
        document_ref = document_refs.get(passage.source)
        if document_ref is None:
            continue
        locator = {k: v for k, v in passage.locator.items() if k != "block_id"} | (
            {"block_id": passage.locator["block_id"]} if "block_id" in passage.locator else {})
        out.append(build.Quote(f"{prefix}{index}", company_id, purpose, document_ref, passage.text, passage.kind, locator,
                               reopened=passage.reopened, reader="identity-statements"))
    return out


def request_sections(resolution: Resolution, company_id: str, old_series: list[tuple[str, str]],
                     new_series: list[tuple[str, str]], documents: list[dict], document_refs: dict[str, str],
                     effective_from: dict | None = None, metric_key: str | None = None, known_from: str | None = None) -> dict:
    """The registry sections for one resolution (with `source_documents` and `decision_evidence`)."""
    if resolution.outcome == ESTABLISHED:
        return {}          # the registry already carries the identity: nothing new is decided
    quotes = quotes_of(resolution, company_id, document_refs)
    tokens = [q.token for q in quotes]
    decision = {"method": resolution.method, "rationale": resolution.rationale}
    for name in ("conflicting", "missing", "questions"):
        if getattr(resolution, name):
            decision[name] = list(getattr(resolution, name))
    if resolution.also:      # other relationships stated at the same time: context, never a second label
        decision["also_stated"] = [{"type": a["type"], "quote": a["quote"]} for a in resolution.also]
    request: dict = {}
    if resolution.outcome == DECIDED and resolution.type != "UNCERTAIN":
        type_ = resolution.type
        record = build.relationship(company_id, type_, [] if type_ == "NEW" else old_series,
                                    [] if type_ == "DISCONTINUED" else new_series, tokens, effective_from=effective_from,
                                    decided_by=resolution.decided_by or build.DECIDER, decision=decision)
        if known_from:
            record["known_from"] = known_from
        request["relationships"] = [record]
    else:
        record = build.relationship(company_id, "UNCERTAIN", old_series, new_series, tokens, effective_from=effective_from,
                                    decision=decision)
        request["relationships"] = [record]
        signature = {"group_key": new_series[0][0], "kpi_key": new_series[0][1],
                     "predecessors": [{"group_key": g, "kpi_key": k} for g, k in old_series]}
        summary = {"outcome": resolution.outcome, "proposed": resolution.proposed,
                   "signals": resolution.candidate.signals if resolution.candidate else [],
                   "missing": resolution.missing, "conflicting": resolution.conflicting, "questions": resolution.questions}
        request["candidates"] = [build.candidate(company_id, "identity", signature, summary=summary, ref="c1")]
        if metric_key:
            request["series_links"] = [build.link(company_id, g, k, metric_key, "provisional", [], effective_from=effective_from)
                                       for g, k in new_series]
    return build.with_quotes(request, quotes, documents)


def entity_review(view: RegistryView, company_id: str, relationship: dict) -> list[dict]:
    """`identity` candidates for every measure of the entities an entity-level change names (cross-measure consistency):
    revenue and profit of a changed entity are decided together, never one SAME and one changed by their numbers."""
    if relationship.get("type") not in ENTITY_CHANGES:
        return []
    entities = list(relationship.get("from_entities") or []) + list(relationship.get("to_entities") or [])
    return [build.candidate(company_id, "identity", {"group_key": g, "kpi_key": k, "entity_change": relationship.get("relationship_id")},
                            summary={"reason": "entity_changed", "type": relationship["type"]})
            for g, k in measures_under_review(view, entities)]
