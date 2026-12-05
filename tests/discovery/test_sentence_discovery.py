"""Sentence discovery (P3-15): code reads the printed figure; the period, unit and scale must be in the block; hedged or
growth-only statements are not metrics. Reorganization statements are exact, reopened quotations."""
from datetime import date

from kpi_extractor.discovery.sentences import definition_statements, metric_sentences, quotes_of, reorganization_statements
from kpi_extractor.documents.document import parse_document
from kpi_extractor.sources.documents import SourceDocument

HTML = ("<html><head><meta charset=\"utf-8\"></head><body><p>Highlights from fiscal year 2026 compared with fiscal year 2025 included: "
        "•Microsoft Cloud revenue increased 27% to $214.4 billion. •Azure revenue increased 40%. "
        "•Search revenue grew 5% to approximately $3.1 billion.</p>"
        "<p>During the quarter ended June 30, 2026, we reorganized our brands. Specifically, the Evergreen and Emerging "
        "and MG Asia operating segments were combined into a new segment called “Everyone Everywhere.” This change has "
        "been reflected in all historical periods presented. The Tinder and Hinge operating segments remain unchanged.</p>"
        "<p>•Everyone Everywhere (“E&amp;E”) consists of the world-wide activity of the brands Match® and Pairs™.</p>"
        "</body></html>").encode()


def test_metric_sentence_read_by_code_with_its_period():
    document = parse_document(HTML, "https://example.test/x.htm")
    source = SourceDocument.from_bytes(HTML, company_id="co", cik="1", document="x.htm", document_type="EX-99.1",
                                       url="https://example.test/x.htm", capture="fixture")
    found = metric_sentences(document, "co", lambda e, m: (str(e.year), "Q2"), lambda y: date(int(y), 6, 30), source, HTML)
    assert [(d.label, d.measure, d.readings[0].fiscal_period, d.readings[0].value) for d in found] == \
        [("Microsoft Cloud revenue", "revenue", "FY", 214400000000)]
    assert found[0].readings[0].evidence[0].completeness == "reproducible"


def test_reorganization_and_definition_statements_are_reopened_quotes():
    document = parse_document(HTML, "https://example.test/x.htm")
    statements = reorganization_statements(document)
    assert {s.purpose for s in statements} == {"relationship", "basis", "continuity"}
    assert next(s for s in statements if s.purpose == "relationship").new_name == "Everyone Everywhere"
    quotes = quotes_of(statements, document, "co", "doc_x", HTML)
    assert all(q.reopened for q in quotes) and len({q.ref for q in quotes}) == 3
    assert quotes_of(statements, document, "co", "doc_x", HTML.replace(b"remain", b"stay"))[2].reopened is False
    assert [s.new_name for s in definition_statements(document)] == ["Everyone Everywhere"]
