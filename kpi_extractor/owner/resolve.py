"""Code readers driven by a line's stored source: one XBRL fact, or one table cell. No AI, no guessing: a source that
resolves to no figure, or to two different figures, says so and the refresh decides what comes of it."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date

from ..documents.document import Document, Table, clean, parse_number
from ..domain.periods import inclusive_days
from ..xbrl.labels import _axis_name, local_name
from .anchors import anchor_pattern
from .change_columns import undated_change_columns
from .compared_blocks import compared_columns
from .compared_headers import compared_header_columns
from .dated_rows import period_rows
from .fiscal_headers import fiscal_label, header_label, in_year  # noqa: F401 - fiscal_label for owner/refresh.py
from .fiscal_year_rows import fiscal_year_columns
from .labelled_tables import labelled_columns
from .period_captions import captioned_columns, segment_columns
from .period_groups import grouped_columns
from .quarter_headers import quarter_header_columns
from .sentence_periods import sentence_columns
from .sources import TableSource, XbrlSource
from .table_blocks import block_rows, empty_columns, names_below, repeated_header, unmarked, without_mark
from .versus_captions import prints_zero, versus_caption, versus_columns

ONE, NONE, MANY = "one", "none", "many"


@dataclass
class Found:
    """What a source gave for one period: one figure, none, or several that differ."""
    status: str
    value: float | None = None
    reason: str = ""
    locator: dict = field(default_factory=dict)
    # A finding about the whole document rather than this line (the table is gone, its scale changed): a basis change.
    basis: bool = False
    # The different figures that matched, in the filing's order (status MANY): a held row shows the first.
    candidates: list[float] = field(default_factory=list)
    # The XBRL fact read (status ONE), for its evidence; never part of a stored row.
    fact: object = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class Fact:
    concept: str
    start: date | None
    end: date
    dims: frozenset  # (axis, member) local names
    value: float
    precision: float = 1.0  # what the figure is rounded to (decimals -6: a million)
    unit: str | None = None  # its unit_ref ("usd", "pure", "number")
    # The facts frame's row it came from (context, unit, decimals, fact id), for its evidence (xbrl/evidence.py).
    row: dict | None = field(default=None, compare=False, hash=False, repr=False)


def facts_of(frame) -> list[Fact]:
    """A filing's XBRL facts (edgartools' frame: concept, numeric_value, period_start, period_end, dim_* columns) as plain
    facts, once per filing."""
    if frame is None or len(frame) == 0:
        return []
    columns = [column for column in frame.columns if column.startswith("dim_")]
    facts = []
    for row in frame.to_dict("records"):
        value = row.get("numeric_value")
        end = _day(row.get("period_end")) or _day(row.get("period_instant"))  # an instant's empty period_end is NaN: true
        if value is None or end is None or (isinstance(value, float) and math.isnan(value)):
            continue
        dims = frozenset((_axis_name(column), local_name(str(row[column]))) for column in columns
                         if row.get(column) is not None and not (isinstance(row[column], float) and math.isnan(row[column])))
        unit = row.get("unit_ref")
        facts.append(Fact(local_name(str(row["concept"])), _day(row.get("period_start")), end, dims, float(value),
                          _precision(row.get("decimals")), str(unit) if isinstance(unit, str) else None, row))
    return facts


def _precision(decimals) -> float:
    try:
        places = int(float(decimals))
    except (TypeError, ValueError, OverflowError):  # "INF": exact
        return 1.0
    return float(10 ** -places) if places < 0 else 1.0


def _day(text) -> date | None:
    try:
        return date.fromisoformat(str(text)[:10])
    except ValueError:  # None and NaN too
        return None


# Inclusive days a duration covers: a quarter (13 or 14 weeks), a year to date past the first quarter, a half year
# (26 or 27 weeks), a fiscal year (52 or 53 weeks), or an explicit transition/custom duration.
_SPANS = {"quarter": (75, 105), "ytd": (150, 300), "half": (170, 200), "fy": (350, 380),
          "transition_stub": (1, 365), "custom_duration": (1, 400)}


def _covers(fact: Fact, end: date, duration: str, instant: bool) -> bool:
    if fact.end != end:
        return False
    if instant:
        return fact.start is None or fact.start == fact.end
    if fact.start is None:
        return False
    low, high = _SPANS[duration]
    return low <= inclusive_days(fact.start, fact.end) <= high


def _members(fact: Fact, ignore: set[str]) -> dict[str, str]:
    return {axis: member for axis, member in fact.dims if member not in ignore and axis not in ignore}


def _round_value(value: float, scale: float = 1.0) -> float:
    """Preserve precision for sub-dollar unit metrics and cents-scaled readings (e.g. 17.72 cents -> 0.1772, 30.5 cents
    -> 0.305) while keeping 2 decimal places for ordinary amounts."""
    if scale < 1.0 or (value != 0 and abs(value) < 1.0):
        return round(value, 6 if abs(value) < 0.01 else 4)
    return round(value, 2)


def _fmt_value(value: float) -> str:
    return f"{value:,.4g}" if 0 < abs(value) < 1.0 else f"{value:,.0f}"


def resolve_xbrl(facts: list[Fact], source: XbrlSource, end: date, duration: str) -> Found:
    concepts, ignore, lines = set(source.concepts), set(source.ignore), source.member_sets()
    matched = [fact for fact in facts if fact.concept in concepts and _covers(fact, end, duration, source.instant)
               and frozenset(_members(fact, ignore).items()) in lines]
    # A fact that carries exactly the line's members beats one that carries them plus an ignored wrapper where the two
    # differ: Howmet's Fastening Systems third-party sales are the bare-member fact (1,745), not OperatingSegmentsMember's
    # (1,746, before the segment's intersegment eliminations).
    if len({fact.value for fact in matched}) > 1 and (bare := [f for f in matched if frozenset(f.dims) in lines]):
        matched = bare
    # A fraction-tagged percent is scaled before it is rounded: 0.619 x 100 is 61.9, where 0.619 rounded is 0.62.
    # Sub-dollar unit metrics and cents-scaled facts keep up to 4 decimals (6 below $0.01).
    values = sorted({_round_value(fact.value * source.scale, source.scale) for fact in matched})
    ordered = list(dict.fromkeys(_round_value(source.sign * fact.value * source.scale, source.scale) for fact in matched))
    locator = {"concepts": source.concepts, "members": source.members, "duration": "instant" if source.instant else duration,
               **({"scale": source.scale} if source.scale != 1.0 else {})}
    if not values:
        return Found(NONE, reason=f"no {'/'.join(source.concepts)} fact for {_member_text(source.members)} "
                                  f"({locator['duration']} to {end.isoformat()})", locator=locator)
    if len(values) > 1:
        return Found(MANY, reason=f"{len(values)} different {'/'.join(source.concepts)} facts for "
                                  f"{_member_text(source.members)}: {', '.join(_fmt_value(v) for v in values[:4])}", locator=locator,
                     candidates=ordered)
    fact = next(fact for fact in matched if _round_value(fact.value * source.scale, source.scale) == values[0])
    return Found(ONE, source.sign * values[0], locator={**locator, "concept": fact.concept, "members": _members(fact, ignore),
                                                         "precision": fact.precision,
                                                         "start": fact.start.isoformat() if fact.start else None}, fact=fact)


def _member_text(members: dict[str, str]) -> str:
    return " + ".join(members.values()) if members else "no dimension"


def new_members(facts: list[Fact], sources: list[XbrlSource], known: list[str], end: date, duration: str) -> list[str]:
    """Member sets the filing tags on the lines' own concepts and axes that no line maps: a new segment or product line,
    which is a basis change for the owner's hand pass, never a line built by itself."""
    if not sources:
        return []
    concepts = {concept for source in sources for concept in source.concepts}
    ignore = {member for source in sources for member in source.ignore} | set(known)
    shapes = {frozenset(source.members) for source in sources if source.members}
    mapped = {frozenset(source.members.items()) for source in sources}
    known_as = {(axis, other): member for source in sources for axis, member in source.members.items()
                for other in source.aliases.get(member, [])}
    # What every line shares (Dell's ISG lines all carry the ISG member): another table's lines (CSG's) are not new here.
    fixed = frozenset.intersection(*[frozenset(source.members.items()) for source in sources])
    found = set()
    for fact in facts:
        if fact.concept not in concepts or not _covers(fact, end, duration, sources[0].instant):
            continue
        members = _members(fact, ignore)
        items = frozenset((axis, known_as.get((axis, member), member)) for axis, member in members.items())
        if frozenset(members) in shapes and items not in mapped and fixed <= items \
                and not any(member in ignore for member in members.values()):
            found.add(" + ".join(sorted(members.values())))
    return sorted(found)


