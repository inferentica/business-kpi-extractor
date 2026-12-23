"""Derived figures, one home (D-7): the calculation rules every path calls, and the lineage their evidence names.

A derived figure is a deterministic computation over identified figures, never a general formula. The rules are the
contract's (docs/architecture/quotiva-v2-evidence.md section 4, `DerivationLocator.rule`):

- `q4_from_fy_less_q1_q3`: Q4 = FY - Q1 - Q2 - Q3 (domain/derive.py, from a year and its three quarters)
- `q4_from_fy_less_9m`: Q4 = FY - 9M (domain/derive.py from a Q3 report's year to date; owner/refresh.py)
- `h2_from_fy_less_h1`: H2 = FY - H1 (owner/halves.py)
- `fy_from_quarters`: FY = Q1 + Q2 + Q3 + Q4 (domain/derive.py, years of release breakdowns)
- `share_of_total`: TOTAL * SHARE / 100, an amount from a printed percent share of a printed total (chart amounts:
  readers/charts.py gives the share and total pair; no stored path derives one yet)
- `remainder`: TOTAL - ROW1 - ... - ROWn, what a total holds beside its listed rows (domain/derive.py's balancing row of
  a nine months' split; owner/remainder.py's release total less its remainder rows)

Two layers, one arithmetic:
- `less`, `total`, `amount_of_share`, `rounded` are the arithmetic itself. They work on floats (the stored v1 rows, unchanged:
  the automated lane and the owner refresh call them with what they stored before) and on exact Decimals.
- The typed rules take named `DerivationValue` inputs (exact Decimal, unit, currency, basis, fiscal period, the
  observation and the event that served it, its availability) and return a `DerivationResult` whose `locator()` is the
  contract's `DerivationLocator`. They refuse what the arithmetic must never combine: other units, currencies, bases,
  fiscal years or period sets, and shares or ratios summed over periods. Which figures may be derived at all (a
  per-unit price, a rate the owner's years show is no sum: owner/refresh.py `_adds_up`; a line on two bases:
  domain/derive.py `_later_basis`) stays with each path's own rule.

The statements package keeps its own fourth quarter (statements/statement_extractor/selection/fourth.py): it may import
this package only through its one bridge (statement_extractor/sources/edgar.py, statements/tests/test_isolation.py), and
what it decides is which vintage of the year and nine months to pair; its arithmetic is the same FY - 9M.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal

from ..evidence import DerivationInput, DerivationLocator, Evidence, config_fingerprint, evidence_problem
from .periods import FinancialPeriod, derivation_period_problem
from .units import UnitDescriptor, is_temporal_summable, unit_arithmetic_problem

CALC_VERSION = "derivation@1"
# v1 units that never add up over periods or parts: the year's 61.4% less nine months' 60.2% is no fourth quarter, nor
# are four quarters of a ratio its year (owner/year_rows.py `_adds_up` refuses them too).
NON_ADDITIVE_UNITS = ("percent", "ratio", "bps")


class DerivationRefused(ValueError):
    """The inputs cannot be combined by the rule (another unit, currency, basis, year or period, or no sum)."""


class IncompleteLineage(ValueError):
    """An input names no immutable observation, serving event or availability: no native derivation evidence."""


# --- the arithmetic (floats for stored rows, Decimals for evidence) ------------------------------------------------------

def less(whole, parts):
    """The whole less its parts: a year less its quarters, nine months or first half; a total less its rows."""
    return whole - sum(parts)


def total(parts):
    """The parts added up: a year from its four quarters."""
    return sum(parts)


def amount_of_share(share, whole):
    """The amount a percent share (57 for 57%) of a whole is."""
    return whole * share / 100


def rounded(value, places: int | None):
    """The value to `places` decimal places (None: as it is). A float rounds as Python's `round` does, which is what the
    owner refresh has always stored; a Decimal rounds half to even."""
    if places is None:
        return value
    if isinstance(value, Decimal):
        return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN)
    return round(value, places)


def exact(value) -> Decimal:
    """A figure as an exact Decimal: a float by its shortest repr (195000000.0 is 195000000), never its binary expansion."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise TypeError("a boolean is no figure")
    return Decimal(repr(value)) if isinstance(value, float) else Decimal(value)


