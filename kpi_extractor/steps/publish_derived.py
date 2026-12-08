"""Derived figures on their way to L5 (steps/publish.py's derived half): each becomes a derivation (domain/derivation.py)
only when every input is an observation with its serving event and availability, and the rule gives the stored figure
exactly; otherwise it stays v1-only or is held, with its outcome.

Inputs come from two places:
- served observations: one the log serves (`l5_slots`), or one this same request publishes (the year beside its
  fourth quarter), named by its ID or ref and its event;
- supporting observations (contract v2 section 8.1): a printed figure that is no customer series, read in this run from
  its own document with reproducible evidence (`DerivedReading.inputs`): the nine months a fourth quarter is the year
  less (`q4_from_fy_less_9m`, fiscal period `9M`), a chart's printed share and total (`share_of_total`). It is
  published in the same request (`role: "supporting"`, reason `calculation_input`, the series' own keys) before the
  derived figure, which cites it by `o<n>` and `#n`. One the log already serves with the same figure is cited as it is.
  One it serves with another figure is corrected only when the reading is the same printing place read again (its XBRL
  fact or owner mapping, `misread_value`),
  with the derived figure corrected in the same batch (`input_corrected`); otherwise both are held (`input_changed`).
- `share_of_total` needs both inputs' reproducible evidence to cite one common document (contract v2 section 8.5): the
  slide that prints the share and the total together. Otherwise the amount is held (`no_common_document`).
No ID is ever invented: an input named by label or period alone gives no derivation.

Registry safeguard (Phase 3, when the slot book carries the company's `RegistryView`): a share of a total or a
remainder also needs the TOTAL and every component related in the registry (`registry_relation_problem`): each series
established for the period, the component's business entity a member of the TOTAL's entity (its parent), the same
measure, links on the derived figure's basis, and no recorded definition or basis change of either series covering the
period. Same issuer, group, basis and document never relate two figures by themselves; without that relation the
derived figure is held (`inputs_unrelated`).
"""
from __future__ import annotations

import re

from dataclasses import dataclass, field, replace

from ..domain.derivation import (DerivationRefused, DerivationValue, IncompleteLineage, derivation_evidence, exact,
                                 fy_from_quarters, h2_from_fy_less_h1, q4_from_fy_less_9m, q4_from_fy_less_q1_q3,
                                 share_of_total)
from ..ops.slots import names_series, same_figure
from ..registry.view import covers
from .publish import Batch, EvidencedReading, _key, path_of, reason_of

CALC_CONFIG = {"rules": "domain/derivation.py"}
_PENDING = ("o_pending", "#1")   # an input this request will publish: its ref and event are known once it is placed


@dataclass(frozen=True)
class DerivedReading:
    """A derived v1 row and the inputs this run read for it with their own evidence (`inputs`, by the rule's input name:
    "9M", "SHARE", "TOTAL"; each a supporting `EvidencedReading`). Inputs it does not carry are served observations.
    `mapping_ref` is the owner mapping that chose every input's place, stated on the derivation's record."""
    row: dict
    inputs: dict = field(default_factory=dict)
    mapping_ref: str | None = None
    path: str = ""
    hold: str = ""                     # why this run could not read an input (kept as the outcome's detail)
    evidence: tuple = ()
    role: str | None = None


def as_derived(entry, owner: bool = False) -> DerivedReading | EvidencedReading:
    if isinstance(entry, (DerivedReading, EvidencedReading)):
        return entry if entry.path else replace(entry, path=path_of(entry.row, owner))
    return DerivedReading(entry, path=path_of(entry, owner))


# Each rule: the builder, its inputs (keyword, contract name, the input's period; None: the derived row's own period), and
# the places the stored figure was rounded to.
_RULES = {
    "h2": (h2_from_fy_less_h1, (("fy", "FY", "FY"), ("h1", "H1", "H1")), 2),
    "q4_quarters": (q4_from_fy_less_q1_q3, (("fy", "FY", "FY"), ("q1", "Q1", "Q1"), ("q2", "Q2", "Q2"), ("q3", "Q3", "Q3")),
                    None),
    "fy_sum": (fy_from_quarters, (("q1", "Q1", "Q1"), ("q2", "Q2", "Q2"), ("q3", "Q3", "Q3"), ("q4", "Q4", "Q4")), None),
    "q4_9m": (q4_from_fy_less_9m, (("fy", "FY", "FY"), ("nine_months", "9M", "9M")), None),
    "share": (share_of_total, (("share_", "SHARE", None), ("total_", "TOTAL", None)), 2),
}