# --- tables -------------------------------------------------------------------------------------------------------

_FOOTNOTE = re.compile(r"\s*(\((?:[a-z]{1,2}|\d{1,2})\)|\*+|†|‡)(?=\s|$|:)", re.I)
_DASH = re.compile(r"^\(?\s*[-–—]+\s*\)?$")
_MONTHS = {name: index + 1 for index, name in enumerate(
    "january february march april may june july august september october november december".split())}
# "March 27,2021" (Tractor Supply's releases) leaves out the space after the comma; a comma or a space must still part
# day from year, so "March 272021" is not a date.
_DATE = re.compile(r"\b(?P<month>[A-Za-z]{3,9})\.? ?(?P<day>\d{1,2})(?:, ?| )(?P<year>(?:19|20)\d{2})\b"
                   r"|\b(?P<m>\d{1,2})/(?P<d>\d{1,2})/(?P<y>(?:19|20)?\d{2})\b")
_YEAR_ONLY = re.compile(r"\s*(19|20)\d{2}\s*")
# A balance column's date as a header prints it: "As of May 31, 2026", "At August 31, 2026" (FactSet's organic ASV table).
_AS_OF = re.compile(r"(?:as\s+(?:of|at)|at)\s+", re.I)


def _date_cell(cell: str) -> bool:
    return bool(_DATE.fullmatch(_AS_OF.sub("", cell, count=1) if _AS_OF.match(cell) else cell))
