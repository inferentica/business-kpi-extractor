"""Periods no document reports on its own: Q4 from the annual report, and full years from four reported quarters."""
from __future__ import annotations

from ..quality.checks import derived_gap
from .derivation import NON_ADDITIVE_UNITS, less, total as added
from .fiscal import fiscal_year_next, is_transition_fiscal_year
from .periods import is_standard_fiscal_label
from .units import is_temporal_summable, unit_arithmetic_problem
from ..readers.segment_income import GROUP_KEY as INCOME_GROUP

QUARTERS = ("Q1", "Q2", "Q3")
# Rows that balance a split to revenue (intersegment eliminations, corporate and reconciling items, revenue outside every
# split). A period without one had nothing to balance: the row is zero there, not a business that is missing; and
# unlike a business, it may turn negative.
def balancing(key: str) -> bool:
    """A line that may turn either way in a quarter: eliminations, reconciling items, and the gap a split leaves, by
    whatever name the filing gives it (Alphabet's "Hedging gains (losses)", once stored as "Unallocated")."""
    return "elimination" in key or "hedg" in key or "gainsloss" in key or key in ("unallocated", "reconcilingitems", "corporate")


def _is_summable_value(value: dict) -> bool:
    """Whether a row is eligible for temporal summation/subtraction (S0-C4)."""
    if value.get("unit") in NON_ADDITIVE_UNITS:
        return False
    if value.get("temporal_semantics") is not None or value.get("temporal_aggregation_rule") is not None:
        return is_temporal_summable(value.get("temporal_semantics") or "period_flow",
                                    value.get("temporal_aggregation_rule"))
    return True


def _sources_incompatible_reason(sources: list[dict], fiscal_year: str | None) -> str | None:
    if fiscal_year and (is_transition_fiscal_year(fiscal_year) or not is_standard_fiscal_label(fiscal_year, "FY")):
        return "nonstandard or transition fiscal year cannot use standard period derivation"
    descs = [source.get("unit_descriptor") for source in sources if source.get("unit_descriptor") is not None]
    if descs and (len(descs) != len(sources) or any(unit_arithmetic_problem(descs[0], d) for d in descs[1:])):
        return "derived inputs have incompatible unit descriptors"
    regimes = {source.get("calendar_regime_id") for source in sources if source.get("calendar_regime_id")}
    if len(regimes) > 1:
        return "derived inputs span incompatible calendar regimes"
    return None


