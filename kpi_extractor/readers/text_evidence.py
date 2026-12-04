"""Text evidence (contract v2, kind "text"): a figure printed in a sentence, located by its text block and reopened in the
document's bytes.

The locator names the block (its id, its position among the file's blocks and the SHA-256 of its text), the exact quote
from the block, the figure inside the quote with its offset, and the unit and scale words of the sentence. AI may point
to the sentence; the figure is never typed by a model: `printed_figures` finds the figures in the quote by code, and the
value must be one of them, at its offset.

Block text for hashing (`block_text`, the one definition): the block's text as `documents.document.parse_document` stores
it, with non-breaking spaces read as spaces, every run of whitespace collapsed to one space and the ends stripped
(`documents.cells.clean`), as UTF-8. A block whose wording or spacing changes has another hash.
"""
from __future__ import annotations

import re

from ..documents.cells import clean
from ..documents.document import _NUMBER, _SCALE_WORDS, _TEXT_BLOCK_CHARS, Document, parse_document
from ..evidence import Evidence, TextLocator, config_fingerprint, sha256_hex
from ..sources.documents import SourceDocument, assemble_evidence

READER = "text-anchor"
# What follows a number as part of the printed figure: a closing parenthesis, then a percent sign or a scale word.
_TAIL = re.compile(r"\)?(?:%|\s?percent\b|\s?(?:thousand|million|billion|trillion|bn|mn)\b)?", re.I)
_UNIT_WORDS = re.compile(r"\b(?:" + "|".join(sorted(_SCALE_WORDS, key=len, reverse=True)) + r")s?\b|\bpercent\b|\bbasis points?\b|\bbps\b|"
                         r"\bper (?:share|unit|month|year|user)\b|\b(?:dollars?|euros?|pounds?|yen|shares)\b|[%$€£¥]", re.I)
_SCALE_ONLY = re.compile(r"^(?:thousand|million|billion|trillion|mn|mm|bn)s?$", re.I)
_CONFIG = {"block_text": "documents.cells.clean (nbsp as space, whitespace runs collapsed, stripped), UTF-8, sha256",
           "block_chars": _TEXT_BLOCK_CHARS, "figures": "documents.document._NUMBER + tail " + _TAIL.pattern,
           "unit_words": _UNIT_WORDS.pattern, "quote": "exact, once in the block", "version": 1}
READER_CONFIG = config_fingerprint(_CONFIG)


def block_text(text: str) -> str:
    """A block's text as it is hashed and quoted from."""
    return clean(text)


def block_sha256(text: str) -> str:
    return sha256_hex(block_text(text))


def printed_figures(text: str) -> list[tuple[str, int]]:
    """The figures printed in a text, found by code: each as printed ("(1,234)", "1.65%", "$32 billion") with its offset."""
    found = []
    for match in _NUMBER.finditer(text):
        start = match.start() + len(match.group(0)) - len(match.group(0).lstrip())   # the pattern may take a space before it
        end = match.end()
        tail = _TAIL.match(text, end)
        end = tail.end() if tail else end
        token = text[start:end]
        if token.startswith("(") and not token.endswith(")"):
            token, start = token[1:], start + 1
        elif token.endswith(")") and "(" not in token:
            token = token[:-1]
        found.append((token, start))
    return found


def unit_words_of(quote: str) -> tuple[str, ...]:
    """The unit and scale words of a sentence, as printed, once each in order (reusing the document's scale words)."""
    seen: dict[str, None] = {}
    for match in _UNIT_WORDS.finditer(quote):
        seen.setdefault(match.group(0), None)
    return tuple(seen)


def block_position(document: Document, block_id: str) -> int:
    return list(document.blocks).index(block_id)


def text_evidence(document: Document, block_id: str, quote: str, value_text: str, source: SourceDocument | None = None,
                  raw_bytes: bytes | None = None, *, value_offset: int | None = None, disclosure_role: str = "direct",
                  version: str | None = None, config: dict | None = None, encoding: str | None = None) -> Evidence:
    """The evidence for a figure in a quoted sentence of a text block. The quote must be in the block, once; the value
    must be a figure code finds in the quote (at `value_offset` where it appears more than once). With the registered
    document's bytes (their hash must be the registration's) the locator is reopened there and a match makes the record
    reproducible; with no bytes, other bytes, or a reopening that finds other text, it is partial."""
    text = block_text(document.blocks[block_id].text)
    quote = clean(quote)
    if text.count(quote) != 1 or not quote:
        raise ValueError(f"the quote is not once in block {block_id}")
    offsets = [offset for token, offset in printed_figures(quote) if token == value_text]
    if value_offset is not None:
        offsets = [offset for offset in offsets if offset == value_offset]
    if len(offsets) != 1:
        raise ValueError(f"{value_text!r} is not one figure printed in the quote" if not offsets else "the figure is in the quote more than once: give its offset")
    words = unit_words_of(quote)
    scale = next((word for word in words if _SCALE_ONLY.match(word)), None)
    mark = re.search(r"[A-Z]{0,3}[$€£¥]", value_text)
    locator = TextLocator(block_id=block_id, block_index=block_position(document, block_id), block_sha256=block_sha256(text),
                          quote=quote, value_text=value_text, value_offset=offsets[0], unit_words=words)
    reopened = None
    if source is not None and source.matches(raw_bytes):
        reopened = reopen_text(locator, raw_bytes, document.url_of(block_id), encoding=encoding)
    return assemble_evidence(locator=locator, printed_text=value_text, reader=READER,
                             reader_config=config_fingerprint(config) if config else READER_CONFIG, source=source,
                             reopened_text=reopened, disclosure_role=disclosure_role,
                             unit_text=mark.group(0) if mark else None, scale_text=scale, version=version)


def reopen_text(locator: TextLocator, raw_bytes: bytes, url: str = "", *, encoding: str | None = None) -> str | None:
    """The figure's printed text found again in the document's bytes (the bytes the document was parsed from), or None.
    The document is parsed again; the block is found by its id and must be at the locator's position with the locator's
    text hash; the quote must be in it exactly once, and the value must be a figure printed in the quote at its offset."""
    prefix = re.match(r"^([A-Z]+_)?", locator.block_id).group(1) or ""
    try:  # decoded as the reader decoded them (`encoding`), else parsed as bytes
        document = parse_document(raw_bytes.decode(encoding, errors="replace") if encoding else raw_bytes, url, prefix)
    except (ValueError, TypeError):
        return None
    block = document.blocks.get(locator.block_id)
    if block is None or list(document.blocks).index(locator.block_id) != locator.block_index:
        return None
    text = block_text(block.text)
    if block_sha256(text) != locator.block_sha256 or locator.quote != clean(locator.quote) or text.count(locator.quote) != 1:
        return None
    if locator.quote[locator.value_offset:locator.value_offset + len(locator.value_text)] != locator.value_text:
        return None
    if (locator.value_text, locator.value_offset) not in printed_figures(locator.quote):
        return None
    return locator.value_text