_YTD = re.compile(r"\b(six|nine|26|39|twenty-six|thirty-nine)[- ](months?|weeks?)\b|year[- ]to[- ]date|\bytd\b", re.I)
_QUARTER = re.compile(r"\b(three|13|thirteen|fourteen|14)[- ](months?|weeks?)\b|\bquarter\b|\bq[1-4]\b", re.I)
_YEAR = re.compile(r"\b(twelve|12|52|53|fifty-two|fifty-three)[- ](months?|weeks?)\b|\b(fiscal )?years? ended\b|\bfull[- ]year\b|\bfy\b", re.I)


# Characters a cell can hold that print nothing: Nebius's empty cells are zero-width spaces, which made them headers.
_INVISIBLE = re.compile(r"[\u200b-\u200d\u2060\ufeff]")


def _text(cell: str | None) -> str:
    return clean(_INVISIBLE.sub(" ", cell or ""))


def row_label(text: str) -> str:
    return _FOOTNOTE.sub("", _text(text)).rstrip(":").strip()


def _amount(text: str | None) -> float | None:
    text = _INVISIBLE.sub("", text or "")
    if not text.strip():
        return None
    if _DASH.match(text.strip().lstrip("$").strip()):
        return 0.0
    parsed = parse_number(text)
    return None if parsed is None or parsed.percent else parsed.value


def _percent(text: str | None) -> float | None:
    """A percent cell as printed: 4.6 for "4.6%", -10.1 for "(10.1)%" or "-10.1%"; a plain number in a percent row too
    (a "%" column header leaves the sign off its cells)."""
    text = _INVISIBLE.sub("", text or "")
    if not text.strip() or _DASH.match(text.strip()):
        return None
    parsed = parse_number(text)
    return None if parsed is None or parsed.scale_word else parsed.value


def _cell(text: str | None, unit: str) -> float | None:
    return _percent(text) if unit == "percent" else _amount(text)


def _words(text: str | None) -> str:
    """Cells whose words run together ("Years EndedDecember 31"): a capital after a small letter starts a word."""
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text or "")


