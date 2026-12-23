"""Opaque `doc_k` prompt anonymization and filename-leakage validator (`OD-4`, `P4-14`).

Reuses `kpi_extractor.identity.verifier_contract.opaque_document_map` to build deterministic
1-to-1 mappings from real document keys (filenames, accessions, paths) to opaque `doc_1`, `doc_2`, ...
identifiers for proposer and verifier prompts, then round-trips `doc_k` back to real document keys
for deterministic validation, reopening, and scoring.
"""
from __future__ import annotations

import dataclasses
import re
from typing import Iterable

from ..identity.verifier_contract import VerifierPassage, VerifierRequest, opaque_document_map

_OPAQUE_RE = re.compile(r"^doc_\d+$")
_ACCESSION_RE = re.compile(r"\b\d{10}-\d{2}-\d{6}\b")
_FILENAME_EXT_RE = re.compile(
    r"\b[A-Za-z0-9][A-Za-z0-9._-]{1,}\.(?:htm|html|xml|pdf|xbrl|txt|json|csv)\b",
    re.I,
)

# Locator keys that can carry raw filenames, URLs, paths, accessions, or CIKs.
_SENSITIVE_LOCATOR_KEYS = frozenset({
    "document",
    "doc",
    "filename",
    "file",
    "file_name",
    "path",
    "local_path",
    "raw_path",
    "url",
    "href",
    "uri",
    "accession",
    "accession_number",
    "source_key",
    "source",
    "cik",
})


def _basename(key: str) -> str:
    return key.replace("\\", "/").rsplit("/", 1)[-1]


def _contains_token(text: str, token: str) -> bool:
    """Match a document key/basename without false-positiving short plain-word fixture keys (e.g. 'old'/'new')."""
    if not token or _OPAQUE_RE.match(token):
        return False
    is_filename_like = any(ch in token for ch in ("/", "\\", ".", "-", "_")) or any(ch.isdigit() for ch in token)
    if is_filename_like:
        return token in text
    if len(token) < 5:
        return False
    return bool(re.search(rf"(?<![A-Za-z0-9_]){re.escape(token)}(?![A-Za-z0-9_])", text))


def _value_leaks_filename(value: object, real_docs: Iterable[str]) -> bool:
    if not isinstance(value, str):
        return False
    if _ACCESSION_RE.search(value) or _FILENAME_EXT_RE.search(value):
        return True
    for real in real_docs:
        if not real or _OPAQUE_RE.match(real):
            continue
        if _contains_token(value, real):
            return True
        base = _basename(real)
        if len(base) >= 4 and _contains_token(value, base):
            return True
    return False


def find_filename_leaks(prompt_text: str, real_documents: Iterable[str]) -> list[str]:
    """Return sorted unique leaks of real document keys, basenames, SEC accessions, or filenames."""
    leaks: set[str] = set()
    docs = [str(d) for d in real_documents if d]
    for real in docs:
        if _OPAQUE_RE.match(real):
            continue
        if _contains_token(prompt_text, real):
            leaks.add(real)
        base = _basename(real)
        if len(base) >= 4 and _contains_token(prompt_text, base):
            leaks.add(base)
    for match in _ACCESSION_RE.findall(prompt_text):
        leaks.add(match)
    for match in _FILENAME_EXT_RE.findall(prompt_text):
        leaks.add(match)
    return sorted(leaks)


def assert_no_filename_leaks(prompt_text: str, real_documents: Iterable[str]) -> None:
    """Raise `ValueError` if any real filename, document key, accession, or extension leaks into `prompt_text`."""
    leaks = find_filename_leaks(prompt_text, real_documents)
    if leaks:
        raise ValueError(f"filename/accession leakage detected in prompt: {leaks}")


