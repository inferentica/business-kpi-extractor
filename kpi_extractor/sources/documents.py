"""Source-document registration (evidence contract v2, section 2) and the helpers every evidence builder shares.

`SourceDocument` is the record a request's `source_documents` section carries for each document its evidence cites: which
filing file, the SHA-256 of the exact bytes a reader read, how they were captured, and when the issuer made it public. It
holds no network code: fetching stays in `sources/sec.py` and `sources/archive.py`.

`assemble_evidence` is the one place an evidence envelope is finished: a record is `reproducible` only when the reader
reopened its own locator in bytes whose hash is the registered document's and found the printed text again; in every
other case it is `partial`, never claimed otherwise.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ..domain.registered_documents import document_ref_of
from ..evidence import Evidence, ModelRef, Verification, evidence_problem

CAPTURES = ("archive", "download", "fixture")
PRECISIONS = ("second", "date", "unknown")
BASES = ("edgar_acceptance", "filing_date", "company_site", "unknown")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_FALLBACK_VERSION = "1.0.0"  # pyproject.toml's version, for a checkout that is not installed


@lru_cache(maxsize=1)
def reader_version() -> str:
    """The code version a reader records: the extractor's version and, where the code runs from a git checkout (or
    GITHUB_SHA names it), its commit: `1.0.0+g1a2b3c4d5e6f`. Without either, the version alone."""
    import os
    from importlib import metadata
    try:
        version = metadata.version("business-kpi-extractor")
    except metadata.PackageNotFoundError:
        version = _FALLBACK_VERSION
    commit = (os.environ.get("GITHUB_SHA") or "").strip()[:12]
    if not commit:
        try:
            out = subprocess.run(["git", "rev-parse", "--short=12", "HEAD"], cwd=Path(__file__).resolve().parent,
                                 capture_output=True, text=True, timeout=5, check=False)
            commit = out.stdout.strip() if out.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            commit = ""
    return f"{version}+g{commit}" if re.fullmatch(r"[0-9a-f]{7,40}", commit) else version


@dataclass(frozen=True)
class SourceDocument:
    company_id: str
    cik: str
    accession: str | None
    document: str                  # the exact file inside the filing, or the URL for a company document
    document_type: str             # 10-K, 10-Q, EX-99.1, xbrl-instance, presentation, ...
    form: str | None
    url: str
    content_sha256: str            # SHA-256 of the exact bytes the reader read
    byte_length: int
    capture: str                   # "archive" | "download" | "fixture"
    archive_key: str | None = None
    disclosed_at: str | None = None
    disclosed_precision: str = "unknown"
    disclosed_basis: str = "unknown"
    ingested_at: str | None = None
    ingested_precision: str = "unknown"

    def __post_init__(self) -> None:
        if not _HEX64.match(self.content_sha256 or ""):
            raise ValueError("content_sha256 is not a SHA-256")
        if self.capture not in CAPTURES:
            raise ValueError(f"capture is not one of {CAPTURES}")
        if self.capture == "archive" and not self.archive_key:
            raise ValueError("an archive capture names its archive_key")
        if self.capture != "archive" and self.archive_key:
            raise ValueError("only an archive capture has an archive_key (a download is never the archived original)")
        if self.disclosed_precision not in PRECISIONS or self.ingested_precision not in PRECISIONS:
            raise ValueError(f"precision is not one of {PRECISIONS}")
        if self.disclosed_basis not in BASES:
            raise ValueError(f"disclosed_basis is not one of {BASES}")
        if (self.disclosed_at is None) != (self.disclosed_precision == "unknown"):
            raise ValueError("a disclosure time has a precision, and an unknown precision has no time")
        if self.byte_length < 0:
            raise ValueError("byte_length is negative")

    @classmethod
    def from_bytes(cls, raw: bytes, *, company_id: str, cik: str, document: str, document_type: str, url: str,
                   capture: str, accession: str | None = None, form: str | None = None, archive_key: str | None = None,
                   disclosed_at: str | None = None, disclosed_precision: str = "unknown", disclosed_basis: str = "unknown",
                   ingested_at: str | None = None, ingested_precision: str = "unknown") -> "SourceDocument":
        """The record for these exact bytes: the hash and length are computed here, never passed in."""
        return cls(company_id=company_id, cik=str(cik), accession=accession, document=document, document_type=document_type,
                   form=form, url=url, content_sha256=hashlib.sha256(raw).hexdigest(), byte_length=len(raw), capture=capture,
                   archive_key=archive_key, disclosed_at=disclosed_at, disclosed_precision=disclosed_precision,
                   disclosed_basis=disclosed_basis, ingested_at=ingested_at, ingested_precision=ingested_precision)

    @property
    def document_ref(self) -> str:
        return document_ref_of(self.company_id, self.accession, self.document, self.content_sha256)

    def matches(self, raw: bytes | None) -> bool:
        """Whether these are the registered bytes (a reader never claims a reopening in any others)."""
        return raw is not None and len(raw) == self.byte_length and hashlib.sha256(raw).hexdigest() == self.content_sha256

    def payload(self) -> dict:
        """The record as the request's `source_documents` section carries it; absent optional fields are left out."""
        data = {"document_ref": self.document_ref, "company_id": self.company_id, "cik": self.cik,
                "accession": self.accession, "document": self.document, "document_type": self.document_type,
                "form": self.form, "url": self.url, "content_sha256": self.content_sha256, "byte_length": self.byte_length,
                "capture": self.capture, "archive_key": self.archive_key, "disclosed_at": self.disclosed_at,
                "disclosed_precision": self.disclosed_precision, "disclosed_basis": self.disclosed_basis,
                "ingested_at": self.ingested_at, "ingested_precision": self.ingested_precision}
        return {key: value for key, value in data.items() if value is not None}

    def envelope_fields(self) -> dict:
        """The evidence envelope's document fields, copied from the registration. The publication time is the
        disclosure's, never the ingestion time (which would claim the issuer published when Quotiva fetched)."""
        return {"document_ref": self.document_ref, "accession": self.accession, "document": self.document,
                "document_sha256": self.content_sha256, "archive_key": self.archive_key,
                "source_published_at": self.disclosed_at, "source_published_precision": self.disclosed_precision,
                "source_published_confidence": "unknown" if self.disclosed_basis == "unknown" else "source"}


