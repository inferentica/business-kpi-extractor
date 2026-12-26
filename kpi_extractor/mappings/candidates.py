"""Candidate mappings from verified readings (Workstream G §11.2): bounded, code-supported readers only.

A verified reading is a figure already shown to be its filing's (an owner reading under Allow, or an observation with
reproducible evidence). From it, the owner mapping derivation (owner/derive.py `xbrl_candidates`, `table_candidates`)
and the text reader (owner/text_source.py) propose where the figure sits; each proposal is then re-read by the same
reader the refresh uses and checked against the line (owner/validate.py `check`, text_source `text_problems`). Nothing is
generated as code: a candidate is an owner source (`XbrlSource`, `TableSource`, `TextSource`) and nothing else, and no
model is called.

A candidate carries the context that rejects (each rejection is kept with its reason):
- a wrong period: only a fact or column of the reading's own span and end is read (resolve `_covers`, column dates);
- a similarly named metric: a row or member that shares no specific word with the line, or a percent/share member,
  fails the name and kind checks; two places equal to the figure are ambiguous, and none is taken;
- a wrong unit or currency: an XBRL fact in another currency or in shares/pure for an amount, a money cell for a count
  (SNOW: a count never maps to a per-share or share-count row);
- a wrong section: a row is read under its table's section and anchor (`TableSource.section`);
- an incompatible basis: a scale the table does not state, a table that declares another scale;
- an unrelated equal value: two different sources giving the figure are ambiguous; one source giving it once is only a
  `candidate` (never applicable before a held-out replay, replay.py); an empty or zero cell never confirms a mapping.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from ..documents.document import Document
from ..domain.units import parse_xbrl_unit
from ..owner.derive import Evidence, _resolves, table_candidates, xbrl_candidates
from ..owner.resolve import ONE, Fact, _covers, resolve_table, resolve_xbrl
from ..owner.sources import TableSource, TextProvenance, TextSource, XbrlSource
from ..owner.text_source import printed_unit_words, read_text, text_problems
from ..owner.validate import _member_text, affinity, check, source_problems
from ..xbrl.evidence import XbrlFact
from .record import MappingRecord, locator_of, scale_exponent, unit_of

_PERIOD_SEMANTICS = {"FY": "year", "H1": "half", "H2": "half", "9M": "nine_months"}
_FORMS = {"release": ("8-K",), "report": ("10-Q", "10-K"), "interim": ("6-K",)}
_WORD = re.compile(r"[A-Za-z]+")


def period_semantics(fiscal_period: str, balance: bool = False) -> str:
    return "instant" if balance else _PERIOD_SEMANTICS.get(fiscal_period, "quarter")


def facts_from_xbrl(xbrl_facts: list[XbrlFact]) -> list[Fact]:
    """Inline XBRL facts (xbrl/evidence.py `facts_in`) as the owner resolver's facts (local names), keeping each source
    fact in `row` so its evidence can be built from the filing's own context."""
    out = []
    for item in xbrl_facts:
        try:
            value = float((item.printed_text or "").replace(",", ""))
        except ValueError:
            continue
        ix = item.ix or {}
        value *= 10 ** int(ix.get("scale") or 0)
        if ix.get("sign") == "-":
            value = -value
        period = item.period
        start = date.fromisoformat(period["start"]) if "start" in period else None
        end = date.fromisoformat(period.get("end") or period["instant"])
        dims = frozenset((axis.split(":")[-1], member.split(":")[-1]) for axis, member in item.dimensions.items())
        places = int(item.decimals) if item.decimals.lstrip("-").isdigit() else None
        out.append(Fact(item.concept.split(":")[-1], start, end, dims, value,
                        float(10 ** -places) if places is not None and places < 0 else 1.0, item.unit, {"xbrl_fact": item}))
    return out


@dataclass(frozen=True)
class VerifiedReading:
    """A figure verified against its filing: the v1-style row (group_key, kpi_key, kpi_label, unit currency|count|percent,
    currency, fiscal_year, fiscal_period, period_end, value) and the filing it was read in."""
    row: dict
    accession: str
    form: str
    side: str                                  # release | report | interim
    facts: list[Fact] | None = None
    document: Document | None = None
    sentence: tuple[str, str] | None = None    # (block id, value text) for a figure in a sentence
    verified: bool = True
    balance: bool = False

    @property
    def end(self) -> date:
        return date.fromisoformat(str(self.row["period_end"])[:10])

    def evidence(self) -> Evidence:
        return Evidence(self.row, None, self.facts, self.document)


@dataclass
class Rejected:
    where: str
    why: str


@dataclass
class CandidateResult:
    record: MappingRecord | None
    reason: str | None = None
    rejected: list[Rejected] = field(default_factory=list)
    pool: list = field(default_factory=list)


def _currency_problem(fact: Fact, row: dict) -> str | None:
    unit = (fact.unit or "").lower()
    fact_cur, _, _ = parse_xbrl_unit(fact.unit)
    if (row.get("unit") or "currency") == "currency":
        if fact_cur is not None:
            if row.get("currency") and fact_cur != row["currency"].upper():
                return f"the fact is in {fact_cur}, the line in {row['currency']}"
            return None
        return f"the fact's unit {fact.unit!r} is no currency"
    if fact_cur is not None or unit.startswith("iso4217:"):
        return f"a {row.get('unit')} line read from a money fact ({fact.unit})"
    return None