def derive_periods(values: list[dict], set_aside: list[dict] = ()) -> list[dict]:
    """Q4 = FY − Q1 − Q2 − Q3 where the year is reported on its own (10-Ks, annual reports); FY = Q1 + … + Q4 for breakdowns read
    from earnings releases. Only when every period lists the same KPIs, so a renamed segment never yields a bogus value.
    `set_aside`: rows the owner rejected for their own period, each with the accession it was read from (see
    _set_aside_nine)."""
    aside: dict[tuple[str, str], dict[str, dict]] = {}
    for row in set_aside:
        if row.get("method") == "xbrl" and row.get("fiscal_period") == "Q3" and row.get("source_accession"):
            aside.setdefault((row["group_key"], row["fiscal_year"]), {})[row["kpi_key"]] = row
    by_group_year: dict[tuple[str, str], dict[str, dict[str, dict]]] = {}
    for value in values:
        # Only verified figures feed the arithmetic: a flagged partial reading (TSMC's release naming a few nodes beside
        # the report's full table) must neither block a derived quarter nor enter one.
        if value["group_kind"] != "revenue_breakdown" or value["validation_status"] != "verified":
            continue
        if not _is_summable_value(value):
            continue
        periods = by_group_year.setdefault((value["group_key"], value["fiscal_year"]), {})
        periods.setdefault(value["fiscal_period"], {})[value["kpi_key"]] = value
    derived: list[dict] = []
    for (group, year), periods in by_group_year.items():
        if is_transition_fiscal_year(year) or not is_standard_fiscal_label(year, "FY"):
            continue
        annual, quarters = periods.get("FY"), [periods.get(quarter) for quarter in QUARTERS]
        fourth = periods.get("Q4")
        if annual and all(quarters):
            quarters = [_align(annual, quarter) for quarter in quarters]
        if annual and _method(annual) in ("xbrl", "ai") and (fourth is None or _only_derived(fourth)):
            next_year = fiscal_year_next(year)
            following = by_group_year.get((group, next_year), {}) if next_year else {}
            # Every way the year's Q4 can be derived on one basis, most direct first; the first that holds up is used.
            # Broadcom's 10-K reclassified revenue its Q3 10-Q had counted, so its own nine months leave a negative
            # Q4, while next year's restated nine months do not.
            ways = []
            own = _nine_months(annual, periods.get("Q3"), None)
            restated_nine = _nine_months(annual, None, following.get("Q3"))
            if own:
                ways.append(lambda own=own: _combine_year_to_date(annual, *own))
            if restated_nine:
                ways.append(lambda nine=restated_nine: _combine_year_to_date(annual, *nine))
            if not own and not restated_nine and next_year and (kept := _set_aside_nine(
                    annual, periods.get("Q3"), aside.get((group, next_year)))):
                ways.append(lambda nine=kept: _combine_year_to_date(annual, *nine))
            # Quarters from next year's reports (their year-ago columns) less the year as next year's 10-K restates it:
            # one basis throughout (Bank of America's 2018, read from its 2019 filings' comparatives).
            first = next(iter(annual))
            later = _later_year(annual, following.get("FY")) if all(quarters) and all(first in quarter for quarter in quarters) \
                and _later_basis([quarter[first] for quarter in quarters], annual[first]) else None
            if later and _same_keys(later, *quarters):
                ways.append(lambda later=later: _combine(later, quarters, "Q4"))
            if all(quarters) and _same_keys(annual, *quarters):
                ways.append(lambda: _combine(annual, quarters, "Q4"))
            restated = _restated_year(annual, following.get("FY"), following.get("Q3"))
            if restated:
                ways.append(lambda restated=restated: _combine_year_to_date(*restated))
            attempts = [_whole_rows(way()) for way in ways]
            chosen = next((rows for rows in attempts if rows and all(r["validation_status"] == "verified" for r in rows)),
                          attempts[0] if attempts else [])
            if chosen and any("derived Q4 is negative" in r["notes"] for r in chosen) \
                    and all(r["validation_status"] != "verified" for r in chosen if "derived Q4 is negative" in r["notes"]):
                # A line that is never negative coming out below zero: the year's report groups the lines differently
                # from its quarters (TSMC's 2024 annual report moved customers out of "Others" that its 10-Qs' nine
                # months had in it), so no Q4 of them can be worked out. The quarters and the year stand; Q4 is left.
                chosen = [{**r, "validation_status": "rejected",
                           "notes": ["the year's report groups these lines differently from its quarters"]} for r in chosen]
            derived.extend(chosen)
        if not annual or _only_derived(annual):
            parts = [*quarters, fourth]
            if all(parts) and _same_keys(*parts) and all(_method(part) == "ai" for part in parts):
                derived.extend(_whole_rows(_combine(None, parts, "FY")))
    return derived


def _signed(row: dict) -> bool:
    """A figure that may be a loss in any quarter: a segment's operating income (Intel's All Other, −$8 million in
    Q4 2025 after three profitable quarters)."""
    return row.get("group_key") == INCOME_GROUP


def _kept(row: dict, inputs: list[dict] | None = None, how: str | None = None) -> dict | None:
    """What a derived figure keeps of its source's locator: the segment it is a line of (AMD's Client under Client and
    Gaming), so a worked-out Q4 nests where its quarters do. With its inputs, it also says what it was worked out from:
    each period with its method and filing, and the arithmetic, so a derived figure traces to the figures behind it."""
    parent = (row.get("locator") or {}).get("parent")
    kept = {"parent": parent} if parent else {}
    if inputs:
        kept["derived_as"] = how
        kept["derived_from"] = [{"period": f"{source.get('fiscal_year')} {source.get('fiscal_period')}",
                                 "method": source.get("method"), "accession": source.get("source_accession"),
                                 # An input row the owner rejected for its own period: only its prior-year column is used.
                                 **({"own_period_rejected": True} if source.get("own_period_rejected") else {})}
                                for source in inputs]
    return kept or None