def assemble_evidence(*, locator, printed_text: str | None, reader: str, reader_config: str,
                      source: SourceDocument | None, reopened_text: str | None, disclosure_role: str = "direct",
                      unit_text: str | None = None, scale_text: str | None = None, models: tuple[ModelRef, ...] = (),
                      mapping_ref: str | None = None, version: str | None = None) -> Evidence:
    """The evidence envelope for a reading. `reopened_text` is what the reader found when it reopened `locator` in
    bytes whose hash is `source.content_sha256` (None when it could not, or the bytes were not available). The record
    is `reproducible` only when that text equals the printed text, the document is registered and the result passes the
    contract's checks; otherwise `partial`, which is kept and shown but never enough to publish."""
    version = version or reader_version()
    fields = source.envelope_fields() if source else {}
    base = dict(locator=locator, printed_text=printed_text, reader=reader, reader_version=version,
                reader_config=reader_config, disclosure_role=disclosure_role, unit_text=unit_text, scale_text=scale_text,
                models=models, mapping_ref=mapping_ref, **({"source_published_at": None} | fields))
    if source is not None and printed_text and reopened_text == printed_text:
        proven = Evidence(**base, completeness="reproducible",
                          verification=Verification(reopened_text=reopened_text, reader_version=version))
        if evidence_problem(proven.payload()) is None:
            return proven
    return Evidence(**base, completeness="partial")
