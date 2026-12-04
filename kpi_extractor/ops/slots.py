"""What the publication log serves for the run's companies (the control plane's read-only `l5_slots` operation), and the
decisions the extractor takes from it: which basis and definition a figure belongs to, the slot's head event, and
whether a reading is a first publication, another disclosure of what is served, or a different figure left for review.

References (owner ruling, 2026-12-05): a period with a recorded default basis takes it; otherwise a series the log
already holds (any slot of it, withdrawn ones too) continues the basis_ref and definition_ref its latest period uses,
`legacy:unknown` included. Only a series with no observation in the log gets new ones, named as contracts 3.2 and the
backend's tests name them: `def:<company_id>:<group_key>:<kpi_key>:1` and `basis:<company_id>:<group_key>:1`.
The extractor never corrects a served figure on its own: a different value at a served slot is logged and left.

Continuity (contract v2 section 8.2): equal value, unit and currency never make two printings one observation. A reading
joins an observation already served only on a basis the extractor can state truthfully: `xbrl_fact` (an XBRL record of
the same concept and dimensions as reproducible XBRL evidence the observation already has, ending on its period end) or
`mapping` (the same owner `mapping_ref` as reproducible evidence it already has, naming its own series). A new period of
a series the log already holds is published only with an owner `mapping_ref` naming the series, or XBRL evidence of the
concept and dimensions of the series' earlier native XBRL evidence; a new series needs none. Anything else is held
(`continuity_unestablished`, `attachment_unestablished`), never published: Phase 3 resolves identity. `legacy:unknown`
stays unknown: a legacy-only series has no native evidence, so only an owner mapping continues it.

What the observation already holds comes from `l5_slots` (contract v2 section 8.7): each slot's `xbrl_identity`
(`{concept, dimensions}` of its reproducible XBRL evidence, or null), its `mapping_refs` (the owner mappings its
reproducible records cite) and its `role` ("supporting" or null). A slot answer without them attaches nothing. Besides
the mapping and XBRL supports, a reproducible derivation by a period rule continues its series (its inputs are the
series' own periods); supporting observations are no served series and need no continuation.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal

from ..domain.derivation import exact


def definition_name(company_id: str, group_key: str, kpi_key: str) -> str:
    return f"def:{company_id}:{group_key}:{kpi_key}:1"


def basis_name(company_id: str, group_key: str) -> str:
    return f"basis:{company_id}:{group_key}:1"


_MAPPING = re.compile(r"^sources:v[0-9]+:(?P<line>[^@]+)@")


def names_series(mapping_ref: str | None, row: dict) -> bool:
    """Whether an owner mapping reference (`sources:v<n>:<group>.<kpi>@<hash>`) names the row's own series."""
    match = _MAPPING.match(mapping_ref or "")
    return match is not None and match["line"] == f"{row['group_key']}.{row['kpi_key']}"


PERIOD_RULES = ("q4_from_fy_less_q1_q3", "q4_from_fy_less_9m", "h2_from_fy_less_h1", "fy_from_quarters")


def _identity(evidence) -> tuple[str, str] | None:
    """(concept, dimensions as canonical JSON) of a reproducible XBRL record, or None."""
    payload = evidence.payload()
    if payload.get("kind") != "xbrl" or payload.get("completeness") != "reproducible":
        return None
    locator = payload.get("locator") or {}
    return (locator["concept"], json.dumps(locator.get("dimensions") or {}, sort_keys=True)) if locator.get("concept") else None


def _held_identity(slot: dict) -> tuple[str, str] | None:
    """The slot's `xbrl_identity` as (concept, dimensions JSON), or None."""
    identity = slot.get("xbrl_identity")
    if not isinstance(identity, dict) or not identity.get("concept"):
        return None
    return identity["concept"], json.dumps(identity.get("dimensions") or {}, sort_keys=True)


def _period_rule(evidence) -> bool:
    payload = evidence.payload()
    return payload.get("kind") == "derivation" and payload.get("completeness") == "reproducible" \
        and (payload.get("locator") or {}).get("rule") in PERIOD_RULES


def _period_end(evidence) -> str | None:
    period = (evidence.payload().get("locator") or {}).get("period") or {}
    return str(period.get("end") or period.get("instant") or "")[:10] or None