def _combine(annual: dict | None, quarters: list[dict], target: str) -> list[dict]:
    rows = []
    for key in (annual or quarters[-1]):
        parts = [quarter[key] for quarter in quarters]
        base = annual[key] if annual else parts[-1]
        # The arithmetic is domain/derivation.py's: FY - Q1 - Q2 - Q3, or Q1 + Q2 + Q3 + Q4.
        values = [part["value"] for part in parts]
        value = less(annual[key]["value"], values) if annual else added(values)
        sources = [*parts, *([annual[key]] if annual else [])]
        verified = all(source["validation_status"] == "verified" for source in sources)
        notes = [] if verified else ["derived from values that need review"]
        rejected = False
        if reason := _sources_incompatible_reason(sources, base.get("fiscal_year")):
            verified, rejected, notes = False, True, [*notes, reason]
        if annual and value < 0 <= annual[key]["value"] and not balancing(key) and not _signed(annual[key]):
            verified, notes = False, [*notes, "derived Q4 is negative"]
        if annual and _later_basis(parts, annual[key]):
            # No filing states a Q4 worked out across two bases, so none is served: the owner rejected all 14 such
            # (JPM and MSFT 2016, 2026-11-10) when they were only held for review.
            verified, rejected, notes = False, True, [*notes, LATER_BASIS_NOTE]
        rows.append({
            **base,
            "fiscal_period": target,
            "period_end": base["period_end"],
            "value": value,
            "method": "derived",
            "validation_status": "rejected" if rejected else "verified" if verified else "needs_review",
            "reconciliation_error_pct": None,
            "notes": notes,
            "locator": _kept(base, sources, "year less its quarters" if annual else "sum of its quarters"),
        })
    # Carry the reported revenue total through the same arithmetic, so derived periods still reconcile.
    totals = [_total(period) for period in quarters]
    annual_total = _total(annual) if annual else None
    if all(total is not None for total in totals) and (annual is None or annual_total is not None):
        total = less(annual_total, totals) if annual else added(totals)
        if total:
            _reconcile(rows, total)
    return rows


LATER_BASIS_NOTE = "worked out from quarters a later report restates, less the year as first reported"


def _later_basis(parts: list[dict], year: dict) -> bool:
    """A quarter taken from a later report's year-ago column is on that report's basis; the year as its own report gave
    it may not be. Apple's 2019 reports restated 2018's quarters for a new revenue standard, and its 2018 10-K's year less
    them gave a Q4 that matched neither basis (iPhone $38.6B, reported $37.2B)."""
    return any((part.get("locator") or {}).get("year_ago") for part in parts) and not (year.get("locator") or {}).get("year_ago")


def _align(annual: dict, quarter: dict) -> dict:
    """A quarter laid out like its year before subtracting:
    - rows the year folds into "Other" (Nvidia's 10-K shows four regions, its 10-Qs six) are added to the quarter's
      "Other";
    - an immaterial row the year does not list (TSMC's 10nm, under 1% of the quarter) is left out;
    - a row the year lists that a whole quarter does not (TSMC's 7nm before its Q2 2018 ramp) was nothing then: the
      quarter's own parts already add up to its total."""
    missing = [key for key in annual if (balancing(key) or _complete(quarter)) and key not in quarter]
    if missing and quarter:
        template = next(iter(quarter.values()))
        quarter = {**quarter, **{key: {**template, "kpi_key": key, "kpi_label": annual[key]["kpi_label"], "value": 0.0}
                                 for key in missing}}
    extra = [key for key in quarter if key not in annual]
    if not extra:
        return quarter
    aligned = {key: value for key, value in quarter.items() if key in annual}
    total = sum(float(value["value"]) for value in quarter.values()) or 1.0
    folded = 0.0
    for key in extra:
        value = float(quarter[key]["value"])
        if "other" in annual and "other" in quarter:
            folded += value
        elif abs(value) >= 0.01 * abs(total):
            return quarter  # a material row the year lacks: the two do not describe one breakdown
    if folded:
        aligned["other"] = {**quarter["other"], "value": float(quarter["other"]["value"]) + folded}
    return aligned


def _complete(quarter: dict) -> bool:
    """Whether a quarter's parts add up to the total its own report gives."""
    total = _total(quarter) if quarter else None
    return bool(total) and abs(sum(float(row["value"]) for row in quarter.values()) - total) <= abs(total) * 0.001


