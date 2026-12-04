"""Evidence for the automated lane's stored figures, from the same reading (a mixin of the pipeline), with L5
publication on only (steps/publish.py). With it off nothing here runs and no byte more is read.

- XBRL breakdowns (steps/reports.py): each verified breakdown line names its concept and member; its fact is the frame row
  of that concept whose only dimension (consolidation's "operating segments" aside) is that member, over the report's
  period and span, as xbrl/breakdowns.py read it. One such fact (or several printing the same figure) whose value is the
  line's is confirmed in the report's own Inline XBRL document and becomes reproducible `xbrl` evidence; without the
  report's original bytes, or where the document does not state it so, the frame's fact alone gives `partial` evidence.
  A line summed from several members gets none.
- Table cells and sentences: every verified row the run stored with a cell locator (table, row, column) or a quote
  (block, quote, value text) read from one filing's exhibits gets `table` or `text` evidence from that parsed document,
  reopened in the exhibit's original bytes where the archive holds them (sources/capture.py), else `partial`.
- Nine months (contract v2 section 8.1): a fourth quarter domain/derive.py worked out as the year less its first nine
  months names the Q3 row it took them from; its report's nine-month fact of the line's concept and member (the same
  frame rule, a 250 to 290 day span ending at the Q3 period end, the value the Q3 row's locator kept) becomes the
  supporting `9M` observation's evidence, confirmed in that report's own document when the archive holds its bytes.
  The Q3 report is read again from the archive only for this, and only with publication on. A nine months worked out
  as what the other rows leave (a balancing row) has no fact: it stays v1-only.
The rows themselves are untouched: the evidence rides beside them in `self.evidenced`.
"""
from __future__ import annotations

from datetime import date

import pandas as pd

from ..readers.table_evidence import table_evidence
from ..readers.text_evidence import text_evidence
from ..sources.capture import CapturedFiling, file_name
from ..xbrl.evidence import confirm_in_document, fact_from_frame_row, xbrl_evidence
from ..xbrl.labels import _axis_name, local_name
from ..xbrl.model import _NEUTRAL_MEMBERS
from .publish import EvidencedReading
from .publish_derived import DerivedReading, nine_months_row

_SPANS = {True: (330, 400), False: (80, 100)}
NINE_MONTHS = (250, 290)
_NINE_RULE = "year less its first nine months"


def _slot(row: dict) -> tuple:
    return row["group_key"], row["kpi_key"], str(row["fiscal_year"]), row["fiscal_period"]


def breakdown_fact_row(facts: pd.DataFrame, concept: str | None, member: str | None, period_end: date, annual: bool,
                       value: float, span: tuple[int, int] | None = None) -> dict | None:
    """The frame row of a breakdown line's fact (see the module), or None. `span` overrides the quarter's or year's
    days (the nine months')."""
    if not concept or not member or facts is None or len(facts) == 0:
        return None
    columns = [column for column in facts.columns if str(column).startswith("dim_")]
    low, high = span or _SPANS[bool(annual)]
    found = []
    for _, row in facts[facts["concept"] == concept].iterrows():
        start, end = pd.to_datetime(row.get("period_start"), errors="coerce"), pd.to_datetime(row.get("period_end"), errors="coerce")
        if pd.isna(start) or pd.isna(end) or end.date() != period_end or not low <= (end - start).days <= high:
            continue
        dims = {_axis_name(column): str(row[column]) for column in columns if pd.notna(row[column])}
        kept = [m for a, m in dims.items() if (a, local_name(m)) not in _NEUTRAL_MEMBERS]
        if kept == [member] and pd.notna(row.get("numeric_value")):
            found.append(row)
    if not found or len({float(row["numeric_value"]) for row in found}) != 1 or float(found[0]["numeric_value"]) != float(value):
        return None
    return {key: (None if isinstance(item, float) and item != item else item) for key, item in found[0].to_dict().items()}


