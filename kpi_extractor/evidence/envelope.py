"""The common evidence envelope (contracts 4.1, docs/architecture/quotiva-v2-evidence.md section 3)."""
from __future__ import annotations

from dataclasses import dataclass

from .locators import DerivationLocator, LegacyLocator, PageLocator, TableLocator, TextLocator, XbrlLocator

CONTRACT_VERSION = 2
Locator = XbrlLocator | TableLocator | TextLocator | PageLocator | DerivationLocator | LegacyLocator


@dataclass(frozen=True)
class ModelRef:
    name: str
    revision: str
    role: str = "read"                # "read" | "locate" | "structure"


@dataclass(frozen=True)
class Verification:
    """The reader reopened its own locator in the registered bytes and found this printed text."""
    reopened_text: str
    reader_version: str
    method: str = "reopened"


@dataclass(frozen=True)
class Evidence:
    locator: Locator
    printed_text: str | None
    reader: str
    reader_version: str
    reader_config: str
    source_published_at: str | None
    source_published_precision: str = "unknown"      # "second" | "date" | "unknown"
    source_published_confidence: str = "unknown"     # "source" | "stored" | "unknown"
    source_published_zone: str | None = None
    completeness: str = "partial"                    # "reproducible" | "partial"
    disclosure_role: str = "direct"                  # "direct" | "comparative" | "recast"
    document_ref: str | None = None
    accession: str | None = None
    document: str | None = None
    document_sha256: str | None = None
    archive_key: str | None = None
    unit_text: str | None = None
    scale_text: str | None = None
    ingested_at: str | None = None
    ingested_precision: str = "unknown"
    ingested_confidence: str = "unknown"
    models: tuple[ModelRef, ...] = ()
    mapping_ref: str | None = None
    verification: Verification | None = None

    @property
    def kind(self) -> str:
        return self.locator.kind

    def payload(self) -> dict:
        """The record as the backend's request carries it; absent optional fields are left out."""
        data = {
            "kind": self.kind, "document_ref": self.document_ref, "accession": self.accession, "document": self.document,
            "document_sha256": self.document_sha256, "archive_key": self.archive_key, "printed_text": self.printed_text,
            "unit_text": self.unit_text, "scale_text": self.scale_text, "source_published_at": self.source_published_at,
            "source_published_precision": self.source_published_precision,
            "source_published_zone": self.source_published_zone,
            "source_published_confidence": self.source_published_confidence, "ingested_at": self.ingested_at,
            "ingested_precision": self.ingested_precision, "ingested_confidence": self.ingested_confidence,
            "reader": self.reader, "reader_version": self.reader_version, "reader_config": self.reader_config,
            "models": [{"name": m.name, "revision": m.revision, "role": m.role} for m in self.models] or None,
            "mapping_ref": self.mapping_ref, "disclosure_role": self.disclosure_role, "completeness": self.completeness,
            "verification": ({"method": self.verification.method, "reopened_text": self.verification.reopened_text,
                              "reader_version": self.verification.reader_version} if self.verification else None),
            "locator": self.locator.payload(),
        }
        if data["ingested_confidence"] == "unknown":
            data.pop("ingested_confidence")
        return {key: value for key, value in data.items() if value is not None}
