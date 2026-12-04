"""The exact bytes a run read from a filing, registered as source documents (evidence contract v2, section 2).

A reader's evidence is reproducible only against the bytes it parsed, so those bytes are kept with their registration
when they are read, never fetched again later. `capture_part` registers one file: `archive` (with its key) only when the
bytes came out of Quotiva's R2 archive (an exhibit from the archive's exhibits record, or an XBRL instance from its
`xbrl.json`), else `download`. The issuer's disclosure is the filing's EDGAR acceptance time when the filing object
carries it, else its filing date (precision `date`, basis `filing_date`); never the time Quotiva read it.
Nothing here fetches: the run hands over what it already read.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone

from .base import FilingRef
from .documents import SourceDocument


@dataclass(frozen=True)
class CapturedPart:
    """One file of a filing as read: its id prefix in the parsed document ("" for a report's own document, "A_" for a
    release's first exhibit), its registration, and the bytes."""
    prefix: str
    source: SourceDocument
    raw: bytes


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


def capture_part(raw: bytes | str, *, prefix: str, ref: FilingRef, company_id: str, cik: str, document: str,
                 document_type: str, url: str, archive_key: str | None = None) -> CapturedPart:
    """The registration of bytes the run read. A str is the text as read, held as its UTF-8 bytes."""
    data = raw.encode("utf-8") if isinstance(raw, str) else raw
    at, precision, basis = disclosure(ref)
    source = SourceDocument.from_bytes(data, company_id=company_id, cik=str(cik), document=document,
                                       document_type=document_type, url=url,
                                       capture="archive" if archive_key else "download", accession=ref.accession,
                                       form=ref.form, archive_key=archive_key, disclosed_at=at, disclosed_precision=precision,
                                       disclosed_basis=basis)
    return CapturedPart(prefix, source, data)


def file_name(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[-1] or url