def exact_text(value: Decimal) -> str:
    """A Decimal as the contract's exact text: no exponent, no trailing fractional zeros ("779000000", "0.5")."""
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


# --- typed rules ---------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class DerivationValue:
    """One input: an identified figure. `observation_id` and `event_id` (a UUID or `#n` for this request's n-th event)
    are the immutable observation and the event that served it; `available_at` its market availability (its earliest
    verified disclosure). An input without them can still be computed with, but gives no native evidence."""
    value: Decimal
    unit: str                         # currency | count | percent | ratio
    currency: str | None
    basis_ref: str
    fiscal_year: str
    fiscal_period: str                # Q1 to Q4, H1, H2, FY, or 9M (a year to date through Q3)
    observation_id: str | None = None
    event_id: str | None = None
    available_at: str | None = None
    available_precision: str = "unknown"   # second | date | unknown
    available_confidence: str = "unknown"  # source | stored | unknown
    available_zone: str | None = None
    line: str | None = None           # group.kpi, where the rule combines lines (share, remainder)
    financial_period: FinancialPeriod | None = None
    unit_descriptor: UnitDescriptor | dict | None = None
    temporal_semantics: str = "period_flow"
    temporal_aggregation_rule: str = "sum_disjoint_flows"

    def __post_init__(self):
        object.__setattr__(self, "value", exact(self.value))
        object.__setattr__(self, "fiscal_year", str(self.fiscal_year))

    @classmethod
    def from_row(cls, row: dict, *, basis_ref: str, observation_id: str | None = None, event_id: str | None = None,
                 available_at: str | None = None, available_precision: str = "unknown",
                 available_confidence: str = "unknown", available_zone: str | None = None) -> "DerivationValue":
        """An input from a stored v1 value row (its value, unit, currency, period and line)."""
        return cls(exact(row["value"]), row.get("unit") or "currency", row.get("currency"), basis_ref,
                   str(row["fiscal_year"]), row["fiscal_period"], observation_id, event_id, available_at,
                   available_precision, available_confidence, available_zone,
                   f"{row['group_key']}.{row['kpi_key']}" if row.get("group_key") else None,
                   row.get("financial_period"), row.get("unit_descriptor"),
                   row.get("temporal_semantics") or "period_flow",
                   row.get("temporal_aggregation_rule") or "sum_disjoint_flows")


@dataclass(frozen=True)
class DerivationResult:
    rule: str
    formula: str
    value: Decimal
    unit: str
    currency: str | None
    basis_ref: str
    fiscal_year: str
    fiscal_period: str
    inputs: tuple[tuple[str, DerivationValue], ...]
    rounding: str = "exact"           # "exact" or the decimal places the value was rounded to
    calc_version: str = CALC_VERSION

    @property
    def available_at(self) -> str | None:
        """The latest input's availability (TM-4): a derived figure is public only once every input is. None while any
        input's is unknown."""
        times = [item.available_at for _, item in self.inputs]
        return None if any(not time for time in times) else max(times, key=_instant_key)

    @property
    def latest_input(self) -> DerivationValue | None:
        if self.available_at is None:
            return None
        return next(item for _, item in self.inputs if item.available_at == self.available_at)

    @property
    def lineage_problem(self) -> str | None:
        """Why the result gives no native evidence (inputs named by label or period alone), or None."""
        missing = [f"{name} lacks {', '.join(what for what, ok in (('observation_id', item.observation_id),
                                                                    ('event_id', item.event_id),
                                                                    ('available_at', item.available_at)) if not ok)}"
                   for name, item in self.inputs if not (item.observation_id and item.event_id and item.available_at)]
        return "; ".join(missing) or None

    def locator(self) -> DerivationLocator:
        """The contract's locator, or `IncompleteLineage`: an ID is never invented for an input named by label alone."""
        if problem := self.lineage_problem:
            raise IncompleteLineage(f"no native derivation lineage: {problem}")
        return DerivationLocator(
            rule=self.rule, formula=self.formula, calc_version=self.calc_version,
            inputs=tuple(DerivationInput(name=name, observation_id=item.observation_id, event_id=item.event_id,
                                         value=exact_text(item.value), unit=item.unit, currency=item.currency,
                                         basis_ref=item.basis_ref, available_at=item.available_at)
                         for name, item in self.inputs),
            basis_ref=self.basis_ref, unit=self.unit, currency=self.currency, available_at=self.available_at,
            rounding=self.rounding)