def _rule(item: DerivedReading):
    row = item.row
    locator, period = row.get("locator") or {}, row["fiscal_period"]
    how = locator.get("derived_as")
    if "SHARE" in item.inputs:
        return "share", None
    if period == "Q4" and ("9M" in item.inputs or how == "year less its first nine months" or "nine_months" in locator):
        # The owner refresh stores FY - 9M rounded to 2 places; domain/derive.py stores the difference as it is.
        return "q4_9m", 2 if locator.get("source") == "owner_sources" else None
    if period == "H2" and how == "FY - H1":
        return "h2", None
    if period == "Q4" and how == "year less its quarters":
        return "q4_quarters", None
    if period == "FY" and how == "sum of its quarters":
        return "fy_sum", None
    return None, None


def _served(batch: Batch, row: dict, period: str) -> DerivationValue | None:
    probe = {**row, "fiscal_period": period}
    basis = batch.book.basis_of(batch.company, probe)
    if (here := batch.placed.get(_key(probe))) is not None:     # published by this very request
        ref, event, value, evidence = here
        return DerivationValue(exact(value["value"]), value["unit"], value.get("currency"), basis, str(value["fiscal_year"]),
                               period, ref, event, evidence.source_published_at, evidence.source_published_precision,
                               evidence.source_published_confidence, evidence.source_published_zone)
    head = batch.book.head(batch.company, probe, basis)
    if head is None or head.get("observation_id") is None or head.get("head_type") == "WITHDRAW" or head.get("role"):
        return None
    return DerivationValue(exact(head["value"]), head["unit"], head.get("currency"), basis, str(head["fiscal_year"]), period,
                           head["observation_id"], head["head_event_id"], head.get("available_at"),
                           head.get("available_precision") or "unknown", head.get("available_confidence") or "unknown",
                           head.get("available_zone"))


@dataclass
class _Support:
    """A supporting input's plan: cite what the log serves, publish it, or correct it."""
    name: str
    reading: EvidencedReading
    basis: str
    action: str                        # cite | publish | correct
    head: dict | None = None
    value: DerivationValue | None = None


def _support(batch: Batch, name: str, reading: EvidencedReading, target_basis: str) -> tuple[_Support | None, str, str]:
    """The plan for one supporting input, or (None, reason, why)."""
    proven = tuple(e for e in reading.evidence if e.completeness == "reproducible")
    if not proven:
        return None, "input_evidence_partial", f"{name} has no reproducible evidence of its own reading"
    basis = target_basis
    head = batch.book.head(batch.company, reading.row, basis)
    serving = head is not None and head.get("observation_id") is not None and head.get("head_type") != "WITHDRAW"
    if serving and head.get("role") != "supporting":
        return None, "input_slot_served", f"{name}'s slot serves a customer observation, not a supporting one"
    if serving and same_figure(head, reading.row):
        value = DerivationValue(exact(head["value"]), head["unit"], head.get("currency"), basis, str(head["fiscal_year"]),
                                reading.row["fiscal_period"], head["observation_id"], head["head_event_id"],
                                head.get("available_at"), head.get("available_precision") or "unknown",
                                head.get("available_confidence") or "unknown", head.get("available_zone"))
        return _Support(name, reading, basis, "cite", head, value), "", ""
    if serving:
        # The same printing place read again (its XBRL fact or owner mapping) giving another figure is a misreading;
        # anything else (another document, a restatement) is left for review.
        same_place, _ = batch.book.attach({**head, "value": reading.row["value"]}, reading.row, proven)
        if not same_place:
            return None, "input_changed", (f"the log serves {name} {head.get('value')}, the reading gives "
                                           f"{reading.row['value']} from another place: left for review")
        return _Support(name, reading, basis, "correct", head, _pending(reading, basis, proven)), "", ""
    decision = batch.book.decide(batch.company, reading.row, proven)
    if problem := batch.problem(reading, replace(decision, basis_ref=basis), role="supporting"):
        return None, reason_of(problem), f"{name}: {problem}"
    return _Support(name, reading, basis, "publish", head, _pending(reading, basis, proven)), "", ""


