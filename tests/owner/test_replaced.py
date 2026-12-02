"""Reorganized tables in the owner-locked refresh (owner/replaced.py): with a replacement record, a new filing's year-ago
column reprints a period the old lines still hold on the new lines, and the old figures are retired with a note.
Without one, nothing changes."""
from copy import deepcopy
from datetime import date

import pandas as pd

from kpi_extractor.owner.refresh import OwnerRefresh
from kpi_extractor.owner.replaced import replacements
from kpi_extractor.owner.resolve import facts_of
from kpi_extractor.sources.base import FilingRef
from kpi_extractor.store import CompanyStore

SEG = "dim_us-gaap_StatementBusinessSegmentsAxis"
MEMBERS = {"old_a": "OldAMember", "old_b": "OldBMember", "new_x": "NewXMember", "new_y": "NewYMember", "keep": "KeepMember"}
SOURCES = {
    "lines": {f"segments.{kpi}": {"report": {"kind": "xbrl", "concepts": ["Revenues"],
                                             "members": {"StatementBusinessSegmentsAxis": member}}}
              for kpi, member in MEMBERS.items() if not kpi.startswith("old")},
    "groups": {"segments": {"report_total": {"kind": "xbrl", "concepts": ["Revenues"], "members": {}},
                            "known_members": ["OldAMember", "OldBMember"]}},
}
RECORD = {"segments": {"label": "Revenue by Segment", "members": {},
                       "replaced": [{"since": "2026-Q1", "lines": ["old_a", "old_b"], "by": ["new_x", "new_y"]}]}}
ENDS = {"2025Q3": "2025-09-30", "2025Q4": "2025-12-31", "2026Q1": "2026-03-31", "2026Q2": "2026-06-30"}


def _row(kpi, period, value):
    year, quarter = period[:4], period[4:]
    return {"symbol": "FAKE", "group_key": "segments", "kpi_key": kpi, "fiscal_year": year, "fiscal_period": quarter,
            "period_end": ENDS[period], "group_label": "Revenue by Segment", "group_kind": "revenue_breakdown", "group_order": 0,
            "kpi_label": kpi, "kpi_order": 0, "unit": "currency", "currency": "USD", "value": value, "method": "xbrl",
            "validation_status": "verified", "owner_decision": "confirmed", "source_accession": f"acc-{period}",
            "source_url": "https://www.sec.gov/a.htm", "locator": {"total": 1000.0}}


def _stored(extra=()):
    rows = [_row(kpi, period, value) for period in ("2025Q3", "2025Q4") for kpi, value in (("old_a", 300.0), ("old_b", 200.0), ("keep", 500.0))]
    rows += [_row(kpi, period, value) for period in ("2026Q1", "2026Q2") for kpi, value in (("new_x", 340.0), ("new_y", 160.0), ("keep", 500.0))]
    return rows + list(extra)


def _fact(value, start, end, member=None):
    return {"concept": "us-gaap:Revenues", "numeric_value": value, "period_type": "duration", "period_start": start,
            "period_end": end, SEG: f"fake:{member}" if member else None}


def _facts(ago_total=1000.0, ago=True):
    rows = [_fact(1100.0, "2026-07-01", "2026-09-30"), _fact(380.0, "2026-07-01", "2026-09-30", "NewXMember"),
            _fact(170.0, "2026-07-01", "2026-09-30", "NewYMember"), _fact(550.0, "2026-07-01", "2026-09-30", "KeepMember")]
    if ago:  # the year-ago column, on the new segments
        rows += [_fact(ago_total, "2025-07-01", "2025-09-30"), _fact(350.0, "2025-07-01", "2025-09-30", "NewXMember"),
                 _fact(150.0, "2025-07-01", "2025-09-30", "NewYMember"), _fact(500.0, "2025-07-01", "2025-09-30", "KeepMember")]
    return facts_of(pd.DataFrame(rows))


REPORT = FilingRef("acc-2026Q3", "10-Q", date(2026, 10, 30), "periodic_report", "https://www.sec.gov/q3.htm", period_end=date(2026, 9, 30))


def _plan(names=RECORD, values=None, facts=None, rejected=frozenset()):
    spec = {"model": "owner", "version": 2, "sources": SOURCES, "names": names}
    refresh = OwnerRefresh("FAKE", spec, _stored() if values is None else values, {}, rejected=rejected,
                           facts=lambda ref: facts if facts is not None else _facts(), document=lambda ref: None)
    return refresh.plan([REPORT], [])


def _written(plan):
    return sorted((row["kpi_key"], row["fiscal_year"] + row["fiscal_period"], row["value"], row["validation_status"]) for row in plan.rows)


