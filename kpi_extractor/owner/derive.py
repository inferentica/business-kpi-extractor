"""Each owner line's source, worked out from the owner's own figures: the XBRL fact or table cell that equals the stored
figure in the filing it came from, kept only when the same source gives the stored figure in every recent quarter checked.

The hand builds were per-company scripts (concepts, members and release rows hard-coded in each); their output is what
is stored, with each row's filing. So a source is proven against that output rather than copied from the scripts: a line
whose figures no single fact or cell reproduces (a figure from a sentence, a sum the script made) is listed for the
owner, never guessed. A stored hand-written mapping (owner_sources/<SYMBOL>.json) is checked the same way.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from ..documents.document import Document, clean
from .refresh import OwnerLine, _day, period_kind
from ..rules.scale import _PER_UNIT_KPI, _row_scale
from .resolve import (_INVISIBLE, MANY, ONE, Fact, _amount, _anchored, _columns, _covers, _dates, _duration,
                      _first_data_row, _percent, _SCALE_LABEL, _text, resolve_table, resolve_xbrl, row_label)
from .remainder import less_remainder
from .sources import GroupMapping, LineMapping, LineRef, OwnerSources, TableSource, XbrlSource
from .measure import cents_stated, xbrl_unit_problem
from .validate import cell_of, check, kind_problems, source_problems, stated_scales, tolerance

# Members a filer adds around the same figure in some filings and not others (Dell's segment facts carry
# OperatingSegmentsMember on ConsolidationItemsAxis from 2024): a mapping ignores them rather than requiring them.
WRAPPERS = ("OperatingSegmentsMember", "SegmentReportingSegmentsMember", "ReportableSegmentsMember")
CHECKED = 4  # recent quarters a source must reproduce


@dataclass
class Evidence:
    """A stored figure and the filing it came from, ready to check a source against. The filing's facts and document are
    read when first asked for (a 10-Q's document is read only when no XBRL fact proves the line)."""
    row: dict
    ref: object  # FilingRef
    _facts: object = None  # list[Fact] | None, or a callable giving them
    _document: object = None  # Document | None, or a callable giving it

    @property
    def facts(self) -> list[Fact] | None:
        if callable(self._facts):
            self._facts = self._facts()
        return self._facts

    @property
    def document(self) -> Document | None:
        if callable(self._document):
            self._document = self._document()
        return self._document

    @property
    def end(self) -> date:
        return _day(self.row["period_end"])

    @property
    def duration(self) -> str:
        """The span its figure covers: "quarter", "half" (H1, H2) or "fy"."""
        return period_kind(self.row["fiscal_period"])

    @property
    def value(self) -> float:
        return float(self.row["value"])


@dataclass
class LineResult:
    key: str
    mapping: LineMapping | None = None
    checked: int = 0
    problem: str | None = None
    notes: list[str] = field(default_factory=list)


def _same(a: float, b: float, scale: float = 1.0) -> bool:
    magnitude = max(abs(a), abs(b))
    if scale == 1.0 and (magnitude < 1.0 or (min(abs(a), abs(b)) == 0 and magnitude <= 1.0)):
        return abs(a - b) <= 1e-4 * magnitude
    return abs(a - b) <= max(0.5 * scale, 1e-9 * abs(b))


# A stored percent (61.9) and the figure a source gives: printed to one decimal, so within a tenth. The half-unit
# tolerance of amounts would take any fact within half a point for a share.
PERCENT_TOLERANCE = 0.1
# The most a cell may differ from the stored figure it is taken to give, as a share of it, however coarse its scale.
PROOF_GAP = 0.02


def _percent_line(evidence: Evidence) -> bool:
    return evidence.row.get("unit") == "percent"


def _matches(got, evidence: Evidence, source, document: Document | None = None) -> bool:
    """Whether what a source read is the stored figure: a percent within a tenth; a fact to the unit; a cell within half
    its last printed digit at its scale, or the stored figure's own rounding (never half of a large scale: 0.62 at the
    table's 1,000 is no 828)."""
    if got.status != ONE:
        return False
    if _percent_line(evidence):
        return abs(got.value - evidence.value) <= PERCENT_TOLERANCE
    if isinstance(source, XbrlSource):
        return _same(got.value, evidence.value)
    located = cell_of(document, got)
    gap = abs(got.value - evidence.value)
    # A cell printed to a few digits at a large scale holds a stored figure to more digits only by rounding it: "2" (millions)
    # is no 1,650,000 (ED's O&R firm gas deliveries against Con Edison Transmission's income tax). Within 2% of it, or exact.
    return gap <= tolerance(located[3] if located else None, source.scale, evidence.value) \
        and (gap == 0 or gap <= PROOF_GAP * abs(evidence.value))


def _near(value: float, stored: float, cell: str, scale: float) -> bool:
    return abs(value - stored) <= tolerance(cell, scale, stored)


def _fraction(fact: Fact) -> bool:
    """A fact tagged as a fraction of one: a "...Percentage" concept (ConcentrationRiskPercentage1), or a pure number."""
    return bool(re.search(r"Percentage\d*$", fact.concept)) or (fact.unit or "").lower() == "pure"


def _xbrl_variants(fact: Fact, scale: float = 1.0) -> list[XbrlSource]:
    members = dict(fact.dims)
    variants = [XbrlSource(concepts=[fact.concept], members=members, scale=scale)]
    wrapped = {axis: member for axis, member in members.items() if member not in WRAPPERS}
    if wrapped != members:
        variants.insert(0, XbrlSource(concepts=[fact.concept], members=wrapped, scale=scale,
                                      ignore=sorted({m for m in members.values() if m in WRAPPERS})))
    return variants


def _fact_scale(fact: Fact, evidence: Evidence) -> float | None:
    """What a fact is multiplied by to give the stored figure, or None when it does not give it. A percent line takes a
    fraction-tagged fact times 100 (SharkNinja's 0.619 for 61.9), and a fact as filed only when it is not a fraction."""
    if not _percent_line(evidence):
        return 1.0 if _same(fact.value, evidence.value) else None
    if _fraction(fact) and abs(fact.value) <= 1:
        return 100.0 if abs(fact.value * 100 - evidence.value) <= PERCENT_TOLERANCE else None
    return 1.0 if abs(fact.value - evidence.value) <= PERCENT_TOLERANCE else None


def xbrl_candidates(evidence: Evidence) -> list[XbrlSource]:
    """Sources a stored figure's own report holds it under: each fact of its duration equal to it."""
    if not evidence.facts:
        return []
    found: list[XbrlSource] = []
    for fact in evidence.facts:
        if evidence.value != 0 and fact.value == 0:
            continue
        if _covers(fact, evidence.end, evidence.duration, False) and (scale := _fact_scale(fact, evidence)) is not None:
            if xbrl_unit_problem(evidence.row, fact.unit):
                continue
            for variant in _xbrl_variants(fact, scale):
                if variant not in found and not source_problems(evidence.row, variant, concept=True):
                    found.append(variant)
    # The fewest members first (the plain total before a member that happens to equal it).
    return sorted(found, key=lambda source: (len(source.members), -len(source.ignore)))


_BAD_ANCHOR = re.compile(
    # A domain's tail split off ("com", "net") in lower case only: "Net sales in our product categories" is a caption.
    r"@|https?://|\bwww\.|\.(?:com|org|net|io|gov)\b|^(?-i:com|org|net|io|gov)\b"
    r"|\bin (?:millions|thousands|billions)\b|\bunaudited\b|\bpercent\b"
    r"|\b(?:investor relations|for more information|press release|media contact|media relations)\b"
    # A contact's title in the footer above a table ("SVP, Chief Communications Officer").
    r"|\b(?:chief \w+(?: \w+)? officer|svp|evp|senior vice president|vice president)\b"
    r"|\b\d{3}[-.)\s]+\d{3}[-.\s]+\d{4}\b|^%\s*change$",
    re.I,
)
_COMPANY_ONLY = re.compile(r"^[\w&,\-'\s]+\b(?:Inc|Corp|Corporation|Company|Co|Ltd|LLC|PLC|Group|Holdings)\.?$", re.I)
_CAPTION_HINT = re.compile(
    r"\b(?:statements?|segments?|disaggregation|revenues?|sales|operating|income|reconciliation"
    r"|schedules?|supplemental|summary|results|geograph\w*|products?|metrics|highlights|balance|cash flows?)\b",
    re.I,
)


def _anchors(table, document: Document) -> list[str]:
    """Words before or atop a table that could name it: its own closest caption first, rejecting contact footers."""
    # Zero-width spaces print nothing and are no part of a caption (Kroger's 10-Q puts them between its headings).
    context = clean(_INVISIBLE.sub(" ", table.context[-240:]))
    phrases = [clean(part) for part in re.split(r"[.;:()\n]|\s{2,}|(?<=[a-z])\s(?=[A-Z]{2,}\b)", context)]
    # A sentence caption names its table before the period it covers: "CECONY’s electric sales and deliveries for the
    # three months ended September 30, 2026 compared with the 2025 period were" is that table in every quarter's report.
    # (the page number printed before it, "63 O&R’s electric sales and deliveries", is no part of its name)
    phrases += [clean(re.sub(r"^[\d\s]+(?=\D)", "", clean(part.split(" for the ")[0]))) for part in phrases if _PERIOD_CAPTION.search(part)]
    phrases = [p for p in phrases if 2 <= len(p.split()) <= 9 and re.search(r"[A-Za-z]{3}", p)
               and not _BAD_ANCHOR.search(p)
               and not (len(p.split()) <= 4 and _COMPANY_ONLY.fullmatch(p) and not _CAPTION_HINT.search(p))]
    header = [clean(cell) for row in table.rows[:_first_data_row(table)] for cell in row if cell and len(cell.split()) >= 2
              and not re.search(r"\d{4}|months|weeks|ended", cell, re.I) and not _BAD_ANCHOR.search(cell)]
    seen: list[str] = []
    for phrase in [*reversed(phrases), *header]:
        if phrase not in seen:
            seen.append(phrase)
    # Prefer real table captions closest to this table over generic prose or column headers.
    ranked = sorted(
        enumerate(seen),
        key=lambda item: (
            0 if _CAPTION_HINT.search(item[1]) else 1,
            item[0],
        ),
    )
    # A caption that names its period ("Third Quarter 2026 Key Operating Results"): the words without it, tried last.
    dated = []
    for row in table.rows[:_first_data_row(table)]:
        for cell in row:
            for part in re.split(r"[()]", _PERIOD_WORDS.sub(" ", clean(cell or ""))):
                part = clean(part)
                if 2 <= len(part.split()) <= 9 and _CAPTION_HINT.search(part) and not _BAD_ANCHOR.search(part) \
                        and not re.search(r"\d", part) and part not in seen and part not in dated:
                    dated.append(part)
    return [phrase for _, phrase in ranked[:8]] + dated[:2]


_PERIOD_CAPTION = re.compile(r" for the (?:three|six|nine|twelve|\d+) months? ended\b|\bfor the (?:quarter|year|period) ended\b", re.I)
_PERIOD_WORDS = re.compile(r"\b(?:first|second|third|fourth)\s+quarter\b|\b(?:fiscal\s+)?(?:19|20)\d{2}\b|\bQ[1-4]\b", re.I)


def _except_anchor(table, label: str) -> str | None:
    """An anchor from the table's "(in millions, except production and delivery volumes)" when the exception names the
    row: the words that mark the same table in every filing (Rivian's 10-Q and 10-K), whatever caption is above it."""
    text = clean(f"{table.context[-300:]} {' '.join(' '.join(row) for row in table.rows[:_first_data_row(table)])}")
    words = {word.rstrip("s") for word in re.findall(r"[a-z]{3,}", label.lower())}
    for match in re.finditer(r"\bexcept\s+([A-Za-z][A-Za-z ,\-]*?)\s*(?:\)|$|[.;])", text):
        clause = match.group(1).split()
        if clause and words & {word.lower().rstrip(",s") for word in clause}:
            *head, last = [re.escape(word.rstrip(",")) for word in clause]
            last = last[:-1] + "s?" if last.endswith("s") else last + "s?"
            return r"except\s+" + r"\s+".join([*head, last])
    return None


def _col_label(table, col: int) -> str | None:
    """The column's own non-date label when several columns share one date/duration ("United States", "International")."""
    for row in reversed(table.rows[:_first_data_row(table)]):
        if col >= len(row):
            continue
        cell = _text(row[col])
        if not cell or _dates(cell) or _duration(cell) or re.fullmatch(r"[\d$,.%()\-\s]+", cell):
            continue
        # A cell that only declares the scale ("(in millions)", "$ in millions"), not one that names the column and its
        # unit ("Revenues in Millions (a)", Con Edison's MD&A sales tables).
        if _SCALE_LABEL.fullmatch(cell) or re.match(r"\(?\s*(?:[$€£]\s*)?in\s+(?:millions|thousands|billions)\b", cell, re.I) \
                or re.search(r"\bunaudited\b", cell, re.I):
            continue
        return cell
    return None


def _section_of(table, row_index: int) -> str | None:
    """The heading above a row whose label repeats in its table ("Reconciliation to consolidated net revenue")."""
    label = row_label(table.rows[row_index][0])
    if sum(1 for row in table.rows if row and row_label(row[0]).lower() == label.lower()) < 2:
        return None
    for index in range(row_index - 1, -1, -1):
        row = table.rows[index]
        if row and clean(row[0]).endswith(":") and not any(_amount(cell) is not None for cell in row[1:]):
            heading = row_label(row[0])
            if heading.lower() not in ("net revenue", "operating income", "revenue", "revenues"):
                return re.escape(heading)
            continue
    return None


def _readings(document: Document, table, index: int, col: int, cell: str, declared: float | None,
              evidence: Evidence) -> list[tuple[float, str, int]]:
    """The (scale, unit, sign) a cell could be read at to give the stored figure. An amount at the table's declared
    scale (where it declares none, 1 or a scale its row, column or a heading states: never a scale nothing states); for
    a count line, or a row priced per unit, the figure as printed (times the row's own "(in millions)"), a deduction
    printed in parentheses with its sign turned ("Closings (9)" is 9 stores closed); for a percent line, a percent cell
    as printed. Each within half the cell's last printed digit at that scale: Dollar Tree's $244 per square foot is no
    "0.30" (million) per share, SNOW's 828 customers no "0.62" (thousand) per share. A dash or zero is nothing."""
    out = []
    if _percent_line(evidence):
        value = _percent(cell)
        if value is not None and value != 0 and abs(value - evidence.value) <= PERCENT_TOLERANCE:
            out.append((1.0, "percent", 1))
        return out
    amount = _amount(cell)
    if amount is None or amount == 0:
        return out
    row = table.rows[index]
    label = row_label(row[0])
    count = evidence.row.get("unit") == "count"
    unit_scales: list[float] = []
    if count or _PER_UNIT_KPI.search(label):
        unit_scales.append(_row_scale(label) or 1.0)
    if cents_stated(table, index, col) and 0.01 not in unit_scales:
        unit_scales.append(0.01)
    for scale in unit_scales:
        out += [(scale, "count", sign) for sign in (1, -1) if _near(sign * amount * scale, evidence.value, cell, scale)]
    # A count is a whole number of the table's units or more: 9,511 stores are not "0.5" in a table "in millions".
    scales = [declared] if declared else sorted(stated_scales(document, table, index, col))
    out += [(scale, "amount", 1) for scale in scales
            if _near(amount * scale, evidence.value, cell, scale) and (scale, "count", 1) not in out
            and not (count and abs(evidence.value) < scale)]
    return out


def _source(anchor: str, label: str, section, scale: float, unit: str, sign: int, **more) -> TableSource:
    return TableSource(anchor=anchor, row=re.escape(label), section=section, scale=scale, sign=sign, unit=unit, **more)


def table_candidates(evidence: Evidence) -> list[TableSource]:
    """Sources a stored figure's own document holds it under: each cell equal to it at the table's scale, in the column
    for its period."""
    document = evidence.document
    if document is None:
        return []
    found: list[TableSource] = []

    def gives(source: TableSource) -> str:
        got = resolve_table(document, source, evidence.end, evidence.duration)
        if got.status == ONE and _matches(got, evidence, source, document):
            # The cell is the figure; it is the line's only when its row, unit and scale are too (owner/validate.py).
            if check(evidence.row, source, got, document):
                return "rejected"
            if source not in found:
                found.append(source)
            return ONE
        return got.status

    for table in document.tables.values():
        declared = table.declared_scale() or document.default_scale()
        for index, row in enumerate(table.rows):
            if not row or not row_label(row[0]):
                continue
            label = row_label(row[0])
            for col, cell in enumerate(row[1:], start=1):
                for scale, unit, sign in _readings(document, table, index, col, cell, declared, evidence):
                    section = _section_of(table, index)
                    anchors = [re.escape(anchor) for anchor in _anchors(table, document)]
                    if unit == "count" and (named := _except_anchor(table, label)):
                        anchors.insert(0, named)
                    for anchor in anchors:
                        status = gives(_source(anchor, label, section, scale, unit, sign))
                        if status == ONE:
                            break
                        if status == MANY and (col_lbl := _col_label(table, col)):
                            col_pat = rf"(?<!\w){re.escape(col_lbl)}(?!\w)"
                            if gives(_source(anchor, label, section, scale, unit, sign, column_header=col_pat)) == ONE:
                                break
                        dates, span, _ = _columns(table, index).get(col, ([], None, ""))
                        if unit != "amount" and span == "fy" and evidence.duration == "quarter" \
                                and any(abs((day - evidence.end).days) <= 6 for day in dates):
                            # A figure over its own 52 weeks in every quarter (Dollar Tree's sales per square foot).
                            if gives(_source(anchor, label, section, scale, unit, sign, span=span)) == ONE:
                                break
                        if not dates and span in (None, evidence.duration) and unit != "amount" \
                                and _CAPTION_HINT.search(anchor.replace("\\", "")):
                            # A column its header names by no date ("Q3 Fiscal 2026"): its place in the table.
                            if gives(_source(anchor, label, section, scale, unit, sign, column=col)) == ONE:
                                break
    # A count read under its table's "except ..." first: those words mark the same table in the 10-K.
    return sorted(found, key=lambda source: not source.anchor.startswith("except"))


def _resolves(source, evidence: Evidence) -> bool | None:
    """Whether a source gives a stored figure: True, False, or None for a stored zero it gives as a dash or zero, which
    agrees but proves nothing. A cell that is a dash or zero, at a scale nothing states, or a money cell for a count or
    percent never gives a figure (owner/validate.py)."""
    if isinstance(source, XbrlSource):
        if evidence.facts is None:
            return False
        got = resolve_xbrl(evidence.facts, source, evidence.end, evidence.duration)
        if got.status == ONE and got.value == 0:
            return None if evidence.value == 0 else False
        return got.status == ONE and _matches(got, evidence, source) and not (
            got.fact is not None and xbrl_unit_problem(evidence.row, getattr(got.fact, "unit", None)))
    document = evidence.document
    got = resolve_table(document, source, evidence.end, evidence.duration)
    if got.status == ONE and got.value == 0:
        return None if evidence.value == 0 else False
    return got.status == ONE and _matches(got, evidence, source, document) and not check(evidence.row, source, got, document)


def proven(candidates: list, evidence: list[Evidence]) -> tuple[object | None, int]:
    """The first candidate that gives every stored figure checked, and how many it was checked on: at least one of them
    a figure other than zero."""
    for candidate in candidates:
        results = [_resolves(candidate, item) for item in evidence]
        if False not in results and True in results:
            return candidate, len(evidence)
    return None, 0


def _prove(pool: list, evidence: list[Evidence], what: str, notes: list[str], fresh: bool = False) -> tuple[object | None, int]:
    """The first source in the pool that gives every stored figure checked; failing that, one that gives the newest
    several, at least two (a line renamed or restated before them: Dell's "Corporate and other" took two lines' place in
    FY2025). A source proven on the newest quarter alone is never stored: one cell or fact can equal one figure by
    chance (ED's capital expenditure and AFUDC facts equalled segment revenues), so that line goes to the hand reads.
    A source found anew (`fresh`) is no proof either where every figure checked is the same: any equal cell or fact
    gives it (ED's NYPA revenue of 1 in each quarter equalled Con Edison Transmission's)."""
    if fresh and len(evidence) > 1 and len({round(item.value, 4) for item in evidence}) == 1:
        notes.append(f"every stored figure checked for the {what} is the same ({evidence[0].value:,.4g}): any equal figure "
                     "gives it, no source is proven; the line is read by hand")
        return None, 0
    source, checked = proven(pool, evidence)
    if source is None:
        for newest in range(len(evidence) - 1, 1, -1):
            source, checked = proven(pool, evidence[:newest])
            if source is not None:
                notes.append(f"{what} checked on the newest {newest} quarters only: {len(evidence) - newest} earlier ones differ")
                break
    if source is None:
        notes.append(f"no {what} gives the stored figures ({len(evidence)} checked)")
        if len(evidence) > 1 and proven(pool, evidence[:1])[0] is not None:
            notes.append(f"a {what} gives only the newest quarter's figure: a proof on one quarter is not kept, "
                         "the line is read by hand")
    return source, checked


def derive_line(line: OwnerLine, releases: list[Evidence], reports: list[Evidence], existing: LineMapping | None = None,
                balance: bool = False) -> LineResult:
    """A line's mapping: release cells from its quarters' releases, report facts (or cells) from its quarters' reports.
    A mapping written by hand is checked the same way, never replaced: what it fails is noted for the owner."""
    result = LineResult(line.key)
    if existing is not None and existing.hand and not existing.release and not existing.report:
        return LineResult(line.key, existing, 0, None, ["read by hand (as mapped)"])
    if existing is not None:
        # A stored source that is not the line's in kind (a per-share row, a money row for a percent, a row named for
        # another line) is dropped before anything else, never kept for being stored (SNOW's EPS row, 2026-12-03).
        existing = _valid(line, existing, result.notes)
    if existing is None and all(item.value == 0 for item in [*releases, *reports]) and (releases or reports):
        # Zeros prove nothing: every dash in the filing gives them (Dollar Tree's rebanners after the Family Dollar sale).
        return LineResult(line.key, None, 0, "every stored figure checked is 0, which any dash gives: no source is proven")
    release = report = None
    hand = bool(existing and existing.hand)
    if releases:
        release, checked = _side(existing.release if existing else None, releases, "release table cell", result.notes, hand,
                                 lambda: [c for e in releases[:1] for c in table_candidates(e)])
        result.checked += checked
    if reports:
        def found():
            pool = [c for e in reports[:1] for c in xbrl_candidates(e)]
            source, checked = _prove(pool, reports, "XBRL fact", [], True) if pool else (None, 0)
            if source is None:
                # A figure the report prints but does not tag (Chevron's production, its 10-Q's segment table): its cell.
                source, checked = _prove([c for e in reports[:1] for c in table_candidates(e)], reports,
                                         "XBRL fact or report table cell", result.notes, True)
            return source, checked
        report, checked = _side(existing.report if existing else None, reports, "report source", result.notes, hand, found)
        result.checked += checked
    if release is None and report is None:
        if existing is not None and existing.text is not None:  # read from its sentence (owner/text_source.py), as mapped
            return LineResult(line.key, existing, 0, None, [*result.notes, "read from its sentence mapping, as mapped"])
        result.problem = "; ".join(result.notes) or "no stored figure from a filing to check a source against"
        return result
    result.mapping = LineMapping(release=release, report=report, interim=existing.interim if existing else None,
                                 text=existing.text if existing else None,
                                 hand=existing.hand if existing else None,
                                 balance=balance or bool(existing and existing.balance),
                                 named=existing.named if existing else None)
    return result


def _side(stored, evidence: list[Evidence], what: str, notes: list[str], hand: bool, search) -> tuple[object | None, int]:
    """One side's source: the stored one where it gives the stored figures, else one found anew (`search` gives the
    candidates, or a proven source and its count). A stored source the filings disprove is dropped, never kept for being
    stored (root cause of SNOW's and EMR's false sources surviving each derivation); only a hand mapping, or one no filing
    could be read to check, is kept as it is."""
    if stored is not None:
        source, checked = _prove([stored], evidence, f"stored {what}", notes)
        if source is not None:
            return source, checked
        readable = any((item.facts if isinstance(stored, XbrlSource) else item.document) is not None for item in evidence)
        if hand or not readable:
            notes.append(f"stored {what} kept unchecked" + ("" if readable else ": no filing could be read"))
            return stored, 0
        notes.append(f"stored {what} dropped: it does not give the stored figures")
    found = search()
    if isinstance(found, tuple):
        return found
    return _prove(found, evidence, what, notes, True)


def _valid(line: OwnerLine, mapping: LineMapping, notes: list[str]) -> LineMapping:
    """The mapping less each source that fails owner/validate.py's checks of its kind (per-share or share rows, units),
    with why in the notes. Its name is checked against each filing, where a generic row's heading can name it."""
    kept = {}
    for side in ("release", "report", "interim"):
        source = getattr(mapping, side)
        problems = kind_problems(line.template, source) if source is not None else []
        if problems:
            notes.append(f"stored {side} source dropped: {'; '.join(problems)}")
        kept[side] = None if problems else source
    return mapping.model_copy(update=kept)


def derive_total(group: str, parts: dict[str, list[Evidence]], totals: list[tuple[Evidence, float]],
                 lines: dict[str, LineMapping], origin: str, existing: GroupMapping | None) -> object | None:
    """A group's total source: another line equal to it (a subtotal's parent), else a fact or cell equal to the stored
    total in the same filings."""
    current = (existing.release_total if origin == "release" else existing.report_total) if existing else None
    if origin == "release" and existing is not None and existing.release_remainder:
        # A total with a remainder stands only where it, less those rows, gives every stored sum of the lines.
        members = sum(1 for key in parts if key.split(".")[0] == group)
        return current if isinstance(current, TableSource) and all(
            _ties_less_remainder(current, existing.release_remainder, evidence, total, members)
            for evidence, total in totals) else None
    if current is not None:
        return current if isinstance(current, LineRef) or all(_resolves(current, _as_total(e, t)) for e, t in totals) else None
    if not totals:
        return None
    for key, evidence in parts.items():
        if key.split(".")[0] == group:
            continue
        stored = {(e.row["fiscal_year"], e.row["fiscal_period"]): e.value for e in evidence}
        if all(_same(stored.get((e.row["fiscal_year"], e.row["fiscal_period"]), float("nan")), t) for e, t in totals):
            return LineRef(line=key)
    checks = [_as_total(e, t) for e, t in totals]
    source = None
    if origin == "report":
        source, _ = proven(xbrl_candidates(checks[0]), checks)
    if source is None:
        # Cells from every period's filing, newest first: a release that titles its table differently one quarter
        # (VEEV's Q4 "CONSOLIDATED STATEMENTS OF COMPREHENSIVE INCOME", the others "CONDENSED CONSOLIDATED ...") gives
        # the anchor all of them share, where the newest filing's own would fail the odd one out.
        pool = []
        for check_ in checks:
            pool += [c for c in table_candidates(check_) if c not in pool]
        source, _ = _prove(pool, checks, f"{group} {origin} total", [], True)
    return source


def _ties_less_remainder(source: TableSource, rows: list[TableSource], evidence: Evidence, total: float,
                         members: int) -> bool:
    checked, document = _as_total(evidence, total), evidence.document
    got = resolve_table(document, source, checked.end, checked.duration)
    if got.status != ONE or check(checked.row, source, got, document):
        return False
    less = less_remainder(document, source, got, rows, checked.end, checked.duration)
    return less.status == ONE and abs(less.value - total) <= 0.51 * source.scale * (members + 1)


def _as_total(evidence: Evidence, total: float) -> Evidence:
    # A total is named for its group, not the line it came with: its source is proven by the figure and its kind only.
    return Evidence({**evidence.row, "value": total, "total": True}, evidence.ref, lambda: evidence.facts,
                    lambda: evidence.document)


def sources_from(lines: dict[str, LineResult], groups: dict[str, GroupMapping], derived_from: str) -> OwnerSources:
    return OwnerSources(lines={key: r.mapping for key, r in lines.items() if r.mapping is not None}, groups=groups,
                        derived_from=derived_from)