def _pending(reading: EvidencedReading, basis: str, proven: tuple) -> DerivationValue:
    first = proven[0]
    return DerivationValue.from_row(reading.row, basis_ref=basis, observation_id=_PENDING[0], event_id=_PENDING[1],
                                    available_at=first.source_published_at,
                                    available_precision=first.source_published_precision,
                                    available_confidence=first.source_published_confidence,
                                    available_zone=first.source_published_zone)


def _common_document(supports: dict[str, _Support], inputs: dict[str, DerivationValue]) -> str | None:
    """Why a share and its total do not cite one common document (contract v2 section 8.5), or None."""
    documents = []
    for name in ("SHARE", "TOTAL"):
        support = supports.get(name)
        if support is None:
            return f"{name} is a served observation whose evidence is not this run's reading"
        documents.append({e.document_ref for e in support.reading.evidence if e.completeness == "reproducible"})
    return None if documents[0] & documents[1] else "the share and the total are printed in different documents"


def _printed_line(evidence) -> str | None:
    """The line a share's own printing names: a page label's series, a table cell's row label."""
    locator = evidence.payload().get("locator") or {}
    if evidence.kind == "page":
        return (locator.get("label") or {}).get("series")
    if evidence.kind == "table":
        return locator.get("row_label")
    return None


def _same(text: str | None, other: str | None) -> bool:
    """The backend's rule (contract v2 section 8.5): equal ignoring case and all whitespace (OCR reads "South Korea" as
    "SouthKorea"); nothing looser."""
    squash = lambda value: re.sub(r"\s+", "", value).casefold()
    return text is not None and other is not None and squash(text) == squash(other)


def cross_series_problem(item: DerivedReading, basis_ref: str) -> str | None:
    """Why a share of a total (or a remainder) does not combine figures of one breakdown (contract v2 section 8.5), or
    None: SHARE, TOTAL and the derived figure share their group and basis, TOTAL is an amount, and SHARE's own printing
    names the derived line. A remainder's inputs share the derived figure's group and basis, and none is the TOTAL's
    series. Two figures printed in one document are never related by that alone."""
    row = item.row
    inputs = item.inputs
    for name, reading in inputs.items():
        if reading.row.get("group_key") != row.get("group_key"):
            return f"{name} is of group {reading.row.get('group_key')}, the derived figure of {row.get('group_key')}"
        if reading.basis_ref is not None and reading.basis_ref != basis_ref:
            return f"{name} is on basis {reading.basis_ref}, the derived figure on {basis_ref}"
    if "SHARE" in inputs:
        total = inputs.get("TOTAL")
        if total is not None and total.row.get("unit") in ("percent", "ratio"):
            return f"TOTAL is a {total.row.get('unit')}, not an amount"
        lines = {_printed_line(e) for e in inputs["SHARE"].evidence if e.completeness == "reproducible"}
        if not any(_same(line, row.get("kpi_label")) for line in lines):
            return (f"the share's printed label names {', '.join(sorted(str(x) for x in lines))}, not the derived line "
                    f"{row.get('kpi_label')!r}")
    if "TOTAL" in inputs and any(name.startswith("ROW") and (reading.row.get("kpi_key") == inputs["TOTAL"].row.get("kpi_key"))
                                 for name, reading in inputs.items()):
        return "a remainder's row is the TOTAL's own series"
    return None