def _dates(text: str) -> list[date]:
    found = []
    text = _words(text)
    for match in _DATE.finditer(text):
        try:
            if match.group("month"):
                month = _MONTHS.get(match.group("month").lower()) or next(
                    (index for name, index in _MONTHS.items() if name.startswith(match.group("month").lower()[:3])), None)
                if month:
                    found.append(date(int(match.group("year")), month, int(match.group("day"))))
            else:
                year = int(match.group("y"))
                found.append(date(year + 2000 if year < 100 else year, int(match.group("m")), int(match.group("d"))))
        except ValueError:
            continue
    return found


def _duration(text: str) -> str | None:
    text = _words(text)
    if _YTD.search(text):
        return "ytd"
    if _QUARTER.search(text):
        return "quarter"
    if _YEAR.search(text):
        return "fy"
    return None


# Scale labels: "($ millions)", "(US$ in thousands)", "(Millions of Dollars)"; _SCALE_EXCEPT_LABEL adds ", except ...".
_CURRENCY = r"(?:[A-Z]{0,3}\$|€|£|¥)"
_SCALE_LABEL = re.compile(rf"\(\s*(?:{_CURRENCY}\s*)?(?:(?:dollars |(?:dollar )?amounts )?in\s+)?(?:{_CURRENCY}\s*)?"
                          r"(?:thousands|millions|billions)(?: of (?:u\.s\. )?dollars)?\s*\)", re.I)
_SCALE_EXCEPT_LABEL = re.compile(r"\([^()]*\b(?:thousands|millions|billions)\b[^()]*,\s*except\b[^()]*\)", re.I)
_DAY_CAPTION = re.compile(r"[A-Za-z]{3,9}\.? ?\d{1,2},?")  # e.g. "Quarter Ended September 30,"
_HEADER_LABEL = re.compile(r"description|line item|item|caption|(?:quarterly data )?\(?unaudited\)?|in (?:thousands|millions|billions)"
                           r"|(?:in )?(?:thousands|millions|billions) of (?:u\.?s\.? )?dollars", re.I)


def _strip_text_footnote(cell: str) -> str:
    """Drop footnote marks after text ("Multi-asset(2)", "% Change(1)"); keep figures ("(2)", "US$(2)", "(2) million")."""
    if not cell or re.match(rf"^(?:{_CURRENCY}\s*)?\(", cell):
        return cell
    bare = _FOOTNOTE.sub("", cell.replace(")(", ") ("))  # "Operational Change (1)(2)" (Viatris)
    return bare if re.search(r"[A-Za-z]", bare) and not re.search(r"\d", bare) else cell


def _is_data_cell(cell: str) -> bool:
    text = _strip_text_footnote(_text(cell))
    return bool(text) and _amount(text) is not None and parse_number(text) is not None


def _first_data_row(table: Table) -> int:
    for index, row in enumerate(table.rows):
        if row and row_label(row[0]) and any(_is_data_cell(cell) for cell in row[1:]) \
                and not _years_row(row) and not _scale_dates_row(row) and not _dated_header_row(row) \
                and not versus_caption(row):
            return index
    return len(table.rows)


_YEAR_HEADING = re.compile(r"(?:19|20)\d{2}(?:\s*[-–]\s*(?:19|20)\d{2})?(?:\s+[^\d]+)?")  # "2026 Total", "2026-2025 Variation"


def _day_caption(cell: str) -> bool:
    """A duration caption ending in a month and day, its year in the cells beside it: "Nine Months Ended September 30,"."""
    return bool(_duration(cell)) and bool(_DAY_CAPTION.search(cell)) and not _dates(cell)


def _dated_header_row(row: list[str]) -> bool:
    """A header row whose digit-bearing cells are dates or year headings under a scale or header label (not "Maturity date")."""
    label = row_label(row[0]) if row else ""
    if not (_SCALE_LABEL.fullmatch(label) or _SCALE_EXCEPT_LABEL.fullmatch(label) or _HEADER_LABEL.fullmatch(label)):
        return False
    figures = [text for cell in row[1:] if (text := _strip_text_footnote(_text(cell))) and re.search(r"\d", text)]
    return bool(figures) and all(_date_cell(cell) or _YEAR_HEADING.fullmatch(cell) or _day_caption(cell)
                                 or _duration(cell) and _dates(cell) for cell in figures) \
        and any(_date_cell(cell) or not _YEAR_ONLY.fullmatch(cell) for cell in figures)