class AutomatedEvidence:
    """Needs the pipeline's `_l5_company`, `_capture_report`, `_owner_captured`, `evidenced`, `values`, `_documents`."""

    def _l5_xbrl_records(self, ref, facts, records: list[dict], period_end: date, annual: bool) -> None:
        if getattr(self, "_l5_company", None) is None or not records:
            return
        self._capture_report(ref)
        part = (self._owner_captured(ref) or CapturedFiling()).parts.get("")
        for record in records:
            locator = record.get("locator") or {}
            if record.get("method") != "xbrl" or record.get("validation_status") != "verified":
                continue
            row = breakdown_fact_row(facts, locator.get("concept"), locator.get("member"), period_end, annual, record["value"])
            framed = fact_from_frame_row(row) if row is not None else None
            if framed is None:
                continue
            confirmed = confirm_in_document(framed, part.raw) if part is not None else None
            if confirmed is not None:
                self.evidenced.append(EvidencedReading(record, (xbrl_evidence(confirmed, part.source, part.raw),),
                                                       documents=(part.source.payload(),)))
            else:  # no original bytes, or the document does not state it so: the frame's fact alone, partial
                self.evidenced.append(EvidencedReading(record, (xbrl_evidence(framed),)))

    def _l5_keep_exhibit(self, ref, prefix: str, exhibit, raw) -> None:
        """An exhibit's original bytes for a one-filing document (a combined document's prefixes are not the filing's):
        out of the archived submission, when they decode to the text read (sources/capture.py)."""
        self._capture(ref, raw, prefix, getattr(exhibit, "document", None) or file_name(exhibit.url),
                      str(getattr(exhibit, "document_type", "") or "exhibit"), exhibit.url)

    def _l5_cell_records(self) -> None:
        """Table or text evidence for this run's stored verified rows that name a cell or a quote."""
        if getattr(self, "_l5_company", None) is None:
            return
        loaded = getattr(self.store, "_loaded", {})
        have = {_slot(reading.row) for reading in self.evidenced}
        for key, value in self.values.items():
            row = dict(value)
            if row.get("validation_status") != "verified" or dict(loaded.get(key) or {}) == row or _slot(row) in have:
                continue
            accession, locator = row.get("source_accession"), row.get("locator") or {}
            document = self._documents.get(accession)
            captured = (self.__dict__.get("_captured") or {}).get(accession)
            if document is None:
                continue
            place = locator.get("table") if isinstance(locator.get("row"), int) else locator.get("block")
            part = captured.part_of(str(place)) if place and captured else None
            source, raw, encoding = (part.source, part.raw, part.encoding) if part else (None, None, None)
            try:
                if locator.get("table") in document.tables and isinstance(locator.get("col"), int):
                    evidence = table_evidence(document, locator["table"], locator["row"], locator["col"], source, raw,
                                              encoding=encoding)
                elif locator.get("block") in document.blocks and locator.get("quote") and locator.get("value_text"):
                    evidence = text_evidence(document, locator["block"], locator["quote"], locator["value_text"], source, raw,
                                             encoding=encoding)
                else:
                    continue
            except (ValueError, KeyError, IndexError):
                continue
            self.evidenced.append(EvidencedReading(row, (evidence,), documents=(source.payload(),) if source else ()))

    def _l5_written(self) -> list[dict]:
        """The rows this run stored or changed (the outcomes report those without evidence too); [] with publication off."""
        if getattr(self, "_l5_company", None) is None:
            return []
        loaded = getattr(self.store, "_loaded", {})
        return [dict(value) for key, value in self.values.items() if dict(loaded.get(key) or {}) != dict(value)]

    def _l5_nine_months(self, derived: list[dict], reports: list) -> list:
        """The run's derived rows for publication: a fourth quarter worked out as the year less its first nine months
        carries those nine months as a supporting input with their own XBRL evidence (see the module) where the Q3
        report states them as one fact; the rest stay as they are. Nothing is read with publication off."""
        if getattr(self, "_l5_company", None) is None:
            return list(derived)
        refs = {ref.accession: ref for ref in reports}
        return [self._l5_nine_months_of(row, refs) if (row.get("locator") or {}).get("derived_as") == _NINE_RULE
                and row.get("validation_status") == "verified" else row for row in derived]

    def _l5_nine_months_of(self, row: dict, refs: dict) -> DerivedReading | dict:
        sources = (row.get("locator") or {}).get("derived_from") or []
        source = sources[1] if len(sources) == 2 else {}
        year, _, period = str(source.get("period") or "").partition(" ")
        q3 = dict(self.values.get((row["group_key"], row["kpi_key"], year, "Q3")) or {})
        locator = q3.get("locator") or {}
        field = "ytd" if year == str(row["fiscal_year"]) else "prior_ytd"
        nine, ref = locator.get(field), refs.get(source.get("accession"))
        if period != "Q3" or field != "ytd" or not isinstance(nine, (int, float)) or ref is None:
            why = ("the nine months are the following year's restated comparative" if field == "prior_ytd" else
                   "the Q3 report the nine months came from is not among this run's reports" if ref is None else
                   "the nine months were worked out from the other rows, not printed as one fact")
            return DerivedReading(row, path="fy_less_9m", hold=why)
        try:
            xbrl = self._xbrl(ref)
            facts = xbrl.facts.to_dataframe() if xbrl is not None else None
        except Exception as error:  # noqa: BLE001 - no facts, no evidence: the v1 row stands
            return DerivedReading(row, path="fy_less_9m", hold=f"the Q3 report's XBRL was not read ({type(error).__name__})")
        end = date.fromisoformat(str(q3.get("period_end"))[:10])
        found = breakdown_fact_row(facts, locator.get("concept"), locator.get("member"), end, False, nine, NINE_MONTHS)
        framed = fact_from_frame_row(found) if found is not None else None
        if framed is None:
            return DerivedReading(row, path="fy_less_9m", hold="the Q3 report states the nine months as no one fact of "
                                                               "the line's concept and member")
        self._capture_report(ref)
        part = (self._owner_captured(ref) or CapturedFiling()).parts.get("")
        confirmed = confirm_in_document(framed, part.raw) if part is not None else None
        evidence = xbrl_evidence(confirmed, part.source, part.raw) if confirmed is not None else xbrl_evidence(framed)
        supporting = EvidencedReading(nine_months_row(row, nine, end, ref.accession, ref.filed), (evidence,),
                                      documents=(part.source.payload(),) if confirmed is not None else (),
                                      path="fy_less_9m", role="supporting")
        return DerivedReading(row, {"9M": supporting}, path="fy_less_9m")