def registry_relation_problem(view, item: DerivedReading, basis_ref: str) -> str | None:
    """Why the registry does not relate a share's (or a remainder's) TOTAL and components, or None. `view` is the
    company's RegistryView; None keeps the Phase 2 structural checks alone."""
    if view is None or "TOTAL" not in item.inputs:
        return None
    row = item.row
    period = {"fiscal_year": str(row["fiscal_year"])[:4], "fiscal_period": row["fiscal_period"]}
    total = item.inputs["TOTAL"].row
    components = [row] + [r.row for name, r in item.inputs.items() if name.startswith("ROW")]

    def established(series_row: dict, what: str) -> tuple[dict | None, str | None]:
        series = (series_row["group_key"], series_row["kpi_key"])
        links = [l for l in view.links_of(*series, period) if l["status"] == "established"]
        if not links or view.certainty(*series) != "resolved":
            return None, f"{what} {series[0]}.{series[1]} has no established registry identity for the period"
        link = links[0]
        if link.get("basis_ref") and link["basis_ref"] != basis_ref:
            return None, f"{what} is linked on basis {link['basis_ref']}, the derived figure is on {basis_ref}"
        for relationship in view.relationships_of(*series):
            if relationship["type"] in ("REDEFINED", "BASIS_CHANGE", "SPLIT", "MERGED", "RECLASSIFIED") and \
                    covers(relationship.get("effective_from"), relationship.get("effective_to"), period):
                return None, f"{what}'s definition or basis changed ({relationship['type']}) over the period"
        return view.metric(link["metric_id"]), None

    total_metric, why = established(total, "TOTAL")
    if why:
        return why
    for component in components:
        metric, why = established(component, "the component")
        if why:
            return why
        entity = view.entity(metric.get("entity_id")) or {}
        if not total_metric.get("entity_id") or entity.get("parent_entity_id") != total_metric.get("entity_id"):
            return (f"{component['group_key']}.{component['kpi_key']}'s entity is not a member of the TOTAL's entity in "
                    f"the registry")
        if (metric.get("measure") or None) != (total_metric.get("measure") or None):
            return f"the component measures {metric.get('measure')}, the TOTAL {total_metric.get('measure')}"
    return None


def place_derived(batch: Batch, item: DerivedReading) -> None:
    """One derived row: a derivation published (with its supporting inputs), held, or left v1-only, with its outcome."""
    rule, places = _rule(item)
    if rule is None and item.hold:
        batch.outcome(item, "held", "inputs_unread", item.hold)
        return
    if rule is None:
        how = (item.row.get("locator") or {}).get("derived_as") or "its rule"
        batch.outcome(item, "v1_only", "no_rule", f"{how} has no rule with served or supporting inputs")
        return
    build, names, default_places = _RULES[rule]
    places = places if rule == "q4_9m" else default_places
    target = batch.book.decide(batch.company, item.row, ())
    if rule == "share" and (why := cross_series_problem(item, target.basis_ref)
                            or registry_relation_problem(getattr(batch.book, "registry", {}).get(batch.company), item,
                                                         target.basis_ref)):
        batch.outcome(item, "held", "inputs_unrelated", why)
        return
    inputs: dict[str, DerivationValue] = {}
    supports: dict[str, _Support] = {}
    for keyword, name, period in names:
        if name in item.inputs:
            support, reason, why = _support(batch, name, item.inputs[name], target.basis_ref)
            if support is None:
                batch.outcome(item, "held", reason, why)
                return
            supports[name], inputs[keyword] = support, support.value
        elif (value := _served(batch, item.row, period or item.row["fiscal_period"])) is not None:
            inputs[keyword] = value
        else:
            detail = item.hold or f"input {name} is neither served nor read in this run with its own evidence"
            batch.outcome(item, "v1_only" if not item.inputs and not item.hold else "held", "inputs_not_served", detail)
            return
    if rule == "share" and (why := _common_document(supports, inputs)):
        batch.outcome(item, "held", "no_common_document", why)
        return
    try:
        result = build(**inputs, rounding=places)
    except DerivationRefused as error:
        batch.outcome(item, "held", "derivation_refused", str(error))
        return
    if result.value != exact(item.row["value"]):
        batch.outcome(item, "held", "rule_differs", f"the rule gives {result.value}, the stored figure is {item.row['value']}")
        return
    correcting = any(s.action == "correct" for s in supports.values())
    try:
        draft = _evidence(result, item)
    except IncompleteLineage as error:
        batch.outcome(item, "v1_only", "inputs_not_served", str(error))
        return
    decision = batch.book.decide(batch.company, item.row, (draft,))
    head = batch.book.head(batch.company, item.row, decision.basis_ref)
    if correcting and (head is None or head.get("observation_id") is None or head.get("head_type") == "WITHDRAW"):
        batch.outcome(item, "held", "input_changed", "a corrected input's derived figure is not served, so it is not corrected")
        return
    if not correcting and decision.action == "hold":
        batch.outcome(item, "held", decision.reason, decision.why)
        return
    if not correcting and decision.action == "add":
        batch.add(_as_reading(item, draft), decision)
        return
    _commit(batch, item, build, inputs, supports, places, decision, head if correcting else None)


