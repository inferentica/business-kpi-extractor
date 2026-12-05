"""The generic multi-period reader (discovery/supplemental_grid.py) is independent of any issuer: it reads every grid and row
of a disclosure with nothing preselected, and only these tests choose a line and know its figures.

- Microsoft's September deck (text grids, As Reported / As Restated) and October recast exhibit (dated table columns);
- a second issuer's supplemental schedule: Truist's "Unaudited Supplemental Historical Financial Information" (quarter
  columns under "Quarter Ended" with abbreviated dates, scale in the stub), copied into the cache's supplemental/ set;
- synthetic grids with labels, periods, currency, scale and layouts no public case has;
- the code path (reader, its history views, the registry flow's backfill) names no issuer, line or figure.
Real-source tests are skipped without the local public-source cache (QUOTIVA_SOURCES)."""
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from kpi_extractor.discovery.model import normalized
from kpi_extractor.documents.document import parse_document
from kpi_extractor.domain.fiscal import fiscal_label
from kpi_extractor.discovery.supplemental_grid import grid_cells, readings, rows_labelled, supplemental_grids
from kpi_extractor.sources.filing_bytes import CachedSource, FilingDocument, cache_root

ROOT = Path(__file__).resolve().parents[2] / "kpi_extractor"
DECK = ("789019", "0001193125-26-380280", "d291965dex991.htm", "2026-09-02T20:30:24Z", "0630")
RECAST = ("789019", "0001193125-26-436149", "msft-ex99_1.htm", "2026-10-28T20:11:03Z", "0630")
TRUIST = ("92230", "0000092230-24-000013", "ex991-4qhistory.htm", "2024-04-15", "1231")


def cached(case) -> FilingDocument | None:
    cik, accession, name, accepted, fye = case
    source = CachedSource()
    if source._path(cik, accession, name) is None:
        return None
    return FilingDocument(source, "co_test", cik, accession, name, "8-K", "EX-99.1", None, accepted,
                          lambda end, months: fiscal_label(end, fye, annual=months == 12))


def need(case) -> FilingDocument:
    document = cached(case)
    if document is None:
        pytest.skip(f"{case[2]} not in the local source cache ({cache_root()})")
    return document


def periods(cells) -> dict:
    return {f"{c.fiscal_year}-{c.fiscal_period}": c.value for c in cells}


# --- Microsoft -----------------------------------------------------------------------------------------------------------

def test_deck_every_grid_and_row_read_with_nothing_preselected():
    deck = need(DECK)
    grids = supplemental_grids(deck.parsed)
    text = [g for g in grids if g.kind == "text"]
    assert {g.structure for g in text} == {"original", "recast"}
    for grid in text:
        assert grid.scale == Decimal(10) ** 6 and grid.scale_text == "$ in millions"
        assert [f"{c.year}-{c.label}" for c in grid.columns][:5] == ["2026-Q1", "2026-Q2", "2026-Q3", "2026-Q4", "2026-FY"]
        for row in grid.rows:
            cells = grid_cells(grid, row, DECK[4])
            assert len(cells) == len(grid.columns)
            for cell in cells:   # each cell is located: the row quote holds the printed figure at its offset
                quote = cell.location["quote"]
                assert quote[cell.location["offset"]:].startswith(cell.printed)
    # Only here is a line chosen: Azure as restated, FY2025 and FY2026 printed, FY2024 not.
    (grid, row), = rows_labelled(grids, "Azure", "recast")
    azure = periods(grid_cells(grid, row, DECK[4]))
    assert (azure["2026-FY"], azure["2025-FY"], azure["2026-Q1"]) == (101_938_000_000, 72_610_000_000, 22_384_000_000)
    assert "2024-FY" not in azure
    assert grid_cells(grid, row, DECK[4])[0].period_end == date(2025, 9, 30)
    (grid, row), = rows_labelled(grids, "Server products and cloud services", "original")
    assert periods(grid_cells(grid, row, DECK[4]))["2026-Q1"] == 28_872_000_000


def test_deck_readings_are_reproducible_in_the_registered_bytes():
    deck = need(DECK)
    grids = supplemental_grids(deck.parsed)
    (grid, row), = rows_labelled(grids, "Azure", "recast")
    out = readings(deck.parsed, grid, row, DECK[4], deck.registration, deck.raw, (deck.registration.payload(),))
    assert len(out) == 10 and {r.role for r in out} == {"recast"}
    assert all(r.evidence[0].payload()["completeness"] == "reproducible" for r in out)
    assert out[0].evidence[0].payload()["scale_text"] == "$ in millions"


def test_recast_exhibit_dated_columns_on_the_companys_calendar():
    recast = need(RECAST)
    grids = supplemental_grids(recast.parsed)
    assert any(g.kind == "table" for g in grids)
    (grid, row), = rows_labelled(grids, "Azure")
    assert periods(grid_cells(grid, row, RECAST[4])) == {"2026-FY": 101_938_000_000, "2025-FY": 72_610_000_000,
                                                         "2024-FY": 54_070_000_000}
    out = readings(recast.parsed, grid, row, None, recast.registration, recast.raw, fiscal=recast.fiscal)
    assert [r.fiscal_year for r in out] == ["2026", "2025", "2024"]
    assert all(r.evidence[0].payload()["completeness"] == "reproducible" for r in out)


# --- a second issuer -----------------------------------------------------------------------------------------------------