def _nine_months(annual: dict, third: dict | None, next_third: dict | None) -> tuple[dict, float, dict] | None:
    """(member → nine-month value, their total, the rows they came from) on the year's basis, if any report has them."""
    candidates = []
    if third:
        candidates.append((third, "ytd", "ytd_total"))
    if next_third:
        candidates.append((next_third, "prior_ytd", "prior_ytd_total"))
    for rows, field, total_field in candidates:
        values = {key: (row.get("locator") or {}).get(field) for key, row in rows.items()}
        values = {key: value for key, value in values.items() if isinstance(value, (int, float))}
        totals = [(row.get("locator") or {}).get(total_field) for row in rows.values()]
        total = next((t for t in totals if isinstance(t, (int, float))), None)
        missing = [key for key in annual if balancing(key) and key not in values]
        if total is not None and len(missing) == 1 and set(values) | set(missing) == set(annual):
            values = {**values, missing[0]: less(float(total), list(values.values()))}  # what the other rows leave over
        if total is not None and set(values) == set(annual):
            return values, _same_scope(rows, values, float(total)), rows
    return None


def _same_scope(rows: dict, nine: dict, total: float) -> float:
    """The nine months' total on the group's own scope. Segment income is the business segments alone, its total their
    own sum (readers/segment_income.py, since 2026-11-22), so its nine months add up the same way. A reading stored before
    then kept the consolidated figure beside them (Nvidia's Q3 FY2018 10-Q: 2,137 against segments of 2,548), so FY less
    the nine months failed to reconcile for that alone and Q4 flipped to the year less its rounded quarters (GPU 1,165,
    then 1,166 on 2026-12-10)."""
    if next(iter(rows.values())).get("group_key") == INCOME_GROUP and set(nine) == set(rows):
        return sum(float(value) for value in nine.values())
    return total


def _set_aside_nine(annual: dict, third: dict | None, rejected: dict[str, dict] | None) -> tuple[dict, float, dict] | None:
    """The year's nine months from next year's Q3 report when the owner rejected that report's rows for their own period
    (Broadcom's four FY2018 segments, rejected when the 2019 recast became FY2018's stored basis): the report's prior-year
    nine-month column is still the issuer's printed figure for this year, on this year's basis, so a Q4 worked out from it
    stands (FY2017's was withdrawn as "inputs no longer available", 2026-12-10). Only when the same report's prior-year
    quarter column is this year's stored Q3, line for line: the rejection was of the later period, not of the reading."""
    if not rejected or not third or set(rejected) != set(third):
        return None
    if any(not isinstance(prior := (row.get("locator") or {}).get("prior"), (int, float))
           or abs(float(prior) - float(third[key]["value"])) > max(abs(float(third[key]["value"])) * 1e-6, 0.5)
           for key, row in rejected.items()):
        return None
    sources = {key: {**row, "validation_status": "verified", "own_period_rejected": True} for key, row in rejected.items()}
    return _nine_months(annual, None, sources)


def _later_year(annual: dict, next_year: dict | None) -> dict | None:
    """The year as next year's 10-K restates it (its year-ago column), on the basis of quarters taken from next year's
    reports, when it covers the same rows and adds up to the year's reported revenue."""
    if not next_year:
        return None
    priors = {key: (row.get("locator") or {}).get("prior") for key, row in next_year.items()}
    # The restated year adds up to the total the same report restates beside it (Bank of America's 2019 10-K: 2018 at
    # $91,630 million, first reported $91,857 million), else to the year as first reported.
    restated = next((t for row in next_year.values() if isinstance(t := (row.get("locator") or {}).get("prior_total"), (int, float))), None)
    total = restated if restated is not None else _total(annual)
    if not all(isinstance(value, (int, float)) for value in priors.values()) or total is None \
            or abs(sum(priors.values()) - total) > abs(total) * 0.001:
        return None
    base = next(iter(annual.values()))
    return {key: {**row, "fiscal_year": base["fiscal_year"], "fiscal_period": "FY", "period_end": base["period_end"],
                  "value": priors[key], "locator": {**(row.get("locator") or {}), "total": total, "year_ago": True},
                  "notes": [*(row.get("notes") or []), "the year as the following year's 10-K restates it"]}
            for key, row in next_year.items()}


