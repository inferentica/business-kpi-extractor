"""Offline replay of the recorded OCR run (workflow run 43590799656) for the Docling evaluation: what the current
agreement check (documents/image_pages.agreed_page) made of each page, where DeepSeek read a given cell, which
RapidOCR words lie in a cell, and the page-level diagnostic. No network, no DeepSeek call, no Docling import."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from html.parser import HTMLParser
from pathlib import Path

from ..documents.image_pages import DEEPSEEK, LOCAL, _digits, agreed_page
from .ocr_score import figures

RECORDED_ARTIFACT_SHA256 = "75b49b69ca9842c368eb64e3556fe42cf39df8882e6d63dc965db0731eac6a09"
LAYOUT, TEXT = "deepseek_rich_layout_recognition", "deepseek_text_recognition"


def load_artifact(path: Path, *, check_hash: bool = True) -> dict[str, dict]:
    """The recorded OCR run's pages by id. The full artifact is checked against its recorded SHA-256; the trimmed subset
    kept in evals/ (`docling_cells.recorded.json`) names the artifact it was cut from instead."""
    data = Path(path).read_bytes()
    parsed = json.loads(data)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("pages"), list):
        raise ValueError(f"{path} is not an OCR run (no pages)")
    trimmed = isinstance(parsed.get("source"), dict) and parsed["source"].get("artifact_sha256") == RECORDED_ARTIFACT_SHA256
    if check_hash and not trimmed and hashlib.sha256(data).hexdigest() != RECORDED_ARTIFACT_SHA256:
        raise ValueError(f"{path} is not the recorded artifact of run 43590799656 (sha256 differs)")
    return {page["id"]: page for page in parsed["pages"]}


def deepseek_text(page: dict) -> str:
    """DeepSeek's rich layout output, its text output when the layout result is empty (the production order)."""
    for purpose in (LAYOUT, TEXT):
        text = "".join(item.get("text") or "" for item in (page.get(purpose) or {}).get("pages") or [])
        if text.strip():
            return text
    return ""


def words_of(page: dict, name: str = "rapidocr_x2") -> list[tuple[float, float, float, float, str]]:
    return [(w[0], w[1], w[2], w[3], w[4]) for w in (page.get(name) or {}).get("words") or []]


class _Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._span = 1

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.tables.append([])
        elif tag == "tr" and self.tables:
            self._row = []
            self.tables[-1].append(self._row)
        elif tag in ("td", "th") and self._row is not None:
            self._cell, self._span = [], int(dict(attrs).get("colspan") or 1)
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            text = re.sub(r"\s+", " ", "".join(self._cell)).strip()
            self._row.extend([text] + [""] * (self._span - 1))     # a spanning cell keeps the columns after it aligned
            self._cell = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def deepseek_tables(text: str) -> list[list[list[str]]]:
    """The tables of DeepSeek's reading as rows of cell texts (a spanning cell is one cell)."""
    clean = re.sub(r"<｜[^｜]*｜>(?:\[\[[^\]]*\]\])?(?:<｜/box｜>)?", " ", text)
    parser = _Tables()
    parser.feed(clean)
    return parser.tables


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def locate_deepseek_cell(tables: list[list[list[str]]], row_label: str, printed: str, section: str | None = None) -> dict | None:
    """Where DeepSeek read the figure of one fixture cell: among the rows whose first cell matches the printed row label
    (inside the section a combined label names), the cell whose figure is the printed one or differs from it by one digit
    (a misread is still DeepSeek's reading of that cell). The printed figure only places the pointer; whether DeepSeek's
    digits are right is what the replay then reports. None when no such cell exists: DeepSeek did not read that table."""
    want_section, _, want_row = row_label.partition(", ") if ", " in row_label else ("", "", row_label)
    headings = {_norm(row[0]) for table in tables for row in table if row and row[0] and not any(row[1:])}
    if want_section and _norm(want_section) not in headings:        # a comma inside the label, not a section before the row
        want_section, want_row = "", row_label
    target = figures(printed)
    if not target:
        return None
    options = []
    for t_index, table in enumerate(tables):
        current = ""
        for r_index, row in enumerate(table):
            if not row:
                continue
            if not any(row[1:]):
                current = row[0]
                continue
            if want_section and _norm(want_section) not in _norm(current):
                continue
            # a row-group label ("Net revenue") can precede the row's own label: take the first or second cell, whichever matches better
            ats = [0] + ([1] if len(row) > 2 and row[1].strip() and not figures(row[1]) else [])
            ratio, at = max((SequenceMatcher(None, _norm(row[i]), _norm(want_row)).ratio(), i) for i in ats)
            if ratio < 0.8:
                continue
            for c_index, cell in enumerate(row[at + 1:], at + 1):
                found = figures(cell)
                if len(found) == 1 and len(found[0][0]) == len(target[0][0]) and found[0][2] == target[0][2]:
                    diff = sum(a != b for a, b in zip(found[0][0], target[0][0]))
                    if diff <= 1:
                        options.append((diff, -ratio, t_index, r_index, c_index))
    if not options:
        return None
    _, _, t_index, r_index, c_index = min(options)
    row = tables[t_index][r_index]
    return {"table": t_index, "row": r_index, "col": c_index, "text": row[c_index], "row_label": row[0]}


