"""Held-out replay of a candidate mapping (Workstream G §11.3; skill references/automation_handoff.md §3).

The standard: a mapping is replay-validated only when it reads, with the refresh's own readers, filings it was not made
from, as of a genuine prior-state cutoff, and every reading equals an expectation defined independently from the
disclosure. Here:

- held out: no case's target is a filing the candidate was generated from, and every target was filed after them;
- prior state: the replay sees only what was known before each target (`PriorState`): a target filed after the cutoff,
  or any later information, is refused before anything is read;
- independent expectations: recorded beforehand (`Expectation`: source location, metric identity, definition, basis,
  period, unit, currency and value), kept out of the planner: `plan_case` reads with the mapping and the target's bytes
  alone; `score` compares afterwards;
- future applicability: at least one case reads a period the prior state did not hold. A mapping that only reproduces
  the stored values it was made from has not shown it reads the next filing.

The summary (`ReplayResult.summary`) is what the registry records with `replay_validated` (registry.apply_links checks
heldout, independent_expectations, cases, passed = cases and cutoff). Passing it is not activation, and activation in a
local test database is not production promotion (authority.py)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Callable

from ..documents.document import Document
from ..owner.resolve import ONE, Fact, resolve_table, resolve_xbrl
from ..owner.sources import TableSource, XbrlSource
from ..owner.text_source import read_text
from .record import MappingRecord

CODE_VERSION = "mappings-replay@1"
_DURATION = {"year": "fy", "half": "half", "ytd": "ytd", "nine_months": "ytd", "quarter": "quarter",
             "instant": "quarter", "transition_stub": "transition_stub", "custom_duration": "custom_duration"}


class ReplayRefused(ValueError):
    """The replay's set-up breaks the held-out rule (not a failed case: nothing was read)."""


@dataclass(frozen=True)
class Filing:
    accession: str
    form: str
    filed: date


@dataclass(frozen=True)
class ReplayCase:
    """One period read from one held-out filing."""
    target: Filing
    fiscal_year: str
    fiscal_period: str
    period_end: date


@dataclass(frozen=True)
class Expectation:
    """What the disclosure says, written down independently before the replay (never given to the planner)."""
    target: str                      # accession
    metric_key: str
    group_key: str
    kpi_key: str
    definition_ref: str
    basis_ref: str
    fiscal_year: str
    fiscal_period: str
    period_end: str
    unit: str
    currency: str | None
    value: float
    location: dict                   # {"kind": "xbrl", "concept", "dimensions"} | {"kind": "table", "row_label", ...}


@dataclass(frozen=True)
class PriorState:
    """What was known at the cutoff: the filings available and the periods the series held (owner history)."""
    cutoff: date
    filings: tuple[Filing, ...]
    held_periods: frozenset[tuple[str, str]]       # (fiscal_year, fiscal_period) the series held at the cutoff

    def before(self, target: Filing) -> tuple[Filing, ...]:
        return tuple(f for f in self.filings if f.filed < target.filed)


@dataclass
class CaseResult:
    case: ReplayCase
    read: dict | None
    passed: bool
    problems: list[str] = field(default_factory=list)
    new_period: bool = False


@dataclass
class ReplayResult:
    record: MappingRecord
    cutoff: date
    derived_from: tuple[str, ...]
    cases: list[CaseResult]

    @property
    def new_periods(self) -> int:
        return sum(1 for c in self.cases if c.new_period)

    @property
    def passed(self) -> bool:
        return bool(self.cases) and all(c.passed for c in self.cases) and self.new_periods >= 1

    @property
    def summary(self) -> dict:
        """The `replay` the registry records with `replay_validated`."""
        return {"heldout": True, "independent_expectations": True, "cases": len(self.cases),
                "passed": sum(1 for c in self.cases if c.passed), "cutoff": self.cutoff.isoformat(),
                "new_periods": self.new_periods, "targets": sorted({c.case.target.accession for c in self.cases}),
                "derived_from": list(self.derived_from), "code_version": CODE_VERSION,
                "failures": [f"{c.case.target.accession} {c.case.fiscal_year} {c.case.fiscal_period}: {'; '.join(c.problems)}"
                             for c in self.cases if not c.passed]}


Opener = Callable[[Filing], tuple[list[Fact] | None, Document | None]]


