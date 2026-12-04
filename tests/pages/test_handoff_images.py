"""The six handoff exhibit images (docs/operations/quotiva-docling-handoff.md in the backend repo) and the ASML breakdown slide:
page evidence for their cells, replayed offline from the recorded OCR probe. Runs only when the images and the recorded run
are cached on this machine ($QUOTIVA_SOURCES, the SEC paced cache; the recorded evaluation-43590799656 artifact);
nothing here downloads or commits them."""
import hashlib
import io
import json
from pathlib import Path

import pytest
from PIL import Image

from kpi_extractor.documents.image_pages import agreed_page
from kpi_extractor.documents.page_records import reopen_page
from kpi_extractor.evidence import evidence_problem
from kpi_extractor.readers.charts import chart_label_evidence, ocr_words, read_breakdowns
from kpi_extractor.readers.page_evidence import image_figure_evidence
from tests.pages.sources import source_of
from kpi_extractor.evals.local_paths import docling_artifacts_dir, sources_dir

SOURCES = sources_dir()
PROBE = docling_artifacts_dir() / "evaluation-43590799656" / "ocr-probe.json"
IMAGES = {  # probe id -> (path under SOURCES, sha256 of the bytes the replay was checked against)
    "BBD-003": ("1160330/0001292814-26-004994/bbdpr3q266k_003.jpg", "d43a6e5d295a7290282f7b531a7b82b2c3b94e10a0356f0f594558185b197391"),
    "ASX-image015": ("1122411/0000950103-26-016323/image_015.jpg", "43fff7a1f638032a65759500d803b485400f1752b54d47a2b968fad4eaed7e16"),
    "RIO-results024": ("863064/0000863064-26-000041/ex1prodresults024.jpg", "5987db41b44de1f45b75d676c9727f2b7ffd99d1a66aa2e0532be2fab3566641"),
    "ABEV-007": ("1565025/0001292814-26-005040/abev202610296k_007.jpg", "63ea3b80d4626468945306d50ab98058710e9e8dc228a5ccc71c7a7305074d9d"),
    "F-2026002": ("37996/0000037996-26-000190/exhibit99tooctober282026002.jpg", "6384c13f4655a677b7b654f4e671f667bc352a74a1401f69d5c1b84964e3ef9c"),
    "TSM-presentatione004": ("1046179/0001046179-26-000726/a3q26presentatione004.jpg", "fd8dc18d197d07efd484f019f49c9b2616695de2b7746dddb620bb436e3d4f3e"),
}
ASML = ("937966/0001628280-26-065813/a2026_10x14xpresentation009.jpg", "818c5a31c3cb63fe60989d18901e024b5041db642ec5aeda5e46d224f1b73e92")
# The handoff's fixture cells: exhibit, printed row, printed column, printed cell, approximate centre (x, y), the handoff's
# verdict of the current agreement, and the unit's words as printed.
CELLS = [
    ("BBD-003", "Income Tax / Social Contribution", "3Q25", "(1,574)", (510, 448), "Held", "R$ million"),
    ("BBD-003", "Income Tax / Social Contribution", "3Q26", "(1,734)", (405, 448), "Held", "R$ million"),
    ("BBD-003", "Operating Income", "3Q26", "8,947", (405, 416), "Accepted", "R$ million"),
    ("BBD-003", "Recurring Net Income", "3Q25", "6,205", (510, 480), "Accepted", "R$ million"),
    ("ABEV-007", "BRAZIL BEER", "VOLUME", "+2.1%", (335, 320), "Accepted", None),
    ("ABEV-007", "BRAZIL BEER", "NET REVENUE", "+7.8%", (451, 320), "Accepted", None),
    ("ABEV-007", "BRAZIL BEER", "EBITDA", "+6.9%", (563, 320), "Accepted", None),
    ("ABEV-007", "BRAZIL BEER", "EBITDA MARGIN", "-30 BPS", (681, 320), "Held", None),
    ("RIO-results024", "Hamersley mines", "Q4 2025", "63,972", (576, 255), "Held", "'000 tonnes"),
    ("RIO-results024", "Hamersley mines", "Q3 2026", "58,073", (720, 255), "Accepted", "'000 tonnes"),
    ("RIO-results024", "Rio Tinto iron ore production ('000 tonnes) (a)", "Q4 2025", "80,515", (576, 380), "Accepted", "'000 tonnes"),
    ("RIO-results024", "Rio Tinto iron ore production ('000 tonnes) (a)", "Q3 2026", "74,573", (720, 380), "Accepted", "'000 tonnes"),
    ("ASX-image015", "Operating income excl. PPA", "Q2 / 2026", "21,932,480", (670, 206), "Held", "TWD thousand"),
    ("ASX-image015", "Operating income excl. PPA", "Q3 / 2026", "33,933,592", (738, 206), "Accepted", "TWD thousand"),
    ("ASX-image015", "Operating income", "Q2 / 2026", "21,130,100", (670, 193), "Accepted", "TWD thousand"),
    ("ASX-image015", "Non Op gain/(loss)", "Q3 / 2026", "(431,762)", (738, 219), "Held", "TWD thousand"),
    ("F-2026002", "Ford Blue Segment, EBIT ($M)", "Third Quarter / 2026", "1,392", (535, 388), "Accepted", "$M"),
    ("F-2026002", "Ford Blue Segment, EBIT ($M)", "First Nine Months / 2026", "4,469", (852, 388), "Accepted", "$M"),
    ("F-2026002", "Ford Model e Segment, EBIT ($M)", "Third Quarter / 2026", "(1,058)", (527, 544), "Accepted", "$M"),
    ("F-2026002", "Ford Model e Segment, EBIT ($M)", "First Nine Months / 2026", "(2,754)", (852, 544), "Accepted", "$M"),
    ("TSM-presentatione004", "Net Revenue (US$ billions)", "3Q26", "46.72", (636, 289), "Accepted", "US$ billions"),
    ("TSM-presentatione004", "Net Revenue", "3Q26", "1,494.24", (636, 318), "Accepted", "NT$ billions"),
    ("TSM-presentatione004", "Net Revenue", "2Q26", "1,270.38", (891, 318), "Accepted", "NT$ billions"),
    ("TSM-presentatione004", "Gross Margin", "3Q26", "66.4%", (636, 349), "Accepted", None),
]