def _restated_year(annual: dict, next_year: dict | None, next_third: dict | None):
    """The year and its nine months both as next year's filings restate them, when they cover the same rows and the
    restated year adds up to the year's reported revenue."""
    if not next_year or not next_third:
        return None
    priors = {key: (row.get("locator") or {}).get("prior") for key, row in next_year.items()}
    if not all(isinstance(value, (int, float)) for value in priors.values()):
        return None
    total = _total(annual)
    if total is None or abs(sum(priors.values()) - total) > abs(total) * 0.001:
        return None
    nine = _nine_months(next_year, None, next_third)
    if not nine:
        return None
    base = next(iter(annual.values()))
    year = {key: {**row, "fiscal_year": base["fiscal_year"], "period_end": base["period_end"], "value": priors[key],
                  "locator": {**(row.get("locator") or {}), "total": total},
                  "notes": [*(row.get("notes") or []), "on the layout of the following year's filings"]}
            for key, row in next_year.items()}
    return (year, *nine)


def _combine_year_to_date(annual: dict, nine: dict, nine_total: float, sources: dict) -> list[dict]:
    rows = []
    for key, year in annual.items():
        value = less(year["value"], [nine[key]])  # FY - 9M
        source = sources.get(key) or next(iter(sources.values()))  # a balancing row the nine months left implicit
        verified = year["validation_status"] == "verified" and source["validation_status"] == "verified"
        notes = [] if verified else ["derived from values that need review"]
        rejected = False
        if reason := _sources_incompatible_reason([year, source], year.get("fiscal_year")):
            verified, rejected, notes = False, True, [*notes, reason]
        # Hedging or eliminations may turn either way, as may a segment's operating income.
        if value < 0 <= year["value"] and not balancing(key) and not _signed(year):
            verified, notes = False, [*notes, "derived Q4 is negative"]
        rows.append({**year, "fiscal_period": "Q4", "value": value, "method": "derived",
                     "validation_status": "rejected" if rejected else "verified" if verified else "needs_review",
                     "reconciliation_error_pct": None, "notes": notes,
                     "locator": _kept(year, [year, source], "year less its first nine months")})
    annual_total = _total(annual)
    if annual_total is not None:
        total = less(annual_total, [nine_total])
        if total:
            _reconcile(rows, total)
    return rows


def _reconcile(rows: list[dict], total: float) -> None:
    """A derived period is verified only if its parts add up to its derived total, like any reported one, and it is
    published whole: one flagged part (a negative Q4) flags them all."""
    # Lines of another row of the period (Apollo's management fees by asset class) are counted in that row.
    keys = {row["kpi_key"] for row in rows}
    top = [row for row in rows if (row.get("locator") or {}).get("parent") not in keys]
    error, too_far = derived_gap(sum(row["value"] for row in top), total)
    for row in rows:
        row["reconciliation_error_pct"] = error
        row["locator"] = {**(row.get("locator") or {}), "total": total}
        if too_far and row["validation_status"] == "verified":
            row["validation_status"] = "needs_review"
            row["notes"] = [*row["notes"], f"derived parts differ from the derived total by {error:.1%}"]
    _whole(rows)


def _whole_rows(rows: list[dict]) -> list[dict]:
    _whole(rows)
    return rows


def _whole(rows: list[dict]) -> None:
    if any(row["validation_status"] != "verified" for row in rows):
        for row in rows:
            if row["validation_status"] == "verified":
                row["validation_status"] = "needs_review"
                row["notes"] = [*row["notes"], "another part of this period needs review"]


def _total(period: dict) -> float | None:
    locator = next(iter(period.values())).get("locator") or {}
    total = locator.get("total")
    return float(total) if isinstance(total, (int, float)) else None


def _same_keys(*periods: dict) -> bool:
    keys = set(periods[0])
    return all(set(period) == keys for period in periods[1:])


def _method(period: dict) -> str:
    return next(iter(period.values()))["method"]


def _only_derived(period: dict | None) -> bool:
    return bool(period) and all(value["method"] == "derived" for value in period.values())


def same_derivation(stored: dict, derived: dict) -> bool:
    """Whether a stored derived figure already says what the new one says: its value, its standing and its inputs. One
    derived before its inputs were kept is written once more to record them (a locator alone makes no new version)."""
    return (float(stored["value"]) == float(derived["value"]) and stored["validation_status"] == derived["validation_status"]
            and (stored.get("locator") or {}).get("derived_from") == (derived.get("locator") or {}).get("derived_from"))
