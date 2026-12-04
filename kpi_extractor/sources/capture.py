"""The exact bytes a run read from a filing, registered as source documents (evidence contract v2, section 2).

`content_sha256` is the hash of the exact bytes fetched or archived, never of decoded and re-encoded text. A reader
parses text; that text is registered only through bytes that decode to exactly it (`capture_part` checks it), and the
reader reopens its locator by decoding those bytes the same way (`CapturedPart.encoding`).

`archived_part` finds a document's bytes in the filing's full submission as Quotiva's R2 archive holds it
(`filings/<cik>/raw/<accession>.txt.gz`, sources/archive.py): capture `archive` with that key. Where no original bytes
are at hand (a filing the archive lacks; an exhibit kept only as decoded text in the archive's exhibits record; a
submission edgartools fetched and decoded), nothing is registered and the reading's evidence can only be `partial`.
The issuer's disclosure is the filing's EDGAR acceptance time when the filing object carries it, else its filing date
(precision `date`, basis `filing_date`); never the time Quotiva read it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone

from .archive import submission_document
from .base import FilingRef
from .documents import SourceDocument


@dataclass(frozen=True)
class CapturedPart:
    """One file of a filing as read: its id prefix in the parsed document ("" for a report's own document, "A_" for a
    release's first exhibit), its registration, and the bytes."""
    prefix: str
    source: SourceDocument
    raw: bytes
    encoding: str = "utf-8"           # how the reader's text was decoded from `raw` (errors replaced)


@dataclass
class CapturedFiling:
    parts: dict[str, CapturedPart] = field(default_factory=dict)     # by prefix
    instance: CapturedPart | None = None                              # the XBRL instance, when one was read

    def part_of(self, element_id: str) -> CapturedPart | None:
        """The file a parsed table or block id ("B_T4", "T12", "A_P3") was read from."""
        prefix = element_id.split("_", 1)[0] + "_" if "_" in element_id and element_id.split("_", 1)[0].isupper() else ""
        return self.parts.get(prefix)


def disclosure(ref: FilingRef) -> tuple[str, str, str]:
    """(disclosed_at, precision, basis): EDGAR's acceptance time where the filing object holds it, else the filing date."""
    accepted = getattr(getattr(ref, "filing", None), "acceptance_datetime", None)
    if isinstance(accepted, str) and len(accepted) > 10:
        try:
            accepted = datetime.fromisoformat(accepted.replace("Z", "+00:00"))
        except ValueError:
            accepted = None
    if isinstance(accepted, datetime) and accepted.tzinfo is not None:
        moment = accepted.astimezone(timezone.utc).replace(microsecond=0)
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ"), "second", "edgar_acceptance"
    filed = ref.filed.isoformat() if isinstance(ref.filed, date) else str(ref.filed)[:10]
    return filed, "date", "filing_date"


def capture_part(raw: bytes, *, prefix: str, ref: FilingRef, company_id: str, cik: str, document: str,
                 document_type: str, url: str, capture: str, archive_key: str | None = None, text_read: str | None = None,
                 encoding: str = "utf-8") -> CapturedPart | None:
    """The registration of the exact bytes `raw`. With `text_read` (the text the reader parsed), None unless the bytes
    decode to exactly that text: other bytes are never registered for a reading."""
    if not isinstance(raw, bytes):
        raise TypeError("a source document is registered from its bytes, never from decoded text")
    if text_read is not None and raw.decode(encoding, errors="replace") != text_read:
        return None
    at, precision, basis = disclosure(ref)
    source = SourceDocument.from_bytes(raw, company_id=company_id, cik=str(cik), document=document,
                                       document_type=document_type, url=url, capture=capture, accession=ref.accession,
                                       form=ref.form, archive_key=archive_key, disclosed_at=at, disclosed_precision=precision,
                                       disclosed_basis=basis)
    return CapturedPart(prefix, source, raw, encoding)


def archived_part(archive, ref: FilingRef, document: str, text_read: str, *, prefix: str, company_id: str, cik: str,
                  document_type: str, url: str) -> CapturedPart | None:
    """The document's bytes out of the archived full submission, registered when they decode to the text the reader
    parsed; None when the archive lacks the submission or its bytes are not that text."""
    raw = archive.submission_bytes(ref.accession) if archive is not None else None
    data = submission_document(raw, document) if raw else None
    if data is None:
        return None
    return capture_part(data, prefix=prefix, ref=ref, company_id=company_id, cik=cik, document=document,
                        document_type=document_type, url=url, capture="archive",
                        archive_key=archive.raw_submission_key(ref.accession), text_read=text_read)


def file_name(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[-1] or url