def words_in(words: list, box: tuple[float, float, float, float], pad: float = 2.0, max_width_ratio: float = 1.6) -> str | None:
    """What RapidOCR read inside a cell box: the words whose centers lie in it, left to right. A recognized line that is
    much wider than the cell (RapidOCR returns "58,57463,972 55,82857,369" as one run across three cells) is not a
    reading of this cell and is left out, so a cell is never charged with its neighbours' digits."""
    width = max(1.0, box[2] - box[0])
    inside = [w for w in words if box[0] - pad <= (w[0] + w[2]) / 2 <= box[2] + pad and box[1] - pad <= (w[1] + w[3]) / 2 <= box[3] + pad
              and (w[2] - w[0]) <= max_width_ratio * width]
    return " ".join(w[4] for w in sorted(inside, key=lambda w: w[0])) or None


@dataclass
class PageReplay:
    page_id: str
    html: str
    kept: int
    single: dict[str, str]
    tables: list
    words: list
    size: tuple[int, int]


def replay_page(page: dict, size: tuple[int, int]) -> PageReplay:
    text, words = deepseek_text(page), words_of(page)
    html, kept, single = agreed_page(text, words, size)
    return PageReplay(page["id"], html, kept, single, deepseek_tables(text), words, size)


def current_status(replay: PageReplay, deepseek_cell: dict | None) -> tuple[str, str | None]:
    """What production does with the figure at a cell: held when DeepSeek's digits are one a single model read
    (hold_single_reads, by digits) or DeepSeek read nothing at that cell; otherwise accepted."""
    if deepseek_cell is None:
        return "held", "no DeepSeek reading found at the cell"
    found = figures(deepseek_cell["text"])
    if len(found) != 1:
        return "held", "DeepSeek's cell is not one figure"
    model = replay.single.get(_digits(re.sub(r"[()%\s-]", "", deepseek_cell["text"])))
    if model:
        return "held", f"read by one OCR model only ({model})"
    return "accepted", None


def page_diagnostic(replay: PageReplay, truth_text: str, docling_texts: list[str] | None) -> dict:
    """Page-level matching of printed tokens (amount, sign and percent marker): not cell correctness. Tokens in the
    agreed text vs the page's printed truth, and the same when DeepSeek-only tokens that a Docling table cell also
    reads count as agreed (Docling's RapidOCR is one family with Quotiva's, so it can corroborate DeepSeek only)."""
    truth = Counter(figures(truth_text))
    text = re.sub(r"<[^>]+>", " ", replay.html)
    read = figures(text)
    agreed = Counter(f for f in read if _digits(f[0]) not in replay.single)
    deepseek_only = Counter(f for f in read if replay.single.get(_digits(f[0])) == DEEPSEEK)
    docling = Counter(f for t in docling_texts or [] for f in figures(t))
    corroborated = Counter({f: min(c, docling[f]) for f, c in deepseek_only.items() if docling[f]})
    both = agreed + corroborated
    return {"truth": sum(truth.values()),
            "agreed_matched": sum((agreed & truth).values()), "agreed_unmatched": sum((agreed - truth).values()),
            "with_docling_matched": sum((both & truth).values()), "with_docling_unmatched": sum((both - truth).values())}
