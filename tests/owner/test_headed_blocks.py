"""Tables printed as blocks with their own period rows (Charles River, Molson Coors), a table of changes dated by its
sentence, a decimal comma, and a metric that returns after quarters without a figure."""
from datetime import date

import pandas as pd
import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.resolve import NONE, ONE, facts_of, resolve_table
from kpi_extractor.owner.sources import TableSource
from tests.owner.test_owner_refresh import SOURCES, _fact, _owner_row, _refresh, _report

URL = "https://www.sec.gov/x.htm"
Q3, YEAR = date(2026, 9, 26), date(2026, 12, 31)


def _growth(rows, code, end=Q3, duration="quarter"):
    title = [["", "RECONCILIATION OF GAAP REVENUE GROWTH", "", "", "", ""]]
    source = TableSource(anchor="RECONCILIATION OF GAAP REVENUE GROWTH", row=r"Non-GAAP revenue growth, organic", unit="percent",
                         column_header=f"^{code} ?Segment")
    return resolve_table(Document(URL, tables={"T1": Table("T1", "SCHEDULE 6", title + rows)}), source, end, duration)


ORGANIC = [["Three Months Ended September 26, 2026", "Total CRL", "", "DSA Segment", "MS Segment", "RMS Segment"],
           ["Revenue growth, reported", "(2.2)%", "", "(0.7)%", "(6.2)%", "(2.8)%"],
           ["Non-GAAP revenue growth, organic (4)", "4.7%", "", "5.9%", "7.4%", "(0.6)%"],
           ["Nine Months Ended September 26, 2026", "Total CRL", "", "DSA Segment", "MS Segment", "RMS Segment"],
           ["Revenue growth, reported", "(1.3)%", "", "(0.6)%", "(2.2)%", "(2.3)%"],
           ["Non-GAAP revenue growth, organic (4)", "1.0%", "", "1.5%", "3.8%", "(2.5)%"]]


def test_a_period_in_the_label_cell_heads_its_block():
    assert [_growth(ORGANIC, code).value for code in ("DSA", "MS", "RMS")] == [5.9, 7.4, -0.6]
    assert _growth(ORGANIC, "DSA", duration="ytd").value == 1.5
    assert _growth(ORGANIC, "DSA", end=date(2025, 9, 27)).status == NONE
    assert _growth(ORGANIC, "CDMO").status == NONE


def test_a_decimal_comma_is_left_to_a_person():
    rows = [[cell.replace(".", ",") if "%" in cell else cell for cell in row] for row in ORGANIC]
    assert _growth(rows, "DSA").status == NONE  # "5,9%" read as 5 before
    assert _growth([ORGANIC[0], ["Non-GAAP revenue growth, organic", "1,204%", "", "1,150%", "2%", "3%"]], "DSA").value == 1150.0


def _volumes(caption, dates, scale=1):
    head = [*dates, "Change"]
    return [["(In millions of hectoliters) (Unaudited)", caption, "", ""],
            ["Americas", *head], ["Financial Volume", f"{13 * scale}.333", "13.738", "(2.9)%"], ["Total Americas Brand Volume", f"{12 * scale}.1", "14.6", "1%"],
            ["EMEA&APAC", *head], ["Financial Volume", f"{5 * scale}.479", "5.649", "(3.0)%"],
            ["Consolidated", *head], ["Financial Volume", f"{18 * scale}.809", "19.385", "(3.0)%"]]


DATES = ["December 31, 2026", "December 31, 2025"]
VOLUMES = Document(URL, tables={
    "T1": Table("T1", "WORLDWIDE AND SEGMENT BRAND AND FINANCIAL VOLUME", _volumes("For the three months ended", DATES)),
    "T2": Table("T2", "WORLDWIDE AND SEGMENT BRAND AND FINANCIAL VOLUME 18", _volumes("For the years ended", DATES, 4))})


