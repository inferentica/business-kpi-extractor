"""Issuer passages as registry quotations cite them: a sentence of a text block, or a row of a table, of one source
document's exact bytes.

A text quotation's locator is `{block_id, block_index, block_sha256}` (the block's text as `readers.text_evidence.block_text`
hashes it); a table quotation's is `{table_index, row_index, row_label}`. A passage is `reopened` only when code read the
quotation again at its place in the parsed bytes (`reopen`): the block at its position with its hash holding the quotation
verbatim, or the table row with its label holding it. Nothing here judges what a passage means."""
from __future__ import annotations

import functools
import hashlib
import re
from dataclasses import dataclass, field

from ..documents.cells import clean
from ..documents.document import Document, parse_document
from ..readers.text_evidence import block_sha256, block_text

_SENTENCE_END = re.compile(r"(?<=[.;!?])\s+(?=[A-Z(“\"‘'])")
MAX_QUOTE = 4000           # the backend's limit on a quotation
MAX_SENTENCE = 1200        # a longer "sentence" is run-together text (a table read as prose), never one statement


def normalize(text: str) -> str:
    """Typography folded for matching only (quotations stay verbatim): curly quotes and dashes, spaces."""
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return clean(text.replace("–", "-").replace("—", "-"))


@functools.lru_cache(maxsize=16)
def _parsed(sha256: str, raw: bytes, url: str) -> Document:   # sha256 keys the cache; the bytes are what is parsed
    return parse_document(raw, url)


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
        return iter(self._sentences)

    @functools.cached_property
    def _sentences(self) -> list[tuple[str, int, str]]:
        out = []
        for index, (block_id, block) in enumerate(self.document.blocks.items()):
            text = block_text(block.text)
            for sentence in _SENTENCE_END.split(text):
                sentence = sentence.strip()
                if 12 <= len(sentence) <= MAX_SENTENCE:
                    out.append((block_id, index, sentence))
        return out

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
