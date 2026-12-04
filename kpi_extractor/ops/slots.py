"""What the publication log serves for the run's companies (the control plane's read-only `l5_slots` operation), and the
decisions the extractor takes from it: which basis and definition a figure belongs to, the slot's head event, and
whether a reading is a first publication, another disclosure of what is served, or a different figure left for review.

References (owner ruling, 2026-12-05): a period with a recorded default basis takes it; otherwise a series the log
already holds (any slot of it, withdrawn ones too) continues the basis_ref and definition_ref its latest period uses,
`legacy:unknown` included. Only a series with no observation in the log gets new ones, named as contracts 3.2 and the
backend's tests name them: `def:<company_id>:<group_key>:<kpi_key>:1` and `basis:<company_id>:<group_key>:1`.
The extractor never corrects a served figure on its own: a different value at a served slot is logged and left.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ..domain.derivation import exact


def definition_name(company_id: str, group_key: str, kpi_key: str) -> str:
    return f"def:{company_id}:{group_key}:{kpi_key}:1"


def basis_name(company_id: str, group_key: str) -> str:
    return f"basis:{company_id}:{group_key}:1"


@dataclass(frozen=True)
class Decision:
    action: str                       # "publish" | "add" | "skip"
    basis_ref: str | None = None
    definition_ref: str | None = None
    predecessor_event_id: str | None = None
    reason_code: str = "first_disclosure"
    related_event_ids: tuple[str, ...] = ()
    observation_id: str | None = None  # "add": the served observation the evidence joins
    why: str = ""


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

    # --- decisions --------------------------------------------------------------------------------------------------

    def decide(self, company: str, row: dict) -> Decision:
        basis = self.basis_of(company, row)
        definition = self.definition_of(company, row, basis)
        head = self.head(company, row, basis)
        if head is None:
            return Decision("publish", basis, definition)
        if head.get("head_type") == "WITHDRAW" or head.get("observation_id") is None:
            return Decision("publish", basis, definition, head["head_event_id"], "republish", (head["head_event_id"],))
        if same_figure(head, row):
            return Decision("add", basis, definition, observation_id=head["observation_id"])
        return Decision("skip", basis, definition, why=f"the slot serves {head.get('value')} {head.get('unit')}, the reading "
                                                       f"gives {row['value']}: a different figure is left for review")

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
            self.slots[_slot_key(observation["company_id"], observation["group_key"], observation["kpi_key"],
                                 observation["fiscal_year"], observation["fiscal_period"], observation["basis_ref"])] = {
                **{name: observation[name] for name in ("company_id", "group_key", "kpi_key", "fiscal_year",
                                                        "fiscal_period", "basis_ref", "unit", "currency", "definition_ref",
                                                        "value")},
                "head_event_id": event["event_id"], "head_type": event.get("type"),
                "observation_id": event["observation_id"], "available_at": at[0], "available_precision": at[1],
                "available_confidence": at[2], "available_zone": at[3]}


def same_figure(slot: dict, row: dict) -> bool:
    """The served observation is this reading's figure: the same exact value, unit and currency."""
    try:
        return exact(Decimal(str(slot["value"]))) == exact(row["value"]) and slot.get("unit") == row.get("unit") \
            and (slot.get("currency") or None) == (row.get("currency") or None)
    except (ArithmeticError, TypeError, ValueError, KeyError):
        return False
