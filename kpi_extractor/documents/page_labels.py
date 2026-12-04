"""The printed row label and column header of a value on a page, from where its neighbours' words stand.

Page evidence names a value by its printed row or series and its printed column or category. A reader that knows the
table gives them itself; when it has only words with boxes (a native PDF's, a local OCR model's) this finds them by
position: the row label is the words on the value's line to its left, the column header the nearest header-like lines
above it, over the same column. All boxes are in one space with the origin at the top left (as the page is shown)."""
from __future__ import annotations

import re
from dataclasses import dataclass

_FIGURE = re.compile(r"^\(?[-–—+]?\$?\s*\d[\d,.]*\s*(?:%|bps|BPS)?\)?$|^[-–—]$")
_YEAR = re.compile(r"^(?:19|20)\d{2}$")
_LEVELS = 3


@dataclass(frozen=True)
class LabelBox:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2


def _is_figure(text: str) -> bool:
    return bool(_FIGURE.match(text.strip())) and not _YEAR.match(text.strip())


def row_label(boxes: list[LabelBox], target: LabelBox) -> str:
    """The printed words on the target's line, to its left, that are no figures, left to right."""
    height = max(1.0, target.y1 - target.y0)
    line = [box for box in boxes if box is not target and abs(box.cy - target.cy) <= 0.6 * height and box.x1 <= target.x0 + 1
            and not _is_figure(box.text)]
    return " ".join(box.text.strip() for box in sorted(line, key=lambda box: box.x0)).strip()


def column_header(boxes: list[LabelBox], target: LabelBox, levels: int = _LEVELS) -> tuple[str, ...]:
    """The header lines above the target over its column (top first): nearest lines whose words contain a letter or are a
    year, stopping at a gap of more than three line heights between header lines."""
    height = max(1.0, target.y1 - target.y0)
    # Over the column: the header's centre stands within the value's width, or the value's centre within the header's
    # (a header spanning columns); a neighbouring column's header is not.
    above = [box for box in boxes if box.y1 <= target.y0 + 1
             and (target.x0 - 4 <= box.cx <= target.x1 + 4 or box.x0 <= target.cx <= box.x1)
             and (any(char.isalpha() for char in box.text) or _YEAR.match(box.text.strip()))]
    lines: list[list[LabelBox]] = []
    for box in sorted(above, key=lambda box: -box.cy):
        if lines and abs(lines[-1][0].cy - box.cy) <= 0.6 * height:
            lines[-1].append(box)
        else:
            lines.append([box])
    chosen: list[str] = []
    previous = None
    for line in lines[:levels]:
        if previous is not None and previous - max(box.y1 for box in line) > 3 * height:
            break
        chosen.append(" ".join(box.text.strip() for box in sorted(line, key=lambda box: box.x0)))
        previous = min(box.y0 for box in line)
    return tuple(reversed(chosen))
