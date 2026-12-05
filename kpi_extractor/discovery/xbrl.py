"""XBRL discovery: the members, breakdown groups and reporting changes a filing's tagged facts show beyond the known
structure. Structural rules only; no value decides anything.

`breakdown_facts` is the one enumeration of a period's breakdown facts, shared with the owner gap finder
(owner/finder.py): it keeps a fact when its concept is in scope, it covers the period, and its members (wrappers dropped)
name only breakdown axes; every other fact is excluded with its reason:
- `total`: no member left once wrappers are dropped (the consolidated figure);
- `consolidating`: a ConsolidationItemsAxis member (eliminations, corporate, unallocated) — part of a reconciliation,
  never an economic line of its own (strict mode; known lines naming one are carried before this rule);
- `domain`: a domain member (the axis' whole);
- `unrelated_dimension`: an axis no breakdown or known line uses (equity components, debt instruments, ...);
- `not_reportable_segment`: a profit measure (operating income, a segment profit measure) by anything but reportable
  segments.
`XbrlDiscovery` then classifies the kept facts: `carried` (a known line's exact concept and members: the refresh reads
it), `new_member` (a known group's axes and fixed members, a member no line has), `new_group` (a concept and axis set no
known group has, with at least two members: one member is not a breakdown), and states reporting changes: known members
a group no longer reports beside members it now does, and a carried member whose own label changed (its scope may have
changed: the refresh of that line is held, never continued on the member name).
An unmatched number is never a candidate, and a candidate is never dropped because another line has its value.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date

from ..owner.derive import WRAPPERS
from ..owner.resolve import Fact, _covers
from ..xbrl.model import REVENUE_CONCEPTS
from .model import Discovery, Known, KnownLine, Reading, normalized

REVENUE = frozenset(concept.split(":", 1)[-1] for concept in REVENUE_CONCEPTS)
OPERATING_INCOME = "OperatingIncomeLoss"
SEGMENT_AXIS = "StatementBusinessSegmentsAxis"
TABLE_AXES = frozenset({"ProductOrServiceAxis", SEGMENT_AXIS, "StatementGeographicalAxis"})
CONSOLIDATING_AXES = frozenset({"ConsolidationItemsAxis"})
ENTITY_KINDS = {SEGMENT_AXIS: "segment", "ProductOrServiceAxis": "product", "StatementGeographicalAxis": "geography",
                "SubsegmentsAxis": "segment"}


def breakdown_facts(facts: list[Fact], end: date, duration: str, concepts, axes, ignore, profit_concepts=(OPERATING_INCOME,),
                    strict: bool = False):
    """(fact, members, reason) for every fact of a concept in scope covering the period; reason None for a breakdown
    fact, else why it is not one (see the module's rules)."""
    for fact in facts:
        if fact.concept not in concepts or not _covers(fact, end, duration, False):
            continue
        members = {axis: member for axis, member in fact.dims if member not in ignore}
        if not members:
            yield fact, members, "total"
        elif strict and set(members) & CONSOLIDATING_AXES:
            yield fact, members, "consolidating"
        elif strict and any(member.endswith("Domain") for member in members.values()):
            yield fact, members, "domain"
        elif not set(members) <= set(axes):
            yield fact, members, "unrelated_dimension"
        elif fact.concept in profit_concepts and set(members) != {SEGMENT_AXIS}:
            yield fact, members, "not_reportable_segment"
        else:
            yield fact, members, None


def measure_of(concept: str) -> str:
    if concept in REVENUE:
        return "revenue"
    return "operating_income" if concept == OPERATING_INCOME else "segment_profit"


def exact(value: float):
    """A fact's value as an exact number (XBRL amounts are whole units)."""
    return int(round(value)) if abs(value - round(value)) < 1e-6 else value


@dataclass
class _Group:
    key: str
    shape: frozenset
    fixed: frozenset
    concepts: frozenset
    lines: list[KnownLine]


@dataclass
class XbrlResult:
    discoveries: list[Discovery] = field(default_factory=list)
    carried: dict[tuple[str, str], Fact] = field(default_factory=dict)      # known line -> its fact this period
    held: dict[tuple[str, str], str] = field(default_factory=dict)          # known line -> why its refresh is held
    excluded: Counter = field(default_factory=Counter)
    consolidating: set = field(default_factory=set)                         # (period end, value) of reconciling facts


class XbrlDiscovery:
    """Discovery over one filing's facts against a company's known structure. `label(member)` gives the filing's own
    label for a member local name (official_labels over the filing's catalog); `fiscal(end, months)` names a period;
    `evidence(fact)` gives (evidence records, document registrations) for a fact."""

    def __init__(self, company_id: str, known: Known, label=lambda member: None, fiscal=None, evidence=None):
        self.company_id, self.known, self.label = company_id, known, label
        self.fiscal = fiscal or (lambda end, months: (str(end.year), "FY" if months == 12 else f"Q{(end.month - 1) // 3 + 1}"))
        self.evidence = evidence or (lambda fact: ((), ()))
        lines = known.xbrl_lines()
        self.ignore = set(WRAPPERS) | {member for line in lines for member in line.ignore}
        self.concepts = set(REVENUE) | {OPERATING_INCOME} | {c for line in lines for c in line.concepts}
        self.profit = self.concepts - REVENUE
        self.axes = (set(TABLE_AXES) | {axis for line in lines for axis, _ in line.members}) - CONSOLIDATING_AXES
        self.groups = self._groups(lines)

    @staticmethod
    def _groups(lines: list[KnownLine]) -> list[_Group]:
        by: dict[str, list[KnownLine]] = {}
        for line in lines:
            if line.members:
                by.setdefault(line.group_key, []).append(line)
        out = []
        for key, members in sorted(by.items()):
            fixed = frozenset.intersection(*[frozenset(line.members) for line in members])
            for shape in sorted({frozenset(axis for axis, _ in line.members) for line in members}, key=sorted):
                out.append(_Group(key, shape, fixed, frozenset(c for line in members for c in line.concepts), members))
        return out

    def _carried_line(self, fact: Fact, members: dict) -> KnownLine | None:
        items = tuple(sorted(members.items()))
        return next((line for line in self.known.xbrl_lines() if fact.concept in line.concepts and line.members == items), None)

    def _own_member(self, members: dict, group_key: str) -> str:
        """The member that names the line within its group (the group's fixed members, like a sales channel, left out)."""
        fixed = next((g.fixed for g in self.groups if g.key == group_key), frozenset())
        own = [member for axis, member in sorted(members.items()) if (axis, member) not in fixed]
        return own[0] if len(own) == 1 else "+".join(own or sorted(members.values()))

    def _group_of(self, fact: Fact, members: dict) -> _Group | None:
        items = frozenset(members.items())
        found = [g for g in self.groups if g.shape == frozenset(members) and g.fixed <= items and fact.concept in g.concepts]
        return found[0] if found else None

    def discover(self, facts: list[Fact], end: date, duration: str, document_ref: str | None = None) -> XbrlResult:
        result = XbrlResult()
        seen: set[tuple] = set()
        new: dict[tuple, Discovery] = {}
        groups_new: dict[tuple, list[tuple[Fact, dict]]] = {}
        # Known lines first: a line a known mapping names exactly is carried even where a rule would exclude its kind.
        for fact in facts:
            if fact.concept in self.concepts and _covers(fact, end, duration, False):
                members = {axis: member for axis, member in fact.dims if member not in self.ignore}
                if (line := self._carried_line(fact, members)) is not None and line.retired:
                    result.held.setdefault((line.group_key, line.kpi_key),
                                           "a retired line's member is tagged again: a conflict to review, never continuity")
                elif line is not None:
                    result.carried.setdefault((line.group_key, line.kpi_key), fact)
        for fact, members, reason in breakdown_facts(facts, end, duration, self.concepts, self.axes, self.ignore,
                                                     self.profit, strict=True):
            mark = (fact.concept, tuple(sorted(members.items())))
            if mark in seen:
                result.excluded["repeated"] += 1
                continue
            seen.add(mark)
            if self._carried_line(fact, members) is not None:
                continue
            if reason is not None:
                result.excluded[reason] += 1
                if reason == "consolidating":
                    result.consolidating.add((fact.end.isoformat(), exact(fact.value)))
                continue
            group = self._group_of(fact, members)
            if group is None:
                groups_new.setdefault((fact.concept, frozenset(members)), []).append((fact, members))
                continue
            new[mark] = self._member(fact, members, group.key, facts, document_ref)
        for (concept, axes), found in sorted(groups_new.items(), key=lambda item: (item[0][0], sorted(item[0][1]))):
            if len({tuple(sorted(m.items())) for _, m in found}) < 2:
                result.excluded["single_member"] += len(found)
                continue
            group_key = "axis:" + "+".join(sorted(axes)) + ":" + concept
            # Members every fact of the new group shares (Alphabet's products all carry the Google Services segment)
            # qualify the group; the other member names the line.
            self.groups.append(_Group(group_key, frozenset(axes),
                                      frozenset.intersection(*[frozenset(m.items()) for _, m in found]), frozenset({concept}), []))
            result.discoveries.append(Discovery(
                "new_group", self.company_id, {"source": "xbrl", "concept": concept, "axes": sorted(axes)},
                f"{measure_of(concept)} by {' and '.join(sorted(axes))}", group_key, measure_of(concept),
                ENTITY_KINDS.get(sorted(axes)[0], "business"), document_ref,
                detail={"members": sorted(m for _, members in found for m in members.values())}))
            for fact, members in found:
                new[(fact.concept, tuple(sorted(members.items())))] = self._member(fact, members, group_key, facts, document_ref)
        _mark_subtotals(list(new.values()))
        result.discoveries += list(new.values())
        result.discoveries += self._changes(result, new, document_ref)
        return result

    def _member(self, fact: Fact, members: dict, group_key: str, facts: list[Fact], document_ref: str | None) -> Discovery:
        member = self._own_member(members, group_key)
        label = self.label(member) or member
        signature = {"source": "xbrl", "concept": fact.concept, "members": dict(sorted(members.items()))}
        axis = sorted(members)[0]
        return Discovery("new_member", self.company_id, signature, label, group_key, measure_of(fact.concept),
                         ENTITY_KINDS.get(axis, "business"), document_ref, self._readings(fact, members, facts),
                         detail={"member_label": label})

    def _readings(self, fact: Fact, members: dict, facts: list[Fact]) -> list[Reading]:
        """Every period the filing tags for this concept and member set: its own and its comparatives."""
        out, periods = [], set()
        for other in facts:
            if other.concept != fact.concept or other.start is None:
                continue
            if {a: m for a, m in other.dims if m not in self.ignore} != members:
                continue
            months = round((other.end - other.start).days / 30.4)
            if months not in (3, 12) or (other.end, months) in periods:
                continue
            periods.add((other.end, months))
            year, period = self.fiscal(other.end, months)
            evidence, documents = self.evidence(other)
            out.append(Reading(year, period, other.end.isoformat(), exact(other.value), tuple(evidence), tuple(documents),
                               "current" if other.end == fact.end and months == round((fact.end - fact.start).days / 30.4)
                               else "comparative"))
        return sorted(out, key=lambda r: (r.period_end, r.fiscal_period))

    def _changes(self, result: XbrlResult, new: dict, document_ref: str | None) -> list[Discovery]:
        """Known members a group stopped reporting beside the ones it now reports, and carried members relabeled."""
        out = []
        for group_key, lines in sorted(self.known.groups().items()):
            lines = [line for line in lines if line.members and not line.retired]
            if not lines:
                continue
            carried = [line for line in lines if (line.group_key, line.kpi_key) in result.carried]
            ended = sorted(line.kpi_key for line in lines if (line.group_key, line.kpi_key) not in result.carried)
            added = sorted("+".join(f"{a}={m}" for a, m in members) for (_, members), d in new.items() if d.group_key == group_key)
            if ended and (carried or added):
                out.append(Discovery("reporting_change", self.company_id,
                                     {"source": "xbrl", "group": group_key, "change": "structure", "ended": ended, "added": added},
                                     f"{group_key}: {', '.join(ended)} no longer reported", group_key, document_ref=document_ref,
                                     detail={"ended": ended, "added": added}))
            fixed = frozenset.intersection(*[frozenset(line.members) for line in lines]) if len(lines) > 1 else frozenset()
            for line in carried:
                own = [member for axis, member in line.members if (axis, member) not in fixed]
                member = own[0] if len(own) == 1 else None
                now = self.label(member) if member else None
                if member and line.labels and now and normalized(now) not in {normalized(name) for name in line.labels}:
                    result.held[(line.group_key, line.kpi_key)] = (
                        f"member {member} is now labelled {now!r} (was {line.label!r}): its scope may have changed, so the "
                        "line is not continued on the member name")
                    out.append(Discovery("reporting_change", self.company_id,
                                         {"source": "xbrl", "group": group_key, "change": "member_relabeled", "member": member,
                                          "from": normalized(line.labels[0]), "to": normalized(now)},
                                         f"{group_key}.{line.kpi_key}: {member} relabeled {now!r}", group_key,
                                         document_ref=document_ref, detail={"kpi_key": line.kpi_key, "from": line.label, "to": now}))
        return out


def _mark_subtotals(members: list[Discovery]) -> None:
    """A new member whose figure is, in every period both print, exactly the sum of two or more other new members of its
    group is a subtotal level of them (Alphabet's Google advertising: Search, YouTube ads and Network): it is held apart,
    so one aggregate never mixes a level with its parts. An exact aggregation identity, not a threshold."""
    from itertools import combinations
    by_group: dict[str, list[Discovery]] = {}
    for d in members:
        by_group.setdefault(d.group_key, []).append(d)
    for group in by_group.values():
        for d in group:
            own = _periods(d)
            others = [o for o in group if o is not d]
            for size in range(2, min(len(others), 6) + 1):
                hit = next((parts for parts in combinations(others, size) if own and all(
                    all(k in _periods(part) for part in parts) and sum(_periods(part)[k] for part in parts) == v
                    for k, v in own.items())), None)
                if hit:
                    d.status = "held"
                    d.detail["level"] = "subtotal"
                    d.detail["parts"] = sorted(part.label for part in hit)
                    d.reasons.append("a subtotal of " + ", ".join(sorted(part.label for part in hit))
                                     + " in every period printed: held apart from its parts")
                    break


def _periods(discovery: Discovery) -> dict:
    return {(r.fiscal_year, r.fiscal_period): r.value for r in discovery.readings}