def _years_row(row: list[str]) -> bool:
    """A header row with a label of its own whose only figures are the columns' years (e.g. "2026 | 2025 | % Change(1)")."""
    cells = [unmarked(_strip_text_footnote(cell)) for cell in without_mark(list(map(_text, row[1:]))) if cell]
    return bool(cells) and all(_YEAR_ONLY.fullmatch(cell) or not re.search(r"\d", cell) for cell in cells) \
        and any(_YEAR_ONLY.fullmatch(cell) for cell in cells)


def _scale_dates_row(row: list[str]) -> bool:
    """A header row of full dates under a label that declares only the scale: "($ millions) | August 30,2026 | August
    31,2025" (Levi's release highlights), whose days of the month would otherwise read as its first figures."""
    cells = [_text(cell) for cell in row[1:] if _text(cell)]
    return bool(row) and bool(_SCALE_LABEL.fullmatch(_text(row[0]))) and bool(cells) \
        and all(_date_cell(cell) for cell in cells)


def _misaligned_from(header: list[list[str]], width: int) -> int:
    """The first column whose date, in such a row, falls under a caption that is no duration while other columns are
    headed by one: a "% Increase" caption spanning both header rows leaves the date row short of cells on the grid, so
    that date and every one right of it sit over another column (Levi's "Nine Months Ended" dates begin under "% Increase
    Organic Net Revenues"). `width` when none does."""
    for index, row in enumerate(header):
        if not _scale_dates_row(row) or not any(_duration(cell) for above in header[:index] for cell in above):
            continue
        for col in range(1, len(row)):
            if not row[col]:
                continue
            over = [next((above[at] for at in range(min(col, len(above) - 1), 0, -1) if above[at]), "")
                    for above in header[:index]]
            if any(over) and not any(_duration(cell) for cell in over):
                return col
    return width


def _spans_right(cell: str) -> bool:
    """Whether a header cell reaches over the blanks to its right: a duration or a caption, not its column's date or year."""
    return bool(cell) and bool(_duration(cell) or not _dates(cell)) and not _YEAR_ONLY.fullmatch(cell)


def _subheader(row: list[str]) -> bool:
    """A header row among a table's figures: no label, and nothing but durations, dates and years in its cells (Dollar
    Tree's "52 Weeks Ended / October 31, 2026" over its sales per square foot, below its 13- and 39-week store counts)."""
    cells = [_text(cell) for cell in row[1:] if _text(cell)]
    return bool(row) and not row_label(row[0]) and bool(cells) and all(
        _duration(cell) or _dates(cell) or _YEAR_ONLY.fullmatch(cell) for cell in cells)


def _header_rows(table: Table, row: int | None = None) -> list[list[str]]:
    """The header a row's figures sit under: the table's own, or the nearest run of sub-header rows above the row."""
    first = _first_data_row(table)
    if row is not None:
        for index in range(row - 1, first, -1):
            if (start := repeated_header(table.rows, index, _years_row, _duration)) is not None:
                return table.rows[start:index + 1]
            if _subheader(table.rows[index]):
                start = index
                while start - 1 > first and _subheader(table.rows[start - 1]):
                    start -= 1
                names = names_below(table.rows[index + 1:row], lambda cell: _strip_text_footnote(_text(cell)))
                return table.rows[start:index + 1 + names]
    return table.rows[:first]


