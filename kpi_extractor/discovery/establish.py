"""Candidate establishment (Phase 3 §9.5–9.7): from discoveries to one L5 request with the registry sections.

For each discovery, in order:
1. its evidence is captured (the readings' records, reopened) and its meaning stated (measure, entity kind, quotation);
2. possible existing identities are listed from the registry (names equal to its label, the series it would take):
   candidates only — a name or an equal figure never proves identity, so a discovery with any is held for an issuer
   statement, never merged;
3. duplicates resolve (§9.6, Finalization §5): a candidate the registry already established or linked continues its
   metric only while that mapping still applies — the series is still linked to the metric for the period, and the
   definition's terms and the basis are still the discovery's (`definition_change`); otherwise it is held for a new
   identity decision. A discovery whose own content address (its metric key) is already linked on its series is
   another disclosure of that identity (evidence added, no new identity). A series linked to another metric keeps its
   identity (a missing mapping is a mapping to propose, not an identity to create). Two readers' views of one printed
   line in one filing are one metric only on positive equivalence (equivalence.proof: the inline fact's element sits in
   the table cell, or both cite one source location); a label, period and value that agree only pair them, and an
   unproven pair is resolved as two candidates on keys of their own, the later one's series link provisional;
4. otherwise it is established: an entity, a metric (keys from `model.entity_key_of` / `metric_key_of`: the printed
   name and a digest of its context, never the name alone), a definition bound to it with its terms (cited by a
   reproducible quotation of its printing), a basis for its group's structure, a series link, the candidate and its
   state;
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
from ..registry.requests import (DECIDER, Quote, candidate, classification_assertion, entity, entity_annotation, link,
                                 metric, relationship, stable_uuid, with_quotes)
from ..registry.view import RegistryView
from .equivalence import proof
from .model import (Discovery, Known, Reading, context_digest, definition_terms, entity_key_of, metric_key_of, normalized,
                    scope_suffix, slug)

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
    joined: list[Discovery] = field(default_factory=list)  # other views of the same printed line (proven: `proofs`)
    proofs: list[str] = field(default_factory=list)        # how each joined view was proven the same (equivalence.proof)
    paired: list[str] = field(default_factory=list)        # candidate IDs it agrees with by label, period and value only
    link_status: str = "established"                       # provisional for the later of an unproven pair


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
                 currency: str = "USD", basis_of=None, source_anchored_keys: bool = False):
        self.company_id, self.view, self.known, self.decided_by, self.currency = company_id, view, known, decided_by, currency
        self.basis_of = basis_of or (lambda group, structure: f"basis:{company_id}:{group}:{structure}")
        self.source_anchored_keys = source_anchored_keys

    # --- planning ---------------------------------------------------------------------------------------------------
    def series_for(self, discovery: Discovery) -> tuple[str, str]:
        """The series a discovery would take: a known group's, or a group named for what the new group measures (a new
        table's by its total row — or its section when the total names nothing — and its scope words)."""
        group = discovery.group_key
        if group.startswith(("axis:", "text:", "table:")):
            base = _GROUPS.get((discovery.measure, discovery.entity_kind))
            if base is None and group.startswith("table:"):
                section, *rest = group[len("table:"):].split("~")
                total = rest[0].split("_", 1)[1] if rest and rest[0].startswith("total_") else ""
                base = total or section
            base = base or slug(group.split(":")[-1])
            if words := [w for w in discovery.signature.get("scope") or () if w not in base.split("_")]:
                base = f"{base}_{'_'.join(words)}"
            group = base if base not in self.known.groups() else f"{base}_discovered"
        return group, kpi_prefix(self.known, group) + slug(discovery.label)

    def plan(self, discoveries: list[Discovery]) -> list[Plan]:
        plans: list[Plan] = []
        by_line: dict[tuple, list[Plan]] = {}
        table_groups: dict[str, str] = {}
        taken: dict[tuple[str, str], str] = {}               # series -> the context digest planned on it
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
            # A label, period and value that agree make a candidate pair; the pair is one metric only when the two views
            # are proven one printed figure (the inline fact's element in the table cell, or one source location).
            mark = (normalized(discovery.label), current.fiscal_year if current else None,
                    current.fiscal_period if current else None, current.value if current else None)
            pairs = [p for p in by_line.get(mark, []) if p.discovery.signature.get("source") != discovery.signature.get("source")]
            joined = None
            for first in pairs:
                if any(o.signature.get("source") == discovery.signature.get("source") for o in first.joined):
                    continue
                if (how := proof(first.discovery, discovery)) is not None:
                    joined = first
                    first.joined.append(discovery)    # the same printed line seen as a fact and as its cell
                    first.proofs.append(how)
                    if discovery.group_key.startswith("table:") and first.series:
                        table_groups.setdefault(discovery.group_key, first.series[0])
                    break
            if joined is not None:
                continue
            # Unproven: resolved on its own; it never shares a series (an aggregate) with a different context.
            digest = context_digest(discovery)
            if taken.get(series, digest) != digest:
                series = self._distinct(series, discovery, taken)
            plan = self._plan_one(discovery, series)
            if pairs:
                plan.paired = [p.discovery.candidate_id for p in pairs]
                if plan.state == "established":
                    plan.link_status = "provisional"
                    plan.reason = ("agrees with " + ", ".join(sorted({p.discovery.signature.get('source', '') for p in pairs}))
                                   + " reading(s) by label, period and value only: not proven one printed figure, so "
                                   "resolved apart (provisional) and no evidence is shared")
            taken.setdefault(plan.series or series, digest)
            by_line.setdefault(mark, []).append(plan)
            plans.append(plan)
        return plans

    @staticmethod
    def _distinct(series: tuple[str, str], discovery: Discovery, taken: dict) -> tuple[str, str]:
        """Another series key for a discovery whose context differs from the one already planned on `series`: its scope
        words, or else a digest of its context."""
        group, kpi = series
        if (suffix := scope_suffix(discovery)) and (group, f"{kpi}_{suffix}") not in taken:
            return group, f"{kpi}_{suffix}"
        return group, f"{kpi}_{context_digest(discovery)[:6]}"

    def _plan_one(self, discovery: Discovery, series: tuple[str, str]) -> Plan:
        current = next((r for r in discovery.readings if r.role == "current"), discovery.readings[0] if discovery.readings else None)
        period = {"fiscal_year": current.fiscal_year, "fiscal_period": current.fiscal_period} if current else None
        known = latest_state(self.view, discovery.candidate_id)
        if known and known.get("state") in ("established", "linked") and known.get("metric_id"):
            # A stable candidate ID names the candidate record; continuing its metric is a decision that holds only while
            # the established mapping applies.
            target = tuple((known.get("series") or {}).get(k) for k in ("group_key", "kpi_key")) if known.get("series") else series
            if (why := self.definition_change(discovery, target, known["metric_id"], period)) is not None:
                return Plan(discovery, "held", target, identities=[known["metric_id"]],
                            reason=f"the candidate was established as {known['metric_id']}, but {why}: a new identity "
                                   "decision is needed, never continuity on the candidate ID")
            return Plan(discovery, "historical", target, metric_id=known["metric_id"],
                        reason="the candidate is established and its mapping still applies: its periods continue that metric")
        metric_key = metric_key_of(discovery, series, source_anchored=self.source_anchored_keys)
        if (linked := self.view.metric_of(*series, period)) is not None or (linked := self.view.metric_of(*series)) is not None:
            if self.definition_change(discovery, series, linked, period) is None:
                # Resolve existing identity by live series_links + definition/basis check (never metric_key hash equality).
                return Plan(discovery, "historical", series, metric_id=linked,
                            reason="its series is linked and its definition and basis apply: another disclosure of that metric")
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
        return Plan(discovery, "established", series, metric_key=metric_key,
                    entity_key=entity_key_of(discovery, source_anchored=self.source_anchored_keys))

    def definition_change(self, discovery: Discovery, series: tuple[str, str], metric_id: str,
                          period: dict | None) -> str | None:
        """None when the registry's mapping of `series` to `metric_id` still applies to this discovery for `period`;
        otherwise why not: the series no longer linked to the metric for the period, a definition the registry does not
        hold, definition terms the discovery no longer states (measure, name, scope, concept, members, structure), or a
        basis that has ended."""
        from ..registry.view import covers
        links = [l for l in self.view.links_of(*series, period) if l.get("metric_id") == metric_id]
        if not links:
            return f"the series {series[0]}.{series[1]} is not linked to it for {_period_text(period)}"
        link = links[0]
        definition = next((d for d in self.view.definitions if link.get("definition_ref")
                           and d.get("definition_ref") == link["definition_ref"]), None)
        if definition is None:
            return "the registry holds no definition for the link, so its applicability cannot be checked"
        if period and not covers(definition.get("effective_from"), definition.get("effective_to"), period) \
                and definition.get("effective_to"):
            return f"its definition {definition['definition_ref']} ended before {_period_text(period)}"
        stored, now = definition.get("terms") or {}, definition_terms(discovery)
        # A view proven the same printed figure as the line's established reader (a table cell of a tagged fact) states
        # the reader-neutral terms only: measure, unit, name and structure.
        shared = set(stored) & set(now) if stored.get("source") == now.get("source") else \
            set(stored) & set(now) & {"measure", "unit", "entity", "structure"}
        changed = sorted(k for k in shared if _term(stored[k]) != _term(now[k]))
        if "measure" not in stored:
            changed.append("measure (not stated by the registry's definition)")
        if changed:
            return "its definition terms changed (" + ", ".join(changed) + ")"
        basis = next((b for b in self.view.bases if link.get("basis_ref") and b.get("basis_ref") == link["basis_ref"]), None)
        if basis is not None and period and basis.get("effective_to") and not covers(basis.get("effective_from"),
                                                                                     basis.get("effective_to"), period):
            return f"its basis {basis['basis_ref']} ended before {_period_text(period)}"
        if basis is not None and discovery.detail.get("structure") and (basis.get("terms") or {}).get("structure") \
                and not str(basis["terms"]["structure"]).startswith(discovery.detail["structure"]):
            return f"it is printed on the {discovery.detail['structure']} structure, not the basis' {basis['terms']['structure']}"
        return None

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
                for index in range(1 + len(plan.joined)):
                    states.append({"candidate": f"c{len(cands) - len(plan.joined) + index}", "state": plan.state,
                                   "reason": plan.reason[:500]})
                continue
            if plan.state in ("linked", "historical") and plan.metric_id:
                for index in range(1 + len(plan.joined)):
                    states.append({"candidate": f"c{len(cands) - len(plan.joined) + index}", "state": "linked",
                                   "metric_id": plan.metric_id, "series": {"group_key": plan.series[0], "kpi_key": plan.series[1]}})
                self._observe(request, plan, d, extra_readings.get(d.candidate_id, []), problems)
                continue
            if plan.state != "established":
                continue
            quote = definition_quotes.get(d.candidate_id) or next(
                (definition_quotes[o.candidate_id] for o in plan.joined if o.candidate_id in definition_quotes), None)
            if quote is None or not quote.reopened:
                plan.state, plan.reason = "held", "no reproducible quotation of its printing to cite for its definition"
                for index in range(1 + len(plan.joined)):
                    states.append({"candidate": f"c{len(cands) - len(plan.joined) + index}", "state": "held",
                                   "reason": plan.reason})
                continue
            used_quotes.append(quote)
            group, kpi = plan.series
            basis_ref = self.basis_of(group, structure)
            definition_ref = f"def:{self.company_id}:{group}:{kpi}:1"
            if plan.entity_key not in seen_entities and not self._entity_known(plan.entity_key):
                seen_entities.add(plan.entity_key)
                entities.append(entity(self.company_id, plan.entity_key, d.entity_scope_code or d.entity_kind or "unclassified",
                                       [quote.token], description=d.label))
            eff_measure = d.measure or "unclassified"
            eff_unit_type = _MEASURE_TYPE.get(eff_measure) or d.unit or "unclassified"
            metrics.append(metric(self.company_id, plan.metric_key, plan.entity_key, eff_measure,
                                  eff_unit_type, [quote.token], description=f"{d.label} {eff_measure}"))
            definitions.append({"definition_ref": definition_ref, "company_id": self.company_id, "group_key": group,
                                "kpi_key": kpi, "version": 1, "description": f"{d.label}: {eff_measure.replace('_', ' ')} as printed",
                                "metric_key": plan.metric_key, "evidence_ids": [quote.token],
                                "terms": definition_terms(d),
                                **({"effective_from": effective_from} if effective_from else {})})
            if (group, basis_ref) not in seen_bases and not self._basis_known(group, basis_ref):
                seen_bases.add((group, basis_ref))
                bases.append({"basis_ref": basis_ref, "company_id": self.company_id, "group_key": group,
                              "label": f"{group} ({structure})", "evidence_ids": [quote.token],
                              "terms": {"structure": structure, **(basis_terms or {})}})
            links.append(link(self.company_id, group, kpi, plan.metric_key, plan.link_status, [quote.token],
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

    def _entity_known(self, entity_key: str) -> bool:
        return any(e.get("entity_key") == entity_key for e in self.view.entities)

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
            eff_unit = reading.unit or d.unit or _MEASURE_TYPE.get(d.measure or "", "currency")
            eff_currency = (reading.currency or self.currency) if eff_unit == "currency" else reading.currency
            row = {"group_key": group, "kpi_key": kpi, "fiscal_year": year, "fiscal_period": period,
                   "period_end": reading.period_end, "value": _exact(reading.value), "unit": eff_unit,
                   "currency": eff_currency, "validation_status": "verified", "group_label": group, "kpi_label": d.label,
                   **({"unit_descriptor": reading.unit_descriptor} if reading.unit_descriptor else {}),
                   **({"financial_period_id": reading.financial_period_id} if reading.financial_period_id else {}),
                   **({"period_classification": reading.period_classification} if reading.period_classification else {})}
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
        eff_unit = (current.unit if current else None) or d.unit or _MEASURE_TYPE.get(d.measure or "", "currency")
        return {"company_id": self.company_id, "metric_key": plan.metric_key, "group_key": group, "kpi_key": kpi,
                "definition_ref": definition_ref, "basis_ref": basis_ref, "source_kind": kind, "locator": locator,
                "filing_types": ["10-K"] if annual else ["10-Q", "10-K"], "period_semantics": "year" if annual else "quarter",
                "unit": eff_unit, **({"effective_from": {"fiscal_year": current.fiscal_year,
                                                          "fiscal_period": current.fiscal_period}} if current else {}),
                "evidence_ids": [quote.token], "state": "candidate"}


def content_id(company_id: str, prefix: str, kind: str, key: str) -> str:
    """The backend's content address of an entity or metric key (registry.entity_id_of / metric_id_of)."""
    import hashlib
    return f"{prefix}_" + hashlib.sha256(f"{company_id}|{kind}|{key}".encode()).hexdigest()[:32]


def _term(value):
    return normalized(value) if isinstance(value, str) else value


def _period_text(period: dict | None) -> str:
    return f"{period['fiscal_year']}-{period['fiscal_period']}" if period else "its periods"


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


def establish_candidates(company_id: str, discoveries: list[Discovery], *, run_id: str, job: str, filing: str,
                         documents: list[dict], quotes: list[Quote] = (),
                         candidate_quotes: dict[str, Quote | list[Quote]] | None = None) -> dict:
    """Phase A pre-classification candidate durability (FDT-S2, AR04/AR05): builds an idempotent candidate-only
    publication request (`allow_registry_only=True`) with zero observations/events."""
    req = PublicationRequest(run_id=run_id, job=job, filing=filing)
    for doc in documents:
        req.register(doc)
    extra = [q for val in (candidate_quotes or {}).values() for q in (val if isinstance(val, (list, tuple)) else [val])]
    seen = {q.ref: q for q in (*quotes, *extra)}
    for q in seen.values():
        req.add_decision_evidence(q.item())
    for idx, d in enumerate(discoveries, 1):
        ref = f"c{idx}"
        mapped = (candidate_quotes or {}).get(d.candidate_id)
        d_quotes = list(mapped) if isinstance(mapped, (list, tuple)) else ([mapped] if mapped else [])
        print_ref = f"q_print_{d.candidate_id[5:17]}"
        if print_ref in seen and all(q.ref != print_ref for q in d_quotes):
            d_quotes.append(seen[print_ref])
        ev_ids = [q.token for q in d_quotes]
        req.add_candidate(candidate(company_id, d.kind, d.signature, d.document_ref, d.summary(), ref, ev_ids or None))
        item: dict = {"candidate": ref, "state": d.status if d.status in ("open", "held", "unsupported") else "open"}
        if ev_ids:
            item["evidence_ids"] = ev_ids
        if d.reasons or d.unclassified_reason:
            item["reason"] = ("; ".join(d.reasons) if d.reasons else d.unclassified_reason)[:500]
        req.add_candidate_state(item)
    return req.build(allow_registry_only=True)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_qname(value: object) -> bool:
    if not isinstance(value, str) or ":" not in value or any(ch.isspace() for ch in value):
        return False
    prefix, local = value.split(":", 1)
    return bool(prefix and local)


def printing_quote(discovery: Discovery, company_id: str, purpose: str = "definition", *,
                   allow_xbrl_page: bool = True) -> Quote | None:
    """Reproducible quotation of a discovery's printing across table, text, xbrl, and page evidence (AR06).
    Only emits locators satisfying Backend SQL `registry.decision_locator_problem()`."""
    current = sorted(discovery.readings, key=lambda r: r.role != "current")
    for kinds in (("table", "text"), ("xbrl", "page") if allow_xbrl_page else ()):
        for reading in current:
            for evidence in reading.evidence:
                payload = evidence.payload()
                kind, loc = payload.get("kind"), payload.get("locator")
                if payload.get("completeness") != "reproducible" or kind not in kinds or not isinstance(loc, dict):
                    continue
                if kind == "table":
                    ti, ri, rl = loc.get("table_index"), loc.get("row_index"), loc.get("row_label")
                    if not (_is_int(ti) and _is_int(ri) and isinstance(rl, str) and rl.strip()):
                        continue
                    quote, where = rl, {"table_index": ti, "row_label": rl, "row_index": ri, "column_header": loc.get("column_header")}
                elif kind == "text":
                    bi, sha, qt = loc.get("block_index"), loc.get("block_sha256"), loc.get("quote")
                    if not (_is_int(bi) and isinstance(sha, str) and len(sha) == 64 and isinstance(qt, str) and qt.strip()):
                        continue
                    quote, where = qt, {"block_index": bi, "block_sha256": sha}
                elif kind == "xbrl":
                    concept, dims, members, ctx = loc.get("concept"), loc.get("dimensions"), loc.get("members"), loc.get("context_ref")
                    has_d, has_m, has_c = isinstance(dims, dict), isinstance(members, dict), isinstance(ctx, str) and bool(ctx.strip())
                    if not _is_qname(concept) or not (has_d or has_m or has_c):
                        continue
                    printed = payload.get("printed_text") or str(reading.value)
                    quote = f"{discovery.label}: {printed}"
                    where = {"concept": concept, "printed_text": printed, **({"dimensions": dims} if has_d else {}),
                             **({"members": members} if has_m else {}), **({"context_ref": ctx} if has_c else {})}
                else:
                    page, bbox = (loc.get("page") if loc.get("page") is not None else loc.get("page_number")), loc.get("bbox")
                    if not _is_int(page) or page < 1 or not bbox:
                        continue
                    printed = payload.get("printed_text") or str(reading.value)
                    quote, where = f"{discovery.label}: {printed}", {"page": page, "bbox": bbox, "printed_text": printed}
                if not isinstance(quote, str) or not quote.strip():
                    continue
                return Quote(ref=f"q_print_{discovery.candidate_id[5:17]}", company_id=company_id, purpose=purpose,
                             document_ref=payload["document_ref"], quote=quote, kind=kind, locator=where,
                             reopened=True, reader="discovery-printing")
    return None


def view_after(view: RegistryView, request: dict) -> RegistryView:
    """The company's registry as the backend would show it once `request` is applied (local replay only): entities and
    metrics by their content-addressed IDs, the request's links and definitions, and each candidate with its latest
    state."""
    from .model import candidate_id_of

    def ident(prefix: str, kind: str, key: str) -> str:
        return content_id(view.company_id, prefix, kind, key)

    entities = list(view.entities) + [{"entity_id": ident("ent", "entity", e["entity_key"]), **e}
                                      for e in request.get("entities", [])]
    metrics = list(view.metrics) + [{"metric_id": ident("met", "metric", m["metric_key"]), "metric_key": m["metric_key"],
                                     "entity_id": ident("ent", "entity", m["entity_key"])} for m in request.get("metrics", [])]
    links = list(view.links) + [{**l, "metric_id": ident("met", "metric", l["metric_key"])} for l in request.get("series_links", [])]
    definitions = list(view.definitions) + [{**d, "metric_id": ident("met", "metric", d["metric_key"])} if d.get("metric_key")
                                            else dict(d) for d in request.get("definitions", [])]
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
    return RegistryView(view.company_id, entities, metrics, names, links, view.relationships, definitions,
                        view.bases + request.get("bases", []), view.mappings, list(candidates.values()), unresolved)
