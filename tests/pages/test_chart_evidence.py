"""Printed chart labels as `page` evidence; nothing measured ever is; an amount from a share needs a derivation."""
import io
from dataclasses import replace

import pytest
from PIL import Image

from kpi_extractor.evidence import evidence_problem
from kpi_extractor.readers.charts import (AmountFromShare, ChartBreakdown, NotPrintedError, PrintedLabel, Word,
                                          amounts_from_shares, chart_label_evidence, measured_value_evidence, ocr_words,
                                          read_breakdowns)
from tests.pages.pdf_builder import make_pdf, shown_texts
from tests.pages.sources import FIXTURES, source_of
from tests.readers.test_charts import SLIDE

RAW = (FIXTURES / "table.png").read_bytes()
SIZE = Image.open(io.BytesIO(RAW)).size
WORDS = ocr_words(RAW, (0, 0), 2)


def _label(text="58,073", **fields) -> PrintedLabel:
    word = next(w for w in WORDS if w.text == text)
    return PrintedLabel(text, (word.x0, word.y0, word.x1, word.y1), **{"series": "Hamersley mines", "category": "Q3 2026",
                                                                       "header": ("Production",), **fields})


def test_a_printed_label_is_page_evidence_with_value_source_printed_label():
    evidence = chart_label_evidence(source_of("chart.png", RAW), _label(), reader_version="test-1", image_size=SIZE)
    payload = evidence.payload()
    assert evidence_problem(payload) is None and evidence.completeness == "reproducible"
    locator = payload["locator"]
    assert locator["value_source"] == "printed_label" and locator["image"] == "chart.png" and "agreement" not in locator
    assert locator["label"] == {"series": "Hamersley mines", "category": "Q3 2026"} and locator["column_header"] == ["Production"]
    assert payload["reader"] == "chart-label" and [m["name"] for m in payload["models"]] == ["rapidocr"]
    assert payload["printed_text"] == payload["verification"]["reopened_text"] == "58,073"


def test_a_value_measured_from_bars_pixels_or_interpolation_is_never_evidence():
    with pytest.raises(NotPrintedError):
        measured_value_evidence(source_of("chart.png", RAW), value=17.3, method="bar height")
    # An interpolated number offered as a label: nothing is printed there, so there is no record, partial or otherwise.
    interpolated = _label("58,073")
    interpolated = PrintedLabel("17.3%", interpolated.bbox, interpolated.series, interpolated.category, interpolated.header)
    assert chart_label_evidence(source_of("chart.png", RAW), interpolated, reader_version="test-1", image_size=SIZE) is None
    # A box over blank paper, a text that is no number, a box with another number in it.
    blank = PrintedLabel("58,073", (400, 380, 500, 410), "Hamersley mines", "Q3 2026")
    assert chart_label_evidence(source_of("chart.png", RAW), blank, reader_version="test-1", image_size=SIZE) is None
    with pytest.raises(NotPrintedError):
        chart_label_evidence(source_of("chart.png", RAW), PrintedLabel("Hamersley", (0, 0, 5, 5), "s", "c"),
                             reader_version="test-1", image_size=SIZE)
    wrong = PrintedLabel("58,574", _label().bbox, "Hamersley mines", "Q3 2026")
    assert chart_label_evidence(source_of("chart.png", RAW), wrong, reader_version="test-1", image_size=SIZE) is None


def test_a_label_without_its_series_or_category_or_registration_is_partial():
    assert chart_label_evidence(source_of("chart.png", RAW), _label(category=""), reader_version="test-1",
                                image_size=SIZE).completeness == "partial"
    assert chart_label_evidence(source_of("chart.png", RAW, document_ref=None), _label(), reader_version="test-1",
                                image_size=SIZE).completeness == "partial"


def test_a_chart_label_in_a_native_pdf_page_is_page_evidence_in_points():
    pytest.importorskip("pdfplumber")
    texts = [(100, 300, 12, "Technology"), (100, 250, 12, "EUV"), (160, 250, 12, "57%")]
    raw = make_pdf([{"mediabox": [0, 0, 612, 792], "rotate": 90, "texts": shown_texts(90, texts)}])
    from kpi_extractor.documents.pdf_pages import read_pdf_page

    page = read_pdf_page(raw, 1)
    word = next(w for w in page.words if w.text == "57%")
    label = PrintedLabel("57%", word.bbox, "EUV", "Q2 2026", ("Technology",))
    evidence = chart_label_evidence(source_of("deck.pdf", raw), label, reader_version="test-1", pdf_page=page)
    locator = evidence.payload()["locator"]
    assert evidence_problem(evidence.payload()) is None and evidence.completeness == "reproducible"
    assert (locator["page"], locator["space"], locator["origin"], locator["rotation"], locator["value_source"]) == (1, "pdf_points", "bottom_left", 90, "printed_label")
    assert [m for m in evidence.payload().get("models", [])] == []
    assert locator["readers"][0]["family"] == "pdfplumber"
    with pytest.raises(ValueError):
        chart_label_evidence(source_of("deck.pdf", raw), label, reader_version="test-1", pdf_page=page, image_size=SIZE)


def test_a_pies_shares_carry_where_each_is_printed_with_its_series_and_quarter():
    words = [Word(*box[:4], box[4]) for box in SLIDE]
    pies = {(pie.axis, pie.fiscal_period): pie for pie in read_breakdowns(words)}
    pie = pies[("technology", "Q2")]
    label = pie.labels["ArF Dry"]
    assert label.text == "4%" and label.series == "ArFDry" and label.category == "Q22026"
    assert label.header == ("Net system sales breakdown (quarterly)", "Technology")
    # The share's box is the right-hand part of the word that holds the label and the share ("ArFDry4%").
    word = next(w for w in words if w.text == "ArFDry4%")
    assert label.bbox[2] == word.x1 and word.x0 < label.bbox[0] < word.x1
    # The words alone still give the same pies as before: labels are extra, and never part of what pies compare as.
    assert pie == ChartBreakdown(pie.subject, pie.axis, pie.fiscal_year, pie.fiscal_period, dict(pie.shares))


def test_an_amount_from_a_printed_share_gets_no_page_evidence_only_the_inputs_of_a_derivation():
    pie = ChartBreakdown("Net system sales", "technology", "2026", "Q2", {"EUV": 57.0, "ArFi": 29.0})
    share = chart_label_evidence(source_of("chart.png", RAW), _label(), reader_version="test-1", image_size=SIZE)
    total = chart_label_evidence(source_of("chart.png", RAW), _label("58,574"), reader_version="test-1", image_size=SIZE)
    amounts = amounts_from_shares(pie, {"EUV": share}, total)
    assert [(a.name, a.rule, a.inputs, a.evidence) for a in amounts] == [("EUV", "share_of_total", ("share", "total"), None)]
    assert amounts[0].share is share and amounts[0].total is total and isinstance(amounts[0], AmountFromShare)
    assert not hasattr(amounts[0], "locator") and not hasattr(amounts[0], "payload")   # nothing to publish as the amount's own
    # Only a printed label can be the share: a native evidence of another kind is refused.
    with pytest.raises(NotPrintedError):
        amounts_from_shares(pie, {"EUV": replace(total, locator=_ocr_locator())}, None)


def _ocr_locator():
    from kpi_extractor.evidence import PageLocator, PageReader

    return PageLocator(space="image_pixels", page_size={"width": 1, "height": 1}, origin="top_left", bbox=(0, 0, 1, 1),
                       label={"series": "s", "category": "c"}, value_source="ocr", readers=(PageReader("r", "v", "f"),), image="x.png")
