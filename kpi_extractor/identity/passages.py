"""Issuer passages as registry quotations cite them: a sentence of a text block, or a row of a table, of one source
document's exact bytes.

A text quotation's locator is `{block_id, block_index, block_sha256}` (the block's text as `readers.text_evidence.block_text`
hashes it); a table quotation's is `{table_index, row_index, row_label}`. A passage is `reopened` only when code read the
quotation again at its place in the parsed bytes (`reopen`): the block at its position with its hash holding the quotation
verbatim, or the table row with its label holding it. Nothing here judges what a passage means."""
from __future__ import annotations

import calendar
import functools
import hashlib
import html
import re
from dataclasses import dataclass, field
from datetime import date

from ..documents.cells import clean
from ..documents.document import Document, parse_document
from ..domain.fiscal import fiscal_label
from ..readers.text_evidence import block_sha256, block_text
from .contracts import ELIGIBLE, disclosure_eligibility

_SENTENCE_END = re.compile(r"(?<=[.;!?])\s+(?=[A-Z(“\"‘'])")
MAX_QUOTE = 4000           # the backend's limit on a quotation
MAX_SENTENCE = 1200        # a longer "sentence" is run-together text (a table read as prose), never one statement


def normalize(text: str) -> str:
    """Typography folded for matching only (quotations stay verbatim): curly quotes and dashes, spaces."""
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return clean(text.replace("–", "-").replace("—", " - "))


@functools.lru_cache(maxsize=32)
def _parsed(sha256: str, raw: bytes, url: str) -> Document:   # sha256 keys the cache; the bytes are what is parsed
    return parse_document(raw, url)


@functools.lru_cache(maxsize=64)
def _cached_sentences(sha256: str, raw: bytes, url: str) -> tuple[tuple[str, int, str], ...]:
    doc = _parsed(sha256, raw, url)
    out = []
    for index, (block_id, block) in enumerate(doc.blocks.items()):
        text = block_text(block.text)
        for sentence in _SENTENCE_END.split(text):
            sentence = sentence.strip()
            if 12 <= len(sentence) <= MAX_SENTENCE:
                out.append((block_id, index, sentence))
    return tuple(out)


@dataclass(frozen=True)
class Passage:
    """One quotation of a source document: `kind` text (a sentence of a block) or table (a row)."""
    source: str                     # the caller's key for the document (a document_ref or a benchmark source id)
    kind: str
    locator: dict
    text: str
    reopened: bool = False
    referenced_period: dict | None = None
    referenced_date: str | None = None
    temporal_tier: int | None = None

    def mentions(self) -> str:
        return normalize(self.text)


@dataclass
class SourceText:
    """A source document's bytes and their parse."""
    key: str
    raw: bytes
    url: str = ""
    document_ref: str | None = None
    disclosed_at: str | None = None
    meta: dict = field(default_factory=dict)
    reporting_period: dict | None = None
    fiscal_year_end: str | None = None

    @functools.cached_property
    def sha256(self) -> str:
        return hashlib.sha256(self.raw).hexdigest()

    @property
    def document(self) -> Document:
        return _parsed(self.sha256, self.raw, self.url)

    def sentences(self):
        """(block_id, block_index, sentence) for every sentence of every text block, in document order."""
        return iter(_cached_sentences(self.sha256, self.raw, self.url))

    def sentence_passage(self, block_id: str, block_index: int, sentence: str) -> Passage:
        text = block_text(self.document.blocks[block_id].text)
        locator = {"block_id": block_id, "block_index": block_index, "block_sha256": block_sha256(text)}
        return Passage(self.key, "text", locator, sentence, reopened=reopen(self, locator, sentence, "text"))

    def rows(self):
        """(table_index, row_index, row_label, row_text) of every table row with a label and a figure."""
        for table in self.document.tables.values():
            for row_index, row in enumerate(table.rows):
                label = clean(row[0]) if row and row[0] else ""
                if label and len(row) > 1:
                    yield table.index, row_index, label, row_text(row)

    def row_passage(self, table_index: int, row_index: int) -> Passage | None:
        table = next((t for t in self.document.tables.values() if t.index == table_index), None)
        if table is None or not 0 <= row_index < len(table.rows) or not table.rows[row_index] or not table.rows[row_index][0]:
            return None
        row = table.rows[row_index]
        locator = {"table_index": table_index, "row_index": row_index, "row_label": clean(row[0])}
        text = row_text(row)
        return Passage(self.key, "table", locator, text, reopened=reopen(self, locator, text, "table"))


def row_text(row: list[str]) -> str:
    return " | ".join(clean(cell) for cell in row if cell and clean(cell))


