"""Candidate establishment (Phase 3 §9.5–9.7): from discoveries to one L5 request with the registry sections.

For each discovery, in order:
1. its evidence is captured (the readings' records, reopened) and its meaning stated (measure, entity kind, quotation);
2. possible existing identities are listed from the registry (names equal to its label, the series it would take):
   candidates only — a name or an equal figure never proves identity, so a discovery with any is held for an issuer
   statement, never merged;
3. duplicates resolve (§9.6): a candidate the registry already established or linked continues its metric (its new
   periods are historical observations of that series, not a new metric); a series already linked keeps its identity
   (a missing mapping is a mapping to propose, not an identity to create); two views of one printed line in one filing
   (its tagged fact and its table cell) are one metric;
4. otherwise it is established: an entity, a metric, a definition bound to it (cited by a reproducible quotation of its
   printing), a basis for its group's structure, an established series link, the candidate and its state;
5. its current and historical readings become observations (first disclosure for the filing's own period, backfill for
   earlier ones), with every disclosure's evidence;
6. a candidate source mapping descriptor is produced for the mapping lane to register (never active from discovery).
Unsupported and held discoveries keep their candidate with the state and its reason, so they stay in the denominator.
`reevaluate` re-plans only the company's unresolved candidates that the new discoveries name again (bounded, §9.7).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from ..ops.publication import Observation, PublicationRequest
from ..registry.requests import DECIDER, Quote, candidate, entity, link, metric, relationship, stable_uuid, with_quotes
from ..registry.view import RegistryView
from .model import Discovery, Known, Reading, normalized, slug

_LATEST = ("established", "linked", "held", "rejected", "unsupported", "open")
_MEASURE_TYPE = {"revenue": "currency", "operating_income": "currency", "segment_profit": "currency",
                 "remaining_performance_obligation": "currency", "bookings": "currency", "operating_statistic": "count"}
_GROUPS = {("revenue", "segment"): "segments", ("operating_income", "segment"): "segment_income",
           ("segment_profit", "segment"): "segment_profit", ("revenue", "product"): "products",
           ("revenue", "geography"): "geography"}


@dataclass
class Plan:
    discovery: Discovery
    state: str                          # established | linked | historical | held | unsupported | duplicate
    series: tuple[str, str] | None = None
    metric_key: str | None = None
    metric_id: str | None = None
    entity_key: str | None = None
    reason: str = ""
    identities: list[str] = field(default_factory=list)   # possible existing identities (metric IDs), never decided
    joined: list[Discovery] = field(default_factory=list)  # other views of the same printed line


@dataclass
class Establishment:
    request: dict | None
    plans: list[Plan]
    mappings: list[dict]
    problems: list[str] = field(default_factory=list)


def latest_state(view: RegistryView, candidate_id: str) -> dict | None:
    """The registry's candidate and its latest state, as l5_registry lists them ({candidate_id, state, metric_id, series})."""
    return next((c for c in view.candidates if c.get("candidate_id") == candidate_id), None)


def kpi_prefix(known: Known, group_key: str) -> str:
    keys = [line.kpi_key for line in known.groups().get(group_key, [])]
    heads = {key.split("_", 1)[0] for key in keys if "_" in key}
    return next(iter(heads)) + "_" if len(heads) == 1 and len(keys) > 1 else ""


