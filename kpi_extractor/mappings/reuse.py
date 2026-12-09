"""Deterministic reuse (Workstream G §11.3): a later filing read through an applicable mapping, with no model call.

`read_later` takes a mapping as the registry lists it (`registry.company_view`, read through `RegistryView`), the period
to read and the filing's facts or parsed document, and:
1. holds unless the mapping applies to the period (`RegistryView.mapping_applies`, the client side of
   registry.mapping_applies: state active or test_active, inside its window, the series' link, definition and basis for
   the period the mapping's, and no other definition version covering the period);
2. reads with the owner refresh's own bounded reader (resolve_xbrl, resolve_table, read_text) — no AI locator, no OCR,
   no control-plane call of any kind;
3. holds a reading that fails the line's checks (owner/validate.py: unit, per-share/share rows, dash or zero, scale);
4. returns the v1-style row and its typed evidence (an XBRL record confirmed in the filing's own bytes), ready for the
   ordinary publication step (steps/publish.py), whose continuity rules then apply unchanged.

Test activation reuse is a local demonstration, not production promotion (authority.py)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from ..documents.document import Document
from ..domain.units import parse_xbrl_unit, xbrl_unit_to_descriptor
from ..owner.resolve import ONE, Fact, resolve_table, resolve_xbrl
from ..owner.sources import TableSource, XbrlSource
from ..owner.text_source import read_text, text_problems
from ..owner.validate import check
from ..registry.view import RegistryView
from ..sources.documents import SourceDocument
from ..xbrl.evidence import xbrl_evidence
from .record import MappingRecord
from .candidates import _currency_problem
from .replay import _DURATION

READER_PATH = "registry_mapping"


@dataclass
class LaterReading:
    status: str                         # "read" | "held"
    reason: str = ""
    value: float | None = None
    row: dict | None = None
    evidence: tuple = ()
    documents: tuple[dict, ...] = ()
    model_calls: int = 0                # always 0: nothing here can call a model
    locator: dict = field(default_factory=dict)


def read_later(view: RegistryView, mapping: dict, template: dict, *, fiscal_year: str, fiscal_period: str, period_end: date,
               accession: str, facts: list[Fact] | None = None, document: Document | None = None,
               registration: SourceDocument | None = None, raw: bytes | None = None) -> LaterReading:
    """One period of a later filing through one mapping (`mapping` as company_view lists it). `template` is the series'
    row as the owner left it (labels, unit, currency); only period and value change."""
    period = {"fiscal_year": fiscal_year, "fiscal_period": fiscal_period}
    if (why := view.mapping_applies(mapping, period)) is not None:
        return LaterReading("held", f"mapping not applicable: {why}")
    record = MappingRecord.from_view(mapping, template.get("metric_key", ""), view.company_id)
    source = record.owner_source()
    duration = _DURATION[record.period_semantics]
    row = {**template, "fiscal_year": fiscal_year, "fiscal_period": fiscal_period, "period_end": period_end.isoformat(),
           "source_accession": accession, "validation_status": "verified",
           **({"unit_descriptor": record.unit_descriptor} if record.unit_descriptor is not None else {})}
    if isinstance(source, XbrlSource):
        got = resolve_xbrl(facts or [], source, period_end, duration)
        problems = check(row | {"value": None}, source, got) if got.status == ONE else []
        if got.status == ONE and got.fact is not None and (unit := _currency_problem(got.fact, row)):
            problems.append(unit)
    elif isinstance(source, TableSource):
        got = resolve_table(document, source, period_end, duration)
        problems = check(row | {"value": None}, source, got, document) if got.status == ONE else []
    else:
        got = read_text(document, source, (fiscal_year, fiscal_period)).found
        problems = text_problems(row | {"value": None}, source, got) if got.status == ONE else []
    if got.status != ONE:
        return LaterReading("held", f"the mapping reads no single figure: {got.reason}")
    if problems:
        return LaterReading("held", "; ".join(problems))
    evidence: tuple = ()
    if isinstance(source, XbrlSource) and got.fact is not None and isinstance(got.fact.row, dict) \
            and (fact := got.fact.row.get("xbrl_fact")) is not None:
        if template.get("currency"):
            fact_cur, _, _ = parse_xbrl_unit(fact.unit)
            if fact_cur != template["currency"].upper():
                return LaterReading("held", f"the fact is in {fact.unit}, the series in {template['currency']}")
        if "unit_descriptor" not in row and (inferred := xbrl_unit_to_descriptor(fact.unit)) is not None:
            row["unit_descriptor"] = inferred.to_dict()
        evidence = (xbrl_evidence(fact, registration, raw),)
    value = int(got.value) if float(got.value).is_integer() else got.value
    return LaterReading("read", "", got.value, row | {"value": value}, evidence,
                        (registration.payload(),) if registration is not None else (), 0, got.locator)
