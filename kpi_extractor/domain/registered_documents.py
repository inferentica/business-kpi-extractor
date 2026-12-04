"""Registered source documents (contract v2 section 2, `publication.source_documents`): the registration a request carries
for each document its evidence cites, and how an evidence record's envelope copies it.

`Observation -> Evidence -> Registered source document -> Archived source`. A registration is a plain dict with the
contract's fields; the sources lane (`sources/documents.py`) produces them, and this module only checks and reads them,
so the request builder (ops/publication.py) and the owner's evidence (owner/evidence.py) judge them one way.
"""
from __future__ import annotations

import hashlib
import re

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
REQUIRED = ("document_ref", "company_id", "document", "document_type", "url", "content_sha256", "byte_length", "capture",
            "disclosed_precision", "disclosed_basis")
FIELDS = (*REQUIRED, "cik", "accession", "form", "archive_key", "disclosed_at", "ingested_at", "ingested_precision")
CAPTURES = ("archive", "download", "fixture")
BASES = ("edgar_acceptance", "filing_date", "company_site", "unknown")
EDGAR_ZONE = "America/New_York"


def document_ref_of(company_id: str, accession: str | None, document: str, content_sha256: str) -> str:
    """`doc_` + SHA-256 of the company, the accession (empty outside EDGAR), the file and its bytes' hash, joined by `|`
    (the separator the backend's shared fixtures use). Other bytes are another document."""
    text = "|".join((company_id, accession or "", document, content_sha256))
    return "doc_" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def registration_problem(doc: dict) -> str | None:
    """What makes a registration fail section 2, or None."""
    missing = [name for name in REQUIRED if doc.get(name) in (None, "")]
    if missing:
        return f"source document lacks {', '.join(missing)}"
    unknown = sorted(set(doc) - set(FIELDS))
    if unknown:
        return f"source document carries unknown fields: {', '.join(unknown)}"
    if not _HEX64.match(str(doc["content_sha256"])):
        return "source document content_sha256 is not a SHA-256"
    if not isinstance(doc["byte_length"], int) or isinstance(doc["byte_length"], bool) or doc["byte_length"] < 0:
        return "source document byte_length is not a byte count"
    if doc["document_ref"] != document_ref_of(doc["company_id"], doc.get("accession"), doc["document"], doc["content_sha256"]):
        return "source document_ref is not the hash of its company, accession, document and content"
    if doc["capture"] not in CAPTURES:
        return "source document capture is archive, download or fixture"
    if doc["capture"] == "archive" and not doc.get("archive_key"):
        return "an archived source document names its archive_key"
    if doc["disclosed_basis"] not in BASES:
        return "source document disclosed_basis is edgar_acceptance, filing_date, company_site or unknown"
    if doc["disclosed_precision"] not in ("second", "date", "unknown"):
        return "source document disclosed_precision is second, date or unknown"
    if (doc["disclosed_basis"] == "unknown") != (doc.get("disclosed_at") is None):
        return "a source document's disclosure is known exactly when its basis is"
    return None


def envelope_fields(doc: dict) -> dict:
    """The evidence envelope's document and disclosure fields, copied from the registration: never the ingestion time
    for the disclosure, and the EDGAR zone only for an EDGAR filing date."""
    basis = doc["disclosed_basis"]
    return {
        "document_ref": doc["document_ref"], "accession": doc.get("accession"), "document": doc["document"],
        "document_sha256": doc["content_sha256"], "archive_key": doc.get("archive_key"),
        "source_published_at": doc.get("disclosed_at"), "source_published_precision": doc["disclosed_precision"],
        "source_published_confidence": "unknown" if basis == "unknown" else "source",
        "source_published_zone": EDGAR_ZONE if basis == "filing_date" and doc["disclosed_precision"] == "date" else None,
        "ingested_at": doc.get("ingested_at"), "ingested_precision": doc.get("ingested_precision") or "unknown",
    }


def evidence_document_problem(evidence: dict, doc: dict | None, company_id: str | None) -> str | None:
    """Whether an evidence payload cites its registered document as the backend requires (section 2): the same company,
    bytes, accession and file, and the document's disclosure as its own."""
    if doc is None:
        return f"evidence cites document {evidence.get('document_ref')} that is not registered"
    if company_id is not None and doc["company_id"] != company_id:
        return f"evidence of {company_id} cites a document of {doc['company_id']}"
    if evidence.get("document_sha256") != doc["content_sha256"]:
        return "evidence document_sha256 is not its document's content_sha256"
    if (evidence.get("accession") or None) != (doc.get("accession") or None) or evidence.get("document") != doc["document"]:
        return "evidence accession and document are not its registered document's"
    if evidence.get("source_published_at") != doc.get("disclosed_at") or \
            evidence.get("source_published_precision") != doc["disclosed_precision"]:
        return "evidence source_published_at and precision are not its document's disclosure"
    return None