def _instant_key(text: str) -> str:
    """Times compare by their UTC text: a date ("2026-03-02") sorts before any time later that day."""
    return str(text).replace(" ", "T")


def _same(inputs: list[tuple[str, DerivationValue]], additive: bool, *, temporal: bool = False) -> DerivationValue:
    first = inputs[0][1]
    has_desc = any(item.unit_descriptor is not None for _, item in inputs)
    for name, item in inputs[1:]:
        if item.unit != first.unit:
            raise DerivationRefused(f"{name} is in {item.unit}, {inputs[0][0]} in {first.unit}")
        if item.currency != first.currency:
            raise DerivationRefused(f"{name} is in {item.currency}, {inputs[0][0]} in {first.currency}")
        if item.basis_ref != first.basis_ref:
            raise DerivationRefused(f"{name} is on basis {item.basis_ref}, {inputs[0][0]} on {first.basis_ref}")
        if has_desc:
            if problem := unit_arithmetic_problem(first.unit_descriptor, item.unit_descriptor):
                raise DerivationRefused(f"{name} unit incompatible with {inputs[0][0]}: {problem}")
    if additive and first.unit in NON_ADDITIVE_UNITS:
        raise DerivationRefused(f"a {first.unit} figure does not add up over periods or parts")
    if temporal:
        for name, item in inputs:
            if not is_temporal_summable(item.temporal_semantics, item.temporal_aggregation_rule):
                raise DerivationRefused(
                    f"{name} ({item.temporal_semantics}/{item.temporal_aggregation_rule}) is not temporally summable"
                )
    return first


def _check_period_contract(rule: str, target_period: FinancialPeriod | dict | None,
                           inputs: list[tuple[str, DerivationValue]]) -> None:
    if target_period is None or not all(item.financial_period is not None for _, item in inputs):
        return
    first = inputs[0][1]
    if problem := derivation_period_problem(
        rule,
        target_period,
        [(name, item.financial_period) for name, item in inputs],
        temporal_semantics=first.temporal_semantics,
        temporal_aggregation_rule=first.temporal_aggregation_rule,
    ):
        raise DerivationRefused(problem)


def _periods(inputs: list[tuple[str, DerivationValue]], expected: dict[str, str]) -> None:
    for name, item in inputs:
        if item.fiscal_period != expected[name]:
            raise DerivationRefused(f"{name} is {item.fiscal_period}, not {expected[name]}")
    years = {item.fiscal_year for _, item in inputs}
    if len(years) > 1:
        raise DerivationRefused(f"the inputs span fiscal years {', '.join(sorted(years))}")


def _places(rounding: int | None) -> str:
    if rounding is not None and (not isinstance(rounding, int) or isinstance(rounding, bool) or rounding < 0):
        raise DerivationRefused("rounding is a number of decimal places")
    return "exact" if rounding is None else str(rounding)


def _result(rule: str, formula: str, value: Decimal, inputs, base: DerivationValue, period: str, rounding: int | None,
            unit: str | None = None, currency: str | None = "same") -> DerivationResult:
    return DerivationResult(rule, formula, rounded(value, rounding), unit or base.unit,
                            base.currency if currency == "same" else currency, base.basis_ref, base.fiscal_year, period,
                            tuple(inputs), _places(rounding))


