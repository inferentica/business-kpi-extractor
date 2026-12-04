"""The evidence of each figure the owner-locked refresh writes, built from the reading itself (a mixin of OwnerRefresh).

When the run kept the bytes it read (`capture`, steps/owner_inputs.py: only with L5 publication on), each written row's
reading becomes a typed evidence record from the same parsed document and fact the figure came from: the table cell
(readers/table_evidence.py), the sentence (readers/text_evidence.py) or the XBRL fact confirmed in the filing's own
document (xbrl/evidence.py). Its `mapping_ref` names the owner source mapping that chose the place. The rows stay
exactly as before: the evidence rides beside them in `OwnerPlan.evidence`, keyed by the row object.

A fourth quarter or second half the refresh works out has no reading of its own: it gets no evidence here, and becomes
a derivation only when publication knows its inputs' observations and serving events (steps/publish_derived.py). A
fourth quarter worked out as the year less the Q3 report's nine months keeps both readings' evidence (`OwnerPlan.derived`,
`derived_inputs`): the nine months become a supporting observation the derivation cites (contract v2 section 8.1).
"""
from __future__ import annotations

import json
from dataclasses import replace

from ..evidence import Evidence, sha256_hex
from ..readers.table_evidence import table_evidence
from ..readers.text_evidence import text_evidence
from ..xbrl.evidence import confirm_in_document, fact_from_frame_row, xbrl_evidence
from .periods import OwnerPlan, Reading
from .resolve import ONE
from .sources import TableSource, TextSource, XbrlSource, text_mapping_ref


def mapping_ref(line: str, source) -> str:
    """`sources:v2:<line>@<hash>` for a text mapping; `sources:v1:<line>@<hash>` for an XBRL or table source (version 1
    of the stored mapping), the hash over the source as stored."""
    if isinstance(source, TextSource):
        return text_mapping_ref(line, source)
    return f"sources:v1:{line}@{sha256_hex(json.dumps(source.model_dump(mode='json'), sort_keys=True))[:16]}"


def reading_evidence(reading: Reading, document, captured, line: str, role: str = "direct"):
    """(evidence, the captured part it cites or None) for one reading, or None where the reading has no single place.
    Without the original bytes of its document the record is `partial`: located, never claimed reopened."""
    found, source = reading.found, reading.source
    if found.status != ONE or source is None:
        return None
    where = found.locator or {}
    try:
        if isinstance(source, TableSource) and document is not None and where.get("table") is not None:
            part = captured.part_of(where["table"]) if captured else None
            evidence = table_evidence(document, where["table"], where["row"], where["col"], *_bytes(part),
                                      disclosure_role=role, encoding=part.encoding if part else None)
        elif isinstance(source, TextSource) and document is not None and where.get("block"):
            part = captured.part_of(where["block"]) if captured else None
            evidence = text_evidence(document, where["block"], where["quote"], where["value_text"], *_bytes(part),
                                     disclosure_role=role, encoding=part.encoding if part else None)
        elif isinstance(source, XbrlSource) and getattr(found.fact, "row", None) is not None:
            framed = fact_from_frame_row(found.fact.row)
            if framed is None:
                return None
            part = captured.parts.get("") if captured else None
            confirmed = confirm_in_document(framed, part.raw) if part is not None else None
            evidence = (xbrl_evidence(confirmed, part.source, part.raw, disclosure_role=role) if confirmed is not None
                        else xbrl_evidence(framed, disclosure_role=role))   # the frame's fact alone: partial
            part = part if confirmed is not None else None
        else:
            return None
    except (ValueError, KeyError, IndexError):
        return None
    return replace(evidence, mapping_ref=mapping_ref(line, source)), part


def _bytes(part) -> tuple:
    return (part.source, part.raw) if part is not None else (None, None)


class ReadEvidence:
    """Needs OwnerRefresh's `_capture` (ref -> CapturedFiling or None) and `_doc_of`."""

    _capture = None

    def _add_row(self, plan: OwnerPlan, row: dict, line, reading: Reading, role: str = "direct") -> None:
        plan.rows.append(row)
        if self._capture is None or reading.ref is None:
            return
        if reading.origin == "derived":
            inputs = {}
            for name, given in reading.inputs:
                document = self._doc_of(given.ref) if not isinstance(given.source, XbrlSource) else None
                built = reading_evidence(given, document, self._capture(given.ref), line.key, role)
                inputs[name] = (given, *(built if built is not None else (None, None)))
            if inputs:
                plan.derived[id(row)] = (row, inputs)
            return
        document = self._doc_of(reading.ref) if not isinstance(reading.source, XbrlSource) else None
        built = reading_evidence(reading, document, self._capture(reading.ref), line.key, role)
        if built is not None:
            evidence, part = built
            plan.evidence[id(row)] = (row, evidence, part.source if part is not None else None)

    @staticmethod
    def derived_inputs(plan: OwnerPlan) -> list[tuple[dict, dict]]:
        """(row, {input name: (reading, evidence or None, captured part or None)}) for each written derived row whose
        inputs were read in this run."""
        present = {id(row) for row in plan.rows}
        return [entry for key, entry in plan.derived.items() if key in present]

    @staticmethod
    def evidenced(plan: OwnerPlan) -> list[tuple[dict, Evidence, object]]:
        """(row, evidence, source document or None) for each written row that has evidence."""
        present = {id(row) for row in plan.rows}
        return [entry for key, entry in plan.evidence.items() if key in present]