def _columns(table: Table, row: int | None = None) -> dict[int, tuple[list[date], str | None, str]]:
    """Each column's header: the dates in its own cells, the duration its spanning header names, and its text. A blank
    cell of a header row takes the nearest cell to its left that spans over it, so a header split over rows reads in
    their order: "Three months ended September 30," over the columns, "2025 | 2026" in each (Chevron's 10-Q, Nebius's
    6-K review), and a units row after the years ("(in millions of U.S. dollars)") does not come between them."""
    header = [[_text(cell) for cell in cells] for cells in _header_rows(table, row)]
    width = max((len(row) for row in table.rows), default=0)
    columns = {}
    aligned = _misaligned_from(header, width)
    gaps, lent = empty_columns(table, _first_data_row(table), _text), set()
    corner = " ".join(row[0] for row in header if row and _dates(row[0]))
    for col in range(1, width):
        own_cells = [row[col] if col < len(row) else "" for row in header]
        own = " ".join(cell for cell in own_cells if cell)
        ordered, spanning = [], []
        for row, cell in zip(header, own_cells):
            if cell:
                ordered.append(cell)
                continue
            spanned = next((row[index] for index in range(min(col, len(row) - 1), 0, -1) if row[index]), "")
            if _spans_right(spanned):
                spanning.append(spanned)
                ordered.append(spanned)
        spans = " ".join(cell for cell in dict.fromkeys(spanning) if cell not in own)
        text = " ".join(ordered)
        dates = (_dates(own) or _dates(text) or _dates(f"{spans} {own}")) if col < aligned else []
        # The caption nearest the figures names the duration: "Third quarter" over "2026 | 2025", not the table's title
        # above it ("Third quarter and year-to-date 2026 vs. 2025").
        duration = next((found for cell in reversed(ordered) if (found := _duration(cell))), None) \
            or _duration(f"{spans} {own}")
        if not dates and corner and col < aligned:
            # A header fused into the label cell: "As of and for the Year Ended December 31, 2025(Millions of Dollars)".
            dates, duration = _dates(corner), duration or _duration(corner)
        if not dates and duration and table.period_end:
            year = next((int(cell) for cell in reversed(own_cells) if _YEAR_ONLY.fullmatch(cell)), None)
            if year and col < aligned:
                dates = [in_year(table.period_end, year)]
        if not dates and duration and 1 < col < aligned and col - 1 in gaps:
            # A year header one column left of its figures, over a column no row fills (Martin Marietta: "2026" over the
            # blank cell before "$2,369"): it dates the figures to its right, under its caption's month and day.
            year = next((int(cell) for row in header if col - 1 < len(row) and (cell := row[col - 1])
                         and _YEAR_ONLY.fullmatch(cell)), None)
            if year:
                dates = _dates(clean(f"{spans} {own}") + f" {year}")
                lent.add(col - 1)
        columns[col] = (dates, duration, clean(f"{spans} {own}"))
    for col in lent:  # the year's own column holds no figure: it dates none
        columns[col] = ([], columns[col][1], columns[col][2])
    return columns


_FOURTH = re.compile(r"\bfourth\b|\bq4\b|\b4q\b", re.I)


def _pick_columns(table: Table, end: date, duration: str, instant: bool, column_header: str | None = None,
                  row: int | None = None, label: tuple[str, str] | None = None, percent: bool = False) -> list[int]:
    columns = _columns(table, row)
    dated = {col: info for col, info in columns.items() if any(abs((day - end).days) <= 6 for day in info[0])}
    if not dated and label and not any(info[0] for info in columns.values()):
        # Headers that name a fiscal quarter and no date ("Q2 FY27", owner/fiscal_headers.py): the column naming the
        # period's own label, its span as the label says.
        span = "fy" if label[1] == "FY" else "quarter"
        dated = {col: ([end], span, info[2]) for col, info in columns.items() if header_label(info[2]) == label}
        columns = {**columns, **dated}
    if instant:
        # A balance is the same at its date whatever span the column names: a year-to-date column holds it too (Dollar
        # General's Store Activity table prints only 39-week columns, its ending store count among them).
        picked = sorted(col for col, info in dated.items() if info[1] in (None, "fy", "quarter", "ytd"))
    else:
        wanted = sorted(col for col, info in dated.items() if info[1] == duration)
        if not wanted and duration == "fy" and any(_FOURTH.search(info[2]) for info in dated.values()):
            # A year-to-date column beside the fourth quarter's (Steel Dynamics' Q4 release) is the year; no other is.
            wanted = sorted(col for col, info in dated.items() if info[1] == "ytd")
        if wanted:
            picked = wanted
        elif dated and all(info[1] is None for info in columns.values()):
            # A table of one duration names none in its header ("October 30, 2026 | October 31, 2025"): its dated column.
            picked = sorted(dated)
        else:
            picked = []
    if column_header and picked:
        pattern = re.compile(column_header, re.I)
        named = [col for col in picked if pattern.search(columns[col][2])]
        picked = named or (undated_change_columns(columns, picked, pattern) if percent and not instant else [])
    return picked[:1] if instant else picked


