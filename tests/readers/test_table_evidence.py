"""HTML table evidence: a cell located by table, row and column as drawn, and reopened in the document's bytes."""
from dataclasses import replace

import pytest

from kpi_extractor.documents.document import parse_document
from kpi_extractor.evidence import evidence_problem
from kpi_extractor.readers.table_evidence import reopen_table, table_evidence
from kpi_extractor.sources.documents import SourceDocument

URL = "https://example.test/ex99.htm"
INDENT = 'style="padding-left:18px"'

SEGMENTS = f"""<html><body>
<h2>Selected Results</h2><p>Unrelated text.</p>
<h2>Segment Information</h2>
<p>(in millions)</p>
<table>
 <tr><td></td><td colspan="4">Three Months Ended</td></tr>
 <tr><td></td><td colspan="2">Jun 27, 2026</td><td colspan="2">Jun 28, 2025</td></tr>
 <tr><td>Net sales:</td><td></td><td></td><td></td><td></td></tr>
 <tr><td {INDENT}>Americas</td><td>$</td><td>41,000</td><td>$</td><td>39,500</td></tr>
 <tr><td {INDENT}>Europe</td><td>$</td><td>10,240</td><td>$</td><td>9,900</td></tr>
 <tr><td>Operating income:</td><td></td><td></td><td></td><td></td></tr>
 <tr><td {INDENT}>Americas</td><td>$</td><td>21,701</td><td>$</td><td>20,000</td></tr>
 <tr><td {INDENT}>Europe</td><td>$</td><td>(1,234</td><td>)</td><td>3,100</td></tr>
 <tr><td>Total</td><td>$</td><td>29,000</td><td>$</td><td>28,000</td></tr>
</table></body></html>"""


def register(raw: bytes) -> SourceDocument:
    return SourceDocument.from_bytes(raw, company_id="co_test", cik="1", accession="0000000001-26-000001", document="ex99.htm",
                                     document_type="EX-99.1", form="8-K", url=URL, capture="fixture",
                                     disclosed_at="2026-07-30", disclosed_precision="date", disclosed_basis="filing_date")


def cell(html: str, row_label: str, col: int, nth: int = 0, table: str = "T0"):
    """(evidence, raw bytes, document) for the nth row of that label in a column."""
    raw = html.encode()
    document = parse_document(raw, URL)
    rows = [i for i, r in enumerate(document.tables[table].rows) if r and r[0] == row_label]
    return table_evidence(document, table, rows[nth], col, register(raw), raw), raw, document


def test_a_cell_is_located_by_its_sections_and_every_header_level_and_reopens():
    evidence, raw, _ = cell(SEGMENTS, "Europe", 1)
    loc = evidence.locator
    assert loc.cell_text == "$10,240" and evidence.printed_text == "$10,240"
    assert (loc.table, loc.table_index, loc.heading) == ("T0", 0, "Segment Information")
    assert loc.section == ("Net sales:",) and loc.row_label == "Europe"
    assert loc.column_header == ("Three Months Ended", "Jun 27, 2026")
    assert (loc.unit_scope, evidence.scale_text, evidence.unit_text) == ("table", "in millions", "$")
    assert evidence.completeness == "reproducible" and evidence.verification.reopened_text == "$10,240"
    assert evidence_problem(evidence.payload()) is None


def test_a_repeated_row_label_is_told_apart_by_its_section():
    net, _, _ = cell(SEGMENTS, "Americas", 1, nth=0)
    income, raw, _ = cell(SEGMENTS, "Americas", 1, nth=1)
    assert (net.printed_text, income.printed_text) == ("$41,000", "$21,701")
    assert income.locator.section == ("Operating income:",)
    # the same label and column under the other section is another cell: reopening it with the wrong section finds nothing
    assert reopen_table(replace(income.locator, section=("Net sales:",)), raw, URL, unit_text="$", scale_text="in millions") is None
    assert reopen_table(replace(income.locator, section=()), raw, URL, unit_text="$", scale_text="in millions") is None


def test_a_comparative_column_has_its_own_header_and_a_wrong_year_is_not_found():
    current, raw, _ = cell(SEGMENTS, "Europe", 1)
    prior, _, _ = cell(SEGMENTS, "Europe", 2)
    assert prior.locator.column_header == ("Three Months Ended", "Jun 28, 2025") and prior.printed_text == "$9,900"
    units = {"unit_text": "$", "scale_text": "in millions"}
    assert reopen_table(prior.locator, raw, URL, **units) == "$9,900"
    # the prior-year header over the current-year column, and the other way round
    assert reopen_table(replace(current.locator, column_header=prior.locator.column_header), raw, URL, **units) is None
    assert reopen_table(replace(prior.locator, column_index=1), raw, URL, **units) is None
    wrong_year = replace(current.locator, column_header=("Three Months Ended", "Jun 27, 2025"))
    assert reopen_table(wrong_year, raw, URL, **units) is None


def test_an_incorrect_comparative_period_in_the_document_is_caught():
    evidence, raw, _ = cell(SEGMENTS, "Europe", 1)
    swapped = SEGMENTS.replace("Jun 27, 2026", "@@").replace("Jun 28, 2025", "Jun 27, 2026").replace("@@", "Jun 28, 2025")
    assert reopen_table(evidence.locator, swapped.encode(), URL, unit_text="$", scale_text="in millions") is None
    # the registered bytes are not the swapped ones, so a record built on them would be partial
    other = register(raw)
    assert not other.matches(swapped.encode())