def test_a_reprint_fills_the_new_lines_and_retires_the_old_figures_with_a_note():
    plan = _plan()
    assert _written(plan) == [("keep", "2026Q3", 550.0, "verified"), ("new_x", "2025Q3", 350.0, "verified"),
                              ("new_x", "2026Q3", 380.0, "verified"), ("new_y", "2025Q3", 150.0, "verified"),
                              ("new_y", "2026Q3", 170.0, "verified")]
    reprint = next(row for row in plan.rows if row["fiscal_year"] == "2025")
    assert reprint["period_end"] == "2025-09-30" and reprint["locator"]["total"] == 1000.0
    assert "replaces old_a, old_b" in reprint["notes"][-1]
    assert plan.retire == [
        {"group_key": "segments", "kpi_key": kpi, "fiscal_year": "2025", "fiscal_period": "Q3",
         "note": "Replaced by the reprint on the new segments in 10-Q acc-2026Q3 (filed 2026-10-30)"} for kpi in ("old_a", "old_b")]
    assert plan.hand == []


def test_preserved_replacements_refresh_only_the_new_period():
    names = deepcopy(RECORD)
    names["segments"]["replaced"][0]["preserve_history"] = True
    stored = _stored([_row("old_a", "2026Q2", 300.0), _row("old_b", "2026Q2", 200.0)])
    snapshot = deepcopy(stored)

    plan = _plan(names=names, values=stored)

    assert _written(plan) == [
        ("keep", "2026Q3", 550.0, "verified"),
        ("new_x", "2026Q3", 380.0, "verified"),
        ("new_y", "2026Q3", 170.0, "verified"),
    ]
    assert plan.hand == [] and plan.retire == []
    assert stored == snapshot


def test_without_a_record_the_refresh_is_as_before():
    plain = _plan(names={"segments": {"label": "Revenue by Segment", "members": {}}})
    assert _written(plain) == [row for row in _written(_plan()) if row[1] == "2026Q3"]
    # As before: the old lines, reported within two quarters, are still read for the new quarter (no source: by hand).
    assert plain.retire == [] and sorted((h.kpi_key, h.kind) for h in plain.hand) == [("old_a", "unmapped"), ("old_b", "unmapped")]
    assert _written(_plan(names=None)) == _written(plain)


def test_a_reprint_that_does_not_tie_is_read_by_hand_and_retires_nothing():
    plan = _plan(facts=_facts(ago_total=1100.0))
    assert [row["fiscal_year"] for row in plan.rows] == ["2026"] * 3
    assert plan.retire == []
    assert [(h.fiscal_year, h.fiscal_period, h.kind) for h in plan.hand] == [("2025", "Q3", "hand")]
    assert "add up to 1,000, the total is 1,100" in plan.hand[0].reason


def test_no_year_ago_column_queues_the_reprint_by_hand():
    plan = _plan(facts=_facts(ago=False))
    assert plan.retire == [] and [h.fiscal_year for h in plan.hand] == ["2025"]


def test_a_period_the_new_lines_partly_hold_is_left_to_the_owner():
    plan = _plan(values=_stored([_row("new_x", "2025Q3", 350.0)]))
    assert [row["fiscal_year"] for row in plan.rows] == ["2026"] * 3 and plan.retire == [] and plan.hand == []


def test_a_reprint_the_owner_rejected_before_is_not_written_again():
    plan = _plan(rejected={("segments", "new_x", "2025", "Q3")})
    assert [row["fiscal_year"] for row in plan.rows] == ["2026"] * 3 and plan.retire == []
    assert "rejected new_x" in plan.hand[0].reason


def test_replaced_lines_are_not_current_lines():
    spec = {"model": "owner", "version": 2, "sources": SOURCES, "names": RECORD}
    late = [_row(kpi, "2026Q1", 1.0) for kpi in ("old_a",)]  # a replaced line with a recent figure still gets no new period
    refresh = OwnerRefresh("FAKE", spec, _stored(late), {}, facts=lambda ref: None, document=lambda ref: None)
    assert "segments.old_a" not in refresh.current_lines("quarter")


def test_replacement_records_parse_only_whole_entries():
    assert replacements({"names": {"g": {"replaced": [
        {"since": "2027-Q1", "lines": ["a"], "by": ["b"]}, {"lines": ["a"]}, {"lines": [], "by": ["b"]},
        {"lines": ["a"], "by": ["a"]}, "x"]}, "h": {"label": "H"}, "i": "not a dict"}}) == {
        "g": [replacements({"names": {"g": {"replaced": [{"since": "2027-Q1", "lines": ["a"], "by": ["b"]}]}}})["g"][0]]}
    assert replacements(None) == {} and replacements({"names": []}) == {}


class _Control:
    def __init__(self):
        self.calls = []

    def call(self, operation, **payload):
        self.calls.append((operation, payload))
        return {}


def test_the_store_sends_retirements_in_their_own_call():
    control = _Control()
    store = CompanyStore(control, "FAKE", type("Result", (), {"values": 0, "filings": 0, "errors": [], "needs_review": 0})())
    items = [{"group_key": "segments", "kpi_key": "old_a", "fiscal_year": "2025", "fiscal_period": "Q3", "note": "Replaced by x"}]
    store.retire(items)
    assert control.calls == [("store", {"symbol": "FAKE", "filings": [], "values": [], "retire": items})]