def _evidence(result, item: DerivedReading):
    from ..sources.documents import reader_version

    evidence = derivation_evidence(result, reader_version=reader_version(), config=CALC_CONFIG)
    return replace(evidence, mapping_ref=item.mapping_ref) if names_series(item.mapping_ref, item.row) else evidence


def _as_reading(item: DerivedReading, evidence) -> EvidencedReading:
    return EvidencedReading(item.row, (evidence,), path=item.path)


def _commit(batch: Batch, item: DerivedReading, build, inputs: dict, supports: dict, places, decision, corrected) -> None:
    """Publishes (or corrects) the supporting inputs, then the derived figure citing them by ref and event."""
    keyword_of = {name: keyword for keyword, name, _ in _RULES[_rule(item)[0]][1]}
    related = []
    for name, support in supports.items():
        if support.action == "cite":
            continue
        reading = replace(support.reading, path=support.reading.path or item.path, role="supporting")
        if support.action == "publish":
            ref, event = batch.observe(reading, replace(decision, basis_ref=support.basis, predecessor_event_id=None,
                                                        related_event_ids=()), role="supporting",
                                       reason_code="calculation_input")
        else:
            ref = batch.record(reading, replace(decision, basis_ref=support.basis), "supporting", reading.evidence)
            event = batch.request.correct(ref, replaces_observation_id=support.head["observation_id"],
                                          predecessor_event_id=support.head["head_event_id"], reason_code="misread_value",
                                          proof=(f"{ref}#0",))
            related.append(event)
        batch.outcome(reading, "published", "corrected" if support.action == "correct" else "calculation_input",
                      in_request=True)
        inputs[keyword_of[name]] = replace(support.value, observation_id=ref, event_id=event)
    result = build(**inputs, rounding=places)
    evidence = _evidence(result, item)
    reading = _as_reading(item, evidence)
    if problem := batch.problem(reading, decision):
        batch.outcome(item, "held", reason_of(problem), problem)
        return
    if corrected is None:
        batch.observe(reading, decision)
    else:
        ref = batch.record(reading, decision, None, (evidence,))
        batch.request.correct(ref, replaces_observation_id=corrected["observation_id"],
                              predecessor_event_id=corrected["head_event_id"], reason_code="input_corrected",
                              proof=(f"{ref}#0",), related_event_ids=tuple(related))
    batch.outcome(replace(item, evidence=(evidence,)), "published", "input_corrected" if corrected else "", in_request=True)


# --- the paths' inputs ---------------------------------------------------------------------------------------------------

def nine_months_row(row: dict, value, period_end, accession: str | None, filed_at=None) -> dict:
    """The supporting nine months' row of a fourth quarter: the same series keys, fiscal period `9M`, its own value."""
    return {"group_key": row["group_key"], "kpi_key": row["kpi_key"], "fiscal_year": row["fiscal_year"],
            "fiscal_period": "9M", "period_end": str(period_end)[:10], "value": value, "unit": row.get("unit"),
            "currency": row.get("currency"), "validation_status": "verified", "method": "supporting",
            "source_accession": accession, "filed_at": str(filed_at)[:10] if filed_at else None}


def owner_derived(rows: list[dict], entries: list[tuple[dict, dict]]) -> list:
    """The owner refresh's derived rows for publication: a fourth quarter whose year and nine months were read in this
    run carries the nine months as a supporting input (with the owner mapping both readings share); the rest stay plain
    derived rows, whose inputs must be served."""
    read = {id(row): inputs for row, inputs in entries}
    out: list = []
    for row in rows:
        inputs = read.get(id(row))
        if not inputs or "9M" not in inputs:
            out.append(row)
            continue
        nine, evidence, part = inputs["9M"]
        if evidence is None:
            out.append(DerivedReading(row, path="owner_fy_less_9m", hold="the nine months' reading has no single place "
                                                                         "to evidence (a sum of facts or no figure)"))
            continue
        supporting = EvidencedReading(
            nine_months_row(row, nine.found.value, nine.ref.period_end, nine.ref.accession, nine.ref.filed), (evidence,),
            documents=(part.source.payload(),) if part is not None else (), path="owner_fy_less_9m", role="supporting")
        year = inputs.get("FY")
        shared = evidence.mapping_ref if year and year[1] is not None and year[1].mapping_ref == evidence.mapping_ref else None
        out.append(DerivedReading(row, {"9M": supporting}, mapping_ref=shared, path="owner_fy_less_9m"))
    return out