class Establisher:
    def __init__(self, company_id: str, view: RegistryView, known: Known, *, decided_by: str = DECIDER,
                 currency: str = "USD", basis_of=None):
        self.company_id, self.view, self.known, self.decided_by, self.currency = company_id, view, known, decided_by, currency
        self.basis_of = basis_of or (lambda group, structure: f"basis:{company_id}:{group}:{structure}")

    # --- planning ---------------------------------------------------------------------------------------------------
    def series_for(self, discovery: Discovery) -> tuple[str, str]:
        group = discovery.group_key
        if group.startswith(("axis:", "text:", "table:")):
            base = _GROUPS.get((discovery.measure, discovery.entity_kind)) or slug(group.split(":")[-1])
            group = base if base not in self.known.groups() else f"{base}_discovered"
        return group, kpi_prefix(self.known, group) + slug(discovery.label)

    def plan(self, discoveries: list[Discovery]) -> list[Plan]:
        plans: list[Plan] = []
        by_line: dict[tuple, Plan] = {}
        table_groups: dict[str, str] = {}
        # Tagged facts first, then table rows in table order: a table whose rows join tagged members is that group's.
        discoveries = sorted(discoveries, key=lambda d: d.signature.get("source") != "xbrl")
        for discovery in discoveries:
            if discovery.kind == "new_group":
                plans.append(Plan(discovery, "group", reason="a group candidate: its members are planned one by one"))
                continue
            if discovery.kind in ("reporting_change", "identity", "historical_period"):
                plans.append(Plan(discovery, "held" if discovery.kind == "reporting_change" else "linked",
                                  reason="a reporting change is evidence for the decisions it supports; it is not a metric"))
                continue
            if discovery.status == "unsupported":
                plans.append(Plan(discovery, "unsupported", reason="; ".join(discovery.reasons)))
                continue
            if discovery.status == "held":
                plans.append(Plan(discovery, "held", reason="; ".join(discovery.reasons)))
                continue
            series = self.series_for(discovery)
            if discovery.group_key in table_groups:          # a row of a table whose other rows are a tagged group's
                series = (table_groups[discovery.group_key], series[1])
            current = next((r for r in discovery.readings if r.role == "current"), None)
            # One printed line seen twice in one filing — its tagged fact and its table cell — has one label and one
            # figure for the filing's own period: one metric (joined), never two.
            mark = (normalized(discovery.label), current.fiscal_year if current else None,
                    current.fiscal_period if current else None, current.value if current else None)
            first = by_line.get(mark)
            if first is not None and first.discovery.signature.get("source") != discovery.signature.get("source") \
                    and not any(o.signature.get("source") == discovery.signature.get("source") for o in first.joined):
                first.joined.append(discovery)        # the same printed line seen as a fact and as its cell
                if discovery.group_key.startswith("table:") and first.series:
                    table_groups.setdefault(discovery.group_key, first.series[0])
                continue
            plan = self._plan_one(discovery, series)
            by_line.setdefault(mark, plan)
            plans.append(plan)
        return plans

    def _plan_one(self, discovery: Discovery, series: tuple[str, str]) -> Plan:
        known = latest_state(self.view, discovery.candidate_id)
        if known and known.get("state") in ("established", "linked") and known.get("metric_id"):
            target = tuple((known.get("series") or {}).get(k) for k in ("group_key", "kpi_key")) if known.get("series") else series
            return Plan(discovery, "historical", target, metric_id=known["metric_id"],
                        reason="the candidate is established: its periods continue that metric")
        if (linked := self.view.metric_of(*series)) is not None:
            # Another view of a line whose series is already linked (a tagged member beside the table row the metric was
            # established from): no new identity, and no continuity taken from the key or the label either.
            return Plan(discovery, "held", series, identities=[linked],
                        reason=f"the series it would take is linked to {linked}: continuity needs issuer evidence; a "
                               "missing mapping is not a missing identity")
        names = self.view.find_by_name(discovery.label)
        identities = sorted({n["subject_id"] for n in names if n.get("subject_kind") == "metric"})
        if identities:
            return Plan(discovery, "held", series, identities=identities,
                        reason="a registry name equals its label: a possible existing identity, held for issuer evidence")
        if not any(e.completeness == "reproducible" for r in discovery.readings for e in r.evidence):
            return Plan(discovery, "held", series, reason="no reproducible printing of its figures")
        entity_key = f"{discovery.entity_kind or 'business'}:{slug(discovery.label)}"
        return Plan(discovery, "established", series, metric_key=f"{series[0]}.{series[1]}", entity_key=entity_key)

    # --- the request ------------------------------------------------------------------------------------------------
    def establish(self, discoveries: list[Discovery], *, run_id: str, job: str, filing: str, documents: list[dict],
                  quotes: list[Quote] = (), definition_quotes: dict | None = None, relationships: list[dict] = (),
                  filing_currencies: dict | None = None, structure: str = "original", effective_from: dict | None = None,
                  extra_readings: dict | None = None, refreshed: list[tuple] = (), extra_bases: list[dict] = (),
                  basis_terms: dict | None = None) -> Establishment:
        """`definition_quotes` maps a discovery's candidate ID to the reproducible quotation of its printing (its row);
        `extra_readings` maps a candidate ID to readings other disclosures give for it (history)."""
        plans = self.plan(discoveries)
        definition_quotes, extra_readings = definition_quotes or {}, extra_readings or {}
        request = PublicationRequest(run_id=run_id, job=job, filing=filing, filing_currencies=filing_currencies)
        for document in documents:
            request.register(document)
        # The refresh's readings of known lines (their own series, definition and basis), beside what was discovered.
        for group, kpi, label, reading in refreshed:
            known_plan = Plan(Discovery("new_member", self.company_id, {"refresh": f"{group}.{kpi}"}, label), "linked",
                              (group, kpi))
            self._observe(request, known_plan, Discovery("new_member", self.company_id, {}, label, readings=[reading]), [],
                          [], basis_ref=self.basis_of(group, "original"))
        entities, metrics, definitions, bases, links, cands, states, mappings, problems = [], [], [], [], [], [], [], [], []
        used_quotes = list(quotes)
        seen_entities, seen_bases = set(), set()
        for plan in plans:
            d = plan.discovery
            ref = f"c{len(cands) + 1}"
            cands.append(candidate(self.company_id, d.kind, d.signature, d.document_ref, d.summary(), ref))
            for other in plan.joined:
                cands.append(candidate(self.company_id, other.kind, other.signature, other.document_ref, other.summary(),
                                       f"c{len(cands) + 1}"))
            if plan.state == "group":
                continue                               # stays open: re-evaluated with its members
            if plan.state in ("held", "unsupported"):
                states.append({"candidate": ref, "state": plan.state, "reason": plan.reason[:500]})
                continue
            if plan.state in ("linked", "historical") and plan.metric_id:
                states.append({"candidate": ref, "state": "linked", "metric_id": plan.metric_id,
                               "series": {"group_key": plan.series[0], "kpi_key": plan.series[1]}})
                self._observe(request, plan, d, extra_readings.get(d.candidate_id, []), problems)
                continue
            if plan.state != "established":
                continue
            quote = definition_quotes.get(d.candidate_id) or next(
                (definition_quotes[o.candidate_id] for o in plan.joined if o.candidate_id in definition_quotes), None)
            if quote is None or not quote.reopened:
                plan.state, plan.reason = "held", "no reproducible quotation of its printing to cite for its definition"
                states.append({"candidate": ref, "state": "held", "reason": plan.reason})
                continue
            used_quotes.append(quote)
            group, kpi = plan.series
            basis_ref = self.basis_of(group, structure)
            definition_ref = f"def:{self.company_id}:{group}:{kpi}:1"
            if plan.entity_key not in seen_entities:
                seen_entities.add(plan.entity_key)
                entities.append(entity(self.company_id, plan.entity_key, d.entity_kind or "business", [quote.token],
                                       description=d.label))
            metrics.append(metric(self.company_id, plan.metric_key, plan.entity_key, d.measure,
                                  _MEASURE_TYPE.get(d.measure, "currency"), [quote.token], description=f"{d.label} {d.measure}"))
            definitions.append({"definition_ref": definition_ref, "company_id": self.company_id, "group_key": group,
                                "kpi_key": kpi, "version": 1, "description": f"{d.label}: {d.measure.replace('_', ' ')} as printed",
                                "metric_key": plan.metric_key, "evidence_ids": [quote.token],
                                "terms": {"measure": d.measure, "entity": d.label, "source": d.signature.get("source")},
                                **({"effective_from": effective_from} if effective_from else {})})
            if (group, basis_ref) not in seen_bases and not self._basis_known(group, basis_ref):
                seen_bases.add((group, basis_ref))
                bases.append({"basis_ref": basis_ref, "company_id": self.company_id, "group_key": group,
                              "label": f"{group} ({structure})", "evidence_ids": [quote.token],
                              "terms": {"structure": structure, **(basis_terms or {})}})
            links.append(link(self.company_id, group, kpi, plan.metric_key, "established", [quote.token],
                              definition_ref=definition_ref, basis_ref=basis_ref, decided_by=self.decided_by))
            states.append({"candidate": ref, "state": "established", "metric_key": plan.metric_key,
                           "series": {"group_key": group, "kpi_key": kpi}, "evidence_ids": [quote.token]})
            for index, other in enumerate(plan.joined):
                states.append({"candidate": f"c{len(cands) - len(plan.joined) + index + 1}", "state": "established",
                               "metric_key": plan.metric_key, "series": {"group_key": group, "kpi_key": kpi},
                               "evidence_ids": [quote.token]})
            self._observe(request, plan, d, extra_readings.get(d.candidate_id, []), problems,
                          definition_ref=definition_ref, basis_ref=basis_ref)
            mappings.append(self._mapping(plan, d, definition_ref, basis_ref, quote))
        try:
            built = request.build()
        except Exception as error:  # noqa: BLE001 - a request this side refuses is reported, never sent
            return Establishment(None, plans, mappings, problems + [f"request refused: {error}"])
        documents_cited = [doc for doc in documents]
        built = with_quotes(built, _unique(used_quotes), documents_cited)
        bases += [b for b in extra_bases if b["basis_ref"] not in {x["basis_ref"] for x in bases}]
        for name, items in (("entities", entities), ("metrics", metrics), ("definitions", definitions), ("bases", bases),
                            ("series_links", links), ("relationships", list(relationships)), ("candidates", cands),
                            ("candidate_states", states)):
            if items:
                built[name] = items
        return Establishment(built, plans, mappings, problems)

    def _basis_known(self, group: str, basis_ref: str) -> bool:
        return any(b.get("basis_ref") == basis_ref for b in self.view.bases)

    def _observe(self, request: PublicationRequest, plan: Plan, d: Discovery, extra: list[Reading], problems: list[str],
                 definition_ref: str | None = None, basis_ref: str | None = None) -> None:
        group, kpi = plan.series
        definition_ref = definition_ref or f"def:{self.company_id}:{group}:{kpi}:1"
        basis_ref = basis_ref or self.basis_of(group, "original")
        readings = {}
        for reading in [*d.readings, *[r for o in plan.joined for r in o.readings], *extra]:
            key = (reading.fiscal_year, reading.fiscal_period)
            if key in readings:
                held = readings[key]
                if held.value != reading.value:
                    problems.append(f"{group}.{kpi} {key}: printed as {held.value} and {reading.value}; held")
                    readings[key] = None
                elif held is not None:
                    held.evidence = tuple(held.evidence) + tuple(e for e in reading.evidence if e not in held.evidence)
                    held.documents = tuple({x["document_ref"]: x for x in (*held.documents, *reading.documents)}.values())
                continue
            readings[key] = Reading(**{**reading.__dict__, "evidence": tuple(reading.evidence)})
        for (year, period), reading in sorted(readings.items(), key=lambda item: (item[1].period_end if item[1] else "")):
            if reading is None or not any(e.completeness == "reproducible" for e in reading.evidence):
                continue
            row = {"group_key": group, "kpi_key": kpi, "fiscal_year": year, "fiscal_period": period,
                   "period_end": reading.period_end, "value": _exact(reading.value), "unit": "currency",
                   "currency": self.currency, "validation_status": "verified", "group_label": group, "kpi_label": d.label}
            for document in reading.documents:
                request.register(document)
            evidence = tuple(sorted(reading.evidence, key=lambda e: (e.source_published_at or "9999")))
            observation = Observation.from_row(row, company_id=self.company_id, definition_ref=definition_ref,
                                               basis_ref=basis_ref, evidence=evidence)
            if problem := request.problem_of(observation):
                # Keep the records that each print the figure as the backend requires; the others are reported.
                kept = tuple(e for e in evidence if not request.problem_of(Observation.from_row(
                    row, company_id=self.company_id, definition_ref=definition_ref, basis_ref=basis_ref, evidence=(e,))))
                problems.append(f"{group}.{kpi} {year}-{period}: {len(evidence) - len(kept)} record(s) left out: {problem}")
                if not kept:
                    continue
                observation = Observation.from_row(row, company_id=self.company_id, definition_ref=definition_ref,
                                                   basis_ref=basis_ref, evidence=kept)
            ref = request.observe(observation)
            request.publish(ref, reason_code="first_disclosure" if reading.role == "current" else "backfill")

    def _mapping(self, plan: Plan, d: Discovery, definition_ref: str, basis_ref: str, quote: Quote) -> dict:
        """The candidate source mapping for the mapping lane (contracts SourceMappingInput); origin candidate."""
        group, kpi = plan.series
        source = d.signature.get("source")
        if source == "xbrl":
            locator, kind = {"concepts": [d.signature["concept"]], "members": d.signature["members"],
                             "ignore": ["OperatingSegmentsMember"]}, "xbrl"
        elif source == "table":
            locator, kind = {"section": d.detail.get("section", ""), "row": d.label, "anchor": d.detail.get("section", "")}, "table"
        else:
            locator, kind = {"quote_words": d.detail.get("quote", "")[:200], "metric": d.label}, "text"
        current = next((r for r in d.readings if r.role == "current"), d.readings[0] if d.readings else None)
        annual = current is not None and current.fiscal_period == "FY"
        return {"company_id": self.company_id, "metric_key": plan.metric_key, "group_key": group, "kpi_key": kpi,
                "definition_ref": definition_ref, "basis_ref": basis_ref, "source_kind": kind, "locator": locator,
                "filing_types": ["10-K"] if annual else ["10-Q", "10-K"], "period_semantics": "year" if annual else "quarter",
                "unit": "currency", **({"effective_from": {"fiscal_year": current.fiscal_year,
                                                         "fiscal_period": current.fiscal_period}} if current else {}),
                "evidence_ids": [quote.token], "state": "candidate"}


