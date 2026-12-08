"""Coherent basis transitions (Phase 3 §10.4, P3-19): the request records for an issuer's recast of a breakdown onto a
new basis — external revenue versus revenue gross of intersegment sales, an original versus a recast segment set —
built so the backend's atomic boundary (publication.basis_transitions, memberships) can accept them.

Rules, checked here before anything is sent:
- a recast group's replacement set is the members the issuer prints on the new basis for the period; it is complete
  only when the issuer prints the group's total on that basis and the members add up to it exactly (at the printed
  precision): only a complete set may become the period's default basis;
- an incomplete recast is recorded (adopted_for_default false): the original breakdown stays the default and is never
  retired by it;
- linked measures change together: when revenue and a profit measure (Alibaba's adjusted EBITA) are recast on one
  reporting change, the default moves for none of them unless every linked group's set is complete for that period;
- members of the two bases are never mixed: every replacement member is a line of the new basis (its own membership
  record), and the basis states its terms (revenue scope, structure) with the issuer's quotation.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from ..registry.requests import stable_uuid


@dataclass
class Recast:
    group_key: str
    from_basis_ref: str
    to_basis_ref: str
    fiscal_year: str
    fiscal_period: str
    members: dict[str, Decimal]               # kpi_key -> figure printed on the new basis
    printed_total: Decimal | None = None      # the group's total printed on the new basis, None when not printed
    unit: str = "currency"
    currency: str | None = "USD"
    terms: dict = field(default_factory=dict) # {"revenue_scope": "external" | "gross_of_intersegment", "structure": ...}


def complete(recast: Recast) -> tuple[bool, str]:
    if recast.printed_total is None:
        return False, "the issuer prints no total on the new basis for this period"
    total = sum((Decimal(str(v)) for v in recast.members.values()), Decimal(0))
    if total != Decimal(str(recast.printed_total)):
        return False, f"the members add up to {total}, not the printed total {recast.printed_total}"
    return True, ""


def transition_records(company_id: str, recasts: list[Recast], *, known_from: str, evidence_ids: list[str],
                       linked: list[set[str]] = ()) -> tuple[dict, list[str]]:
    """{"bases", "memberships", "basis_transitions"} for the recasts, and why any is not adopted. `linked` lists the
    groups that change together (one reporting change)."""
    notes, bases, memberships, transitions = [], {}, [], []
    complete_of = {}
    for recast in recasts:
        ok, why = complete(recast)
        complete_of[(recast.group_key, recast.fiscal_year, recast.fiscal_period)] = ok
        if not ok:
            notes.append(f"{recast.group_key} {recast.fiscal_year}-{recast.fiscal_period}: {why}")
    for recast in recasts:
        period = (recast.fiscal_year, recast.fiscal_period)
        partners = next((group for group in linked if recast.group_key in group), {recast.group_key})
        adopt = all(complete_of.get((g, *period), False) for g in partners)
        if complete_of[(recast.group_key, *period)] and not adopt:
            notes.append(f"{recast.group_key} {period[0]}-{period[1]}: complete, but a linked measure's recast is not; "
                         "no default moves")
        bases.setdefault(recast.to_basis_ref, {"basis_ref": recast.to_basis_ref, "company_id": company_id,
                                               "group_key": recast.group_key, "label": f"{recast.group_key} (recast)",
                                               "evidence_ids": list(evidence_ids), "terms": dict(recast.terms),
                                               "effective_from": {"fiscal_year": period[0], "fiscal_period": period[1]},
                                               "known_from": known_from})
        for kpi in sorted(recast.members):
            memberships.append({"record_id": stable_uuid(company_id, "membership", recast.to_basis_ref, kpi, *period),
                                "basis_ref": recast.to_basis_ref, "company_id": company_id, "group_key": recast.group_key,
                                "kpi_key": kpi, "action": "member",
                                "effective_from": {"fiscal_year": period[0], "fiscal_period": period[1]},
                                "known_from": known_from, "evidence_ids": list(evidence_ids)})
        record = {"transition_id": stable_uuid(company_id, "transition", recast.group_key, recast.from_basis_ref,
                                               recast.to_basis_ref, *period),
                  "company_id": company_id, "group_key": recast.group_key, "from_basis_ref": recast.from_basis_ref,
                  "to_basis_ref": recast.to_basis_ref, "periods": [{"fiscal_year": period[0], "fiscal_period": period[1]}],
                  "replacement_set": sorted(recast.members), "adopted_for_default": adopt, "known_from": known_from,
                  "evidence_ids": list(evidence_ids)}
        if recast.printed_total is not None:
            total = Decimal(str(recast.printed_total))
            record.update({"printed_totals": {f"{period[0]}-{period[1]}": int(total) if total == total.to_integral_value() else float(total)},
                           "total_unit": recast.unit, "total_currency": recast.currency, "total_rounding": 0})
        transitions.append(record)
    return {"bases": list(bases.values()), "memberships": memberships, "basis_transitions": transitions}, notes
