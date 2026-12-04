"""Page evidence for native PDF text layers and image-only pages (contract v2, `page` locator).

The values themselves are found by the existing readers (a table reader's cell, `documents/image_pages.py`'s two-model
agreement); this reader records WHERE a value was read so the place reopens in the original bytes:

- a native PDF value: the page, its stored size, rotation and the word's box in PDF points (`documents/pdf_pages.py`
  states the space and origin), `value_source = text_layer`, family pdfplumber;
- an image-only page's figure: the original image's name and pixel size, the box of the figure in original pixels
  (the local model's own box, or its share of a line's box), the crop the reading used (`whole_page_crop`: the page
  enlarged 2x), `value_source = ocr`, families deepseek-ocr and rapidocr counted once each.

Code reads the printed value; no model supplies a number. This module imports no other reader."""
from __future__ import annotations

from pathlib import PurePosixPath

from ..documents import local_ocr, pdf_pages
from ..documents.image_pages import Crop, figure_state, locate_figure, page_thousands_mark, whole_page_crop
from ..documents.page_labels import LabelBox, column_header, row_label
from ..documents.page_records import PageSource, agreement_of, page_evidence, reopen_page
from ..evidence import Evidence, ModelRef, PageLocator, PageReader

PDF_READER, OCR_READER = "pdf-layout", "image-ocr"
DEEPSEEK_FAMILY, DEEPSEEK_MODEL, DEEPSEEK_REVISION = "deepseek-ocr", "deepseek-ocr", "api-unversioned"  # the API names no revision

__all__ = ["pdf_value_evidence", "image_figure_evidence", "reopen_page", "PageSource"]


def _label(series: str | None, category: str | None, header: tuple[str, ...]) -> dict:
    return {"series": series or "", "category": category if category is not None else " ".join(header)}


def pdf_value_evidence(source: PageSource, page: pdf_pages.PdfPage, value: str, *, reader_version: str,
                       near: tuple[float, float] | None = None, series: str | None = None, category: str | None = None,
                       header: tuple[str, ...] | None = None, unit_text: str | None = None,
                       scale_text: str | None = None) -> Evidence | None:
    """The evidence of a value printed in a native PDF page's text layer: the one word of `page` that is exactly `value`
    (`near`, a point in stored page space, chooses among several; none given and several found is no evidence).
    Without `series`, `category` or `header` the printed row label and the column's header lines are taken from the
    words around it. None when the value is not a word of the page."""
    hits = [word for word in page.words if word.text == value]
    if near is not None and hits:
        hits = [min(hits, key=lambda w: ((w.bbox[0] + w.bbox[2]) / 2 - near[0]) ** 2 + ((w.bbox[1] + w.bbox[3]) / 2 - near[1]) ** 2)]
    if len(hits) != 1:
        return None
    word = hits[0]
    boxes = [LabelBox(w.text, *w.shown) for w in page.words]
    target = LabelBox(word.text, *word.shown)
    levels = tuple(header) if header is not None else column_header(boxes, target)
    box = (max(0.0, word.bbox[0]), max(0.0, word.bbox[1]), min(page.width, word.bbox[2]), min(page.height, word.bbox[3]))
    locator = PageLocator(
        space="pdf_points", page_size=page.size, origin="bottom_left", bbox=tuple(round(v, 3) for v in box),
        label=_label(series if series is not None else row_label(boxes, target), category, levels),
        value_source="text_layer", readers=(PageReader(PDF_READER, reader_version, pdf_pages.FAMILY),),
        page=page.number, rotation=page.rotation, crop=None, column_header=levels)
    config = {"reader": PDF_READER, "library": pdf_pages.library_version(), "space": "pdf_points", "origin": "bottom_left",
              "words": {"keep_blank_chars": False, "use_text_flow": False, "extra_attrs": ["size"], "bracket_join": True},
              "reopen_tolerance_pt": 1.0}
    return page_evidence(source, locator, value, reader=PDF_READER, reader_version=reader_version, config=config,
                         unit_text=unit_text, scale_text=scale_text)


