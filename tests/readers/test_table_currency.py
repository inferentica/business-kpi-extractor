"""The currency marker a table cell's evidence carries (readers/table_evidence.py `table_units`, contract v2 section 8.3):
the sign printed on the cell, else the sign printed above it in its column within its block of figures (a financial
table prints "$" on a block's first line only), else the table's own declaration as printed. Never one the reader did
not see: a count or a share under another heading, or a cell printing its own percent, takes none."""
from kpi_extractor.documents.document import parse_document
from kpi_extractor.readers.table_evidence import table_evidence
from tests.readers.test_table_evidence import URL, register

INDENT = 'style="padding-left:18px"'
HTML = f"""<html><body><h2>Revenue</h2><p>(in millions)</p>
<table>
 <tr><td></td><td colspan="2">Three Months Ended Oct 30, 2026</td></tr>
 <tr><td>Net revenue:</td><td></td><td></td></tr>
 <tr><td {INDENT}>Products</td><td>$</td><td>48,925</td></tr>
 <tr><td {INDENT}>Services</td><td></td><td>6,012</td></tr>
 <tr><td>Units shipped (thousands):</td><td></td><td></td></tr>
 <tr><td {INDENT}>Servers</td><td></td><td>1,256</td></tr>
 <tr><td {INDENT}>Gross margin</td><td></td><td>22.5%</td></tr>
</table>
<h2>Europe</h2><p>(in millions of euros)</p>
<table>
 <tr><td></td><td>Q3 2026</td></tr>
 <tr><td>Net sales</td><td>7,516</td></tr>
</table></body></html>"""


def units(table_id: str, label: str) -> str | None:
    raw = HTML.encode()
    document = parse_document(raw, URL)
    table = document.tables[table_id]
    row = next(i for i, cells in enumerate(table.rows) if cells and cells[0] == label)
    col = max(i for i, text in enumerate(table.rows[row]) if any(c.isdigit() for c in text))
    evidence = table_evidence(document, table_id, row, col, register(raw), raw)
    assert evidence.completeness == "reproducible"   # the reopening finds the same units
    return evidence.unit_text


def test_a_column_sign_carries_down_its_block_of_figures():
    assert units("T0", "Products") == "$" and units("T0", "Services") == "$"


def test_a_count_under_another_heading_or_a_printed_percent_takes_no_sign():
    assert units("T0", "Servers") is None and units("T0", "Gross margin") is None


def test_the_tables_declaration_is_the_marker_as_printed():
    assert units("T1", "Net sales") == "euros"


MIXED = f"""<html><body><h2>Selected data</h2>
<table>
 <tr><td>($ in millions, except per share)</td><td>Q3 2026</td></tr>
 <tr><td>Total revenue</td><td>$ 21,436</td></tr>
 <tr><td>Diluted earnings per share</td><td>$ 13.65</td></tr>
 <tr><td>Net interest margin (%)</td><td>2.65</td></tr>
 <tr><td>Efficiency ratio</td><td>64.2%</td></tr>
 <tr><td>Deposit spread (bps)</td><td>215</td></tr>
 <tr><td>Client accounts (in thousands of accounts)</td><td>37,612</td></tr>
 <tr><td>Total client assets (in billions)</td><td>$ 11,590</td></tr>
</table></body></html>"""


def mixed(label: str) -> tuple:
    raw = MIXED.encode()
    document = parse_document(raw, URL)
    table = document.tables["T0"]
    row = next(i for i, cells in enumerate(table.rows) if cells and cells[0] == label)
    evidence = table_evidence(document, "T0", row, len(table.rows[row]) - 1, register(raw), raw)
    assert evidence.completeness == "reproducible"
    return evidence.unit_text, evidence.scale_text, evidence.locator.unit_scope


def test_a_row_of_another_measure_never_takes_the_tables_amount_units():
    """WFC, SCHW and NOW: per-share, percent, basis-point and count rows under a table-wide "$ in millions"."""
    assert mixed("Total revenue") == ("$", "$ in millions", "table")
    assert mixed("Diluted earnings per share") == ("$", None, None)            # $13.65, not $13.65 million
    assert mixed("Net interest margin (%)") == ("%", None, "row")              # the row's own unit
    assert mixed("Efficiency ratio") == (None, None, None)                     # the cell prints its own percent
    assert mixed("Deposit spread (bps)") == ("bps", None, "row")
    assert mixed("Client accounts (in thousands of accounts)") == (None, "in thousands of accounts", "row")
    assert mixed("Total client assets (in billions)") == ("$", "in billions", "row")