def _anchored(document: Document, anchor: str) -> list[Table]:
    pattern = anchor_pattern(anchor)
    tables = []
    for table in document.tables.values():
        header = " ".join(" ".join(row) for row in table.rows[:_first_data_row(table)])
        if pattern.search(clean(_INVISIBLE.sub(" ", table.context[-400:]))) or pattern.search(clean(_INVISIBLE.sub(" ", header))):
            tables.append(table)
    return tables


_EMPTY_CELL = re.compile(r"[\s$()%,]*")


def _heading_row(row: list[str]) -> bool:
    """A row that names a block and carries no figure: a label, then empty cells or a "$" alone."""
    if not clean(row[0]):
        return False
    if all(_EMPTY_CELL.fullmatch(clean(cell)) for cell in row[1:]):
        return True
    # A heading's footnote mark may follow its colon: HP's "Earnings before taxes:(a)".
    return _FOOTNOTE.sub("", clean(row[0])).endswith(":") and not any(_amount(cell) is not None for cell in row[1:])


def _rows(table: Table, source: TableSource) -> list[int]:
    pattern = re.compile(source.row, re.I)
    first, last = block_rows(table, source.block)
    spans = [(first, last)]
    if source.section:
        section = re.compile(source.section, re.I)
        openings = [index for index, row in enumerate(table.rows[:last]) if index >= first and row and section.fullmatch(row_label(row[0]))]
        # A label can open a section and also be a line of its own (HEICO's "Net sales" and "Net sales:" over Flight
        # Support Group): the first heading row (a label with no figure) opens the section, else the first match.
        headings = [index for index in openings if _heading_row(table.rows[index])]
        spans = [_section_span(table, opening, source.unit) for opening in (headings or openings)[:1]]
    return [index for start, stop in spans for index in range(start, min(stop, last))
            if table.rows[index] and pattern.fullmatch(row_label(table.rows[index][0]))]


def _section_span(table: Table, opening: int, unit: str = "amount") -> tuple[int, int]:
    """The rows of the section a heading opens: up to the next heading once the section has figures. A heading is a
    labelled row with nothing in its other cells: with a colon even a row of cells that are not amounts counts
    ("Operating income:"); without one the issuer still moves to a new block ("Gross profit (loss)" after "Earnings
    (Loss) from operations", Martin Marietta). A row of dashes, percents or "n/a" is a line, a blank spacer row is neither.
    A heading before the first figure is the section's own ("Net revenue:"); a percent line's figures are percents. A section
    opened by a row that heads its own years ("Biologics | 2026 | 2025") ends at the next such row (West Pharmaceutical)."""
    start, seen, dated = opening + 1, False, _years_row(table.rows[opening])
    for index in range(start, len(table.rows)):
        row = table.rows[index]
        if row and seen and (_heading_row(row) or dated and clean(row[0]) and _years_row(row)):
            return start, index
        seen = seen or bool(row) and any(_amount(cell) is not None or _cell(cell, unit) is not None for cell in row[1:])
    return start, len(table.rows)


