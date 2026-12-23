"""XBRL evidence (contract v2, kind "xbrl"): the fact as the filing tags it, and reopening it in the filing's bytes.

A fact is identified by its concept, its context (period, entity and dimensions as the document's own context states
them), its unit and its decimals; for Inline XBRL also its element id and `ix` scale, sign and format. Nothing here finds a
fact by its value: a fact is located by context reference and concept (and the unit), and the context's period and
dimensions must then equal the locator's, so a same-valued fact of another member or period is never taken for it.

Two ways in, both carrying the provenance the filing gives: `facts_in(raw)` reads facts directly from an Inline XBRL
document or an XBRL instance, and `fact_from_frame_row` adapts a row of the edgartools facts frame the readers already
use (its `fact_id`, `context_ref`, `unit_ref`, `decimals`, period and `dim_*` columns), which `confirm_in_document` then
checks against the document's own context before anything is claimed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterator

from lxml import etree

from ..evidence import Evidence, XbrlLocator, config_fingerprint
from ..sources.documents import SourceDocument, assemble_evidence

READER = "xbrl"
INLINE_NAMESPACES = ("http://www.xbrl.org/2013/inlineXBRL", "http://www.xbrl.org/2008/inlineXBRL")
_XBRLI = "http://www.xbrl.org/2003/instance"
_XBRLDI = "http://xbrl.org/2006/xbrldi"
_LINK = "http://www.xbrl.org/2003/linkbase"
_CONFIG = {"parser": "lxml-xml", "entities": "not resolved", "inline_namespaces": list(INLINE_NAMESPACES),
           "located_by": ["context_ref", "concept", "unit_ref", "fact_id when given"],
           "must_equal": ["period", "dimensions", "entity", "unit", "decimals", "ix scale, sign, format"],
           "text": "element text, outer whitespace trimmed; numeric facts only", "version": 1}
READER_CONFIG = config_fingerprint(_CONFIG)


@dataclass(frozen=True)
class XbrlFact:
    """One numeric fact with everything the locator needs. `printed_text` is the Inline XBRL element's text, or the
    instance's value text when the filing has no inline document."""
    concept: str
    dimensions: dict[str, str]
    period: dict[str, str]
    context_ref: str
    unit_ref: str
    unit: str
    decimals: str
    printed_text: str | None
    entity: str | None = None
    fact_id: str | None = None
    ix: dict | None = None

    def locator(self) -> XbrlLocator:
        return XbrlLocator(concept=self.concept, dimensions=dict(self.dimensions), period=dict(self.period),
                           context_ref=self.context_ref, unit_ref=self.unit_ref, unit=self.unit, decimals=self.decimals,
                           entity=self.entity, fact_id=self.fact_id, ix=self.ix)


class _Document:
    """A parsed Inline XBRL document or instance: its contexts and units by id, and its numeric fact elements."""

    def __init__(self, raw: bytes):
        parser = etree.XMLParser(recover=True, huge_tree=True, resolve_entities=False, no_network=True)
        self.root = etree.fromstring(raw, parser)
        self.contexts: dict[str, etree._Element] = {}
        self.units: dict[str, str] = {}
        self.facts: list[etree._Element] = []
        self.by_key: dict[tuple[str, str], list[etree._Element]] = {}
        if self.root is None:
            return
        instance = self.root.tag == f"{{{_XBRLI}}}xbrl"
        for element in self.root.iter():
            tag = element.tag
            if not isinstance(tag, str):
                continue
            namespace, _, local = tag[1:].partition("}") if tag.startswith("{") else ("", "", tag)
            if namespace == _XBRLI and local == "context" and element.get("id"):
                self.contexts.setdefault(element.get("id"), element)
            elif namespace == _XBRLI and local == "unit" and element.get("id"):
                self.units.setdefault(element.get("id"), _unit_text(element))
            elif namespace in INLINE_NAMESPACES and local == "nonFraction" and element.get("contextRef"):
                self.facts.append(element)
                self.by_key.setdefault((element.get("contextRef"), _concept_of(element)), []).append(element)
            elif instance and element.getparent() is self.root and namespace not in (_XBRLI, _LINK) \
                    and element.get("contextRef") and element.get("unitRef"):
                self.facts.append(element)
                self.by_key.setdefault((element.get("contextRef"), _concept_of(element)), []).append(element)


def _open(raw: bytes) -> _Document | None:
    try:
        document = _Document(raw)
    except (etree.XMLSyntaxError, ValueError):
        return None
    return document if document.root is not None else None


def _measure(text: str) -> str:
    """A measure as the contract names it: `iso4217:USD`, and the instance namespace's own `shares` and `pure` bare."""
    text = text.strip()
    return text[len("xbrli:"):] if text.startswith("xbrli:") else text


