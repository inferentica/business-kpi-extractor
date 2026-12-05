"""Reusable multi-period backfill: one observation per period across disclosures (`merge_disclosures`), over the generic
multi-period reader (discovery/supplemental_grid.py), which reads the periods a disclosure prints for every row of its
multi-period tables and text grids (recast exhibits, supplemental schedules, investor decks).

The functions below the merge are that reader's narrow views kept for their callers (the multi-period fixture builder,
discovery/case_*.py, and its tests): `slide_grids` (a document's text grids), `find_row` (the one row printed under a
label), `grid_readings` and `table_row_readings` (a row's printed periods as Readings). They hold no layout of their own.

`merge_disclosures` keeps one reading per series, period and basis: the evidence of every disclosure that prints the
same figure, earliest disclosure first (the observation's availability is its earliest verified disclosure); different
figures for one period are held, never chosen by value.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from ..documents.document import Document
from .supplemental_grid import Grid, GridRow, quarter_end, readings, rows_labelled, table_grids, text_grids
from .model import Reading

__all__ = ["Disclosed", "Grid", "GridRow", "find_row", "grid_readings", "merge_disclosures", "quarter_end", "slide_grids",
           "table_row_readings"]


def slide_grids(document: Document) -> list[Grid]:
    """The document's text grids (discovery/supplemental_grid.py)."""
    return text_grids(document)


def find_row(grids: list[Grid], label: str, structure: str | None = None) -> tuple[Grid, GridRow] | None:
    """The row printed under this label (normalized) in a grid of this structure; None when absent or printed twice."""
    found = rows_labelled(grids, label, structure)
    return found[0] if len(found) == 1 else None


def grid_readings(document: Document, grid: Grid, row: GridRow, fiscal_year_end: str, source=None, raw: bytes | None = None,
                  documents=()) -> list[Reading]:
    """Each period the grid prints for the row, with evidence reopened in the document's bytes."""
    return readings(document, grid, row, fiscal_year_end, source, raw, documents)


@dataclass
class Disclosed:
    """A reading as one disclosure prints it, for `merge_disclosures`."""
    series: tuple[str, str]
    basis_ref: str
    reading: Reading


def merge_disclosures(items: list[Disclosed]) -> tuple[list[Disclosed], list[str]]:
    """One reading per (series, period, basis): the same figure from several disclosures is one reading with every
    disclosure's evidence, earliest disclosure first; different figures are held (named in the second list)."""
    by: dict[tuple, list[Disclosed]] = {}
    for item in items:
        by.setdefault((item.series, item.reading.fiscal_year, item.reading.fiscal_period, item.basis_ref), []).append(item)
    out, held = [], []
    for key, group in by.items():
        group = sorted(group, key=lambda d: d.reading.disclosed_at or "9999")
        if len({d.reading.value for d in group}) > 1:
            held.append(f"{key[0][0]}.{key[0][1]} {key[1]}-{key[2]}: printed as "
                        + ", ".join(f"{d.reading.value} ({d.reading.disclosed_at})" for d in group))
            continue
        first = group[0]
        evidence = tuple(e for d in group for e in d.reading.evidence)
        documents = tuple({doc["document_ref"]: doc for d in group for doc in d.reading.documents}.values())
        out.append(replace(first, reading=replace(first.reading, evidence=evidence, documents=documents)))
    return out, held


def table_row_readings(document: Document, label: str, fiscal, source=None, raw: bytes | None = None, documents=(),
                       role: str = "recast") -> list[Reading]:
    """Every period the one table row printed under this label gives (a recast annual report's "Year Ended June 30, 2026 |
    2025 | 2024"); none when no table, or more than one, prints the row with periods."""
    found = rows_labelled(table_grids(document), label)
    if len(found) != 1:
        return []
    grid, row = found[0]
    return readings(document, grid, row, None, source, raw, documents, role=role, fiscal=fiscal)