def resolve_table(document: Document | None, source: TableSource, end: date, duration: str,
                  table_id: str | None = None, label: tuple[str, str] | None = None) -> Found:
    """The source's one figure for the period; `table_id` searches that table alone (a total's remainder rows)."""
    locator = {"anchor": source.anchor, "row_pattern": source.row,
               **({"section": " > ".join(filter(None, [source.block, source.section]))} if source.block or source.section else {}),
               **({"column_header": source.column_header} if source.column_header else {})}
    if document is None:
        return Found(NONE, reason="the document could not be read", locator=locator, basis=True)
    tables = [table for table in _anchored(document, source.anchor) if table_id in (None, table.id)]
    if not tables:
        return Found(NONE, reason=f"no table found under {source.anchor!r} (layout changed?)", locator=locator, basis=True)
    cells, scales, without_column, captioned = [], set(), 0, False
    duration = source.span or duration
    for table in tables:
        rows = period_rows(table, _rows(table, source), end, _dates)
        if not rows:
            continue
        declared = table.declared_scale() or document.default_scale()
        for row in rows:
            versus = versus_columns(table, row, duration, source, label, _dates, _duration) if source.column is None else None
            columns = [source.column] if source.column is not None else versus if versus is not None else \
                compared_columns(table, row, end, duration, source, _dates, _duration)
            columns = fiscal_year_columns(table, row, duration, source, label) if columns is None else columns
            columns = quarter_header_columns(table, row, end, duration, source, label, _dates, _duration) if columns is None else columns
            columns = segment_columns(table, row, end, duration, source, _first_data_row(table), label, _dates, _duration) if columns is None else columns
            columns = grouped_columns(_header_rows(table, row), table.rows[:row], end, duration, source, _dates, _duration) if columns is None else columns
            if columns is None:
                columns = _pick_columns(table, end, duration, source.instant, source.column_header, row, label, source.unit == "percent")
                if not columns:
                    columns = captioned_columns(table, row, end, duration, source, _first_data_row(table), _dates, _duration) \
                        or labelled_columns(table, row, duration, source, label, _columns(table, row), anchor_pattern(source.anchor)) \
                        or compared_header_columns(table, row, end, duration, source, label, _dates, _duration) \
                        or sentence_columns(table, row, end, duration, source, _dates, _duration)
                    captioned = captioned or bool(columns)
            if not columns:
                without_column += 1
                continue
            for col in columns:
                zero = source.unit == "percent" and prints_zero(table, row, col)  # "—%": printed as no change, not left out
                amount = 0.0 if zero else _cell(table.cell(row, col), source.unit)
                if amount is None:  # the period's column is there, its cell blank (Loews' rate change, Q2 2026)
                    captioned = True
                    continue
                # A count or percent row is outside the declared scale ("in millions, except production volumes").
                if source.unit == "amount" and declared and abs(declared - source.scale) > 1e-9 * source.scale:
                    scales.add(declared)
                    continue
                dates, _, header = _columns(table, row).get(col, ([], None, ""))
                near = min(dates, key=lambda day: abs((day - end).days), default=None)
                cells.append((_round_value(amount * source.scale * source.sign, source.scale), {
                    "table": table.id, "row": row, "col": col, "row_label": row_label(table.rows[row][0]),
                    "header": header[:200], "context": clean(table.context[-120:]), **table.printed(row, col),
                    **({"column_date": near.isoformat()} if near else {}), **({"printed_zero": True} if zero else {})}))
    if scales and not cells:
        return Found(NONE, reason=f"the table now declares a scale of {sorted(scales)[0]:g}, the mapping {source.scale:g}",
                     locator=locator, basis=True)
    values = sorted({value for value, _ in cells})
    if not values and captioned:
        # The period's column was found and its cell holds no figure: the line's own gap, not a changed layout.
        return Found(NONE, reason=f"the {duration} to {end.isoformat()} prints no figure for {source.row!r}", locator=locator)
    if not values:
        why = (f"no column for the {duration} to {end.isoformat()}" if without_column
               else f"no row {source.row!r} under {source.anchor!r}")
        return Found(NONE, reason=why, locator=locator, basis=bool(without_column))
    if len(values) > 1:
        return Found(MANY, reason=f"{len(values)} different cells match: {', '.join(_fmt_value(v) for v in values[:4])}",
                     locator={**locator, "cells": [where for _, where in cells[:4]]},
                     candidates=list(dict.fromkeys(value for value, _ in cells)))
    value, where = next(cell for cell in cells if cell[0] == values[0])
    return Found(ONE, value, locator={**locator, **where})
