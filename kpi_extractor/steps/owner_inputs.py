"""What an owner-built company's run reads from a filing (a mixin of the pipeline): its XBRL facts, its documents and
their plain text, read by code with no AI. With L5 publication on (steps/publish.py), the exact bytes each document was
parsed from are kept with their source-document registration (sources/capture.py), so the owner refresh can build each
figure's evidence from the very bytes it read. With it off nothing more is kept or read than before.
"""
from __future__ import annotations

import string

from ..documents.document import Document, parse_document
from ..owner.foreign import plain_text
from ..owner.resolve import facts_of
from ..sources.archive import ArchivedExhibit, filing_folder
from ..sources.base import FilingRef
from ..sources.capture import CapturedFiling, capture_part, file_name

_EXHIBITS_RECORD = "exhibits-2.json"  # sources/sec.py's archive record of a filing's exhibits


class OwnerInputs:
    """Needs the pipeline's `source`, `symbol`, `log`, `_xbrl`, `_archive_of` and `_owner_text_cache`; `_l5_company`
    (company_id, cik) turns capture on."""

    _l5_company: tuple[str, str] | None = None

    def _owner_captured(self, ref: FilingRef) -> CapturedFiling | None:
        """The bytes this run read from the filing, registered (None when capture is off or nothing was read)."""
        return getattr(self, "_captured", {}).get(ref.accession)

    def _capture(self, ref: FilingRef, raw, prefix: str, document: str, document_type: str, url: str,
                 archive_key: str | None = None) -> None:
        if self._l5_company is None or not raw:
            return
        company_id, cik = self._l5_company
        captured = self.__dict__.setdefault("_captured", {}).setdefault(ref.accession, CapturedFiling())
        captured.parts[prefix] = capture_part(raw, prefix=prefix, ref=ref, company_id=company_id, cik=cik, document=document,
                                              document_type=document_type, url=url, archive_key=archive_key)

    def _owner_facts(self, ref: FilingRef):
        if ref.exhibits and not getattr(ref.filing, "is_xbrl", True):
            return None  # an interim 6-K report without XBRL (Nebius's review): read from its tables only
        try:
            xbrl = self._xbrl(ref)
        except Exception as error:  # noqa: BLE001 - an unreadable report gives no facts; its lines are flagged
            self.log(f"{self.symbol}: {ref.form} {ref.accession} XBRL not read ({type(error).__name__}: {error})"[:300])
            return None
        if xbrl is not None and self._l5_company is not None:
            self._capture_report(ref)  # the inline document the facts are printed in, for their evidence
        return None if xbrl is None else facts_of(xbrl.facts.to_dataframe())

    def _capture_report(self, ref: FilingRef) -> None:
        captured = self._owner_captured(ref)
        if captured is not None and "" in captured.parts:
            return
        try:
            self._capture(ref, self.source.report_html(ref, self._archive_of(ref)), "", file_name(ref.source_url), ref.form,
                          ref.source_url)
        except Exception as error:  # noqa: BLE001 - no bytes, no evidence: the v1 reading stands
            self.log(f"{self.symbol}: {ref.form} {ref.accession} document not kept for evidence ({type(error).__name__})"[:300])

    def _owner_texts(self, ref: FilingRef) -> list[str]:
        """A 6-K's exhibits as plain text, each once per run."""
        cache = self._owner_text_cache
        if ref.accession not in cache:
            try:
                cache[ref.accession] = [plain_text(raw) for exhibit in ref.exhibits[:6]
                                        if (raw := self.source.exhibit_html(exhibit))]
            except Exception as error:  # noqa: BLE001 - an unreadable 6-K is neither a report nor a release
                self.log(f"{self.symbol}: {ref.form} {ref.accession} not read ({type(error).__name__})"[:300])
                cache[ref.accession] = []
        return cache[ref.accession]

    def _owner_text(self, ref: FilingRef) -> str:
        return " ".join(self._owner_texts(ref))

    def _owner_document(self, ref: FilingRef) -> Document | None:
        """A release's or an interim 6-K report's exhibits, or a report's own document, parsed as they are: no OCR of
        picture pages (that is AI)."""
        try:
            if ref.role != "earnings_release" and not ref.exhibits:
                raw = self.source.report_html(ref, self._archive_of(ref))
                self._capture(ref, raw, "", file_name(ref.source_url), ref.form, ref.source_url)
                return parse_document(raw, ref.source_url)
            combined = None
            for index, exhibit in enumerate(ref.exhibits[:6]):
                raw = self.source.exhibit_html(exhibit)
                if not raw:
                    continue
                prefix = f"{string.ascii_uppercase[index]}_"
                key = (self._archive_of(ref).key(filing_folder(ref.filed, ref.form, ref.accession), _EXHIBITS_RECORD)
                       if isinstance(exhibit, ArchivedExhibit) and self._l5_company is not None else None)
                self._capture(ref, raw, prefix, getattr(exhibit, "document", None) or file_name(exhibit.url),
                              str(getattr(exhibit, "document_type", "") or "exhibit"), exhibit.url, key)
                part = parse_document(raw, exhibit.url, prefix=prefix)
                if combined is None:
                    combined = part
                else:
                    combined.extend(part)
            return combined
        except Exception as error:  # noqa: BLE001 - an unreadable document places nothing; its lines are flagged
            self.log(f"{self.symbol}: {ref.form} {ref.accession} not read ({type(error).__name__}: {error})"[:300])
            return None
