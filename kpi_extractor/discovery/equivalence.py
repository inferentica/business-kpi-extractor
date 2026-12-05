"""Source equivalence (Phase 3 Finalization §5.1): when two readings of one filing are one observation.

Two readings are one observation only on positive evidence that they read the same printed figure:
- `inline`: the inline XBRL fact's own element sits in the table cell the other reading cites — the fact's concept,
  context and unit name the element (every element of that fact, so a fact printed in the notes and in the MD&A is found
  in both), and the element's place in the HTML (its table, row and cell, on the parser's grid) is the cell. Values are
  never compared to find it;
- `location`: both readings cite the same reproducible source location (the same document and the same locator);
- `context`: two table printings whose full source context is the same — document, section path, row label, column
  period, unit and scale, and the block's scope (its total row and its scope and basis words; see `table_scope`). Only
  the table reader uses this, for the notes and the MD&A printing one block twice in one filing;
- `registry`: both resolve to the same established registry identity whose definition and basis still apply (decided
  by `establish.Establisher`, which reads the registry).
A label, a period and a value that agree make a candidate pair — never a merge. An unproven pair keeps both candidates,
resolved separately on keys of their own; neither one's evidence is attached to the other.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .model import Discovery, Reading, normalized

# Words that change what a printed figure covers (scope) or the basis it is printed on. Read from a table's heading and
# caption, the section path over the row, the block's total row and the column's header levels.
SCOPE_WORDS = (
    ("discontinued", re.compile(r"\bdiscontinued\b", re.I)),
    ("continuing", re.compile(r"\bcontinuing operations\b", re.I)),
    ("external", re.compile(r"\b(?:external|third[- ]party|unaffiliated)\b", re.I)),
    ("intersegment", re.compile(r"\binter-?segment\b|\binter-?company\b", re.I)),
    ("pro_forma", re.compile(r"\bpro forma\b", re.I)),
    ("non_gaap", re.compile(r"\bnon-?gaap\b", re.I)),
    ("adjusted", re.compile(r"\badjusted\b", re.I)),
    ("constant_currency", re.compile(r"\bconstant currency\b|\bfx[- ]neutral\b", re.I)),
    ("organic", re.compile(r"\borganic\b", re.I)),
    ("recast", re.compile(r"\bas (?:restated|recast|adjusted)\b|\brecast\b|\brestated\b", re.I)),
    ("as_reported", re.compile(r"\bas (?:previously )?reported\b", re.I)),
)


def scope_words(*texts: str) -> list[str]:
    """The scope and basis words the texts state, sorted (none for plain text)."""
    text = " ".join(t for t in texts if t)
    return sorted({name for name, pattern in SCOPE_WORDS if pattern.search(text)})


def total_scope(label: str) -> str:
    """A block's total row as a scope: normalized, a plural ending dropped per word ("Total revenues" = "Total revenue")."""
    return " ".join(word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word
                    for word in normalized(label).split())


# --- inline XBRL elements and the cells they sit in ------------------------------------------------------------------

@dataclass(frozen=True)
class Cell:
    """A cell of a parsed table: the document it is in, the table's id and the (row, column) on the parser's grid."""
    document_ref: str | None
    table: str
    row: int
    col: int


