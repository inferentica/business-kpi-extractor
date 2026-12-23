"""Recast disclosures for an owner-built company: an 8-K (Item 7.01 or 8.01) whose exhibit recasts reported history
(sources/nonroutine.py `recast_filings`), such as Campbell's December 2026 "Segment Information Recast for Change in
Segments", furnished beside its first 10-Q on the new segments.

No figure is read from it and nothing is written: a recast is evidence that a table's basis may have changed, and
whether its lines continue is the owner's decision (owner/restated.py holds the period's new figures where a report's
year-ago column restates them). Each table whose current lines the exhibit names goes to the hand-reading queue (kind
"basis", no period), and the filing is recorded, so it is looked at once. A table that already holds an owner-decided
figure read from a filing filed on or after the recast was decided with the recast public: it is not asked again. An
exhibit naming none of the lines queues one entry for the company.
"""
from __future__ import annotations

import html
import re
from datetime import timedelta

from ..sources.base import FilingRef
from .periods import FilingOutcome, HandRead

RECAST_LOOKBACK = timedelta(days=120)  # about a quarter and its filing weeks: the 8-Ks a run looks at
NOTE = "owner-locked refresh: a recast of reported history, read by code (no AI)"


def _line_names(label: str) -> set[str]:
    """A line's name as a filing prints it: its label without the owner's notes in brackets ("(formerly ...)")."""
    name = re.sub(r"\s*\([^)]*\)", "", label or "").strip()
    return {name.lower()} if len(name) >= 3 else set()


def _plain(raw: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw or ""))).lower()


def recast_checks(refresh, disclosures: list[tuple[FilingRef, str]]) -> tuple[list[HandRead], list[FilingOutcome]]:
    """The hand-reading entries and filing records for recast 8-Ks: each a (filing, its recast exhibits' text)."""
    names: dict[str, set[str]] = {}
    for line in refresh.current_lines().values():
        names.setdefault(line.group, set()).update(_line_names(line.template.get("kpi_label") or ""))
    hand, outcomes = [], []
    for ref, text in disclosures:
        plain = _plain(text)
        named = sorted(group for group, labels in names.items()
                       if any(re.search(rf"(?<!\w){re.escape(label)}(?!\w)", plain) for label in labels))
        decided = {row["group_key"] for row in refresh.values if row.get("owner_decision")
                   and str(row.get("filed_at") or "")[:10] >= ref.filed.isoformat()}
        asked = [group for group in named if group not in decided]
        where = f"{ref.form} {ref.accession} (filed {ref.filed.isoformat()}), " + ", ".join(
            str(getattr(exhibit, "document", "") or getattr(exhibit, "url", "")) for exhibit in ref.exhibits[:3])
        why = (f"the issuer recast reported history in {where}: check each line's scope, definition and basis before "
               "its next period continues it")
        for group in asked or ([] if named else [""]):
            hand.append(HandRead(group, "", "", "", None, "basis", why, ref.accession, ref.source_url))
        notes = [NOTE, (f"queued for the owner's basis check: {', '.join(asked) or 'the company'}" if asked or not named
                        else f"already decided by the owner after it: {', '.join(named)}")]
        outcomes.append(FilingOutcome(ref, "needs_review" if asked or not named else "processed", notes))
    return hand, outcomes