class DocumentAnonymizer:
    """Deterministic 1-to-1 anonymizer mapping real document keys <-> opaque `doc_1`, `doc_2`, ..."""

    def __init__(self, doc_keys: Iterable[str], *, sort_keys: bool = True):
        unique = [str(k) for k in doc_keys if k]
        ordered = sorted(set(unique)) if sort_keys else list(dict.fromkeys(unique))
        self._to_opaque: dict[str, str] = opaque_document_map(ordered)
        self._to_real: dict[str, str] = {v: k for k, v in self._to_opaque.items()}

    @property
    def to_opaque(self) -> dict[str, str]:
        return dict(self._to_opaque)

    @property
    def to_real(self) -> dict[str, str]:
        return dict(self._to_real)

    @property
    def real_documents(self) -> tuple[str, ...]:
        return tuple(self._to_opaque.keys())

    def anonymize_doc(self, doc_key: str) -> str:
        """Map a real document key to its opaque `doc_k` token (registering it deterministically if unseen)."""
        if not doc_key or _OPAQUE_RE.match(doc_key):
            return doc_key
        if doc_key not in self._to_opaque:
            token = f"doc_{len(self._to_opaque) + 1}"
            self._to_opaque[doc_key] = token
            self._to_real[token] = doc_key
        return self._to_opaque[doc_key]

    def restore_doc(self, token: str) -> str:
        """Map an opaque `doc_k` token back to its real document key (pass-through if unknown)."""
        return self._to_real.get(token, token)

    def _scrub_locator(self, locator: dict | None) -> dict:
        if not isinstance(locator, dict):
            return {}
        real_docs = self.real_documents
        scrubbed: dict = {}
        for key, value in locator.items():
            key_l = str(key).lower()
            if key_l in _SENSITIVE_LOCATOR_KEYS:
                if key_l in ("document", "doc") and isinstance(value, str):
                    scrubbed[key] = self.anonymize_doc(value)
                continue
            if _value_leaks_filename(value, real_docs):
                continue
            if isinstance(value, dict):
                scrubbed[key] = self._scrub_locator(value)
            elif isinstance(value, list):
                scrubbed[key] = [
                    self._scrub_locator(v) if isinstance(v, dict) else v
                    for v in value
                    if not _value_leaks_filename(v, real_docs)
                ]
            else:
                scrubbed[key] = value
        return scrubbed

    def anonymize_context(self, context: list[dict]) -> list[dict]:
        """Return a non-mutating copy of `context` with opaque `doc_k` keys and scrubbed locators."""
        out: list[dict] = []
        for item in context:
            copied = dict(item)
            doc = str(copied.get("document") or "")
            if doc:
                copied["document"] = self.anonymize_doc(doc)
            if "locator" in copied:
                copied["locator"] = self._scrub_locator(copied.get("locator"))
            for key in tuple(copied.keys()):
                if key in ("document", "locator", "text", "role"):
                    continue
                if key.lower() in _SENSITIVE_LOCATOR_KEYS or _value_leaks_filename(copied[key], self.real_documents):
                    del copied[key]
            out.append(copied)
        return out

    def anonymize_verifier_request(self, request: VerifierRequest) -> VerifierRequest:
        """Return a copy of `VerifierRequest` with every `passage.document` replaced by opaque `doc_k`."""
        passages = tuple(
            VerifierPassage(
                id=p.id,
                document=self.anonymize_doc(p.document),
                text=p.text,
                source_role=p.source_role,
                disclosed_at=p.disclosed_at,
                reporting_period=p.reporting_period,
            )
            for p in request.passages
        )
        return dataclasses.replace(request, passages=passages)

    def restore_proposal(self, proposal: dict) -> dict:
        """Return a non-mutating copy of a parsed proposal dict with `doc_k` restored to real document keys."""
        restored = dict(proposal)
        if isinstance(restored.get("documents"), (list, tuple)):
            docs = [self.restore_doc(str(d)) for d in restored["documents"]]
            restored["documents"] = tuple(docs) if isinstance(restored["documents"], tuple) else docs
        if isinstance(restored.get("quotations"), (list, tuple)):
            restored_quotes = []
            for q in restored["quotations"]:
                if isinstance(q, dict):
                    qc = dict(q)
                    if "document" in qc and isinstance(qc["document"], str):
                        qc["document"] = self.restore_doc(qc["document"])
                    if isinstance(qc.get("locator"), dict):
                        loc = dict(qc["locator"])
                        for lk in ("document", "doc"):
                            if isinstance(loc.get(lk), str):
                                loc[lk] = self.restore_doc(loc[lk])
                        qc["locator"] = loc
                    restored_quotes.append(qc)
                else:
                    restored_quotes.append(q)
            restored["quotations"] = tuple(restored_quotes) if isinstance(restored["quotations"], tuple) else restored_quotes
        return restored

    def find_leaks(self, prompt_text: str) -> list[str]:
        """Convenience wrapper around `find_filename_leaks` for this anonymizer's registered real documents."""
        return find_filename_leaks(prompt_text, self.real_documents)