def _volume(section, end=YEAR, duration="quarter", document=VOLUMES):
    source = TableSource(anchor="BRAND AND FINANCIAL VOLUME", row="Financial volume", section=section, unit="count", scale=1e6)
    return resolve_table(document, source, end, duration)


@pytest.mark.parametrize("section, quarter, year", [("Americas", 13.333e6, 52.333e6), ("EMEA&APAC", 5.479e6, 20.479e6),
                                                    ("Consolidated", 18.809e6, 72.809e6)])
def test_dates_beside_a_blocks_name_head_its_columns(section, quarter, year):
    assert (_volume(section).value, _volume(section, duration="fy").value) == (quarter, year)


def test_another_quarter_or_an_open_caption_gives_no_figure():
    assert _volume("Americas", end=date(2026, 9, 30)).status == NONE
    both = _volumes("For the three months ended", DATES)
    both[0][3] = "For the years ended"
    document = Document(URL, tables={"T1": Table("T1", "BRAND AND FINANCIAL VOLUME", both)})
    assert _volume("Americas", duration="fy", document=document).status != ONE


DRIVERS = "The following table highlights the drivers of the change in net sales for the {} ended December 31, 2026, compared to December 31, 2025, (in percentages):"


def _mix(context, end=YEAR, duration="fy"):
    rows = [["", "Financial Volume", "Price and Sales Mix", "Currency", "Total"], ["Americas net sales", "(9.2)%", "3.7%", "(0.2)%", "(5.7)%"]]
    source = TableSource(anchor="drivers of the change", row="Americas net sales", column_header="Price and Sales Mix", unit="percent")
    return resolve_table(Document(URL, tables={"T1": Table("T1", context, rows)}), source, end, duration)


def test_a_sentence_of_two_years_dates_a_table_of_changes():
    assert _mix(DRIVERS.format("year")).value == 3.7
    assert _mix(DRIVERS.format("three months"), duration="quarter").value == 3.7
    assert _mix(DRIVERS.format("year"), end=date(2025, 12, 31)).status == NONE  # the change is the later year's
    assert _mix(DRIVERS.format("nine months")).status == NONE


def _returned(last, printed=True):
    rows = [_owner_row("segments", kpi, "2025", period, end, value) for kpi, value in (("alpha", 600.0), ("beta", 400.0))
            for period, end in (("Q3", "2025-09-30"), ("Q4", "2025-12-31"))]
    rows.append(_owner_row("rates", "gamma", last[:4], "Q1", last, 200.0, kind="metric"))
    gamma = {"report": {"kind": "xbrl", "concepts": ["Revenues"], "members": {"StatementBusinessSegmentsAxis": "GammaMember"}}}
    named = (("", 1200.0), ("Alpha", 700.0), ("Beta", 500.0), *((("Gamma", 250.0),) if printed else ()))
    facts = facts_of(pd.DataFrame([_fact(value, "2026-01-01", "2026-03-31", **({"seg": f"fake:{member}Member"} if member else {}))
                                   for member, value in named]))
    sources = {**SOURCES, "lines": {**SOURCES["lines"], "rates.gamma": gamma},
               "groups": {**SOURCES["groups"], "segments": {**SOURCES["groups"]["segments"], "known_members": ["GammaMember"]}}}
    plan = _refresh(values=rows, sources=sources, facts=lambda ref: facts).plan([_report("acc-2026Q1", date(2026, 3, 31))], [])
    return ([row["value"] for row in plan.rows if row["kpi_key"] == "gamma"], [entry for entry in plan.hand if entry.kpi_key == "gamma"])


def test_a_metric_printed_again_after_a_gap_is_read():
    assert _returned("2025-03-31") == ([250.0], [])


def test_a_metric_that_ended_asks_for_nothing():
    assert _returned("2025-03-31", printed=False) == ([], [])
    assert _returned("2023-03-31") == ([], [])  # three years on, the name may mean something else