def plan_case(record: MappingRecord, case: ReplayCase, opener: Opener) -> dict | None:
    """What the mapping reads in the target for the period: the refresh's reader on the target's bytes, nothing else.
    Returns {value, location} or None with no figure."""
    facts, document = opener(case.target)
    source = record.owner_source()
    duration = _DURATION[record.period_semantics]
    if isinstance(source, XbrlSource):
        got = resolve_xbrl(facts or [], source, case.period_end, duration)
    elif isinstance(source, TableSource):
        got = resolve_table(document, source, case.period_end, duration)
    else:
        got = read_text(document, source, (case.fiscal_year, case.fiscal_period)).found
    if got.status != ONE:
        return {"status": got.status, "reason": got.reason}
    location = {"kind": source.kind}
    if isinstance(source, XbrlSource) and got.fact is not None:
        item = (got.fact.row or {}).get("xbrl_fact") if isinstance(got.fact.row, dict) else None
        location |= {"concept": item.concept if item else got.fact.concept,
                     "dimensions": dict(item.dimensions) if item else dict(got.fact.dims),
                     "unit": item.unit if item else got.fact.unit}
    else:
        location |= {key: value for key, value in (got.locator or {}).items() if key in ("row_label", "header", "anchor", "quote")}
    return {"status": ONE, "value": got.value, "location": location}


def _compare(record: MappingRecord, case: ReplayCase, read: dict | None, expected: Expectation | None) -> list[str]:
    if expected is None:
        return ["no independent expectation was recorded for this case"]
    problems = []
    if record.unit_descriptor is not None:
        desc_cur = record.unit_descriptor.get("currency")
        rec_unit = "currency" if desc_cur else record.unit
        rec_cur = desc_cur
    else:
        rec_unit = record.unit if record.unit in ("count", "percent") else "currency"
        rec_cur = record.unit if record.unit not in ("count", "percent", "amount") else None
    for name, mine, theirs in (("metric", record.metric_key, expected.metric_key), ("series", record.line,
                               f"{expected.group_key}.{expected.kpi_key}"), ("definition", record.definition_ref,
                               expected.definition_ref), ("basis", record.basis_ref, expected.basis_ref),
                               ("period", (case.fiscal_year, case.fiscal_period, case.period_end.isoformat()),
                                (expected.fiscal_year, expected.fiscal_period, expected.period_end)),
                               ("unit", rec_unit, expected.unit), ("currency", rec_cur, expected.currency)):
        if mine != theirs:
            problems.append(f"{name} {mine!r} is not the expected {theirs!r}")
    if not read or read.get("status") != ONE:
        problems.append(f"nothing read: {(read or {}).get('reason')}")
        return problems
    if abs(read["value"] - expected.value) > 1e-6 * max(1.0, abs(expected.value)):
        problems.append(f"read {read['value']:,} where the disclosure gives {expected.value:,}")
    location = read.get("location") or {}
    for key, value in expected.location.items():
        if location.get(key) != value:
            problems.append(f"location {key} {location.get(key)!r} is not the disclosure's {value!r}")
    return problems


def replay(record: MappingRecord, cases: list[ReplayCase], opener: Opener, state: PriorState, *,
           derived_from: tuple[Filing, ...], expectations: Callable[[], list[Expectation]]) -> ReplayResult:
    """The held-out replay. `expectations` is called only after every case has been read (they never reach the planner)."""
    if not cases:
        raise ReplayRefused("a replay has at least one case")
    sources = {f.accession for f in derived_from}
    latest_source = max((f.filed for f in derived_from), default=None)
    for case in cases:
        if case.target.accession in sources:
            raise ReplayRefused(f"{case.target.accession} is a filing the candidate was made from: not held out")
        if latest_source is not None and case.target.filed <= latest_source:
            raise ReplayRefused(f"{case.target.accession} was filed before the candidate's own evidence: not held out")
        if case.target.filed > state.cutoff:
            raise ReplayRefused(f"{case.target.accession} was filed after the cutoff {state.cutoff}: later information")
        if case.target not in state.filings:
            raise ReplayRefused(f"{case.target.accession} is not among the filings known at the cutoff")
    reads = [(case, plan_case(record, case, opener)) for case in cases]
    expected = {(e.target, e.fiscal_year, e.fiscal_period): e for e in expectations()}
    results = []
    for case, read in reads:
        problems = _compare(record, case, read, expected.get((case.target.accession, case.fiscal_year, case.fiscal_period)))
        results.append(CaseResult(case, read, not problems, problems,
                                  (case.fiscal_year, case.fiscal_period) not in state.held_periods))
    return ReplayResult(record, state.cutoff, tuple(sorted(sources)), results)
