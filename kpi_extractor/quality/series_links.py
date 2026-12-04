"""Links between lines that only weak signals suggest: recorded on the rows, never applied.

Equal figures, a reused XBRL member, a similar label or a layout's missing row can suggest that two keys are one
metric. None of them shows that the line's scope, definition and reporting basis stayed the same, and two of them
together show it no better (AGENTS.md, "Identity by evidence"). So a step that finds such a link keeps every original
row and key and only notes the link it would have made. Where keeping both keys would count one figure twice in a
breakdown period, the period is held for review instead of serving mixed lines. Rows the owner decided are never
touched."""
from __future__ import annotations

import json
from typing import Iterable

from .reasons import IDENTITY_UNPROVEN, LINK_PROPOSED, OTHER_PART_NOTE, has


def link_note(target: str, signal: str) -> str:
    """The note that records a link a step did not make: the key it would have continued and the signal it saw."""
    return f"{LINK_PROPOSED} {target} ({signal})"


def proposed(rows: Iterable[dict], target: str, signal: str) -> list[dict]:
    """The rows as they are, each with a note proposing the link; none that already has it or that the owner decided."""
    note = link_note(target, signal)
    return [{**row, "notes": [*(row.get("notes") or []), note]} for row in rows
            if not row.get("owner_decision") and note not in (row.get("notes") or [])]


def held(concerned: Iterable[dict], period: Iterable[dict], target: str, signal: str) -> list[dict]:
    """A breakdown period that an unproven link would leave counting one figure twice: the rows concerned are held with
    the proposed link, and the period's other verified rows are held with them, so no partial breakdown is served."""
    concerned = [row for row in concerned if not row.get("owner_decision")]
    keys = {id(row) for row in concerned}
    note = link_note(target, signal)
    out = []
    for row in concerned:
        notes = list(row.get("notes") or [])
        added = [text for text in (IDENTITY_UNPROVEN, note) if text not in notes]
        if added or row["validation_status"] != "needs_review":
            out.append({**row, "validation_status": "needs_review", "notes": [*notes, *added]})
    for row in period:
        if id(row) in keys or row.get("owner_decision") or row["validation_status"] != "verified":
            continue
        out.append({**row, "validation_status": "needs_review",
                    "notes": [*(row.get("notes") or []), *([] if has(row.get("notes"), "other_part") else [OTHER_PART_NOTE])]})
    return out


def same_reading_twice(values: dict) -> list[dict]:
    """One reading served under two keys in one breakdown period: the same filing, cell and figure. It is left by a
    link an earlier run applied, once the original reading is stored again beside the row the link moved (a filing
    re-read after the link). One figure is then counted twice, so the period is held with the link noted. Only XBRL
    facts and table cells: a chart's locator names a slide and a share, which two slices of one pie can have alike."""
    periods: dict[tuple, list[dict]] = {}
    for row in values.values():
        if row["validation_status"] != "rejected" and row["method"] in ("xbrl", "ai") and row.get("group_kind") == "revenue_breakdown":
            periods.setdefault((row["group_key"], row["fiscal_year"], row["fiscal_period"]), []).append(row)
    out = []
    for rows in periods.values():
        readings: dict[tuple, list[dict]] = {}
        for row in rows:
            if row.get("locator") and float(row["value"]):
                signature = (row.get("source_accession"), json.dumps(row["locator"], sort_keys=True, default=str),
                             float(row["value"]))
                readings.setdefault(signature, []).append(row)
        twice = [found for found in readings.values() if len({row["kpi_key"] for row in found}) > 1]
        for found in twice:
            keys = sorted({row["kpi_key"] for row in found})
            out += held(found, [] if len(twice) > 1 else rows, " or ".join(keys), "one reading under two keys")
    # A period with several such readings is held once: later rows for a key replace earlier ones.
    return list({(row["group_key"], row["kpi_key"], row["fiscal_year"], row["fiscal_period"]): row for row in out}.values())