def test_second_issuer_supplemental_schedule():
    truist = need(TRUIST)
    grids = supplemental_grids(truist.parsed)
    # The balance sheet (instants, no span) is no period grid; the income statement's quarters are.
    assert [g.kind for g in grids] == ["table"]
    grid = grids[0]
    assert [str(c.end) for c in grid.columns] == ["2023-12-31", "2023-09-30", "2023-06-30", "2023-03-31"]
    assert {c.months for c in grid.columns} == {3} and grid.scale == Decimal(10) ** 6
    labels = [normalized(row.label) for row in grid.rows]
    assert not any("per share" in label or "per common share" in label for label in labels)
    (g, row), = rows_labelled(grids, "Net Interest Income")
    assert periods(grid_cells(g, row, TRUIST[4])) == {"2023-Q4": 3_519_000_000, "2023-Q3": 3_535_000_000,
                                                      "2023-Q2": 3_603_000_000, "2023-Q1": 3_867_000_000}
    (g, row), = rows_labelled(grids, "Income (loss) before income taxes")
    assert periods(grid_cells(g, row, TRUIST[4]))["2023-Q4"] == -5_247_000_000
    (g, row), = rows_labelled(grids, "Goodwill impairment")         # dashes for nil: only the printed quarter
    assert periods(grid_cells(g, row, TRUIST[4])) == {"2023-Q4": 6_078_000_000}
    out = readings(truist.parsed, g, row, TRUIST[4], truist.registration, truist.raw)
    assert out[0].evidence[0].payload()["completeness"] == "reproducible"


# --- synthetic -----------------------------------------------------------------------------------------------------------

SYNTHETIC_TEXT = ("<html><head><meta charset=\"utf-8\"></head><body><p>Unit Economics As Recast (€ in thousands) FY2031 H1 H2 Full Year FY2032 H1 H2 Full Year "
                  "Sprocket rentals €1,000 €2,000 €3,000 €1,100 €2,200 €3,300 "
                  "Gizmo returns (5) (6) (11) 7 8 15 "
                  "Sprocket margin 12% 13% 12% 14% 15% 14% "
                  "Too short 1 2 3</p>"
                  "<p>Plain prose 2031 Q1 Q2 with no scale clause 1 2</p></body></html>").encode()

SYNTHETIC_TABLE = ("<html><body><table>"
                   "<tr><td>(in billions)</td><td>2Q31</td><td>3Q31</td><td>4Q31</td><td>% Change</td></tr>"
                   "<tr><td>Widget bookings</td><td>1.5</td><td>2.0</td><td>2.5</td><td>25%</td></tr>"
                   "<tr><td>Basic earnings per share</td><td>0.10</td><td>0.20</td><td>0.30</td><td>50%</td></tr>"
                   "</table>"
                   "<table><tr><td></td><td>Q1 2031</td><td>Q2 2031</td></tr>"
                   "<tr><td>Unscaled thing</td><td>4</td><td>5</td></tr></table></body></html>").encode()


def test_synthetic_text_grid_with_unseen_labels_layout_and_currency():
    document = parse_document(SYNTHETIC_TEXT, "https://example.test/synthetic.htm")
    grids = supplemental_grids(document)
    assert len(grids) == 1                                  # the prose has no scale clause: no grid
    grid = grids[0]
    assert (grid.title, grid.structure, grid.scale, grid.scale_text) == ("As Recast", "recast", Decimal(1000), "€ in thousands")
    assert [normalized(r.label) for r in grid.rows] == ["sprocket rentals", "gizmo returns"]   # no % row, no short row
    (g, row), = rows_labelled(grids, "Sprocket rentals")
    cells = grid_cells(g, row, "0930")
    assert [(c.fiscal_year, c.fiscal_period, c.period_end, c.months, c.value) for c in cells][:3] == [
        ("2031", "H1", date(2031, 3, 31), 6, 1_000_000), ("2031", "H2", date(2031, 9, 30), 6, 2_000_000),
        ("2031", "FY", date(2031, 9, 30), 12, 3_000_000)]
    (g, row), = rows_labelled(grids, "Gizmo returns")
    assert periods(grid_cells(g, row, "0930")) == {"2031-H1": -5000, "2031-H2": -6000, "2031-FY": -11000,
                                                   "2032-H1": 7000, "2032-H2": 8000, "2032-FY": 15000}


def test_synthetic_table_fiscal_labels_scale_and_bounds():
    document = parse_document(SYNTHETIC_TABLE, "https://example.test/synthetic.htm")
    grids = supplemental_grids(document)
    scaled = [g for g in grids if g.scale is not None]
    (grid,) = scaled
    assert [f"{c.year}-{c.label}" for c in grid.columns] == ["2031-Q2", "2031-Q3", "2031-Q4"]   # "% Change" is no period
    assert [r.label for r in grid.rows] == ["Widget bookings"]                                 # no per-share row
    assert periods(grid_cells(grid, grid.rows[0], "1231")) == {"2031-Q2": 1_500_000_000, "2031-Q3": 2_000_000_000,
                                                               "2031-Q4": 2_500_000_000}
    unscaled = [g for g in grids if g.scale is None]
    assert all(grid_cells(g, r, "1231") == [] for g in unscaled for r in g.rows)               # no scale assumed


# --- independence of the code path ---------------------------------------------------------------------------------------

def test_the_code_path_names_no_issuer_line_or_figure():
    path = [ROOT / "discovery" / "supplemental_grid.py", ROOT / "discovery" / "history.py",
            ROOT / "steps" / "registry_backfill.py", ROOT / "steps" / "registry_flow.py"]
    words = ("azure", "microsoft", "msft", "truist", "server products", "products_", "72610", "72,610", "101938",
             "54070", "fiscal year 2025", "2024-fy")
    for file in path:
        text = file.read_text().lower()
        found = [word for word in words if word in text]
        assert not found, f"{file.name} names {found}"