def _unit_text(unit: etree._Element) -> str:
    """The unit resolved: its measure, or numerator/denominator ("iso4217:USD/shares") for a ratio."""
    measures = [_measure(m.text) for m in unit.iterfind(f"{{{_XBRLI}}}measure") if m.text]
    if measures:
        return measures[0]
    divide = unit.find(f"{{{_XBRLI}}}divide")
    if divide is None:
        return ""
    parts = [" ".join(_measure(m.text) for m in divide.iterfind(f".//{{{_XBRLI}}}{side}//{{{_XBRLI}}}measure") if m.text)
             for side in ("unitNumerator", "unitDenominator")]
    return "/".join(parts)


def _concept_of(element: etree._Element) -> str:
    name = element.get("name")
    if name:  # Inline XBRL: the name attribute, as the filing prefixes it
        return name.strip()
    local = etree.QName(element).localname
    return f"{element.prefix}:{local}" if element.prefix else local


def _context(context: etree._Element) -> tuple[str | None, dict[str, str], dict[str, str]]:
    """The context's entity (the identifier text), dimensions and period, exactly as the document states them."""
    identifier = context.find(f".//{{{_XBRLI}}}identifier")
    entity = identifier.text.strip() if identifier is not None and identifier.text else None
    dimensions: dict[str, str] = {}
    for member in context.iterfind(f".//{{{_XBRLDI}}}explicitMember"):
        if member.get("dimension") and member.text:
            dimensions[member.get("dimension").strip()] = member.text.strip()
    for member in context.iterfind(f".//{{{_XBRLDI}}}typedMember"):
        if member.get("dimension"):
            dimensions[member.get("dimension").strip()] = "".join(member.itertext()).strip()
    period: dict[str, str] = {}
    instant = context.find(f"{{{_XBRLI}}}period/{{{_XBRLI}}}instant")
    start = context.find(f"{{{_XBRLI}}}period/{{{_XBRLI}}}startDate")
    end = context.find(f"{{{_XBRLI}}}period/{{{_XBRLI}}}endDate")
    if instant is not None and instant.text:
        period = {"instant": instant.text.strip()[:10]}
    elif start is not None and end is not None and start.text and end.text:
        period = {"start": start.text.strip()[:10], "end": end.text.strip()[:10]}
    return entity, dimensions, period


def _ix(element: etree._Element) -> dict | None:
    if etree.QName(element).namespace not in INLINE_NAMESPACES:
        return None
    return {"scale": element.get("scale"), "sign": element.get("sign"), "format": element.get("format")}


def _cik(entity: str | None) -> str | None:
    """The identifier as a CIK without its zero padding ("0000320193" is 320193); any other identifier as printed."""
    return entity.lstrip("0") or "0" if entity and entity.isdigit() else entity


def _same_entity(left: str | None, right: str | None) -> bool:
    if not left or not right:
        return left == right
    digits = lambda text: re.sub(r"\D", "", text).lstrip("0")
    return digits(left) == digits(right) if digits(left) and digits(right) else left == right


def _printed(element: etree._Element) -> str:
    return "".join(element.itertext()).strip()


def _decimals(element: etree._Element) -> str | None:
    value = element.get("decimals")
    return value.strip() if value else None


def _fact_of(document: _Document, element: etree._Element) -> XbrlFact | None:
    context = document.contexts.get(element.get("contextRef", ""))
    decimals = _decimals(element)
    unit_ref = element.get("unitRef")
    if context is None or decimals is None or unit_ref is None or unit_ref not in document.units:
        return None
    entity, dimensions, period = _context(context)
    if not period:
        return None
    return XbrlFact(concept=_concept_of(element), dimensions=dimensions, period=period, context_ref=element.get("contextRef"),
                    unit_ref=unit_ref, unit=document.units[unit_ref], decimals=decimals, printed_text=_printed(element) or None,
                    entity=_cik(entity), fact_id=element.get("id"), ix=_ix(element))


def facts_in(raw: bytes) -> Iterator[XbrlFact]:
    """Every numeric fact of an Inline XBRL document or instance that has the context, unit and decimals a locator
    needs (a fact with `precision` instead of `decimals`, or no unit, is skipped: it cannot be located)."""
    document = _open(raw)
    for element in document.facts if document else ():
        if fact := _fact_of(document, element):
            yield fact


def _candidates(document: _Document, locator: XbrlLocator) -> list[etree._Element]:
    found = []
    for element in document.by_key.get((locator.context_ref, locator.concept), ()):
        if element.get("unitRef") != locator.unit_ref:
            continue
        if locator.fact_id is not None and element.get("id") != locator.fact_id:
            continue
        found.append(element)
    return found


