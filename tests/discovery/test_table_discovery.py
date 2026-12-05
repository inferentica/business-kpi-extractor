"""HTML table discovery (P3-14): breakdown blocks closed by an additive total, known groups by section and label, new
rows with reopenable cell evidence, operating statistics kept unsupported, statements and reconciliations left."""

from kpi_extractor.discovery.model import Known
from kpi_extractor.discovery.tables import TableDiscovery, blocks, column_periods
from kpi_extractor.documents.document import parse_document
from kpi_extractor.sources.documents import SourceDocument

HTML = b"""<html><body>
<p>The following table presents revenue by segment:</p>
<table>
<tr><td></td><td colspan="2">Three Months Ended June 30,</td></tr>
<tr><td></td><td>2026</td><td>2025</td></tr>
<tr><td>(In thousands)</td><td></td><td></td></tr>
<tr><td>Revenue:</td><td></td><td></td></tr>
<tr><td>Tinder</td><td>$469,413</td><td>$476,701</td></tr>
<tr><td>Everyone Everywhere</td><td>181,981</td><td>220,504</td></tr>
<tr><td>Total</td><td>$651,394</td><td>$697,205</td></tr>
<tr><td>Payers:</td><td></td><td></td></tr>
<tr><td>Tinder</td><td>8,518</td><td>8,970</td></tr>
<tr><td>Everyone Everywhere</td><td>2,683</td><td>3,376</td></tr>
<tr><td>Total</td><td>11,201</td><td>12,346</td></tr>
</table>
<p>Costs:</p>
<table>
<tr><td></td><td>Three Months Ended June 30, 2026</td></tr>
<tr><td>Cost of revenue</td><td>$10</td></tr><tr><td>Selling</td><td>5</td></tr>
<tr><td>Total costs and expenses</td><td>$15</td></tr>
</table>
<table>
<tr><td>(In millions)</td><td></td><td></td><td></td></tr>
<tr><td>Year Ended June 30,</td><td>2026</td><td>2025</td><td>2024</td></tr>
<tr><td>Azure</td><td>$101,938</td><td>$72,610</td><td>$54,070</td></tr>
</table></body></html>"""


def fiscal(end, months):
    return str(end.year), "FY" if months == 12 else f"Q{(end.month - 1) // 3 + 1}"


def test_column_periods_read_spanning_and_stub_headings():
    document = parse_document(HTML, "https://example.test/doc.htm")
    first, _, annual = document.tables.values()
    assert [(c.end.isoformat(), c.months) for c in column_periods(first)] == [("2026-06-30", 3), ("2025-06-30", 3)]
    assert [c.end.year for c in column_periods(annual)] == [2026, 2025, 2024]


def test_new_row_of_a_known_group_and_unsupported_operating_statistics():
    document = parse_document(HTML, "https://example.test/doc.htm")
    source = SourceDocument.from_bytes(HTML, company_id="co", cik="1", document="doc.htm", document_type="10-Q",
                                       url="https://example.test/doc.htm", capture="fixture", accession="0000000001-26-000001")
    known = Known.from_sources({"segments.seg_tinder": {"report": {"kind": "xbrl", "concepts": ["Revenues"],
                                                                   "members": {"StatementBusinessSegmentsAxis": "TinderMember"}}}},
                               {"segments.seg_tinder": "Tinder"}, {"segments": {"section": "Revenue:"}})
    found, carried = TableDiscovery("co", known, fiscal, source, HTML, (source.payload(),),
                                    {("segments", "seg_tinder"): 469413000}).discover(document)
    new = {(d.group_key, d.label): d for d in found if d.kind == "new_table_metric"}
    ee = new[("segments", "Everyone Everywhere")]
    assert ee.status == "open" and [(r.fiscal_year, r.value, r.role) for r in ee.readings] == \
        [("2026", 181981000, "current"), ("2025", 220504000, "comparative")]
    assert ee.readings[0].evidence[0].completeness == "reproducible"
    assert {d.label for (g, _), d in new.items() if g == "table:payers~total"} == {"Tinder", "Everyone Everywhere", "Total"}
    assert all(d.status == "unsupported" for (g, _), d in new.items() if g == "table:payers~total")
    assert [r.value for r in carried[("segments", "seg_tinder")]] == [469413000, 476701000]
    assert not any("Cost" in d.label or "Selling" in d.label for d in found)          # a statement's costs: no candidates


def test_a_block_of_another_groups_figures_is_not_that_group():
    document = parse_document(HTML, "u")
    known = Known.from_sources({"segments.seg_tinder": {"report": {"kind": "xbrl", "concepts": ["Revenues"],
                                                                   "members": {"StatementBusinessSegmentsAxis": "TinderMember"}}}},
                               {"segments.seg_tinder": "Tinder"})
    found, carried = TableDiscovery("co", known, fiscal, known_values={("segments", "seg_tinder"): 1}).discover(document)
    assert not carried and not any(d.group_key == "segments" for d in found)
    assert blocks(next(iter(document.tables.values())))[0].current.end.year == 2026