def reopen(source: SourceText, locator: dict, quote: str, kind: str) -> bool:
    """Whether the quotation is read again verbatim at its locator in the source's bytes."""
    document = _parsed(source.sha256, source.raw, source.url)
    if kind == "text":
        blocks = list(document.blocks.items())
        index = locator.get("block_index")
        if not isinstance(index, int) or not 0 <= index < len(blocks):
            return False
        block_id, block = blocks[index]
        if locator.get("block_id") not in (None, block_id):
            return False
        text = block_text(block.text)
        return block_sha256(text) == locator.get("block_sha256") and bool(quote) and quote in text
    if kind == "table":
        table = next((t for t in document.tables.values() if t.index == locator.get("table_index")), None)
        row_index = locator.get("row_index")
        if table is None or not isinstance(row_index, int) or not 0 <= row_index < len(table.rows):
            return False
        row = table.rows[row_index]
        return bool(row) and clean(row[0] or "") == locator.get("row_label") and row_text(row) == quote
    return False


def find_verbatim(source: SourceText, quote: str) -> list[dict]:
    """Every text-block locator whose block holds the quotation verbatim (a model's pointer is checked, not trusted)."""
    found = []
    for index, (block_id, block) in enumerate(source.document.blocks.items()):
        text = block_text(block.text)
        if quote and quote in text:
            found.append({"block_id": block_id, "block_index": index, "block_sha256": block_sha256(text)})
    return found


def enclosing_temporal_context(source: SourceText, locator: dict, quote: str) -> tuple[str | None, list[str]]:
    """For an authenticated text passage, return `(enclosing_sentence, preceding_sentences_in_same_block)`.
    `enclosing_sentence` is set only when `quote` is a strict substring of one sentence in the verified block;
    `preceding_sentences` are up to three sentences immediately preceding the quoted sentence inside the same block."""
    blocks = list(source.document.blocks.items())
    index = locator.get("block_index")
    if not isinstance(index, int) or not 0 <= index < len(blocks):
        return None, []
    block_id, block = blocks[index]
    if locator.get("block_id") not in (None, block_id):
        return None, []
    text = block_text(block.text)
    if "block_sha256" in locator and block_sha256(text) != locator.get("block_sha256"):
        return None, []
    if not quote or quote not in text:
        return None, []
    sents = [s.strip() for s in _SENTENCE_END.split(text) if s.strip()]
    for pos, sent in enumerate(sents):
        if quote in sent:
            enclosing = sent if len(sent) > len(quote.strip()) else None
            return enclosing, sents[max(0, pos - 3):pos]
    # Multi-sentence quote spanning adjacent sentences inside the same block: return preceding sentences before start.
    pos_char = text.find(quote)
    prefix = text[:pos_char].strip()
    if prefix:
        pre_sents = [s.strip() for s in _SENTENCE_END.split(prefix) if s.strip()]
        return None, pre_sents[-3:]
    return None, []


_CAL_MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4, "apr": 4,
    "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8, "september": 9,
    "sep": 9, "sept": 9, "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}
_CAL_MONTH_RE = (r"(?:January|Jan\.?|February|Feb\.?|March|Mar\.?|April|Apr\.?|May|June|Jun\.?|July|Jul\.?|"
                 r"August|Aug\.?|September|Sept?\.?|October|Oct\.?|November|Nov\.?|December|Dec\.?)")
_COVER_ENDED = re.compile(
    rf"For\s+the\s+(?:(?P<q>quarterly|transition)\s+period|(?P<fy>fiscal\s+year))\s+ended\s+"
    rf"(?P<month>{_CAL_MONTH_RE})\s+(?P<day>\d{{1,2}}),?\s+(?P<year>(?:19|20)\d{{2}})\b",
    re.I,
)


def _ixbrl_tag(head: str, tag: str) -> str | None:
    m = re.search(rf'name=["\']{re.escape(tag)}["\'][^>]*>(.*?)</ix:', head, re.I | re.S)
    if not m:
        return None
    val = re.sub(r"<[^>]+>", "", m.group(1))
    return re.sub(r"\s+", " ", html.unescape(val)).strip() or None


def _parse_mmdd(raw: str | None) -> str | None:
    if not raw:
        return None
    s = raw.strip()
    if m := re.fullmatch(r"(?:--)?(\d{1,2})[-/](\d{1,2})", s):
        mo, dy = int(m[1]), int(m[2])
        if 1 <= mo <= 12 and 1 <= dy <= 31:
            return f"{mo:02d}{dy:02d}"
    if m := re.search(rf"(?P<month>{_CAL_MONTH_RE})\s+(?P<day>\d{{1,2}})\b", s, re.I):
        mo = _CAL_MONTHS.get(m["month"].rstrip(".").lower())
        dy = int(m["day"])
        if mo and 1 <= dy <= 31:
            return f"{mo:02d}{dy:02d}"
    return None


def _parse_full_date(raw: str | None) -> date | None:
    if not raw:
        return None
    s = raw.strip()
    if m := re.search(r"\b((?:19|20)\d{2})-(\d{2})-(\d{2})\b", s):
        try:
            return date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            return None
    if m := re.search(rf"(?P<month>{_CAL_MONTH_RE})\s+(?P<day>\d{{1,2}}),?\s+(?P<year>(?:19|20)\d{{2}})\b", s, re.I):
        mo, dy, yr = _CAL_MONTHS.get(m["month"].rstrip(".").lower()), int(m["day"]), int(m["year"])
        if mo and 1 <= dy <= calendar.monthrange(yr, mo)[1]:
            return date(yr, mo, dy)
    return None


