"""Non-routine financial disclosures worth reading for history (Phase 3 §10.1): 8-K Items 7.01 and 8.01 with Item 9.01
exhibits, 6-Ks and amendments that carry recast or supplemental financial information — selected on their own, never
skipped because an earnings release already exists for the quarter.

Selection is targeted, from the filing list SEC already gives (data.sec.gov submissions: form, items, accession, dates,
primary document and its description) and, for a selected filing, its exhibit list: an 8-K is a candidate when it
reports Item 7.01 or 8.01 with Item 9.01 (furnished or filed exhibits); an Item 2.02 results filing is the earnings
release, read by the release path; Items with no financial exhibit (5.02, 5.07, ...) are not read. A candidate's
exhibits are then kept when their description or file name names a reporting change or financial history (recast,
restated, segment, investor metrics, supplemental, historical, financial information); every other exhibit is left.
Nothing here fetches: the caller fetches the selected exhibits through the SEC rate control.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_HISTORY_WORDS = re.compile(r"recast|restat|segment|investor metric|supplement|historical|financial (?:information|data)|"
                            r"reclassif|reorgani[sz]|realign|annual report|10-k|financial statements", re.I)
_FINANCIAL_ITEMS = {"7.01", "8.01"}


@dataclass(frozen=True)
class Candidate:
    accession: str
    form: str
    filed: str
    accepted: str | None
    items: tuple[str, ...]
    primary: str
    reason: str


def candidates(submissions: dict, since: str = "", until: str = "9999") -> list[Candidate]:
    """The filings of a data.sec.gov submissions document that may carry recast or supplemental history."""
    recent = (submissions.get("filings") or {}).get("recent") or {}
    out = []
    for index, form in enumerate(recent.get("form") or []):
        filed = recent["filingDate"][index]
        if not since <= filed <= until:
            continue
        items = tuple(item.strip() for item in (recent.get("items") or [""])[index].split(",") if item.strip())
        base = form.upper().removesuffix("/A")
        reason = None
        if base == "8-K" and "9.01" in items and _FINANCIAL_ITEMS & set(items) and "2.02" not in items:
            reason = "Item " + ", ".join(sorted(_FINANCIAL_ITEMS & set(items))) + " with Item 9.01 exhibits"
        elif base == "8-K" and "9.01" in items and "2.02" in items and _FINANCIAL_ITEMS & set(items):
            # A results filing that also furnishes other financial exhibits: its non-release exhibits are read as well.
            reason = "results filing with Item " + ", ".join(sorted(_FINANCIAL_ITEMS & set(items))) + " exhibits"
        elif base == "6-K":
            reason = "6-K (foreign private issuer report)"
        elif form.upper().endswith("/A") and base in ("10-K", "10-Q", "20-F", "40-F"):
            reason = "amended periodic report"
        if reason:
            out.append(Candidate(recent["accessionNumber"][index], form, filed, (recent.get("acceptanceDateTime") or [None])[index],
                                 items, recent["primaryDocument"][index], reason))
    return out


def history_exhibits(exhibits: list[dict], filing_text: str = "") -> list[dict]:
    """The exhibits of a selected filing that name a reporting change or financial history: each a dict with `type`,
    `description` and `document` as the filing index lists them. An exhibit the index describes only by its type is
    kept when the filing's own Item 7.01/8.01 text names the change ("presentation materials … announcing a change in
    reportable segments"). Consents, covers and graphics are left."""
    out = []
    stated = bool(_HISTORY_WORDS.search(filing_text or ""))
    for exhibit in exhibits:
        kind = (exhibit.get("type") or "").upper()
        if not kind.startswith("EX-99"):
            continue
        words = f"{exhibit.get('description') or ''} {exhibit.get('document') or ''} {exhibit.get('title') or ''}"
        if _HISTORY_WORDS.search(words) or stated:
            out.append(exhibit)
    return out
