"""A report total that holds a fact no line stores (GroupMapping.report_remainder): Micron's segment operating income
ties to its consolidated operating income less corporate costs (CorporateNonSegmentMember), Q1 FY2027 10-Q."""
import copy

import pandas as pd

from kpi_extractor.owner.refresh import OwnerRefresh
from kpi_extractor.owner.resolve import facts_of

from tests.owner.test_owner_refresh import SOURCES, _fact, _keys, _report, _stored

CORPORATE = {"kind": "xbrl", "concepts": ["Revenues"], "members": {"ConsolidationItemsAxis": "CorporateNonSegmentMember"}}


def _plan(remainder: bool, corporate: float = -100.0):
    sources = copy.deepcopy(SOURCES)
    if remainder:
        sources["groups"]["segments"]["report_remainder"] = [CORPORATE]
    rows = [_fact(1100.0, "2026-07-01", "2026-09-30"),
            _fact(700.0, "2026-07-01", "2026-09-30", seg="fake:AlphaMember"),
            _fact(500.0, "2026-07-01", "2026-09-30", seg="fake:BetaMember")]
    if corporate is not None:
        rows.append(_fact(corporate, "2026-07-01", "2026-09-30", cons="us-gaap:CorporateNonSegmentMember"))
    facts = facts_of(pd.DataFrame(rows))
    refresh = OwnerRefresh("FAKE", {"model": "owner", "version": 3, "sources": sources}, _stored(), {},
                           facts=lambda ref: facts, document=lambda ref: None)
    return refresh.plan([_report()], [])


def test_the_lines_tie_to_the_total_less_its_remainder():
    plan = _plan(remainder=True)
    rows = [row for row in plan.rows if row["group_key"] == "segments"]
    assert _keys(rows) == [("segments", "alpha", "2026", "Q3"), ("segments", "beta", "2026", "Q3")]
    assert all(row["validation_status"] == "verified" for row in rows)
    assert rows[0]["locator"]["total"] == 1200.0 and rows[0]["locator"]["total_printed"] == 1100.0


def test_without_the_remainder_the_lines_do_not_tie():
    plan = _plan(remainder=False)
    assert not [row for row in plan.rows if row["group_key"] == "segments"]
    assert [h.kind for h in plan.hand if h.group_key == "segments"] == ["basis"]


def test_a_remainder_the_filing_does_not_tag_leaves_the_table_for_the_owner():
    plan = _plan(remainder=True, corporate=None)
    assert not [row for row in plan.rows if row["group_key"] == "segments"]
    basis = [h for h in plan.hand if h.group_key == "segments" and h.kind == "basis"]
    assert basis and "report remainder CorporateNonSegmentMember" in basis[0].reason
