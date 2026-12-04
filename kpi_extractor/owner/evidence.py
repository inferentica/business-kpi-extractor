"""Owner and manual readings as typed evidence (acceptance P2-05): the same `Evidence` records the automated readers
build, with reader "owner" and, when an owner source mapping chose the place, its `mapping_ref`.

An owner reading names a registered document (evidence contract section 2) and the place in it the owner chose: an
XBRL fact, a table cell or a sentence, with the text printed there. It is `reproducible` only when code reopened that
place in the registered bytes and found the same printed text (`reopened_text`); otherwise it is `partial`. An owner's
note is never a place: a note alone gives no evidence, and never makes a record reproducible.
"""
from __future__ import annotations

from ..domain.registered_documents import envelope_fields, registration_problem
from ..evidence import (Evidence, TableLocator, TextLocator, Verification, XbrlLocator, config_fingerprint,
                        evidence_problem)
from .text_source import TextReading

READER = "owner"


class OwnerEvidenceError(ValueError):
    pass


def owner_evidence(locator: XbrlLocator | TableLocator | TextLocator | None, *, document: dict, printed_text: str,
                   reader_version: str, config: dict | str, reopened_text: str | None = None,
                   unit_text: str | None = None, scale_text: str | None = None, mapping_ref: str | None = None,
                   note: str | None = None, disclosure_role: str = "direct") -> Evidence:
    """The evidence record of an owner's reading. `reader_version` is the skill or extractor version that recorded it,
    `config` its configuration (fingerprinted) or fingerprint. `note` is the owner's own words: kept by the caller, never
    a location and never a reason to call the reading reproducible."""
    if locator is None:
        raise OwnerEvidenceError("an owner note is no location: name the fact, cell or sentence the figure was read from"
                                 if note else "an owner reading names the fact, cell or sentence it was read from")
    if problem := registration_problem(document):
        raise OwnerEvidenceError(problem)
    reproducible = reopened_text is not None and reopened_text == printed_text
    evidence = Evidence(
        locator=locator, printed_text=printed_text, reader=READER, reader_version=reader_version,
        reader_config=config if isinstance(config, str) else config_fingerprint(config),
        completeness="reproducible" if reproducible else "partial", disclosure_role=disclosure_role,
        unit_text=unit_text, scale_text=scale_text, mapping_ref=mapping_ref,
        verification=Verification(reopened_text=reopened_text, reader_version=reader_version) if reproducible else None,
        **envelope_fields(document))
    if problem := evidence_problem(evidence.payload()):
        raise OwnerEvidenceError(problem)
    return evidence


def text_locator(reading: TextReading) -> TextLocator:
    """The contract's `TextLocator` of a sentence the owner refresh read (owner/text_source.py `read_text`)."""
    if reading.found.status != "one":
        raise OwnerEvidenceError(f"no figure was read: {reading.found.reason}")
    where = reading.found.locator
    return TextLocator(block_id=where["block"], block_index=reading.block_index, block_sha256=reading.block_sha256,
                       quote=where["quote"], value_text=where["value_text"], value_offset=reading.value_offset,
                       unit_words=tuple(reading.unit_words))
