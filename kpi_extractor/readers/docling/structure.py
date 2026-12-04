"""Docling's exported document (its own JSON) as candidate cells in the original page's coordinates.

Pure Python over plain dicts, so it is tested without Docling. It recovers structure only: which cell, which row
label, section and header levels, where on the page. It never reads a number out of a cell or checks a unit.
"""
from __future__ import annotations

import re

from .types import CandidateCell

_FIGURE = re.compile(r"\d")
_LABEL_LABELS = {"section_header", "caption", "title", "page_header"}


class MalformedOutput(ValueError):
    """Docling's output did not have the structure this reader needs."""


def _box(bbox: dict, height: float, scale: float, crop: dict | None, offset_x: float = 0.0) -> tuple[float, float, float, float]:
    left, right = float(bbox["l"]), float(bbox["r"])
    top, bottom = float(bbox["t"]), float(bbox["b"])
    if str(bbox.get("coord_origin", "TOPLEFT")).endswith("BOTTOMLEFT"):
        top, bottom = height - top, height - bottom
    x0, x1, y0, y1 = min(left, right), max(left, right), min(top, bottom), max(top, bottom)
    x0, x1, y0, y1 = (value * scale for value in (x0, x1, y0, y1))
    if crop:
        factor = float(crop["scale"])
        x0, x1 = crop["x"] + x0 / factor, crop["x"] + x1 / factor
        y0, y1 = crop["y"] + y0 / factor, crop["y"] + y1 / factor
    return (round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2))


def _is_label(text: str) -> bool:
    return bool(text.strip()) and not _FIGURE.search(text)


def parse_cells(document: dict, *, image_size: tuple[int, int] | None, page_numbers: tuple[int, ...] | None = None,
                crop: dict | None = None, pdf: bool = False) -> tuple[list[CandidateCell], list[str], dict]:
    """Candidate cells (every table, every page asked for), the headings and captions found, and the page size in the
    original space. `image_size` is the picture's pixel size (for an image), `crop` the crop's place in the original."""
    pages = document.get("pages")
    if not isinstance(pages, dict) or not pages or not isinstance(document.get("tables"), list):
        raise MalformedOutput("the exported document has no pages or tables list")
    first = pages[sorted(pages, key=int)[0]]
    try:
        width_pt, height_pt = float(first["size"]["width"]), float(first["size"]["height"])
    except (KeyError, TypeError, ValueError) as error:
        raise MalformedOutput(f"page size missing: {error}") from error
    if pdf:
        scale, page_size = 1.0, {"width": width_pt, "height": height_pt}
    else:
        if not image_size or min(image_size) <= 0:
            raise MalformedOutput("an image needs its pixel size")
        scale = image_size[0] / width_pt
        page_size = {"width": image_size[0], "height": image_size[1]}
    cells: list[CandidateCell] = []
    for index, table in enumerate(document["tables"]):
        try:
            raw = table["data"]["table_cells"]
            prov = (table.get("prov") or [{}])[0]
            page_no = int(prov.get("page_no", 1))
            height = float(pages[str(page_no)]["size"]["height"])
            if page_numbers and page_no not in page_numbers:
                continue
            cells.extend(_table_cells(index, raw, page_no if pdf else None, height, scale, crop))
        except (KeyError, TypeError, ValueError) as error:
            raise MalformedOutput(f"table {index}: {type(error).__name__}: {error}") from error
    texts = [str(item.get("text", "")).strip() for item in document.get("texts", []) if item.get("label") in _LABEL_LABELS]
    if crop:
        page_size = {"width": crop["x"] + crop["width"], "height": crop["y"] + crop["height"]}
    return cells, [text for text in texts if text], page_size


def _table_cells(table_index: int, raw: list[dict], page: int | None, height: float, scale: float, crop: dict | None):
    header_rows = sorted({c["start_row_offset_idx"] for c in raw if c.get("column_header")})
    last_header = max(header_rows) if header_rows else -1
    by_row: dict[int, list[dict]] = {}
    for c in raw:
        by_row.setdefault(c["start_row_offset_idx"], []).append(c)
    corner = " ".join(c["text"].strip() for c in sorted(raw, key=lambda c: c["start_row_offset_idx"])
                      if c["start_col_offset_idx"] == 0 and c["start_row_offset_idx"] <= last_header and _is_label(c["text"]))
    sections = {r: " ".join(c["text"].strip() for c in cs if c.get("row_section")).strip() for r, cs in by_row.items()}
    out = []
    for c in raw:
        r0, r1 = int(c["start_row_offset_idx"]), int(c["end_row_offset_idx"])
        c0, c1 = int(c["start_col_offset_idx"]), int(c["end_col_offset_idx"])
        is_header = bool(c.get("column_header"))
        label = _row_label(by_row.get(r0, []), c0, is_header)
        heads = [] if is_header else [h["text"].strip() for h in sorted(raw, key=lambda h: (h["start_row_offset_idx"], h["start_col_offset_idx"]))
                                      if h.get("column_header") and h["start_col_offset_idx"] <= c0 < h["end_col_offset_idx"] and h["text"].strip()]
        heads = [h for i, h in enumerate(heads) if i == 0 or h != heads[i - 1]]
        section = next((sections[r] for r in range(r0 - 1, -1, -1) if sections.get(r)), "")
        missing = tuple(name for name, ok in (("row_label", is_header or bool(label)), ("column_header", is_header or bool(heads)),
                                              ("unit_text", bool(corner))) if not ok)
        out.append(CandidateCell(table_index=table_index, row_start=r0, row_end=r1, col_start=c0, col_end=c1,
                                 text=str(c.get("text", "")), bbox=_box(c["bbox"], height, scale, crop), page=page,
                                 row_label=label, section=(section,) if section else (), column_header=tuple(heads),
                                 is_header=is_header, corner_text=corner, missing=missing))
    return out


def _row_label(row: list[dict], col: int, is_header: bool) -> str:
    if is_header:
        return ""
    labelled = [c for c in sorted(row, key=lambda c: c["start_col_offset_idx"]) if c.get("row_header") and c["start_col_offset_idx"] < col]
    if not labelled:
        left = [c for c in sorted(row, key=lambda c: c["start_col_offset_idx"]) if c["start_col_offset_idx"] == 0 and 0 < col]
        labelled = [c for c in left if _is_label(c.get("text", ""))]
    return " ".join(c["text"].strip() for c in labelled if c["text"].strip())