@dataclass(frozen=True)
class Decision:
    action: str                       # "publish" | "add" | "hold"
    basis_ref: str | None = None
    definition_ref: str | None = None
    predecessor_event_id: str | None = None
    reason_code: str = "first_disclosure"
    related_event_ids: tuple[str, ...] = ()
    observation_id: str | None = None  # "add": the served observation the evidence joins
    why: str = ""
    reason: str = ""                  # "hold": continuity_unestablished | attachment_unestablished | served_figure_differs
    added: tuple = ()                 # "add": ((evidence, continuity), ...) for the records whose continuity is stated


_RANK = {"Q1": 1, "H1": 2, "Q2": 2, "Q3": 3, "Q4": 4, "H2": 4, "FY": 5}


def _slot_key(company: str, group: str, kpi: str, year, period: str, basis: str) -> tuple:
    return company, group, kpi, str(year), period, basis


class SlotBook:
    """The `l5_slots` answer, kept for the run and moved forward by each committed batch (`record`)."""

    def __init__(self, answer: dict | None, company_id: str | None = None):
        answer = (answer or {}).get("result", answer or {})
        self.slots: dict[tuple, dict] = {}
        for slot in answer.get("slots") or []:
            self.slots[_slot_key(slot["company_id"], slot["group_key"], slot["kpi_key"], slot["fiscal_year"],
                                 slot["fiscal_period"], slot["basis_ref"])] = dict(slot)
        self.defaults = {(d["company_id"], d["group_key"], str(d["fiscal_year"]), d["fiscal_period"]): d["basis_ref"]
                         for d in answer.get("basis_defaults") or []}
        known = {key[0] for key in self.slots} | {key[0] for key in self.defaults}
        self.company_id = company_id or answer.get("company_id") or (next(iter(known)) if len(known) == 1 else None)

    @classmethod
    def load(cls, control, company_id: str | None = None) -> "SlotBook":
        return cls(control.call("l5_slots"), company_id)

    # --- references -------------------------------------------------------------------------------------------------

    def _series(self, company: str, row: dict) -> list[dict]:
        """The series' slots, latest period last."""
        slots = [slot for key, slot in self.slots.items() if key[:3] == (company, row["group_key"], row["kpi_key"])]
        return sorted(slots, key=lambda slot: (int(str(slot["fiscal_year"])[:4]) if str(slot["fiscal_year"])[:4].isdigit()
                                               else 0, _RANK.get(slot["fiscal_period"], 0)))

    def basis_of(self, company: str, row: dict) -> str:
        year, period = str(row["fiscal_year"]), row["fiscal_period"]
        if basis := self.defaults.get((company, row["group_key"], year, period)):
            return basis
        served = [key[5] for key in self.slots if key[:5] == (company, row["group_key"], row["kpi_key"], year, period)]
        if len(served) == 1:
            return served[0]
        series = self._series(company, row)
        return series[-1]["basis_ref"] if series else basis_name(company, row["group_key"])

    def definition_of(self, company: str, row: dict, basis: str) -> str:
        head = self.head(company, row, basis)
        if head and head.get("definition_ref"):
            return head["definition_ref"]
        series = [slot for slot in self._series(company, row) if slot.get("definition_ref")]
        return series[-1]["definition_ref"] if series else definition_name(company, row["group_key"], row["kpi_key"])

    def head(self, company: str, row: dict, basis: str) -> dict | None:
        return self.slots.get(_slot_key(company, row["group_key"], row["kpi_key"], row["fiscal_year"], row["fiscal_period"],
                                        basis))

    def series_xbrl(self, company: str, row: dict) -> set[tuple[str, str]]:
        """The (concept, dimensions) of the series' earlier native reproducible XBRL evidence (`xbrl_identity`)."""
        return {identity for slot in self._series(company, row) if (identity := _held_identity(slot)) is not None}

    # --- decisions --------------------------------------------------------------------------------------------------

    def continues(self, company: str, row: dict, evidence=()) -> str | None:
        """None when the reading may publish a new period of its series (a new series, an owner mapping naming the series,
        or XBRL evidence of the series' concept and dimensions); otherwise why not (contract v2 section 8.2)."""
        series = [slot for slot in self._series(company, row) if slot.get("role") != "supporting"]
        if not series:
            return None
        known = self.series_xbrl(company, row)
        for item in evidence:
            if names_series(item.mapping_ref, row) or (_identity(item) is not None and _identity(item) in known) \
                    or _period_rule(item):
                return None
        legacy = all(slot.get("basis_ref") == "legacy:unknown" for slot in series)
        return (f"{'a legacy-only' if legacy else 'the'} series already has observations and the reading names no owner "
                f"mapping of the series" + ("" if legacy else " nor its XBRL concept and dimensions"))

    def attach(self, head: dict, row: dict, evidence=()) -> tuple[tuple, str]:
        """((evidence, continuity), ...) for each record that may join the served observation, and why none may."""
        if "xbrl_identity" not in head and "mapping_refs" not in head:
            return (), "l5_slots names no identity of the served observation, so no continuity can be stated"
        held, mapped = _held_identity(head), set(head.get("mapping_refs") or ())
        added = []
        for item in evidence:
            if held is not None and _identity(item) == held and _period_end(item) == str(row.get("period_end"))[:10]:
                added.append((item, {"basis": "xbrl_fact"}))
            elif item.mapping_ref and item.mapping_ref in mapped and names_series(item.mapping_ref, row):
                added.append((item, {"basis": "mapping"}))
        return tuple(added), ("" if added else "no record is the served observation's XBRL fact or owner mapping: equal "
                                               "numbers never make two printings one observation")

    def decide(self, company: str, row: dict, evidence=()) -> Decision:
        basis = self.basis_of(company, row)
        definition = self.definition_of(company, row, basis)
        head = self.head(company, row, basis)
        if head is not None and head.get("head_type") != "WITHDRAW" and head.get("observation_id") is not None:
            if not same_figure(head, row):
                return Decision("hold", basis, definition, reason="served_figure_differs",
                                why=f"the slot serves {head.get('value')} {head.get('unit')}, the reading gives "
                                    f"{row['value']}: a different figure is left for review")
            added, why = self.attach(head, row, evidence)
            if not added:
                return Decision("hold", basis, definition, reason="attachment_unestablished", why=why)
            return Decision("add", basis, definition, observation_id=head["observation_id"], added=added)
        if why := self.continues(company, row, evidence):
            return Decision("hold", basis, definition, reason="continuity_unestablished", why=why)
        if head is None:
            return Decision("publish", basis, definition)
        return Decision("publish", basis, definition, head["head_event_id"], "republish", (head["head_event_id"],))

    def record(self, request: dict, answer: dict | None, available: dict[str, tuple[str, str, str, str | None]]) -> None:
        """A committed batch's new heads: each event's observation now heads its slot. `available` gives, per observation
        ref, (availability, precision, confidence, zone) from its evidence."""
        result = (answer or {}).get("result", answer or {})
        refs = result.get("observations") or {}
        by_id = {refs.get(o["ref"]): o for o in request.get("observations") or [] if refs.get(o["ref"])}
        for event in result.get("events") or []:
            observation = by_id.get(event.get("observation_id"))
            if observation is None or event.get("type") == "WITHDRAW":
                continue
            at = available.get(observation["ref"], (None, "unknown", "unknown", None))
            proven = [e for e in observation.get("evidence") or [] if e.get("completeness") == "reproducible"]
            xbrl = next(({"concept": e["locator"]["concept"], "dimensions": e["locator"].get("dimensions") or {}}
                         for e in proven if e["kind"] == "xbrl"), None)
            mapped = sorted({e["mapping_ref"] for e in proven if e.get("mapping_ref")})
            self.slots[_slot_key(observation["company_id"], observation["group_key"], observation["kpi_key"],
                                 observation["fiscal_year"], observation["fiscal_period"], observation["basis_ref"])] = {
                **{name: observation[name] for name in ("company_id", "group_key", "kpi_key", "fiscal_year",
                                                        "fiscal_period", "basis_ref", "unit", "currency", "definition_ref",
                                                        "value")},
                "head_event_id": event["event_id"], "head_type": event.get("type"),
                "observation_id": event["observation_id"], "available_at": at[0], "available_precision": at[1],
                "available_confidence": at[2], "available_zone": at[3], "role": observation.get("role"), "xbrl_identity": xbrl, "mapping_refs": mapped}


def same_figure(slot: dict, row: dict) -> bool:
    """The served observation is this reading's figure: the same exact value, unit and currency."""
    try:
        return exact(Decimal(str(slot["value"]))) == exact(row["value"]) and slot.get("unit") == row.get("unit") \
            and (slot.get("currency") or None) == (row.get("currency") or None)
    except (ArithmeticError, TypeError, ValueError, KeyError):
        return False