def _xbrl_rejections(reading: VerifiedReading) -> list[Rejected]:
    """Every fact equal to the figure that is not a candidate, with why (the context a candidate is judged in)."""
    out = []
    for fact in reading.facts or []:
        if abs(fact.value - float(reading.row["value"])) > max(0.5 * fact.precision, 1e-9):
            continue
        where = f"{fact.concept} [{', '.join(m for _, m in sorted(fact.dims)) or 'no dimension'}] to {fact.end}"
        if not _covers(fact, reading.end, _duration(reading), reading.balance):
            out.append(Rejected(where, f"another period ({fact.start} to {fact.end})"))
        elif problem := _currency_problem(fact, reading.row):
            out.append(Rejected(where, problem))
        elif problems := source_problems(reading.row, XbrlSource(concepts=[fact.concept], members=dict(fact.dims)), concept=True) \
                + [p for p in [_member_problem(reading.row, XbrlSource(concepts=[fact.concept], members=dict(fact.dims)))] if p]:
            out.append(Rejected(where, "; ".join(problems)))
    return out


def _duration(reading: VerifiedReading) -> str:
    return {"FY": "fy", "H1": "half", "H2": "half", "9M": "ytd"}.get(reading.row["fiscal_period"], "quarter")


def _place(source, reading: VerifiedReading) -> tuple:
    """Where a source reads: an XBRL concept and members (an ignored wrapper member is the same fact), a table's cell (two
    anchors naming one table are one place), a sentence's phrase."""
    if isinstance(source, XbrlSource):
        return ("xbrl", tuple(source.concepts), tuple(sorted((a, m) for a, m in source.members.items() if m not in source.ignore)))
    if isinstance(source, TableSource):
        where = resolve_table(reading.document, source, reading.end, _duration(reading)).locator or {}
        return ("table", where.get("table"), where.get("row"), where.get("col"))
    return ("text", tuple(source.phrase or source.patterns))


def _distinct(pool: list, reading: VerifiedReading) -> list:
    """One source per place, the derivation's preferred first."""
    seen, out = set(), []
    for source in pool:
        key = _place(source, reading)
        if key not in seen:
            seen.add(key)
            out.append(source)
    return out


def _name(source) -> tuple:
    """What a place is named: a table row by its label, a fact by its concept and members, a sentence by its words."""
    return ("table", source.row.lower()) if isinstance(source, TableSource) else _place(source, None)


def _member_problem(row: dict, source) -> str | None:
    """A member must name the line (registry candidates only: an equal value on a member named for something else is no
    identity, unlike an owner's own choice, which owner/validate.py leaves to the owner)."""
    if not isinstance(source, XbrlSource) or not source.members:
        return None
    text = _member_text(source)
    if affinity(row.get("kpi_label") or "", text, "", row.get("kpi_key") or ""):
        return None
    return f"its member {text!r} names no word of the line {row.get('kpi_label')!r}"


def text_candidate(reading: VerifiedReading, *, by: str = "registry-candidate", at: str = "") -> tuple[TextSource | None, str]:
    """A sentence mapping for a figure in a sentence: the fewest words before the figure (3 to 6) that the text reader
    finds once in the document and that read exactly the figure; or why none."""
    if reading.document is None or reading.sentence is None:
        return None, "no sentence was given"
    block_id, value_text = reading.sentence
    block = reading.document.blocks.get(block_id)
    if block is None or block.text.count(value_text) != 1:
        return None, "the figure is not once in its block"
    before = block.text[:block.text.index(value_text)]
    words = [w.lower() for w in _WORD.findall(before)]
    unit = {"count": "count", "percent": "percent"}.get(reading.row.get("unit"), "amount")
    tail = block.text[block.text.index(value_text):block.text.index(value_text) + len(value_text) + 12]
    unit_words = printed_unit_words(tail.split(",")[0])
    for size in range(3, min(6, len(words)) + 1):
        try:
            source = TextSource(document="report" if reading.side == "report" else "release", phrase=words[-size:],
                                unit_words=unit_words, unit=unit,
                                provenance=TextProvenance(by=by, at=at or str(reading.end), accession=reading.accession,
                                                          quote=block.text[max(0, len(before) - 160):len(before) + len(value_text)]))
        except ValueError:
            continue
        got = read_text(reading.document, source, (str(reading.row["fiscal_year"]), reading.row["fiscal_period"]))
        if got.found.status == ONE and abs(got.found.value - float(reading.row["value"])) <= max(1e-9, got.step / 2) \
                and not text_problems(reading.row, source, got.found):
            return source, ""
    return None, "no phrase before the figure reads it alone and exactly"


