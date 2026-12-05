"""Registry sections of an L5 publication request (backend contract: supabase/functions/_shared/quotiva/publication/
contracts.ts, Phase 3 types). Builders only: they shape what the backend checks; they decide nothing.

Quotations (`Quote`) are named in evidence_ids as `"&<ref>"` within the same request. A quotation is `reproducible` only
when the caller reopened its place and read it there (`reopened=True`); otherwise it is `partial` and cannot back a
decision. Decider strings are bound to the authority by the backend: the extractor decides as `resolver:<version>`,
`rule:<id>` or `model:<proposal>`."""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field

RESOLVER_VERSION = "p3-1"
DECIDER = f"resolver:{RESOLVER_VERSION}"
_NAMESPACE = uuid.UUID("6f0e3a52-4b49-4c5f-9a3e-7d2f1a0c3b11")


def stable_uuid(*parts: str) -> str:
    """A deterministic UUID for a record, so a retried operation sends the same request (I-1)."""
    return str(uuid.uuid5(_NAMESPACE, "|".join(parts)))


def text_block_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Quote:
    """An issuer passage a decision cites (registry.decision_evidence)."""
    ref: str
    company_id: str
    purpose: str                 # old_definition | new_definition | relationship | continuity | scope | basis | entity | conflict | definition
    document_ref: str
    quote: str
    kind: str = "text"           # text | table | page
    locator: dict = field(default_factory=dict)
    reopened: bool = False
    reader: str = "registry-quote"
    reader_version: str = RESOLVER_VERSION

    def item(self) -> dict:
        return {"ref": self.ref, "company_id": self.company_id, "kind": self.kind, "purpose": self.purpose,
                "document_ref": self.document_ref, "quote": self.quote, "locator": self.locator,
                "completeness": "reproducible" if self.reopened else "partial",
                "verification": {"reopened": self.reopened, "reader": self.reader},
                "reader": self.reader, "reader_version": self.reader_version}

    @property
    def token(self) -> str:
        return f"&{self.ref}"


# The backend's vocabularies (registry.entities.kind, registry.metrics.measure_type); a reader's word for a kind it
# cannot name more precisely is `other`, and a currency amount is an `amount`.
ENTITY_KINDS = frozenset({"company", "segment", "product", "business_unit", "geography", "service", "customer_group", "channel",
                          "property", "other", "unclassified"})
MEASURE_TYPES = frozenset({"amount", "ratio", "percent", "count", "per_share", "share", "other", "unclassified"})
_KIND_WORDS = {"business": "other"}
_MEASURE_WORDS = {"currency": "amount"}


def entity_kind(kind: str | None) -> str:
    kind = _KIND_WORDS.get(kind or "unclassified", kind or "unclassified")
    if kind not in ENTITY_KINDS:
        raise ValueError(f"unknown entity kind {kind!r}")
    return kind


def measure_type(value: str | None) -> str:
    value = _MEASURE_WORDS.get(value or "unclassified", value or "unclassified")
    if value not in MEASURE_TYPES:
        raise ValueError(f"unknown measure type {value!r}")
    return value


_measure = measure_type


def entity(company_id: str, key: str, kind: str, evidence: list[str], description: str | None = None,
           parent_key: str | None = None) -> dict:
    out = {"company_id": company_id, "entity_key": key, "kind": entity_kind(kind), "evidence_ids": evidence}
    if description:
        out["description"] = description
    if parent_key:
        out["parent_entity_key"] = parent_key
    return out


def metric(company_id: str, key: str, entity_key: str, measure: str, measure_type: str, evidence: list[str],
           description: str | None = None) -> dict:
    out = {"company_id": company_id, "metric_key": key, "entity_key": entity_key, "measure": measure,
           "measure_type": _measure(measure_type), "evidence_ids": evidence}
    if description:
        out["description"] = description
    return out


def link(company_id: str, group_key: str, kpi_key: str, metric_key: str, status: str, evidence: list[str],
         definition_ref: str | None = None, basis_ref: str | None = None, effective_from: dict | None = None,
         effective_to: dict | None = None, decided_by: str = DECIDER, classification: str | None = None) -> dict:
    out = {"link_id": stable_uuid(company_id, "link", group_key, kpi_key, metric_key, status, str(effective_from)),
           "company_id": company_id, "group_key": group_key, "kpi_key": kpi_key, "metric_key": metric_key,
           "status": status, "evidence_ids": evidence, "decided_by": decided_by}
    for name, value in (("definition_ref", definition_ref), ("basis_ref", basis_ref), ("effective_from", effective_from),
                        ("effective_to", effective_to), ("classification", classification)):
        if value is not None:
            out[name] = value
    return out


def relationship(company_id: str, type_: str, from_series: list[tuple[str, str]], to_series: list[tuple[str, str]],
                 evidence: list[str], effective_from: dict | None = None, effective_to: dict | None = None,
                 decided_by: str = DECIDER, decision: dict | None = None, from_entities: list[str] = (),
                 to_entities: list[str] = (), context: dict | None = None) -> dict:
    series = lambda pairs: [{"group_key": g, "kpi_key": k} for g, k in pairs]  # noqa: E731
    out = {"relationship_id": stable_uuid(company_id, "rel", type_, str(from_series), str(to_series), str(effective_from),
                                          ",".join(from_entities), ",".join(to_entities)),
           "type": type_, "company_id": company_id, "from_series": series(from_series), "to_series": series(to_series),
           "evidence_ids": evidence, "decided_by": decided_by, "rule_version": RESOLVER_VERSION}
    for name, value in (("effective_from", effective_from), ("effective_to", effective_to), ("decision", decision),
                        ("context", context)):
        if value is not None:
            out[name] = value
    if from_entities:
        out["from_entities"] = list(from_entities)
    if to_entities:
        out["to_entities"] = list(to_entities)
    return out


def candidate(company_id: str, kind: str, signature: dict, document_ref: str | None = None, summary: dict | None = None,
              ref: str | None = None) -> dict:
    out = {"company_id": company_id, "kind": kind, "signature": signature}
    for name, value in (("document_ref", document_ref), ("summary", summary), ("ref", ref)):
        if value is not None:
            out[name] = value
    return out


def with_quotes(request: dict, quotes: list[Quote], documents: list[dict] = ()) -> dict:
    """The request with these quotations (and the documents they cite) recorded in the same batch."""
    out = dict(request)
    known = {d["document_ref"] for d in out.get("source_documents") or []}
    out["source_documents"] = list(out.get("source_documents") or []) + [d for d in documents if d["document_ref"] not in known]
    out["decision_evidence"] = list(out.get("decision_evidence") or []) + [q.item() for q in quotes]
    return out