def _exact(value):
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value)) if not isinstance(value, int) else value


def _unique(quotes: list[Quote]) -> list[Quote]:
    return list({quote.ref: quote for quote in quotes}.values())


def merged_relationship(company_id: str, predecessors: list[tuple[str, str]], successor: tuple[str, str],
                        quotes: list[Quote], effective_from: dict, decided_by: str = "rule:issuer-combination-statement") -> dict:
    """MERGED, decided from the issuer's combination statement and both definitions (purposes relationship,
    old_definition, new_definition): the rule the lesson L-20261205-MTCH records. Never from equal sums or names."""
    return relationship(company_id, "MERGED", predecessors, [successor], [q.token for q in quotes],
                        effective_from=effective_from, decided_by=decided_by,
                        decision={"method": "deterministic",
                                  "rationale": "the issuer states the predecessors were combined into the successor and "
                                               "that the change is reflected in all historical periods presented"})


def reevaluate(view: RegistryView, discoveries: list[Discovery], limit: int = 50) -> list[Discovery]:
    """The discoveries that name one of the company's unresolved candidates again (open or held), at most `limit`: a
    later disclosure may resolve them; nothing else of the company's history is rescanned."""
    unresolved = set((view.unresolved or {}).get("candidates") or [])
    return [d for d in discoveries if d.candidate_id in unresolved][:limit]