def generate(reading: VerifiedReading, *, company_id: str, metric_key: str, definition_ref: str, basis_ref: str,
             prefixes: dict[str, str] | None = None, effective_from: dict | None = None, effective_to: dict | None = None,
             evidence_ids: tuple[str, ...] = ()) -> CandidateResult:
    """The one candidate mapping a verified reading supports, or why none (with the rejected places)."""
    row = reading.row
    if not reading.verified:
        return CandidateResult(None, "the reading is not verified against its filing")
    if row.get("value") in (None, "") or float(row["value"]) == 0:
        return CandidateResult(None, "an empty or zero figure never confirms a mapping")
    rejected: list[Rejected] = []
    pool: list = []
    if reading.facts:
        rejected += _xbrl_rejections(reading)
        pool += [s for s in xbrl_candidates(reading.evidence()) if _member_problem(row, s) is None
                 and not any(_currency_problem(f, row) for f in reading.facts if f.concept in s.concepts
                            and dict(f.dims) == s.members and _covers(f, reading.end, _duration(reading), reading.balance))]
    if reading.document is not None and reading.sentence is None:
        pool += table_candidates(reading.evidence())
    if reading.sentence is not None:
        source, why = text_candidate(reading)
        if source is None:
            return CandidateResult(None, why, rejected)
        pool.append(source)
    pool = _distinct(pool, reading)
    if not pool:
        return CandidateResult(None, "no fact, cell or sentence of the reading's period gives the figure as the line's",
                               rejected)
    names = {_name(source) for source in pool}
    if len(names) > 1:
        return CandidateResult(None, f"{len(pool)} different places give the figure: an equal value is no identity, none is "
                                     "taken", rejected, pool)
    # The same row printed in several tables of the document (a summary and the segment table) is one line printed
    # twice: the derivation's preferred table is the candidate, the others are kept as context.
    source = pool[0]
    # Re-read by the refresh's own reader: the source must give exactly the verified figure, and pass the line's checks.
    if isinstance(source, XbrlSource):
        got = resolve_xbrl(reading.facts, source, reading.end, _duration(reading))
        problems = check(row, source, got)
    elif isinstance(source, TableSource):
        got = resolve_table(reading.document, source, reading.end, _duration(reading))
        problems = check(row, source, got, reading.document)
    else:
        got = read_text(reading.document, source, (str(row["fiscal_year"]), row["fiscal_period"])).found
        problems = text_problems(row, source, got)
    if got.status != ONE or problems or (not isinstance(source, TextSource) and _resolves(source, reading.evidence()) is not True):
        return CandidateResult(None, "; ".join(problems) or f"re-reading the source gives {got.status}: {got.reason}",
                               rejected, pool)
    side = "text" if isinstance(source, TextSource) else reading.side
    known = {f.concept: f.row["xbrl_fact"].concept.split(":")[0] for f in reading.facts or []
             if isinstance(f.row, dict) and isinstance(f.row.get("xbrl_fact"), XbrlFact)}
    locator = locator_of(source, source.document if isinstance(source, TextSource) else side, {**known, **(prefixes or {})})
    if isinstance(source, TableSource) and isinstance(got.locator, dict):
        # The backend checks a later record against the place this mapping was proven at, literally: the printed row
        # label and the table's heading as the verified reading found them (the owner source keeps its own patterns
        # for re-reading; contract: evidence §8.2, Phase 3 table).
        table = (getattr(reading.document, "tables", None) or {}).get(got.locator.get("table")) if reading.document else None
        heading = got.locator.get("heading") or (getattr(table, "heading", None) if table is not None else None)
        # The verified printing's own section path (the rows that open its block), when the table has no heading.
        # (the cell the owner reader found, as the table evidence reader would locate it).
        section_path: list[str] = []
        if table is not None and isinstance(got.locator.get("row"), int):
            try:
                section_path = [str(part) for part in table.structure().sections[got.locator["row"]] or ()]
            except (IndexError, AttributeError, ValueError):
                section_path = []
        locator = {**locator, "row_label": got.locator.get("row_label") or locator["row_label"],
                   **({"heading": heading} if heading else {}), **({"section_path": section_path} if section_path else {})}
    context = {"from": {"accession": reading.accession, "form": reading.form, "period_end": str(reading.end),
                        "fiscal_year": str(row["fiscal_year"]), "fiscal_period": row["fiscal_period"]},
               "value": row["value"], "label": row.get("kpi_label"), "found": got.locator,
               "also_printed": [{"anchor": s.anchor, "section": s.section} for s in pool[1:] if isinstance(s, TableSource)],
               "rejected": [{"where": r.where, "why": r.why} for r in rejected]}
    rec_unit = row["unit"] if row.get("unit") not in (None, "currency", "amount") else unit_of(source, row.get("currency"))
    record = MappingRecord(company_id, metric_key, row["group_key"], row["kpi_key"], definition_ref, basis_ref, source.kind,
                           locator, _FORMS.get(locator["side"], ("10-Q", "10-K")),
                           period_semantics(row["fiscal_period"], reading.balance), rec_unit,
                           scale_exponent(getattr(source, "scale", None)), effective_from, effective_to, 1, None,
                           tuple(evidence_ids), "candidate", context=context,
                           unit_descriptor=row.get("unit_descriptor"))
    return CandidateResult(record, None, rejected, pool)
