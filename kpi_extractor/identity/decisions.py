"""A resolution as the registry sections of an L5 publication request (`registry.requests` builders): the issuer
quotations it cites, the relationship it decides (or UNCERTAIN), the identity candidate that stays open, and the
provisional link that keeps the reading without asserting continuity. The backend re-checks every record.

- decided: the typed relationship citing its reopened quotations (`&q<n>` tokens), decided_by `resolver:<v>` (or the
  validated proposal's `model:<id>`), with the decision's method, rationale, conflicts, missing evidence and questions.
- anything else: an UNCERTAIN relationship (quotations kept when any were found, so re-evaluation starts from them) and
  an open `identity` candidate naming the series and its proposed predecessor; a provisional link when a metric is named.
- an entity-level change: an `identity` candidate for every measure of the entity (`entity_review`), so none continues
  as SAME or RENAMED across it unexamined.
- the transition's other subjects (owner ruling 2026-12-05): a business moved between sibling lines is an entity-level
  RECLASSIFIED (`from_entities`: the lines it left, `to_entities`: the lines it joined; the moved business is named in
  `decision.subject` and is not itself put under review, so a metric reported on its own for it may stay SAME on its own
  evidence), and each other line it left or joined is REDEFINED. Each record cites its own quotations. A subject is
  recorded only when the caller maps its name to established entities or series (`subject_refs`); otherwise it stays
  context in the decision (`decision.subjects`). One transition is never forced into one type."""
from __future__ import annotations

from ..registry import requests as build
from ..registry.view import RegistryView
from .resolver import DECIDED, ENTITY_CHANGES, ESTABLISHED, Resolution, SubjectRelationship, measures_under_review
from .statements import Line, core


def quotes_of(resolution: Resolution, company_id: str, document_refs: dict[str, str], prefix: str = "q") -> list[build.Quote]:
    """The resolution's passages as quotations; a passage of a document without a registered ref is left out."""
    return _quotes(resolution.quotes, company_id, document_refs, prefix)


def _quotes(passages, company_id: str, document_refs: dict[str, str], prefix: str, start: int = 1) -> list[build.Quote]:
    out = []
    for index, (purpose, passage) in enumerate(passages, start=start):
        document_ref = document_refs.get(passage.source)
        if document_ref is None:
            continue
        locator = {k: v for k, v in passage.locator.items() if k != "block_id"} | (
            {"block_id": passage.locator["block_id"]} if "block_id" in passage.locator else {})
        out.append(build.Quote(f"{prefix}{index}", company_id, purpose, document_ref, passage.text, passage.kind, locator,
                               reopened=passage.reopened, reader="identity-statements"))
    return out


def _ref(name: str, subject_refs: dict[str, dict]) -> dict | None:
    """The caller's record for a subject named as printed: the same name, or a known name the printed one contains."""
    for known, ref in subject_refs.items():
        if core(known) == core(name) or Line.of(known).found_in(name):
            return ref
    return None


def subject_sections(resolution: Resolution, company_id: str, document_refs: dict[str, str],
                     subject_refs: dict[str, dict], effective_from: dict | None = None, known_from: str | None = None,
                     start: int = 1) -> tuple[list[dict], list[build.Quote], list[dict]]:
    """The relationships of the transition's other subjects the caller can name (`subject_refs`: a printed name ->
    {"entity_id": ..., "series": [(group, kpi), ...]}), their quotations (tokens numbered from `start`), and the subjects
    left as context."""
    records, quotes, context = [], [], []
    for subject in resolution.subjects:
        own = _quotes(subject.quotes, company_id, document_refs, "q", start + len(quotes))
        if not {q.purpose for q in own} >= {"relationship", "old_definition", "new_definition"}:
            context.append(_context(subject))
            continue
        tokens = [q.token for q in own]
        decision = {"method": resolution.method, "rationale": subject.rationale,
                    "subject": {"kind": subject.kind, "name": subject.subject}}
        if subject.kind == "entity":
            from_ids = [r["entity_id"] for n in subject.from_lines if (r := _ref(n, subject_refs)) and r.get("entity_id")]
            to_ids = [r["entity_id"] for n in subject.to_lines if (r := _ref(n, subject_refs)) and r.get("entity_id")]
            if not (from_ids or to_ids):
                context.append(_context(subject))
                continue
            if (moved := _ref(subject.subject, subject_refs)) and moved.get("entity_id"):
                decision["subject"]["entity_id"] = moved["entity_id"]
            record = build.relationship(company_id, subject.type, [], [], tokens, effective_from=effective_from,
                                        decided_by=resolution.decided_by or build.DECIDER, decision=decision,
                                        from_entities=from_ids, to_entities=to_ids)
        else:
            series = [tuple(s) for s in ((_ref(subject.subject, subject_refs) or {}).get("series") or [])]
            if not series:
                context.append(_context(subject))
                continue
            record = build.relationship(company_id, subject.type, series, series, tokens, effective_from=effective_from,
                                        decided_by=resolution.decided_by or build.DECIDER, decision=decision)
        if known_from:
            record["known_from"] = known_from
        records.append(record)
        quotes.extend(own)
    return records, quotes, context