def link_id_for(company_id: str, group: str, kpi: str, metric_key: str) -> str:
    return stable_uuid(company_id, "link", group, kpi, metric_key, "established", "None")


def printing_quote(discovery: Discovery, company_id: str, purpose: str = "definition") -> Quote | None:
    """The quotation of a discovery's own printing — its row label in the table that prints its current figure, or its
    sentence — from the first reproducible table or text record of its current reading (None without one)."""
    current = sorted(discovery.readings, key=lambda r: r.role != "current")
    for reading in current:
        for evidence in reading.evidence:
            payload = evidence.payload()
            if payload.get("completeness") != "reproducible" or payload.get("kind") not in ("table", "text"):
                continue
            locator = payload["locator"]
            if payload["kind"] == "table":
                quote = locator["row_label"]
                where = {"table_index": locator["table_index"], "row_label": locator["row_label"],
                         "row_index": locator["row_index"], "column_header": locator.get("column_header")}
            else:
                quote = locator["quote"]
                where = {"block_index": locator["block_index"], "block_sha256": locator["block_sha256"]}
            return Quote(ref=f"q_print_{discovery.candidate_id[5:17]}", company_id=company_id, purpose=purpose,
                         document_ref=payload["document_ref"], quote=quote, kind=payload["kind"], locator=where,
                         reopened=True, reader="discovery-printing")
    return None


