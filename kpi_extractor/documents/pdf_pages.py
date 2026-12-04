"""A native PDF page's words with their places in the page's own space, for evidence that reopens in the original bytes.

Library: pdfplumber (pdfminer.six), the statements package's PDF reader library; imported only here and only when a
PDF is read. pdfplumber reports a word's box as the page is *shown*: rotated by the page's /Rotate, origin at the top
left, y growing downward. Evidence names the page as it is *stored* (contract v2, section 4), so every box is
transformed back explicitly:

- space: PDF points (1/72 inch) of the page's MediaBox, the box pdfplumber reads the page's size from;
- origin: the MediaBox's bottom-left corner, y growing upward (the PDF user space itself), so `bbox` is
  [x0, y0, x1, y1] with x0 < x1 and y0 < y1 and a point (x, y) is x points right of and y points above that corner;
- rotation: the page's /Rotate (0, 90, 180, 270), recorded, never applied to `bbox`;
- page_size: the unrotated MediaBox's width and height.

pdfplumber's own numbers are quirky for a MediaBox that does not start at (0, 0) (its x is absolute, its top is measured
from the box's *top* edge in absolute y); `read_pdf_page` removes the offset with the page's `bbox` and the tests pin
every rotation, with and without an offset box. A CropBox smaller than the MediaBox is not applied: pdfplumber reads
the whole MediaBox and so does the reopening.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass

FAMILY = "pdfplumber"
_TOLERANCE = 1.0   # points: a word belongs to a box when its centre lies within this of it
_FIGURE = re.compile(r"^\(?-?\$?[\d,]*\.?\d+\)?%?$|^[—–-]$")


@dataclass(frozen=True)
class PdfWord:
    text: str
    bbox: tuple[float, float, float, float]    # stored page space: points, origin bottom-left, y upward
    shown: tuple[float, float, float, float]   # as displayed: points, origin top-left, y downward, rotation applied


@dataclass(frozen=True)
class PdfPage:
    number: int                                # one-based
    width: float                               # the stored (unrotated) page's size, points
    height: float
    rotation: int
    words: tuple[PdfWord, ...]

    @property
    def size(self) -> dict:
        return {"width": self.width, "height": self.height}


def library_version() -> str:
    import importlib.metadata

    return f"pdfplumber {importlib.metadata.version('pdfplumber')}, pdfminer.six {importlib.metadata.version('pdfminer.six')}"


def shown_to_stored(box: tuple[float, float, float, float], width: float, height: float,
                    rotation: int) -> tuple[float, float, float, float]:
    """A box as displayed (origin top-left, rotation applied) in the stored page's space (origin bottom-left, unrotated;
    `width`, `height` are the stored page's). The inverse of what a viewer does when it turns the page clockwise."""
    corners = [(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])]

    def stored(xd: float, td: float) -> tuple[float, float]:
        if rotation == 0:
            return xd, height - td
        if rotation == 90:
            return td, xd
        if rotation == 180:
            return width - xd, td
        if rotation == 270:
            return width - td, height - xd
        raise ValueError(f"page rotation {rotation} is not 0, 90, 180 or 270")

    points = [stored(x, t) for x, t in corners]
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _union(a: tuple, b: tuple) -> tuple:
    return min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])


def _joined(words: list[PdfWord]) -> list[PdfWord]:
    """A bracket set apart from its figure ("(" "44.0" ")") joined to it, boxes united, as the statements reader does."""
    out: list[PdfWord] = []
    for word in words:
        if out and out[-1].text == "(" and _FIGURE.match(word.text if word.text.startswith("(") else "(" + word.text):
            opening = out.pop()
            word = PdfWord("(" + word.text.lstrip("("), _union(opening.bbox, word.bbox), _union(opening.shown, word.shown))
        elif out and word.text == ")" and _FIGURE.match(out[-1].text + ")"):
            previous = out.pop()
            out.append(PdfWord(previous.text + ")", _union(previous.bbox, word.bbox), _union(previous.shown, word.shown)))
            continue
        out.append(word)
    return out


def _glyphs(text: str) -> str:
    """A character the font names only by its code ("(cid:146)"): its Windows-1252 character (quotes and dashes)."""
    def character(match: re.Match) -> str:
        code = int(match.group(1))
        try:
            return bytes([code]).decode("cp1252") if 128 <= code <= 255 else ""
        except UnicodeDecodeError:
            return ""
    return re.sub(r"\(cid:(\d+)\)", character, text)


def read_pdf_page(raw: bytes, number: int) -> PdfPage:
    """The words of one page (one-based) from its text layer, with boxes in the stored page's space. Raises
    IndexError for a page the document does not have."""
    import pdfplumber  # only reports from PDFs need it

    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        if not 1 <= number <= len(pdf.pages):
            raise IndexError(f"page {number} of {len(pdf.pages)}")
        page = pdf.pages[number - 1]
        rotation = int(page.rotation) % 360
        shown_width, shown_height = float(page.width), float(page.height)
        width, height = (shown_width, shown_height) if rotation in (0, 180) else (shown_height, shown_width)
        left, top = float(page.bbox[0]), float(page.bbox[1])
        # Words split where the font size changes, so a superscript footnote mark is a word of its own and never part
        # of the figure beside it ("2001²").
        found = page.extract_words(keep_blank_chars=False, use_text_flow=False, extra_attrs=["size"])
    words: list[PdfWord] = []
    for item in found:
        text = _glyphs(item["text"])
        if not text:
            continue
        shown = (item["x0"] - left, item["top"] - top, item["x1"] - left, item["bottom"] - top)
        words.append(PdfWord(text, shown_to_stored(shown, width, height, rotation), shown))
    return PdfPage(number, width, height, rotation, tuple(_joined(words)))


def words_in(page: PdfPage, bbox: tuple[float, float, float, float]) -> list[PdfWord]:
    """The words whose centre lies inside a stored-space box, in reading order (as the page is shown)."""
    inside = [word for word in page.words
              if bbox[0] - _TOLERANCE <= (word.bbox[0] + word.bbox[2]) / 2 <= bbox[2] + _TOLERANCE
              and bbox[1] - _TOLERANCE <= (word.bbox[1] + word.bbox[3]) / 2 <= bbox[3] + _TOLERANCE]
    return sorted(inside, key=lambda word: (round(word.shown[1] / 3), word.shown[0]))


def reopen_pdf(raw: bytes, number: int, bbox: tuple[float, float, float, float]) -> str | None:
    """The printed text the text layer holds inside a box of a page of these bytes, or None when the page or the text
    is not there."""
    try:
        page = read_pdf_page(raw, number)
    except Exception:  # noqa: BLE001 - bytes that are no PDF, or a page that is not there: nothing to reopen
        return None
    text = " ".join(word.text for word in words_in(page, bbox))
    return text or None
