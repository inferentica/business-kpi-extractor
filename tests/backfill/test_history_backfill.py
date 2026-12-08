"""Multi-period backfill (P3-17/18): slide grids and dated columns give every printed period; one observation per period
across disclosures, earliest disclosure first; different figures are held, never chosen."""
from datetime import date

from kpi_extractor.discovery.history import Disclosed, find_row, grid_readings, merge_disclosures, quarter_end, slide_grids
from kpi_extractor.discovery.model import Reading
from kpi_extractor.documents.document import parse_document

DECK = (b"<html><body><p>As Restated 2026 2025 ($ in millions) Q1 Q2 Q3 Q4 Fiscal Year Q1 Q2 Q3 Q4 Fiscal Year "
        b"Azure $22,384 $24,129 $26,008 $29,417 $101,938 $16,021 $17,337 $18,540 $20,712 $72,610 "
        b"Other $3 $6 $3 $97 $109 $10 $10 $46 $6 $72</p></body></html>")


def test_quarter_end_on_the_company_calendar():
    assert quarter_end(2026, 1, "0630") == date(2025, 9, 30)
    assert quarter_end(2026, 4, "0630") == date(2026, 6, 30)
    assert quarter_end(2026, 2, "1231") == date(2026, 6, 30)


def test_slide_grid_reads_each_years_quarters_and_year():
    document = parse_document(DECK, "u")
    grids = slide_grids(document)
    grid, row = find_row(grids, "Azure", "recast")
    readings = grid_readings(document, grid, row, "0630")
    assert [(r.fiscal_year, r.fiscal_period, r.period_end, r.value) for r in readings][4:6] == \
        [("2026", "FY", "2026-06-30", 101938000000), ("2025", "Q1", "2024-09-30", 16021000000)]
    assert readings[0].evidence[0].payload()["scale_text"] == "$ in millions"


def reading(year, value, when, ref):
    return Reading(year, "FY", f"{year}-06-30", value, (ref,), ({"document_ref": ref},), "recast", when)


def test_earliest_disclosure_first_and_conflicts_held():
    items = [Disclosed(("products", "azure"), "b", reading("2025", 72610, "2026-10-28", "oct")),
             Disclosed(("products", "azure"), "b", reading("2025", 72610, "2026-09-02", "sep")),
             Disclosed(("products", "azure"), "b", reading("2024", 54070, "2026-10-28", "oct")),
             Disclosed(("products", "azure"), "b", reading("2023", 1, "2026-09-02", "sep")),
             Disclosed(("products", "azure"), "b", reading("2023", 2, "2026-10-28", "oct"))]
    merged, held = merge_disclosures(items)
    by = {m.reading.fiscal_year: m.reading for m in merged}
    assert by["2025"].evidence == ("sep", "oct") and by["2025"].disclosed_at == "2026-09-02"
    assert by["2024"].evidence == ("oct",) and by["2024"].disclosed_at == "2026-10-28"
    assert "2023" not in by and held and "2023-FY" in held[0]