def _tokens(words: list[tuple[float, float, float, float, str]]) -> list[LabelBox]:
    """Each whitespace token of the local model's words with the part of the word's box its characters stand over."""
    import re

    boxes = []
    for x0, y0, x1, y1, text in words:
        width = (x1 - x0) / max(1, len(text))
        boxes.extend(LabelBox(match.group(0), x0 + match.start() * width, y0, x0 + match.end() * width, y1)
                     for match in re.finditer(r"\S+", text))
    return boxes


def image_figure_evidence(source: PageSource, *, words: list[tuple[float, float, float, float, str]], size: tuple[int, int],
                          figure: str, agreed_html: str, single: dict[str, str], reader_version: str, series: str | None = None,
                          category: str | None = None, header: tuple[str, ...] | None = None,
                          unit_text: str | None = None, scale_text: str | None = None,
                          near: tuple[float, float] | None = None, region: tuple[float, float, float, float] | None = None,
                          crop: Crop | None = None,
                          deepseek_revision: str = DEEPSEEK_REVISION) -> Evidence | None:
    """The evidence of a figure read from an image-only page. `words` are the local model's words in the original
    image's pixels (boxes as `readers.charts.ocr_words` returns them, converted back from the reading's crop); `figure` is
    the figure as the page's agreed reading prints it, `agreed_html` and `single` what `agreed_page` returned for the page
    (its HTML and its figures one model alone read): the state of the figure there (`figure_state`) says whether both
    models read it (two families) or the local model alone did (one family, `partial`). A figure not on the page, or read
    by DeepSeek alone, or one the local model's words do not hold, has no place and so no evidence (None): acceptance is
    never widened here. The figure is located by the same agreement `agreed_page` uses. `crop` says how the words were
    read (default: the whole page enlarged 2x, as `steps/loading.py` reads it)."""
    state = figure_state(figure, agreed_html, single)
    found = locate_figure(words, figure, region=region, near=near, thousands=page_thousands_mark(agreed_html)) if state else None
    if found is None:
        return None
    both_models = state == "both"
    width, height = size
    box = (max(0.0, found.bbox[0]), max(0.0, found.bbox[1]), min(float(width), found.bbox[2]), min(float(height), found.bbox[3]))
    boxes, target = _tokens(words), LabelBox(found.text, *found.bbox)
    levels = tuple(header) if header is not None else column_header(boxes, target)
    families = (DEEPSEEK_FAMILY, local_ocr.FAMILY) if both_models else (local_ocr.FAMILY,)
    version, hashes = local_ocr.versions()
    crop = crop or whole_page_crop(size)
    locator = PageLocator(
        space="image_pixels", page_size={"width": width, "height": height}, origin="top_left",
        bbox=tuple(round(v, 2) for v in box), label=_label(series if series is not None else row_label(boxes, target), category, levels),
        value_source="ocr", readers=tuple(PageReader(OCR_READER, reader_version, family) for family in families),
        image=PurePosixPath(source.document.split("?")[0]).name, rotation=0, crop=crop.payload(), column_header=levels,
        agreement=agreement_of(list(families)))
    models = tuple(ModelRef(name, revision, "read") for name, revision in (
        ((DEEPSEEK_MODEL, deepseek_revision),) if both_models else ()) + ((local_ocr.FAMILY, local_ocr.revision()),))
    config = {"reader": OCR_READER, "deepseek": {"model": DEEPSEEK_MODEL, "revision": deepseek_revision},
              "rapidocr": {"package": local_ocr.PACKAGE, "version": version, "models": hashes},
              "local_reading": crop.payload(), "agreement": "image_pages.same_figure (digits, separators, sign, percent)",
              "figure_box": "the local model's box; a share of it by character offsets when it holds several figures",
              "reopen": {"pad_px": 4, "scale": 3, "autocontrast_cutoff": 2}}
    return page_evidence(source, locator, figure, reader=OCR_READER, reader_version=reader_version, config=config,
                         models=models, unit_text=unit_text, scale_text=scale_text)
