"""A new filing whose year-ago column restates a line's stored figure (owner/restated.py): the refresh does not continue
the line by itself. Its table's new period is a basis change for the owner to decide, as for Campbell's fiscal 2027 10-Q,
which printed the recast Q1 FY2026 beside Q1 FY2027 and whose figures the refresh wrote onto the old lines unchecked."""
import pandas as pd

from kpi_extractor.owner.refresh import OwnerRefresh
from kpi_extractor.owner.resolve import facts_of
from kpi_extractor.owner.restated import restated

from tests.owner.test_owner_refresh import SOURCES, _fact, _keys, _owner_row, _report, _stored

YEAR_AGO = [_owner_row("segments", "alpha", "2025", "Q3", "2025-09-30", 850.0),
            _owner_row("segments", "beta", "2025", "Q3", "2025-09-30", 450.0)]


def _facts(alpha_ago: float, beta_ago: float = 450.0):
    return facts_of(pd.DataFrame([
        _fact(1200.0, "2026-07-01", "2026-09-30"), _fact(700.0, "2026-07-01", "2026-09-30", seg="fake:AlphaMember"),
        _fact(500.0, "2026-07-01", "2026-09-30", seg="fake:BetaMember"),
        _fact(alpha_ago + beta_ago, "2025-07-01", "2025-09-30"),
        _fact(alpha_ago, "2025-07-01", "2025-09-30", seg="fake:AlphaMember"),
        _fact(beta_ago, "2025-07-01", "2025-09-30", seg="fake:BetaMember")]))


def _plan(alpha_ago: float, values=None):
    spec = {"model": "owner", "version": 3, "sources": SOURCES}
    refresh = OwnerRefresh("FAKE", spec, values if values is not None else _stored() + YEAR_AGO, {},
                           facts=lambda ref: _facts(alpha_ago), document=lambda ref: None)
    return refresh.plan([_report()], [])


def test_a_restated_year_ago_column_builds_nothing_and_queues_a_basis_read():
    plan = _plan(alpha_ago=900.0)  # the filing moves 50 into Alpha's Q3 2025 (from Beta: the total is not the same)
    assert not [row for row in plan.rows if row["group_key"] == "segments"]
    basis = [h for h in plan.hand if h.kind == "basis"]
    assert [(h.group_key, h.fiscal_year, h.fiscal_period) for h in basis] == [("segments", "2026", "Q3")]
    assert "segments.alpha: 10-Q acc-2026Q3 restates Q3 2025 as 900, the line stores 850" in basis[0].reason
    assert "owner's decision" in basis[0].reason


def test_an_unchanged_year_ago_column_continues_the_lines():
    plan = _plan(alpha_ago=850.0)
    assert _keys(plan.rows) == [("segments", "alpha", "2026", "Q3"), ("segments", "beta", "2026", "Q3")]
    assert not [h for h in plan.hand if h.kind == "basis"]


def test_no_stored_year_ago_figure_is_no_restatement():
    plan = _plan(alpha_ago=900.0, values=_stored())  # nothing stored for Q3 2025: nothing to compare
    assert _keys(plan.rows) == [("segments", "alpha", "2026", "Q3"), ("segments", "beta", "2026", "Q3")]


def test_an_owner_decided_period_is_kept_and_not_asked_again():
    # The owner decided Q3 2026 already (Campbell's Q1 FY2027, confirmed 2026-12-10): nothing is built or queued.
    decided = [_owner_row("segments", "alpha", "2026", "Q3", "2026-09-30", 700.0),
               _owner_row("segments", "beta", "2026", "Q3", "2026-09-30", 500.0)]
    plan = _plan(alpha_ago=900.0, values=_stored() + YEAR_AGO + decided)
    assert not plan.rows and not [h for h in plan.hand if h.kind == "basis"]


def test_rounding_at_the_printed_scale_is_the_same_figure():
    assert not restated(1_665_400_000.0, 1_665_000_000.0, 1_000_000.0)  # millions printed: within half a million
    assert restated(1_699_000_000.0, 1_665_000_000.0, 1_000_000.0)
    assert not restated(850.0, 850.0, 1.0) and restated(851.5, 850.0, 1.0)


def test_a_rebased_line_is_not_a_restatement():
    # An organic measure's year-ago figure is computed anew each period (FactSet's organic ASV and organic revenues, Q1
    # FY2027 release): with the owner's `rebased` note on the lines, a different year-ago column continues them.
    import copy
    sources = copy.deepcopy(SOURCES)
    for key in ("segments.alpha", "segments.beta"):
        sources["lines"][key]["rebased"] = "organic: the year-ago figure leaves out the last twelve months' acquisitions"
    spec = {"model": "owner", "version": 3, "sources": sources}
    refresh = OwnerRefresh("FAKE", spec, _stored() + YEAR_AGO, {}, facts=lambda ref: _facts(900.0), document=lambda ref: None)
    plan = refresh.plan([_report()], [])
    assert _keys(plan.rows) == [("segments", "alpha", "2026", "Q3"), ("segments", "beta", "2026", "Q3")]
    assert not [h for h in plan.hand if h.kind == "basis"]