def q4_from_fy_less_q1_q3(*, fy: DerivationValue, q1: DerivationValue, q2: DerivationValue, q3: DerivationValue,
                          rounding: int | None = None, target_period: FinancialPeriod | dict | None = None,
                          direct_reported: DerivationValue | None = None) -> DerivationResult:
    if direct_reported is not None:
        raise DerivationRefused("direct issuer-reported Q4 takes priority over derived Q4")
    inputs = [("FY", fy), ("Q1", q1), ("Q2", q2), ("Q3", q3)]
    _periods(inputs, {"FY": "FY", "Q1": "Q1", "Q2": "Q2", "Q3": "Q3"})
    base = _same(inputs, additive=True, temporal=True)
    _check_period_contract("q4_from_fy_less_q1_q3", target_period, inputs)
    _places(rounding)
    return _result("q4_from_fy_less_q1_q3", "FY - Q1 - Q2 - Q3", less(fy.value, [q1.value, q2.value, q3.value]),
                   inputs, base, "Q4", rounding)


def q4_from_fy_less_9m(*, fy: DerivationValue, nine_months: DerivationValue, rounding: int | None = None,
                       target_period: FinancialPeriod | dict | None = None,
                       direct_reported: DerivationValue | None = None) -> DerivationResult:
    if direct_reported is not None:
        raise DerivationRefused("direct issuer-reported Q4 takes priority over derived Q4")
    inputs = [("FY", fy), ("9M", nine_months)]
    _periods(inputs, {"FY": "FY", "9M": "9M"})
    base = _same(inputs, additive=True, temporal=True)
    _check_period_contract("q4_from_fy_less_9m", target_period, inputs)
    _places(rounding)
    return _result("q4_from_fy_less_9m", "FY - 9M", less(fy.value, [nine_months.value]), inputs, base, "Q4", rounding)


def h2_from_fy_less_h1(*, fy: DerivationValue, h1: DerivationValue, rounding: int | None = None,
                       target_period: FinancialPeriod | dict | None = None,
                       direct_reported: DerivationValue | None = None) -> DerivationResult:
    if direct_reported is not None:
        raise DerivationRefused("direct issuer-reported H2 takes priority over derived H2")
    inputs = [("FY", fy), ("H1", h1)]
    _periods(inputs, {"FY": "FY", "H1": "H1"})
    base = _same(inputs, additive=True, temporal=True)
    _check_period_contract("h2_from_fy_less_h1", target_period, inputs)
    _places(rounding)
    return _result("h2_from_fy_less_h1", "FY - H1", less(fy.value, [h1.value]), inputs, base, "H2", rounding)


def fy_from_quarters(*, q1: DerivationValue, q2: DerivationValue, q3: DerivationValue, q4: DerivationValue,
                     rounding: int | None = None, target_period: FinancialPeriod | dict | None = None) -> DerivationResult:
    inputs = [("Q1", q1), ("Q2", q2), ("Q3", q3), ("Q4", q4)]
    _periods(inputs, {"Q1": "Q1", "Q2": "Q2", "Q3": "Q3", "Q4": "Q4"})
    base = _same(inputs, additive=True, temporal=True)
    _check_period_contract("fy_from_quarters", target_period, inputs)
    _places(rounding)
    return _result("fy_from_quarters", "Q1 + Q2 + Q3 + Q4", total([q1.value, q2.value, q3.value, q4.value]), inputs,
                   base, "FY", rounding)


