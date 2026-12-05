"""A column whose heading cell is exactly a currency mark or code takes that currency (contract §8.3): Alibaba's results
tables head their columns "RMB" and "US$". SYNTHETIC table."""
from kpi_extractor.documents.document import Table
from kpi_extractor.readers.table_evidence import table_units


def _table(rows):
    return Table(id="T1", index=0, rows=rows, heading="Segment revenue", context="(in millions)")


def test_header_cell_currency_names_the_column():
    table = _table([["", "Three months ended June 30,", ""], ["", "RMB", "US$"], ["China E-commerce Group", "140,072", "19,553"]])
    assert table_units(table, 2, 1)[0] == "RMB"
    assert table_units(table, 2, 2)[0] == "US$"


def test_a_word_heading_names_no_currency():
    table = _table([["", "Revenue", "Margin"], ["China E-commerce Group", "140,072", "35"]])
    assert table_units(table, 1, 1)[0] in (None, "")
