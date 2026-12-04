"""Image-only page figures as `page` evidence: the original pixels, the crop's transform, two OCR families counted once,
and what stays partial."""
import io

import pytest
from PIL import Image

from kpi_extractor.documents import local_ocr
from kpi_extractor.documents.image_pages import Crop, figure_state, to_crop, to_original, whole_page_crop
from kpi_extractor.documents.page_records import agreement_of, reopen_page
from kpi_extractor.evidence import evidence_problem
from kpi_extractor.readers.charts import ocr_words
from kpi_extractor.readers.page_evidence import image_figure_evidence
from tests.pages.sources import FIXTURES, source_of

RAW = (FIXTURES / "table.png").read_bytes()
SIZE = Image.open(io.BytesIO(RAW)).size
# Read as the pipeline reads a page: the whole picture enlarged 2x, boxes back in the original's pixels.
WORDS = [(w.x0, w.y0, w.x1, w.y1, w.text) for w in ocr_words(RAW, (0, 0), 2)]
PAGE = "<div><table><tr><td>Hamersley mines</td><td>58,574</td><td>58,073</td></tr><tr><td>Robe Valley</td><td>(1,574)</td><td>12.5%</td></tr></table></div>"


def _evidence(figure, single=None, html=PAGE, raw=RAW, **fields):
    return image_figure_evidence(source_of("table.png", raw), words=WORDS, size=SIZE, figure=figure, agreed_html=html,
                                 single=single or {}, reader_version="test-1", scale_text="'000 tonnes", **fields)


def test_a_crops_coordinates_convert_back_to_the_original_picture():
    crop = Crop(x=400, y=200, width=600, height=300, scale=2.0)
    # A box at (100, 60)-(180, 100) of the enlarged crop is (450, 230)-(490, 250) in the original.
    assert to_original((100, 60, 180, 100), crop) == (450, 230, 490, 250)
    assert to_crop((450, 230, 490, 250), crop) == (100, 60, 180, 100)
    whole = whole_page_crop((900, 420))
    assert whole.payload() == {"x": 0, "y": 0, "width": 900, "height": 420, "scale": 2}
    assert to_original((10, 20, 30, 40), whole) == (5, 10, 15, 20)
    assert to_crop(to_original((7, 9, 33, 41), crop), crop) == pytest.approx((7, 9, 33, 41))


def test_the_local_models_words_are_in_original_pixels_not_the_enlarged_ones():
    box = next(word for word in WORDS if word[4] == "58,073")
    # Printed at about (660, 175) in the 900 x 420 picture, though it was read at 2x.
    assert box[0] == pytest.approx(660, abs=6) and box[1] == pytest.approx(175, abs=6) and box[2] < SIZE[0]
    again = local_ocr.read_region(RAW, (655, 170, 755, 208))
    assert [word[4] for word in again] == ["58,073"] and again[0][0] == pytest.approx(box[0], abs=6)


def test_a_figure_both_models_read_is_reproducible_page_evidence_that_reopens_in_the_original_image():
    evidence = _evidence("58,073", series="Hamersley mines", category="Q3 2026", header=("Q3 2026",))
    payload = evidence.payload()
    assert evidence_problem(payload) is None and evidence.completeness == "reproducible"
    locator = payload["locator"]
    assert locator["image"] == "table.png" and "page" not in locator
    assert (locator["space"], locator["origin"], locator["rotation"], locator["value_source"]) == ("image_pixels", "top_left", 0, "ocr")
    assert locator["page_size"] == {"width": 900, "height": 420}
    assert locator["crop"] == {"x": 0, "y": 0, "width": 900, "height": 420, "scale": 2}
    x0, y0, x1, y1 = locator["bbox"]
    assert 640 < x0 < 680 and 160 < y0 < 190 and 730 < x1 < 770 and 195 < y1 < 215
    # Families, not invocations: DeepSeek and RapidOCR, each once.
    assert locator["agreement"] == {"families": ["deepseek-ocr", "rapidocr"], "agreeing": 2}
    assert [reader["family"] for reader in locator["readers"]] == ["deepseek-ocr", "rapidocr"]
    models = {model["name"]: model["revision"] for model in payload["models"]}
    assert models["deepseek-ocr"] == "api-unversioned"
    version, hashes = local_ocr.versions()
    assert models["rapidocr"].startswith(version) and all(digest in models["rapidocr"] for digest in hashes.values()) and len(hashes) == 3
    assert payload["printed_text"] == "58,073" and payload["verification"]["reopened_text"] == "58,073"
    assert reopen_page(evidence.locator, RAW) == "58,073"