pytestmark = pytest.mark.skipif(not PROBE.exists() or not all((SOURCES / path).exists() for path, _ in IMAGES.values()),
                                reason="the handoff images and the recorded OCR run are not cached on this machine")


def _page(image_id):
    """The image's bytes, and its page as the pipeline reads it: DeepSeek's recorded reading checked against RapidOCR's
    recorded 2x words by `agreed_page`."""
    path, digest = IMAGES[image_id]
    raw = (SOURCES / path).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == digest
    probe = next(page for page in json.loads(PROBE.read_text())["pages"] if page["id"] == image_id)
    pages = (probe["deepseek_rich_layout_recognition"] or {}).get("pages") or (probe["deepseek_text_recognition"] or {}).get("pages") or []
    text = "".join(page.get("text") or "" for page in pages)
    words = [tuple(word) for word in probe["rapidocr_x2"]["words"]]
    size = Image.open(io.BytesIO(raw)).size
    html, _kept, single = agreed_page(text, words, size)
    return raw, size, words, html, single


def test_every_cell_the_agreement_accepts_has_evidence_that_reopens_and_every_held_cell_stays_without():
    pages, built, held_kept = {}, [], 0
    for image_id, row, column, printed, centre, verdict, unit in CELLS:
        raw, size, words, html, single = pages.setdefault(image_id, _page(image_id))
        evidence = image_figure_evidence(source_of(IMAGES[image_id][0].rsplit("/", 1)[1], raw), words=words, size=size, figure=printed,
                                         agreed_html=html, single=single, reader_version="test-1", series=row, category=column,
                                         header=(column,), unit_text=unit, near=centre)
        if verdict == "Held":
            # Acceptance is unchanged: a figure the agreement holds (one model alone, or never read alike) gets no record.
            assert evidence is None, (image_id, printed)
            held_kept += 1
            continue
        assert evidence is not None, (image_id, printed)
        payload = evidence.payload()
        assert evidence_problem(payload) is None, (image_id, printed)
        assert payload["locator"]["agreement"]["agreeing"] == 2 and payload["printed_text"] == printed
        if evidence.completeness == "reproducible":
            assert reopen_page(evidence.locator, raw).replace(" ", "") == printed.replace(" ", ""), (image_id, printed)
        built.append((image_id, printed, evidence.completeness))
    assert held_kept == 6 and len(built) == 18
    partial = [(image, printed) for image, printed, state in built if state == "partial"]
    # Only Ambev's cells, whose neighbouring figures the local model runs together in one box ("+6.9% -30BPS"), do not reopen.
    assert {image for image, _ in partial} <= {"ABEV-007"}, partial
    assert len(built) - len(partial) >= 15


def test_the_labels_found_from_the_words_give_the_row_and_period_of_tsmcs_cells():
    raw, size, words, html, single = _page("TSM-presentatione004")
    got = {}
    for _image, row, column, printed, centre, _verdict, unit in [c for c in CELLS if c[0] == "TSM-presentatione004"]:
        evidence = image_figure_evidence(source_of("a3q26presentatione004.jpg", raw), words=words, size=size, figure=printed,
                                         agreed_html=html, single=single, reader_version="test-1", near=centre, unit_text=unit)
        locator = evidence.payload()["locator"]
        got[printed] = (locator["label"]["series"], locator["label"]["category"])
    assert got["66.4%"] == ("Gross Margin", "3Q26") and got["1,270.38"] == ("Net Revenue", "2Q26") and got["1,494.24"] == ("Net Revenue", "3Q26")


@pytest.mark.skipif(not (SOURCES / ASML[0]).exists(), reason="the ASML breakdown slide is not cached")
def test_asmls_breakdown_slide_gives_reopenable_printed_labels_for_each_share_of_each_pie():
    raw = (SOURCES / ASML[0]).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == ASML[1]
    size = Image.open(io.BytesIO(raw)).size
    pies = read_breakdowns(ocr_words(raw))
    assert len(pies) == 5
    states = []
    for pie in pies:
        for name, label in pie.labels.items():
            evidence = chart_label_evidence(source_of("a2026_10x14xpresentation009.jpg", raw), label, reader_version="test-1", image_size=size)
            assert evidence is not None and evidence_problem(evidence.payload()) is None, (pie.axis, pie.fiscal_period, name)
            assert evidence.payload()["locator"]["value_source"] == "printed_label"
            assert evidence.payload()["printed_text"] == f"{int(pie.shares[name])}%"
            states.append(evidence.completeness)
    assert states.count("reproducible") == len(states) == 20