def reopen_xbrl(locator: XbrlLocator, raw_bytes: bytes, *, _document: _Document | None = None) -> str | None:
    """The fact's printed text found again in the document's bytes, or None. The fact is looked up by context reference,
    concept and unit (and element id when the locator has one); the context's period, entity and dimensions, the unit,
    the decimals and, for Inline XBRL, the scale, sign and format must all equal the locator's. Several elements with
    the same context and concept that print different text are ambiguous without a fact id: None."""
    document = _document if _document is not None else _open(raw_bytes)
    context = document.contexts.get(locator.context_ref) if document else None
    if context is None:
        return None
    entity, dimensions, period = _context(context)
    if dimensions != dict(locator.dimensions) or period != dict(locator.period):
        return None
    if locator.entity is not None and not _same_entity(entity, locator.entity):
        return None
    if document.units.get(locator.unit_ref) != locator.unit:
        return None
    texts = set()
    for element in _candidates(document, locator):
        if _decimals(element) != locator.decimals:
            continue
        if locator.ix is not None and (_ix(element) or {}) != {"scale": locator.ix.get("scale"), "sign": locator.ix.get("sign"),
                                                                "format": locator.ix.get("format")}:
            continue
        if locator.ix is None and _ix(element) is not None:
            continue
        if text := _printed(element):
            texts.add(text)
    return texts.pop() if len(texts) == 1 else None


def fact_from_frame_row(row, dimension_columns: list[str] | None = None) -> XbrlFact | None:
    """A fact from a row of the edgartools facts frame (the frame the readers use): concept, context, unit, decimals,
    period and `dim_<prefix>_<Axis>` columns. None when the row lacks what a locator needs. Its `printed_text` is the
    frame's instance value, which `confirm_in_document` replaces by the document's printed text."""
    def get(name):
        value = row.get(name) if hasattr(row, "get") else None
        return None if value is None or (isinstance(value, float) and value != value) or str(value) in ("", "nan", "None", "<NA>", "NaT") else value

    columns = dimension_columns if dimension_columns is not None else [str(c) for c in getattr(row, "index", row) if str(c).startswith("dim_")]
    dimensions = {}
    for column in columns:
        member = get(column)
        match = re.match(r"^dim_([^_]+)_(.+)$", column)
        if member is not None and match:
            dimensions[f"{match.group(1)}:{match.group(2)}"] = str(member)
    start, end, instant = get("period_start"), get("period_end"), get("period_instant")
    if start and end and get("period_type") != "instant":
        period = {"start": str(start)[:10], "end": str(end)[:10]}
    elif instant or end:
        period = {"instant": str(instant or end)[:10]}
    else:
        period = {}
    decimals, concept, context, unit_ref = get("decimals"), get("concept"), get("context_ref"), get("unit_ref")
    if not (concept and context and unit_ref and decimals is not None and period):
        return None
    try:
        decimals = str(int(float(decimals)))
    except (TypeError, ValueError, OverflowError):
        decimals = str(decimals).upper()
    currency = get("currency")
    unit = f"iso4217:{currency}" if currency else str(unit_ref)
    concept = str(concept)
    if ":" not in concept and "_" in concept:
        concept = concept.replace("_", ":", 1)
    value = get("value")
    return XbrlFact(concept=concept, dimensions=dimensions, period=period, context_ref=str(context), unit_ref=str(unit_ref),
                    unit=unit, decimals=decimals, printed_text=None if value is None else str(value),
                    entity=None if get("entity_identifier") is None else str(get("entity_identifier")),
                    fact_id=None if get("fact_id") is None else str(get("fact_id")))


def confirm_in_document(fact: XbrlFact, raw_bytes: bytes, *, _document: _Document | None = None) -> XbrlFact | None:
    """The document's own fact for a frame's fact: found by context reference and concept (and the id when the frame
    has one), and kept only if the document's context agrees with the frame's period and dimensions. The document's
    unit, decimals, entity, element id, `ix` and printed text replace the frame's. None when the document does not state
    it the same way: nothing is taken from a matching value."""
    document = _document if _document is not None else _open(raw_bytes)
    context = document.contexts.get(fact.context_ref) if document else None
    if context is None:
        return None
    _entity, dimensions, period = _context(context)
    if dimensions != fact.dimensions or period != fact.period:
        return None
    found = [built for element in document.by_key.get((fact.context_ref, fact.concept), ())
             if (fact.fact_id is None or element.get("id") == fact.fact_id)
             and (built := _fact_of(document, element)) is not None]
    return found[0] if len({(f.printed_text, f.unit_ref, f.decimals) for f in found}) == 1 else None


def xbrl_evidence(fact: XbrlFact, source: SourceDocument | None = None, raw_bytes: bytes | None = None, *,
                  disclosure_role: str = "direct", unit_text: str | None = None, scale_text: str | None = None,
                  _document: _Document | None = None) -> Evidence:
    """The evidence for a chosen fact. With the registered document's bytes (their hash must be the registration's), the
    locator is reopened there and a match makes the record reproducible; with no bytes, other bytes, or a reopening that
    finds another text, it is partial."""
    locator = fact.locator()
    reopened = reopen_xbrl(locator, raw_bytes, _document=_document) if source is not None and source.matches(raw_bytes) else None
    return assemble_evidence(locator=locator, printed_text=fact.printed_text, reader=READER, reader_config=READER_CONFIG,
                             source=source, reopened_text=reopened, disclosure_role=disclosure_role, unit_text=unit_text,
                             scale_text=scale_text)
