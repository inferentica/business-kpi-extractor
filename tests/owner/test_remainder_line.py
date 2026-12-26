"""A line no filing prints, worked out as its table's total less the other lines (owner/remainder_line.py): SBA
Communications' "Other International", from its Q3 2026 figures (International 210,995 thousand, Brazil 94.4 million)."""
from datetime import date

import pytest

from kpi_extractor.owner.refresh import OwnerRefresh
from kpi_extractor.owner.resolve import Fact
from kpi_extractor.owner.sources import OwnerSources, parse_sources
from kpi_extractor.sources.base import FilingRef

INTL = {"kind": "xbrl", "concepts": ["Revenues"], "members": {"StatementBusinessSegmentsAxis": "InternationalMember"}}
BRAZIL = {"kind": "xbrl", "concepts": ["Revenues"],
          "members": {"StatementBusinessSegmentsAxis": "InternationalMember", "StatementGeographicalAxis": "BR"}}
Q3 = FilingRef("acc-q3", "10-Q", date(2026, 11, 3), "periodic_report", "https://www.sec.gov/q3.htm", period_end=date(2026, 9, 30))
NINE = FilingRef("acc-9m", "10-Q", date(2025, 11, 3), "periodic_report", "https://www.sec.gov/9m.htm", period_end=date(2025, 9, 30))
TENK = FilingRef("acc-10k", "10-K", date(2026, 2, 20), "periodic_report", "https://www.sec.gov/k.htm", period_end=date(2025, 12, 31))
REL = FilingRef("acc-rel", "8-K", date(2026, 10, 30), "earnings_release", "https://www.sec.gov/r.htm", period_end=date(2026, 9, 30))
LABELS = {"brazil": "Brazil", "other": "Other International"}


def fact(value, start, end, country=None):
    members = {"StatementBusinessSegmentsAxis": "InternationalMember", **({"StatementGeographicalAxis": country} if country else {})}
    return Fact("Revenues", date.fromisoformat(start), date.fromisoformat(end), frozenset(members.items()), value, 1000.0)


def sources(**lines):
    return {"lines": {"country.brazil": {"report": BRAZIL}, "country.other": {"remainder": "International less Brazil"}, **lines},
            "groups": {"country": {"report_total": INTL}}}


def row(kpi, year, period, end, value):
    return {"symbol": "SBAC", "group_key": "country", "kpi_key": kpi, "fiscal_year": year, "fiscal_period": period, "period_end": end,
            "group_label": "International by Country", "group_kind": "revenue_breakdown", "group_order": 0, "kpi_label": LABELS[kpi],
            "kpi_order": 0, "unit": "currency", "currency": "USD", "value": value, "method": "xbrl", "validation_status": "verified",
            "owner_decision": "confirmed", "source_accession": "acc-old", "source_url": "https://www.sec.gov/o.htm", "locator": {}}


def plan(facts, reports, releases=(), spec=None, last=("2026", "Q2", "2026-06-30")):
    rows = [row(kpi, *last, 100e6) for kpi in LABELS] + [row(kpi, str(int(last[0]) - 1), "FY", f"{int(last[0]) - 1}-12-31", 400e6) for kpi in LABELS]
    filings = {"acc-9m": {"accession": "acc-9m", "status": "processed"}}
    refresh = OwnerRefresh("SBAC", {"model": "owner", "version": 1, "sources": spec or sources()}, rows, filings,
                           facts=lambda ref: facts.get(ref.accession), document=lambda ref: None)
    out = refresh.plan(list(reports), list(releases))
    return {(r["kpi_key"], r["fiscal_period"]): r for r in out.rows}, out


QUARTER = [fact(210995e3, "2026-07-01", "2026-09-30"), fact(94.4e6, "2026-07-01", "2026-09-30", "BR")]


def test_the_line_is_the_total_less_the_other():
    rows, out = plan({"acc-q3": QUARTER}, [Q3])
    other = rows["other", "Q3"]
    assert other["value"] == 116595e3 and other["method"] == "derived" and other["validation_status"] == "verified"
    assert other["locator"]["total"] == 210995e3 and rows["brazil", "Q3"]["method"] == "xbrl" and not out.hand
    assert [(i["line"], i["value"], i["accession"]) for i in other["locator"]["derived_from"]] == \
        [("total", 210995e3, "acc-q3"), ("country.brazil", 94.4e6, "acc-q3")]
    assert "nine months" not in other["notes"][0]


def test_a_fourth_quarter_and_the_year():
    year = [fact(840e6, "2025-01-01", "2025-12-31"), fact(376e6, "2025-01-01", "2025-12-31", "BR")]
    nine = [fact(620e6, "2025-01-01", "2025-09-30"), fact(280e6, "2025-01-01", "2025-09-30", "BR")]
    rows, out = plan({"acc-10k": year, "acc-9m": nine}, [NINE, TENK], last=("2025", "Q3", "2025-09-30"))
    assert {key: r["value"] for key, r in rows.items()} == {("brazil", "Q4"): 96e6, ("other", "Q4"): 124e6, ("brazil", "FY"): 376e6,
                                                            ("other", "FY"): 464e6}
    assert not out.hand and rows["other", "FY"]["method"] == "derived"


def test_it_waits_with_the_line_that_waits_for_the_report():
    rows, out = plan({}, [], [REL])
    assert not rows and not out.hand


@pytest.mark.parametrize("facts", [
    QUARTER[:1],                                                            # the other line is missing
    QUARTER[1:],                                                            # the total is
    [*QUARTER, fact(20e6, "2026-07-01", "2026-09-30", "CL")],               # a second country: the remainder is another thing
    [fact(90e6, "2026-07-01", "2026-09-30"), QUARTER[1]],                   # more than the total
])
def test_anything_unproven_goes_to_a_person(facts):
    rows, out = plan({"acc-q3": facts}, [Q3])
    assert not rows and [(h.group_key, h.kind) for h in out.hand] == [("country", "basis")]


def test_the_total_may_be_another_tables_line():
    spec = sources(**{"segments.intl": {"report": INTL}})
    spec["groups"]["country"]["report_total"] = {"kind": "line", "line": "segments.intl"}
    stored = {**row("other", "2026", "Q2", "2026-06-30", 200e6), "group_key": "segments", "kpi_key": "intl", "kpi_label": "International"}
    for facts, expected in ((QUARTER, 116595e3), ([*QUARTER, fact(20e6, "2026-07-01", "2026-09-30", "CL")], None)):
        refresh = OwnerRefresh("SBAC", {"model": "owner", "version": 1, "sources": spec},
                               [stored, *(row(kpi, "2026", "Q2", "2026-06-30", 100e6) for kpi in LABELS)], {},
                               facts=lambda ref, facts=facts: facts, document=lambda ref: None)
        got = {r["kpi_key"]: r["value"] for r in refresh.plan([Q3], []).rows}
        assert got.get("other") == expected and "intl" in got


def test_the_mapping_takes_no_source_and_one_line_a_table():
    assert parse_sources(sources())[1] is None
    assert parse_sources(sources(**{"country.other": {"remainder": "x", "hand": "y"}}))[1]
    assert parse_sources(sources(**{"country.third": {"remainder": "x"}}))[1]
    assert "remainder" not in OwnerSources.model_validate({"lines": {"a.b": {"hand": "z"}}}).model_dump_json()