def inline_cells(raw: bytes, document_ref: str | None = None) -> dict[tuple[str, str, str | None], list[Cell]]:
    """{(concept local name, context ref, unit ref): cells} for every inline XBRL numeric element that sits in a table cell
    of the document as `documents.parse_document` draws it: the element's top-level table (T<n>), its row (the drawn row
    kept on the grid) and its cell (the column the grid places it on)."""
    from lxml import html

    from ..documents.cells import clean
    from ..documents.table_grid import table_grid
    try:
        root = html.fromstring(raw)
    except (ValueError, TypeError):
        return {}
    for node in root.xpath("//script|//style|//head"):
        node.drop_tree()
    out: dict[tuple, list[Cell]] = {}
    for index, table in enumerate(root.xpath("//table[not(ancestor::table)]")):
        elements = [e for e in table.iter() if isinstance(e.tag, str) and e.tag.lower().split(":")[-1] == "nonfraction"]
        if not elements:
            continue
        rows, meta = table_grid(table)
        trs = table.xpath(".//tr")
        position = {id(tr): n for n, tr in enumerate(trs)}
        for element in elements:
            attrs = {k.lower(): v for k, v in element.attrib.items()}
            name, context = attrs.get("name"), attrs.get("contextref")
            tr = next((a for a in element.iterancestors() if isinstance(a.tag, str) and a.tag.lower() == "tr"), None)
            td = next((a for a in element.iterancestors() if isinstance(a.tag, str) and a.tag.lower() in ("td", "th")), None)
            if not name or not context or tr is None or td is None or id(tr) not in position or td.getparent() is not tr:
                continue
            drawn = position[id(tr)]
            start = 0
            for cell in tr.xpath("./td|./th"):
                if cell is td:
                    break
                start += _span(cell.get("colspan"))
            placed = next((c for c in meta.cells[drawn] if c.start == start), None)
            if placed is None or drawn not in meta.kept or placed.col not in meta.used:
                continue
            row, col = meta.kept.index(drawn), meta.used.index(placed.col)
            printed = re.sub(r"[^\d]", "", clean(element.text_content()))
            # The grid cell must print the element's digits: a check that the place was read right, not a value match.
            if not printed or printed not in re.sub(r"[^\d]", "", rows[row][col] if col < len(rows[row]) else ""):
                continue
            key = (name.split(":")[-1], context, attrs.get("unitref"))
            out.setdefault(key, []).append(Cell(document_ref, f"T{index}", row, col))
    return out


def _span(value) -> int:
    text = str(value or "1")
    return min(max(int(text), 1), 1000) if text.isdigit() else 1


def locate(reading: Reading, cells: dict) -> tuple[Cell, ...]:
    """The table cells the inline elements of a reading's XBRL facts sit in."""
    out = []
    for evidence in reading.evidence:
        payload = evidence.payload()
        if payload.get("kind") != "xbrl":
            continue
        locator = payload["locator"]
        for cell in cells.get((locator["concept"].split(":")[-1], locator["context_ref"], locator.get("unit_ref")), ()):
            if cell.document_ref in (None, payload.get("document_ref")) and cell not in out:
                out.append(Cell(payload.get("document_ref"), cell.table, cell.row, cell.col))
    return tuple(out)


# --- the rule ---------------------------------------------------------------------------------------------------------

def _table_cells(reading: Reading) -> set[Cell]:
    out = set()
    for evidence in reading.evidence:
        payload = evidence.payload()
        if payload.get("kind") == "table":
            locator = payload["locator"]
            out.add(Cell(payload.get("document_ref"), locator["table"], locator["row_index"], locator["column_index"]))
    return out


def _locations(reading: Reading) -> set[tuple]:
    import json
    return {(p.get("document_ref"), p.get("kind"), json.dumps(p.get("locator"), sort_keys=True))
            for e in reading.evidence if (p := e.payload()).get("completeness") == "reproducible"}


def _current(discovery: Discovery) -> Reading | None:
    return next((r for r in discovery.readings if r.role == "current"), None)


def proof(first: Discovery, other: Discovery) -> str | None:
    """How the two discoveries' readings of the filing's own period are proven one printed figure (`inline` or
    `location`), or None. Their other periods must not contradict it: a period both read with a different figure
    refutes it."""
    a, b = _current(first), _current(other)
    if a is None or b is None or (a.fiscal_year, a.fiscal_period) != (b.fiscal_year, b.fiscal_period):
        return None
    how = None
    if set(a.located) & _table_cells(b) or set(b.located) & _table_cells(a):
        how = "inline"
    elif _locations(a) & _locations(b):
        how = "location"
    if how is None:
        return None
    theirs = {(r.fiscal_year, r.fiscal_period): r for r in other.readings}
    for reading in first.readings:
        twin = theirs.get((reading.fiscal_year, reading.fiscal_period))
        if twin is None:
            continue
        if twin.value != reading.value:
            return None
    return how