def test_a_wrong_unit_declaration_in_the_document_is_caught():
    evidence, raw, _ = cell(SEGMENTS, "Europe", 1)
    units = {"unit_text": "$", "scale_text": "in millions"}
    assert reopen_table(evidence.locator, raw, URL, **units) == "$10,240"
    thousands = SEGMENTS.replace("(in millions)", "(in thousands)").encode()
    assert reopen_table(evidence.locator, thousands, URL, **units) is None
    assert reopen_table(evidence.locator, raw, URL, unit_text="$", scale_text="in thousands") is None
    assert reopen_table(evidence.locator, raw, URL) is None  # a declaration the evidence does not state
    assert reopen_table(replace(evidence.locator, unit_scope="column"), raw, URL, **units) is None


def test_the_nearest_heading_must_match_and_a_moved_table_is_not_found():
    evidence, raw, _ = cell(SEGMENTS, "Europe", 1)
    units = {"unit_text": "$", "scale_text": "in millions"}
    assert reopen_table(replace(evidence.locator, heading="Selected Results"), raw, URL, **units) is None
    renamed = SEGMENTS.replace("Segment Information", "Geographic Information").encode()
    assert reopen_table(evidence.locator, renamed, URL, **units) is None
    shifted = SEGMENTS.replace("<table>", "<table><tr><td>Note</td><td>5</td></tr>", 1).encode()
    assert reopen_table(evidence.locator, shifted, URL, **units) is None  # the row moved: not the locator's row


def test_a_negative_figure_is_kept_as_printed():
    evidence, raw, _ = cell(SEGMENTS, "Europe", 1, nth=1)
    assert evidence.printed_text == "$(1,234)"
    assert evidence.completeness == "reproducible"


def test_other_bytes_or_none_make_the_record_partial():
    _, raw, document = cell(SEGMENTS, "Europe", 1)
    source = register(raw)
    other = SEGMENTS.replace("10,240", "10,241").encode()
    assert table_evidence(document, "T0", 4, 1, source, other).completeness == "partial"
    assert table_evidence(document, "T0", 4, 1, source, None).completeness == "partial"
    assert table_evidence(document, "T0", 4, 1, None, raw).completeness == "partial"
    with pytest.raises(ValueError):
        table_evidence(document, "T0", 4, 9, source, raw)


SPANS = """<html><body><h3>Revenue by Region</h3>
<table>
 <tr><th rowspan="2">Region</th><th colspan="2">2026</th><th colspan="2">2025</th></tr>
 <tr><th>Q2</th><th>Q1</th><th>Q2</th><th>Q1</th></tr>
 <tr><td rowspan="2">Americas</td><td>110</td><td>100</td><td>90</td><td>80</td></tr>
 <tr><td>120</td><td>115</td><td>95</td><td>85</td></tr>
 <tr><td>Europe</td><td>50</td><td>45</td><td>40</td><td>35</td></tr>
</table></body></html>"""


def test_rowspan_and_colspan_headers_resolve_to_the_columns_they_cover():
    raw = SPANS.encode()
    document = parse_document(raw, URL)
    below = table_evidence(document, "T0", 3, 0, register(raw), raw)  # the readers' grid puts it a column left of where it is drawn
    assert below.printed_text == "120" and below.locator.column_header == ("2026", "Q2") and below.locator.row_label == "Americas"
    assert below.completeness == "reproducible"
    evidence = table_evidence(document, "T0", 2, 3, register(raw), raw)
    assert evidence.printed_text == "90" and evidence.locator.column_header == ("2025", "Q2")
    assert evidence.locator.row_label == "Americas" and evidence.locator.spans == {"row": 1, "col": 1}
    assert evidence.completeness == "reproducible" and evidence_problem(evidence.payload()) is None
    assert table_evidence(document, "T0", 2, 0, register(raw), raw).locator.spans == {"row": 2, "col": 1}
    europe = table_evidence(document, "T0", 4, 2, register(raw), raw)
    assert europe.locator.column_header == ("2026", "Q1") and europe.printed_text == "45"


def test_a_table_with_no_header_over_its_columns_is_partial():
    html = "<html><body><table><tr><td>Americas</td><td>110</td></tr><tr><td>Europe</td><td>50</td></tr></table></body></html>"
    raw = html.encode()
    document = parse_document(raw, URL)
    evidence = table_evidence(document, "T0", 1, 1, register(raw), raw)
    assert evidence.locator.column_header == () and evidence.completeness == "partial"


def test_a_row_label_scale_is_a_row_declaration():
    html = """<html><body><h4>Operating Metrics</h4><table>
      <tr><td></td><td>Q2 2026</td><td>Q2 2025</td></tr>
      <tr><td>Paid members (in millions)</td><td>12.5</td><td>11.0</td></tr>
      <tr><td>Revenue</td><td>1,000</td><td>900</td></tr></table></body></html>"""
    raw = html.encode()
    document = parse_document(raw, URL)
    evidence = table_evidence(document, "T0", 1, 1, register(raw), raw)
    assert (evidence.locator.unit_scope, evidence.scale_text) == ("row", "in millions")
    assert evidence.completeness == "reproducible"
    assert table_evidence(document, "T0", 2, 1, register(raw), raw).locator.unit_scope is None