def view_after(view: RegistryView, request: dict) -> RegistryView:
    """The company's registry as the backend would show it once `request` is applied (local replay only): metrics and
    entities by their content-addressed IDs, the request's links, and each candidate with its latest state."""
    import hashlib

    def ident(prefix: str, kind: str, key: str) -> str:
        return f"{prefix}_" + hashlib.sha256(f"{view.company_id}|{kind}|{key}".encode()).hexdigest()[:32]

    from .model import candidate_id_of
    metrics = list(view.metrics) + [{"metric_id": ident("met", "metric", m["metric_key"]), "metric_key": m["metric_key"],
                                     "entity_id": ident("ent", "entity", m["entity_key"])} for m in request.get("metrics", [])]
    links = list(view.links) + [{**l, "metric_id": ident("met", "metric", l["metric_key"])} for l in request.get("series_links", [])]
    refs = {c.get("ref"): candidate_id_of(c["company_id"], c["kind"], c["signature"]) for c in request.get("candidates", [])}
    states = {refs.get(s["candidate"], s["candidate"]): s for s in request.get("candidate_states", [])}
    candidates = {c["candidate_id"]: c for c in view.candidates}
    for ref, cid in refs.items():
        state = states.get(cid, {"state": "open"})
        candidates[cid] = {"candidate_id": cid, "state": state["state"], "series": state.get("series"),
                           "metric_id": ident("met", "metric", state["metric_key"]) if state.get("metric_key") else state.get("metric_id")}
    names = list(view.names) + [{"subject_id": ident("met", "metric", m["metric_key"]), "subject_kind": "metric",
                                 "name": m.get("description", "")} for m in request.get("metrics", [])]
    unresolved = {"candidates": sorted(cid for cid, c in candidates.items() if c["state"] in ("open", "held"))}
    return RegistryView(view.company_id, view.entities, metrics, names, links, view.relationships, view.definitions,
                        view.bases + request.get("bases", []), view.mappings, list(candidates.values()), unresolved)