def extract_filing_calendar(raw: bytes, form: str | None = None) -> tuple[str | None, dict | None]:
    """Deterministically extract `(fiscal_year_end_mmdd, reporting_period)` from SEC Inline XBRL DEI tags or
    explicit cover-page period-end text. Never guesses calendar-year `1231` or fabricates a period when absent."""
    if not raw:
        return None, None
    head = raw[:600000].decode("utf-8", errors="ignore")
    fye = _parse_mmdd(_ixbrl_tag(head, "dei:CurrentFiscalYearEndDate"))
    dpe = _parse_full_date(_ixbrl_tag(head, "dei:DocumentPeriodEndDate"))
    fy_focus = _ixbrl_tag(head, "dei:DocumentFiscalYearFocus")
    fp_focus = _ixbrl_tag(head, "dei:DocumentFiscalPeriodFocus")
    doc_type = (_ixbrl_tag(head, "dei:DocumentType") or form or "").upper()
    is_annual = "10-K" in doc_type or "20-F" in doc_type or "40-F" in doc_type or (fp_focus or "").upper() == "FY"
    if fye is None or dpe is None:
        plain = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", head[:120000])))
        if m := _COVER_ENDED.search(plain):
            mo = _CAL_MONTHS.get(m["month"].rstrip(".").lower())
            dy, yr = int(m["day"]), int(m["year"])
            if mo and 1 <= dy <= calendar.monthrange(yr, mo)[1]:
                cov_date = date(yr, mo, dy)
                if dpe is None:
                    dpe = cov_date
                if m.group("fy"):
                    is_annual = True
                    if fye is None:
                        fye = f"{mo:02d}{dy:02d}"
    if fye is None and is_annual and dpe is not None:
        fye = f"{dpe.month:02d}{dpe.day:02d}"
    reporting_period: dict | None = None
    if dpe is not None and fye is not None:
        try:
            fy_str, fp = fiscal_label(dpe, fye, annual=is_annual)
            reporting_period = {"fiscal_year": fy_str, "fiscal_period": fp}
        except ValueError:
            pass
    if reporting_period is None and fy_focus and re.fullmatch(r"(?:19|20)\d{2}", fy_focus):
        fp = (fp_focus or ("FY" if is_annual else "")).upper()
        if fp in ("FY", "Q1", "Q2", "Q3", "Q4", "H1", "H2", "9M"):
            reporting_period = {"fiscal_year": fy_focus, "fiscal_period": fp}
    return fye, reporting_period


_RP_ORDER = {"Q1": 1, "Q2": 2, "H1": 2, "Q3": 3, "9M": 3, "Q4": 4, "H2": 4, "FY": 5}


def _period_precedes(rp: dict | None, target: dict | None) -> bool | None:
    """Whether source reporting period `rp` strictly precedes `target` (old), or covers/follows `target` (new).
    An annual FY of the same fiscal year as a Q1..Q4 target covers the target year -> False (new). Returns None
    when either period cannot be compared."""
    if not rp or not target:
        return None
    try:
        ry, ty = int(str(rp.get("fiscal_year"))[:4]), int(str(target.get("fiscal_year"))[:4])
    except (TypeError, ValueError):
        return None
    rfp, tfp = str(rp.get("fiscal_period") or "").upper(), str(target.get("fiscal_period") or "").upper()
    if rfp not in _RP_ORDER or tfp not in _RP_ORDER:
        return None
    if ry != ty:
        return ry < ty
    if rfp == "FY":
        return False
    if tfp == "FY":
        return False
    return _RP_ORDER[rfp] < _RP_ORDER[tfp]


def infer_source_roles(keys: tuple[str, ...], sources: dict[str, SourceText], target_period: dict | None,
                       cutoff: str | None = None) -> tuple[tuple[str, ...], tuple[str, ...], bool]:
    """Deterministically infer `(old_keys, new_keys, inferred)` from cutoff-eligible filings' own reporting periods
    relative to `target_period`. Returns `inferred=True` ONLY when every eligible source classifies cleanly and yields
    non-empty, distinct old and new sets (fail-closed otherwise)."""
    if not keys or not target_period:
        return keys, keys, False
    eligible = [
        k for k in keys
        if k in sources and (cutoff is None or disclosure_eligibility(sources[k].disclosed_at, cutoff) == ELIGIBLE)
    ]
    if len(eligible) < 2:
        return keys, keys, False
    old_keys: list[str] = []
    new_keys: list[str] = []
    for k in eligible:
        pre = _period_precedes(sources[k].reporting_period, target_period)
        if pre is None:
            return keys, keys, False
        (old_keys if pre else new_keys).append(k)
    if old_keys and new_keys and set(old_keys) != set(new_keys):
        return tuple(old_keys), tuple(new_keys), True
    return keys, keys, False
