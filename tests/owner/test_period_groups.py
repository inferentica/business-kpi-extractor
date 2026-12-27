"""Synchrony's average balance tables (release and 10-K), its 10-K platform tables, and Teledyne's yearly 10-K sentences."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table, TextBlock
from kpi_extractor.owner.resolve import NONE, ONE, resolve_table
from kpi_extractor.owner.sources import TableSource, TextSource, text_rule_hash
from kpi_extractor.owner.text_source import read_text

NOW, BEFORE, YEAR, LAST = date(2026, 9, 30), date(2026, 6, 30), date(2025, 12, 31), date(2024, 12, 31)
BALANCE, INTEREST, YIELD = r"Average ?Balance$", r"Interest ?Income ?/ ?Expense", r"Average ?Yield ?/ ?Rate"
RELEASE = [["", "AVERAGE BALANCES", *[""] * 5], ["", "Quarter Ended", *[""] * 5],
           ["", "Sep 30, 2026", "", "", "Jun 30, 2026", "", ""],
           ["", "", "Interest", "Average", "", "Interest", "Average"],
           ["", "Average", "Income/", "Yield/", "Average", "Income/", "Yield/"],
           ["", "Balance", "Expense", "Rate(1)", "Balance", "Expense", "Rate(1)"],
           ["Assets", *[""] * 6],
           ["Credit cards", "94,337", "5,305", "22.31%", "92,690", "5,092", "22.03%"]]
ANNUAL = [["", "2025", "", "", "2024", "", ""],
          ["Years ended December 31($ in millions)", "AverageBalance", "InterestIncome /Expense", "AverageYield /Rate(1)",
           "AverageBalance", "InterestIncome/Expense", "AverageYield /Rate(1)"],
          ["Credit cards", "92,566", "20,683", "22.34%", "93,907", "20,554", "21.89%"]]
PLATFORM = [["Years ended December 31 ($ in millions)", "2025", "2024"], ["Credit cards", "$42,347", "$44,509"]]


def read(rows, header=None, end=NOW, duration="quarter", unit="amount", **change):
    document = Document("https://www.sec.gov/x.htm", tables={"T1": Table("T1", "AVERAGE BALANCES", rows)})
    source = TableSource(anchor="AVERAGE BALANCES", row="Credit cards", unit=unit, column_header=header,
                         scale=1e6 if unit == "amount" else 1.0, **change)
    return resolve_table(document, source, end, duration)


def test_each_column_under_a_merged_date_is_read_by_its_header():
    assert read(RELEASE, INTEREST).value == 5305e6 and read(RELEASE, INTEREST, BEFORE).value == 5092e6
    assert read(RELEASE, YIELD, unit="percent").value == 22.31 and read(RELEASE, YIELD, BEFORE, unit="percent").value == 22.03
    assert read(RELEASE, BALANCE).value == 94337e6  # under its own date, as before


def test_a_period_the_table_does_not_print_reads_nothing():
    assert read(RELEASE, INTEREST, date(2025, 9, 30)).status == NONE
    assert read(RELEASE, YIELD, date(2025, 9, 30), unit="percent").status == NONE
    assert read(RELEASE, INTEREST, duration="ytd").status == NONE
    assert read(ANNUAL, INTEREST, YEAR).status == NONE and read(PLATFORM, None, YEAR).status == NONE  # the year is no quarter


def test_two_spans_in_one_table_are_told_apart_by_the_caption_over_each():
    rows = [["", "Three Months Ended", "", "Nine Months Ended", ""], ["", "Sep 30, 2026", "", "Sep 30, 2026", ""],
            ["", "Balance", "Interest", "Balance", "Interest"], ["Credit cards", "10", "1", "10", "3"]]
    assert read(rows, "Interest").value == 1e6 and read(rows, "Interest", duration="ytd").value == 3e6


def test_a_period_cell_may_carry_its_own_span():
    rows = [["", "Nine Months Ended Sep 30, 2026", "", "Nine Months Ended Sep 30, 2025", ""], *[["", *row[1:3], *row[4:6]] for row in RELEASE[3:6]],
            ["Credit cards", "93,443", "15,549", "92,287", "15,386"]]
    assert read(rows, INTEREST, duration="ytd").value == 15549e6 and read(rows, INTEREST).status == NONE


@pytest.mark.parametrize("header, unit, now, ago", [(INTEREST, "amount", 20683e6, 20554e6), (BALANCE, "amount", 92566e6, 93907e6),
                                                    (YIELD, "percent", 22.34, 21.89)])
def test_a_year_caption_in_the_label_column_dates_the_groups(header, unit, now, ago):
    assert read(ANNUAL, header, YEAR, "fy", unit).value == now and read(ANNUAL, header, LAST, "fy", unit).value == ago


def test_a_year_caption_in_the_label_column_dates_plain_year_columns():
    assert read(PLATFORM, None, YEAR, "fy").value == 42347e6 and read(PLATFORM, None, LAST, "fy").value == 44509e6
    spaced = [[row[0], "", *row[1:]] for row in PLATFORM]
    assert read(spaced, None, YEAR, "fy").value == 42347e6


def test_a_caption_row_over_the_figures_leaves_the_table_to_its_own_reader():
    rows = [*PLATFORM, ["Quarter Ended December 31", "", ""], ["Credit cards", "$10", "$9"]]
    found = read(rows, None, YEAR, "fy")
    assert found.value == 42347e6 and read(rows, None, YEAR).value != 42347e6


def test_groups_that_differ_or_a_header_naming_two_columns_read_nothing():
    uneven = [["", "Quarter Ended", "", "", ""], ["", "Sep 30, 2026", "", "Sep 30, 2025", ""],
              ["", "Balance", "", "Balance", "Interest"], ["Credit cards", "10", "", "9", "1"]]
    assert read(uneven, "Interest").status == NONE
    assert read(RELEASE, "Interest|Yield").status == NONE
    assert read([["Years ended", "2025", "2024"], PLATFORM[1]], None, YEAR, "fy").status == NONE  # no month and day


# --- sentences ------------------------------------------------------------------------------------------------------

SALES = ("In 2025, approximately 81% of our U.S. Government prime contracts and subcontracts were fixed-price type contracts. "
         "For 2025, 2024 and 2023, approximately 46%, 50%, and 49% of net sales in the Engineered Systems segment was derived "
         "from fixed-price contracts.")
PROVENANCE = {"by": "test", "at": "2026-12-25", "quote": SALES[:40]}


def sentence(phrase, period=("2025", "FY"), **change):
    source = TextSource(document="report", phrase=phrase, unit_words=["%"], unit="percent", provenance=PROVENANCE, **change)
    return read_text(Document("https://www.sec.gov/x.htm", blocks={"B1": TextBlock("B1", SALES)}), source, period).found


def test_a_phrase_may_name_the_fiscal_year_read():
    government = sentence(["in", "{fy}", "approximately"], sentence=r"of our U\.S\.$")
    assert (government.status, government.value, government.locator["anchor"]) == (ONE, 81.0, "in 2025 approximately")
    assert sentence(["for", "{fy}"], number=2, sentence="Engineered Systems segment").value == 46.0


def test_another_year_or_no_year_reads_nothing():
    assert sentence(["in", "{fy}", "approximately"], ("2024", "FY")).status == NONE
    assert sentence(["in", "{fy}", "approximately"], None).status == NONE


def test_a_period_guard_of_the_year_alone_works_for_a_fiscal_year():
    assert sentence(["for", "{fy}"], number=2, period_words=["{fy}"]).value == 46.0
    assert sentence(["for", "{fy}"], number=2, period_words=["{quarter} quarter"]).status == NONE


def test_a_phrase_needs_a_word_and_older_rules_keep_their_hash():
    with pytest.raises(ValueError):
        TextSource(phrase=["{fy}", "{fy}"], provenance=PROVENANCE)
    with pytest.raises(ValueError):
        TextSource(phrase=["in", "2025"], provenance=PROVENANCE)
    plain = TextSource(document="report", phrase=["turnover", "was", "approximately"], unit_words=["%"], unit="percent",
                       provenance=PROVENANCE)
    assert text_rule_hash(plain) == "9b2da397768b6ee896921909ff8e05c695722bb18903dad3934baa01649ec4dd"  # as before "{fy}"


def _segment_table(rows, row="Adjusted Net Revenue", column="PA Consulting", end=date(2025, 12, 26), duration="quarter"):
    source = TableSource(anchor="Segment Information", row=row, scale=1000.0, column_header=column)
    document = Document("https://www.sec.gov/x.htm", tables={"T1": Table("T1", "Segment Information", rows)})
    return resolve_table(document, source, end, duration)


# Jacobs' first quarter fiscal 2026 release: one date over every segment.
ONE_DATE = [["", "For the Three Months Ended", "", ""], ["", "December 26, 2025", "", ""],
            ["Unaudited", "Infrastructure & Advanced Facilities", "PA Consulting", "Total"],
            ["Adjusted Net Revenue", "$1,898,195", "$354,433", "$2,252,628"]]
# Its fourth quarter release, whose date row has a label of its own.
YEAR_END = [["", "For the Three Months Ended", "", "", "For the Year Ended", "", ""],
            ["Quarterly data unaudited", "October 2, 2026", "", "", "October 2, 2026", "", ""],
            ["", "Infrastructure & Advanced Facilities", "PA Consulting", "Total",
             "Infrastructure & Advanced Facilities", "PA Consulting", "Total"],
            ["Adjusted Net Revenue", "$2,229,943", "$364,878", "$2,594,821", "$8,184,573", "$1,407,394", "$9,591,967"]]


def test_one_date_over_a_table_is_every_columns():
    assert _segment_table(ONE_DATE).value == 354_433_000
    assert _segment_table(ONE_DATE, column="Infrastructure").value == 1_898_195_000
    assert _segment_table(ONE_DATE, end=date(2024, 12, 27)).status == NONE
    assert _segment_table(ONE_DATE, duration="fy").status == NONE


def test_a_table_with_a_second_heading_or_a_year_among_its_columns_is_not_of_one_date():
    second = [["", "For the Three Months Ended", "", "Change"], *ONE_DATE[1:]]
    assert _segment_table(second).status == NONE
    ago = [*ONE_DATE[:2], ["", "Infrastructure & Advanced Facilities", "PA Consulting 2024", "Total"], ONE_DATE[3]]
    assert _segment_table(ago).status == NONE
    assert _segment_table([ONE_DATE[1], *ONE_DATE[2:]]).status == NONE  # no duration names the date's span


def test_a_date_row_labelled_quarterly_data_unaudited_is_header():
    end = date(2026, 10, 2)
    assert _segment_table(YEAR_END, end=end).value == 364_878_000
    assert _segment_table(YEAR_END, end=end, duration="fy").value == 1_407_394_000
    assert _segment_table(YEAR_END, column="Infrastructure", end=end).value == 2_229_943_000
    assert _segment_table(YEAR_END, column="Infrastructure", end=end, duration="fy").value == 8_184_573_000