def share_of_total(*, share_: DerivationValue, total_: DerivationValue, rounding: int | None = None,
                   target_period: FinancialPeriod | dict | None = None) -> DerivationResult:
    """An amount from its printed share of a printed total: TOTAL * SHARE / 100. SHARE is a stored percent observation
    (57 is 57%, as Quotiva stores percentages); TOTAL is the amount, whose unit and currency the result takes. Both are
    of one period on one basis (a chart's share of a stated total: readers/charts.py gives the pair)."""
    inputs = [("SHARE", share_), ("TOTAL", total_)]
    if share_.unit != "percent":
        raise DerivationRefused(f"SHARE is in {share_.unit}, not percent")
    if total_.unit in NON_ADDITIVE_UNITS:
        raise DerivationRefused(f"TOTAL is a {total_.unit}, not an amount")
    if share_.basis_ref != total_.basis_ref:
        raise DerivationRefused(f"SHARE is on basis {share_.basis_ref}, TOTAL on {total_.basis_ref}")
    if (share_.fiscal_year, share_.fiscal_period) != (total_.fiscal_year, total_.fiscal_period):
        raise DerivationRefused("a share and its total are of one period")
    _check_period_contract("share_of_total", target_period, inputs)
    _places(rounding)
    return _result("share_of_total", "TOTAL * SHARE / 100", amount_of_share(share_.value, total_.value), inputs, total_,
                   total_.fiscal_period, rounding)


def remainder(*, total_: DerivationValue, rows: list[DerivationValue], rounding: int | None = None,
              target_period: FinancialPeriod | dict | None = None) -> DerivationResult:
    """What a total holds beside its listed rows, for one period on one basis."""
    if not rows:
        raise DerivationRefused("a remainder needs the rows it is the total less")
    inputs = [("TOTAL", total_), *((f"ROW{n}", row) for n, row in enumerate(rows, 1))]
    base = _same(inputs, additive=True, temporal=False)
    if len({(item.fiscal_year, item.fiscal_period) for _, item in inputs}) > 1:
        raise DerivationRefused("a remainder's total and rows are of one period")
    _check_period_contract("remainder", target_period, inputs)
    _places(rounding)
    formula = "TOTAL - " + " - ".join(name for name, _ in inputs[1:])
    return _result("remainder", formula, less(total_.value, [row.value for row in rows]), inputs, base,
                   total_.fiscal_period, rounding)


RULES = {"q4_from_fy_less_q1_q3": q4_from_fy_less_q1_q3, "q4_from_fy_less_9m": q4_from_fy_less_9m,
         "h2_from_fy_less_h1": h2_from_fy_less_h1, "fy_from_quarters": fy_from_quarters,
         "share_of_total": share_of_total, "remainder": remainder}


# --- evidence ------------------------------------------------------------------------------------------------------------

READER = "derivation"


def derivation_evidence(result: DerivationResult, *, reader_version: str, config: dict | str,
                        disclosure_role: str = "direct") -> Evidence:
    """The derivation's evidence record (kind `derivation`, reader "derivation"): the rule, formula, exact inputs with
    their observations and serving events, the shared basis, unit and currency, and availability at the latest input's
    disclosure. `reproducible` only because every input names its observation and event; an input named by label or
    period alone raises `IncompleteLineage` (no native evidence, and no ID is made up). `config` is the calculation's
    configuration (fingerprinted) or its `sha256:` fingerprint."""
    locator = result.locator()
    latest = result.latest_input
    fingerprint = config if isinstance(config, str) else config_fingerprint({"calc_version": result.calc_version, **config})
    precision = latest.available_precision if latest.available_precision != "unknown" else (
        "second" if "T" in str(result.available_at) else "date")
    evidence = Evidence(locator=locator, printed_text=None, reader=READER, reader_version=reader_version,
                        reader_config=fingerprint, source_published_at=result.available_at,
                        source_published_precision=precision,
                        source_published_confidence=latest.available_confidence,
                        source_published_zone=latest.available_zone, completeness="reproducible",
                        disclosure_role=disclosure_role)
    if problem := evidence_problem(evidence.payload()):
        raise IncompleteLineage(f"derivation evidence refused: {problem}")
    return evidence