def test_two_runs_of_one_ocr_family_are_one_reading():
    assert agreement_of(["rapidocr", "rapidocr"]) == {"families": ["rapidocr"], "agreeing": 1}
    assert agreement_of(["deepseek-ocr", "rapidocr", "rapidocr"]) == {"families": ["deepseek-ocr", "rapidocr"], "agreeing": 2}


def test_a_figure_only_the_local_model_read_is_one_family_and_partial():
    local_only = "<p>58,073</p>"
    evidence = _evidence("58,073", single={"58073": "RapidOCR"}, html=local_only, series="Hamersley mines", category="Q3 2026")
    payload = evidence.payload()
    assert evidence.completeness == "partial" and evidence_problem(payload) is None
    assert payload["locator"]["agreement"] == {"families": ["rapidocr"], "agreeing": 1}
    assert [model["name"] for model in payload["models"]] == ["rapidocr"] and "verification" not in payload


def test_acceptance_is_never_widened_a_deepseek_only_figure_or_one_off_the_page_has_no_evidence():
    assert _evidence("58,073", single={"58073": "DeepSeek"}) is None           # held: DeepSeek alone, and it gave no box
    assert _evidence("99,999") is None                                         # not on the page's agreed reading
    assert _evidence("58,074", html=PAGE.replace("58,073", "58,074")) is None  # on the page, but the picture prints 58,073
    assert figure_state("58,073", PAGE, {}) == "both" and figure_state("58,073", PAGE, {"58073": "RapidOCR"}) == "local"
    assert figure_state("58,073", PAGE, {"58073": "DeepSeek"}) is None


def test_the_same_figure_printed_twice_is_located_only_with_a_point_to_choose_by():
    words = [*WORDS, (660, 380, 748, 400, "58,073")]
    both = dict(words=words, size=SIZE, figure="58,073", agreed_html=PAGE, single={}, reader_version="test-1")
    assert image_figure_evidence(source_of("table.png", RAW), **both) is None
    picked = image_figure_evidence(source_of("table.png", RAW), near=(700, 189), **both)
    assert picked is not None and picked.payload()["locator"]["bbox"][1] < 200


def test_a_figure_that_does_not_reopen_in_the_registered_bytes_is_partial():
    blank = io.BytesIO()
    Image.new("RGB", SIZE, "white").save(blank, "PNG")
    evidence = _evidence("58,073", raw=blank.getvalue(), series="Hamersley mines", category="Q3 2026")
    assert evidence.completeness == "partial" and evidence_problem(evidence.payload()) is None


def test_an_ocr_figure_without_its_metric_period_or_unit_in_context_is_partial():
    kwargs = dict(series="Robe Valley", category="Q3 2026")
    assert image_figure_evidence(source_of("table.png", RAW), words=WORDS, size=SIZE, figure="(1,574)", agreed_html=PAGE, single={},
                                 reader_version="test-1", **kwargs).completeness == "partial"          # no unit anywhere
    with_unit = image_figure_evidence(source_of("table.png", RAW), words=WORDS, size=SIZE, figure="12.5%", agreed_html=PAGE, single={},
                                      reader_version="test-1", **kwargs)
    assert with_unit.completeness == "reproducible"                                                      # "%" is its unit
    no_series = _evidence("58,073", series="", category="Q3 2026")
    assert no_series.completeness == "partial"
    no_period = _evidence("58,073", series="Hamersley mines", category="", header=())
    assert no_period.completeness == "partial"
    unregistered = image_figure_evidence(source_of("table.png", RAW, document_ref=None), words=WORDS, size=SIZE, figure="58,073",
                                         agreed_html=PAGE, single={}, reader_version="test-1", series="Hamersley mines",
                                         category="Q3 2026", scale_text="'000 tonnes")
    assert unregistered.completeness == "partial"


def test_the_row_and_column_labels_come_from_the_words_around_the_figure_when_none_are_given():
    evidence = _evidence("(1,574)")
    locator = evidence.payload()["locator"]
    assert locator["label"] == {"series": "Robe Valley", "category": "Q3 2025"} and locator["column_header"] == ["Q3 2025"]
    assert evidence.completeness == "reproducible"