def _context(subject: SubjectRelationship) -> dict:
    return {"subject": subject.subject, "kind": subject.kind, "type": subject.type, "from": list(subject.from_lines),
            "to": list(subject.to_lines), "quote": subject.quotes[0][1].text[:300] if subject.quotes else ""}


def request_sections(resolution: Resolution, company_id: str, old_series: list[tuple[str, str]],
                     new_series: list[tuple[str, str]], documents: list[dict], document_refs: dict[str, str],
                     effective_from: dict | None = None, metric_key: str | None = None, known_from: str | None = None,
                     subject_refs: dict[str, dict] | None = None, context: dict | None = None,
                     analytical_placement: dict | None = None) -> dict:
    """The registry sections for one resolution (with `source_documents` and `decision_evidence`): the question's own
    relationship first, then the relationships of the transition's other subjects the caller names (`subject_refs`)."""
    if resolution.outcome == ESTABLISHED:
        return {}          # the registry already carries the identity: nothing new is decided
    quotes = quotes_of(resolution, company_id, document_refs)
    tokens = [q.token for q in quotes]
    others, other_quotes, other_context = subject_sections(resolution, company_id, document_refs, subject_refs or {},
                                                           effective_from, known_from, start=len(resolution.quotes) + 1)
    decision = {"method": resolution.method, "rationale": resolution.rationale}
    if resolution.subject:
        decision["subject"] = dict(resolution.subject)
    if other_context:
        decision["subjects"] = other_context
    if analytical_placement:
        decision["analytical_placement"] = dict(analytical_placement)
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
                                    decided_by=resolution.decided_by or build.DECIDER, decision=decision,
                                    context=context)
        if known_from:
            record["known_from"] = known_from
        request["relationships"] = [record] + others
    else:
        record = build.relationship(company_id, "UNCERTAIN", old_series, new_series, tokens, effective_from=effective_from,
                                    decision=decision, context=context)
        request["relationships"] = [record] + others
        signature = {"group_key": new_series[0][0], "kpi_key": new_series[0][1],
                     "predecessors": [{"group_key": g, "kpi_key": k} for g, k in old_series]}
        summary = {"outcome": resolution.outcome, "proposed": resolution.proposed,
                   "signals": resolution.candidate.signals if resolution.candidate else [],
                   "missing": resolution.missing, "conflicting": resolution.conflicting, "questions": resolution.questions}
        request["candidates"] = [build.candidate(company_id, "identity", signature, summary=summary, ref="c1")]
        if metric_key:
            request["series_links"] = [build.link(company_id, g, k, metric_key, "provisional", [], effective_from=effective_from)
                                       for g, k in new_series]
    return build.with_quotes(request, quotes + other_quotes, documents)


def entity_review(view: RegistryView, company_id: str, relationship: dict) -> list[dict]:
    """`identity` candidates for every measure of the entities an entity-level change names (cross-measure consistency):
    revenue and profit of a changed entity are decided together, never one SAME and one changed by their numbers."""
    if relationship.get("type") not in ENTITY_CHANGES:
        return []
    entities = list(relationship.get("from_entities") or []) + list(relationship.get("to_entities") or [])
    return [build.candidate(company_id, "identity", {"group_key": g, "kpi_key": k, "entity_change": relationship.get("relationship_id")},
                            summary={"reason": "entity_changed", "type": relationship["type"]})
            for g, k in measures_under_review(view, entities)]
