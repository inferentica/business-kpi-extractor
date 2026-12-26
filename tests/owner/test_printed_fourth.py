"""A fourth quarter as the release prints it (owner/printed_fourth.py), and the year of a line read from releases alone
(owner/year_rows.py). The release's cells are Martin Marietta's Q4 2025 release (8-K 0001193125-26-045530: its first table,
its segment table and its product table); the XBRL facts carry the 10-K's year and the Q3 10-Q's nine months at the values
that give the segment line Specialties 132 where the release prints 133 (441 less 309)."""
from datetime import date

import pandas as pd
import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner.refresh import OwnerRefresh
from kpi_extractor.owner.resolve import facts_of
from kpi_extractor.sources.base import FilingRef

SEG = "dim_us-gaap_StatementBusinessSegmentsAxis"
METRICS = [
    ['', 'Quarter Ended December 31,', '', '', 'Year Ended December 31,', '', ''],
    ['(in millions, unless otherwise noted)', '2025', '2024', '% Change', '2025', '2024', '% Change'],
    ['Aggregates product line:', '', '', '', '', '', ''],
    ['Shipments (tons)', '48.9', '47.9', '2%', '198.5', '191.1', '4%'],
    ['Average selling price per ton', '$23.11', '$21.95', '5%', '$23.30', '$21.80', '7%'],
    ['Revenues', '$1,225', '$1,137', '8%', '$5,004', '$4,514', '11%'],
    ['Gross Profit3', '$420', '$379', '11%', '$1,677', '$1,449', '16%'],
    ['Gross profit per ton3', '$8.59', '$7.92', '9%', '$8.45', '$7.58', '12%'],
]
SEGMENTS = [
    ['MARTIN MARIETTA MATERIALS, INC.', '', '', '', ''],
    ['Unaudited Financial Highlights', '', '', '', ''],
    ['(In millions)', '', '', '', ''],
    ['', 'Three Months Ended', '', 'Year Ended', ''],
    ['', 'December 31,', '', 'December 31,', ''],
    ['', '2025', '2024', '2025', '2024'],
    ['Revenues:', '', '', '', ''],
    ['East Group', '$775', '$743', '$3,194', '$2,941'],
    ['West Group', '626', '592', '2,515', '2,401'],
    ['Total Building Materials business', '1,401', '1,335', '5,709', '5,342'],
    ['Specialties', '133', '77', '441', '320'],
    ['Total', '$1,534', '$1,412', '$6,150', '$5,662'],
]


def _release(metrics=METRICS, segments=SEGMENTS):
    tables = {"T0": Table("T0", "Fourth-Quarter and Full-Year Highlights", metrics),
              "T3": Table("T3", "8 Appendix 9 Appendix", segments)}
    return Document(source_url="https://www.sec.gov/mlm-ex99.htm", tables=tables, order=list(tables))


def _table(anchor, section, row, scale=1e6, **more):
    return {"kind": "table", "anchor": anchor, "section": section, "row": row, "scale": scale, **more}


def _xbrl(member):
    return {"kind": "xbrl", "concepts": ["Revenues"], "members": {"StatementBusinessSegmentsAxis": member}}


def _line(member, row, release=True):
    out = {"report": _xbrl(member)}
    if release:
        out["release"] = _table("Unaudited Financial Highlights", "Revenues", row)
    return out


def _sources(spec_release=True):
    return {
        "lines": {
            "segments.east": _line("EastMember", "East Group"), "segments.west": _line("WestMember", "West Group"),
            "segments.spec": _line("SpecialtiesMember", "Specialties", spec_release),
            "kpi_operating.agg_ship": {"release": _table("Highlights", "Aggregates product line:?", r"Shipments \(tons\)")},
            "kpi_operating.agg_asp": {"release": _table("Highlights", "Aggregates product line:?",
                                                        r"Average selling price per ton ?\d?", 1.0, unit="count")},
        },
        "groups": {"segments": {"report_total": {"kind": "xbrl", "concepts": ["Revenues"], "members": {}},
                                "release_total": _table("Unaudited Financial Highlights", "Revenues", "Total")}},
    }


LABELS = {"agg_ship": "Aggregates shipments (tons)", "agg_asp": "Aggregates average selling price per ton"}


def _row(group, kpi, period, end, value, unit="currency", **extra):
    return {"symbol": "MLM", "group_key": group, "kpi_key": kpi, "fiscal_year": end[:4], "fiscal_period": period, "period_end": end,
            "group_label": "Revenue by Segment" if group == "segments" else "Operating Metrics",
            "group_kind": "revenue_breakdown" if group == "segments" else "metric", "group_order": 0, "kpi_label": LABELS.get(kpi, kpi), "kpi_order": 0,
            "unit": unit, "currency": "USD", "value": value, "method": "xbrl", "validation_status": "verified",
            "owner_decision": "confirmed", "source_accession": "acc-" + period, "source_url": "https://www.sec.gov/a.htm", **extra}


def _stored():
    rows = []
    for period, end in (("Q3", "2025-09-30"), ("FY", "2024-12-31")):
        rows += [_row("segments", "east", period, end, 700e6), _row("segments", "west", period, end, 600e6),
                 _row("segments", "spec", period, end, 131e6),
                 _row("kpi_operating", "agg_ship", period, end, 57.9e6 if period == "Q3" else 191.1e6),
                 _row("kpi_operating", "agg_asp", period, end, 23.24 if period == "Q3" else 21.80)]
    return rows


def _fact(value, start, end, member=None, decimals=-6):
    return {"concept": "us-gaap:Revenues", "numeric_value": value, "period_type": "duration", "period_start": start,
            "period_end": end, "decimals": decimals, SEG: member}


def _facts(year_total=6150e6, decimals=-6):
    year = [_fact(year_total, "2025-01-01", "2025-12-31", None, decimals), _fact(3194e6, "2025-01-01", "2025-12-31", "mlm:EastMember", decimals),
            _fact(2515e6, "2025-01-01", "2025-12-31", "mlm:WestMember", decimals),
            _fact(441e6, "2025-01-01", "2025-12-31", "mlm:SpecialtiesMember", decimals)]
    nine = [_fact(4617e6, "2025-01-01", "2025-09-30", None, decimals), _fact(2419e6, "2025-01-01", "2025-09-30", "mlm:EastMember", decimals),
            _fact(1889e6, "2025-01-01", "2025-09-30", "mlm:WestMember", decimals),
            _fact(309e6, "2025-01-01", "2025-09-30", "mlm:SpecialtiesMember", decimals)]
    return facts_of(pd.DataFrame(year)), facts_of(pd.DataFrame(nine))


YEAR, NINE = _facts()
Q3 = FilingRef("acc-q3", "10-Q", date(2025, 11, 4), "periodic_report", "https://www.sec.gov/q3.htm", period_end=date(2025, 9, 30))
TENK = FilingRef("acc-10k", "10-K", date(2026, 2, 20), "periodic_report", "https://www.sec.gov/10k.htm", period_end=date(2025, 12, 31))
REL = FilingRef("acc-rel", "8-K", date(2026, 2, 11), "earnings_release", "https://www.sec.gov/rel.htm", period_end=date(2025, 12, 31))
FILINGS = {"acc-q3": {"accession": "acc-q3", "status": "processed"}}


def _plan(document=None, sources=None, values=None, filings=None, releases=(REL,), reports=(Q3, TENK), facts=None):
    document = document or _release()
    year, nine = facts or (YEAR, NINE)
    refresh = OwnerRefresh("MLM", {"model": "owner", "version": 3, "sources": sources or _sources()},
                           _stored() if values is None else values, filings or FILINGS,
                           facts=lambda ref: year if ref is TENK else nine, document=lambda ref: document if ref.role == "earnings_release" else None)
    return refresh.plan(list(reports), list(releases))


def _q4(plan, group="segments"):
    return {r["kpi_key"]: r for r in plan.rows if r["fiscal_period"] == "Q4" and r["group_key"] == group}


def test_a_printed_fourth_quarter_within_rounding_beats_the_year_less_nine_months():
    plan = _plan()
    rows = _q4(plan)
    assert {k: r["value"] for k, r in rows.items()} == {"east": 775e6, "west": 626e6, "spec": 133e6}
    assert all(r["validation_status"] == "verified" for r in rows.values())
    spec = rows["spec"]
    assert spec["locator"]["total"] == 1534e6 and spec["locator"]["fy_less_nine_months"] == "132,000,000"
    assert "as the release prints it" in " ".join(spec["notes"]) and spec["source_accession"] == "acc-rel"
    # The year is still the 10-K's.
    assert {r["kpi_key"]: r["value"] for r in plan.rows if r["fiscal_period"] == "FY" and r["group_key"] == "segments"} == {
        "east": 3194e6, "west": 2515e6, "spec": 441e6}


def test_a_printed_fourth_quarter_further_than_rounding_goes_to_a_hand_read_and_the_group_stays_on_the_difference():
    segments = [list(row) for row in SEGMENTS]
    segments[10][1] = "134"  # FY less nine months is 132: two units apart, more than half a unit of each of three cells
    plan = _plan(_release(segments=segments))
    rows = _q4(plan)
    assert {k: r["value"] for k, r in rows.items()} == {"east": 775e6, "west": 626e6}
    assert [(h.kpi_key, h.kind) for h in plan.hand if h.fiscal_period == "Q4" and h.group_key == "segments"] == [("spec", "differs")]
    assert "further apart than rounding" in next(h.reason for h in plan.hand if h.kpi_key == "spec")


def _reclassified(*, rebased=("east", "spec"), east="$771", total="$1,534"):
    """The issuer moved 5 from East to Specialties in the 10-K: the year is on a later basis than the nine months."""
    segments = [list(row) for row in SEGMENTS]
    segments[7][1], segments[10][1], segments[11][1] = east, "137", total
    sources = _sources()
    for key in rebased:
        sources["lines"][f"segments.{key}"]["rebased"] = "each filing reclassifies the year-ago columns"
    return _plan(_release(segments=segments), sources=sources)


def test_a_rebased_lines_printed_fourth_quarter_stands_however_far():
    plan = _reclassified()
    rows = _q4(plan)
    assert {k: (r["value"], r["validation_status"]) for k, r in rows.items()} == {
        "east": (771e6, "verified"), "west": (626e6, "verified"), "spec": (137e6, "verified")}
    assert not [h for h in plan.hand if h.group_key == "segments"]
    assert "different bases" in " ".join(rows["spec"]["notes"]) and "within rounding" in " ".join(rows["west"]["notes"])


def test_a_rebased_lines_printed_fourth_quarter_needs_its_whole_table_and_its_mark():
    for plan, asked in ((_reclassified(total="$1,560"), {"east", "spec"}), (_reclassified(rebased=("spec",)), {"east", "spec"})):
        assert {h.kpi_key for h in plan.hand if h.group_key == "segments" and h.fiscal_period == "Q4"} == asked
        assert {k: r["value"] for k, r in _q4(plan).items()} == {"west": 626e6}


def test_a_group_with_a_line_that_prints_no_fourth_quarter_stays_on_the_difference():
    plan = _plan(sources=_sources(spec_release=False))
    assert {k: r["value"] for k, r in _q4(plan).items()} == {"east": 775e6, "west": 626e6, "spec": 132e6}


def test_printed_lines_that_no_longer_tie_to_the_printed_total_leave_the_group_on_the_difference():
    segments = [list(row) for row in SEGMENTS]
    segments[11][1] = "$1,540"  # the release's own total no longer holds its lines (775 + 626 + 133)
    plan = _plan(_release(segments=segments))
    assert {k: r["value"] for k, r in _q4(plan).items()} == {"east": 775e6, "west": 626e6, "spec": 132e6}


def test_a_release_read_in_an_earlier_run_still_gives_the_printed_quarter_when_the_10k_comes():
    held = [_row("segments", k, "Q4", "2025-12-31", v, decision=None, source_accession="acc-rel", validation_status="needs_review")
            for k, v in (("east", 775e6), ("west", 626e6), ("spec", 133e6))]
    for row in held:
        row["owner_decision"] = None
    filings = {**FILINGS, "acc-rel": {"accession": "acc-rel", "status": "processed", "document_role": "earnings_release"}}
    plan = _plan(values=_stored() + held, filings=filings, reports=(Q3, TENK))
    rows = _q4(plan)
    assert {k: (r["value"], r["validation_status"]) for k, r in rows.items()} == {
        "east": (775e6, "verified"), "west": (626e6, "verified"), "spec": (133e6, "verified")}


def test_a_line_read_from_releases_alone_gets_its_fy_row_from_the_q4_releases_year_column():
    plan = _plan()
    metrics = {r["kpi_key"]: r for r in plan.rows if r["group_key"] == "kpi_operating"}
    fy = {k: r["value"] for k, r in metrics.items() if r["fiscal_period"] == "FY"}
    assert fy == {"agg_ship": 198.5e6, "agg_asp": 23.30}
    assert all(r["validation_status"] == "verified" and r["source_accession"] == "acc-rel"
               for r in plan.rows if r["fiscal_period"] == "FY" and r["group_key"] == "kpi_operating")
    assert {r["kpi_key"]: r["value"] for r in plan.rows if r["fiscal_period"] == "Q4" and r["group_key"] == "kpi_operating"} == {
        "agg_ship": 48.9e6, "agg_asp": 23.11}


def test_a_release_that_prints_no_year_queues_a_hand_entry_for_the_fy_instead_of_leaving_it_out():
    quarter_only = [row[:4] for row in METRICS]
    plan = _plan(_release(metrics=quarter_only))
    assert not [r for r in plan.rows if r["fiscal_period"] == "FY" and r["group_key"] == "kpi_operating"]
    asked = {h.kpi_key: h for h in plan.hand if h.fiscal_period == "FY" and h.group_key == "kpi_operating"}
    assert set(asked) == {"agg_ship", "agg_asp"}
    assert all("FY not printed in release; read the 10-K" in h.reason for h in asked.values())


def test_a_line_with_no_group_total_takes_its_printed_fourth_quarter_without_being_held_for_the_rounding_difference():
    sources = {"lines": {"kpi_operating.spec_rev": {"report": _xbrl("SpecialtiesMember"),
                                                      "release": _table("Unaudited Financial Highlights", "Revenues", "Specialties")}},
               "groups": {"kpi_operating": {"fy_rows": False}}}
    values = [_row("kpi_operating", "spec_rev", "Q3", "2025-09-30", 131e6)]
    plan = _plan(sources=sources, values=values)
    row = next(r for r in plan.rows if r["fiscal_period"] == "Q4")
    assert (row["value"], row["validation_status"]) == (133e6, "verified")


def test_a_printed_fourth_quarter_coarser_than_the_facts_it_is_checked_against_changes_nothing():
    # The 10-K and the 10-Q tag the segments to the thousand (decimals -3); the release prints millions.
    plan = _plan(facts=_facts(decimals=-3))
    assert {k: r["value"] for k, r in _q4(plan).items()} == {"east": 775e6, "west": 626e6, "spec": 132e6}


def test_printed_lines_do_not_build_a_group_that_fy_less_nine_months_would_not():
    # The year's total is 50 more than its segments: FY less nine months leaves 1,583 for lines adding up to 1,533 (a basis
    # change for a person), though the release's own lines tie to the release's own total.
    plan = _plan(facts=_facts(year_total=6200e6))
    assert not _q4(plan)
    assert any(h.kind == "basis" and h.group_key == "segments" and h.fiscal_period == "Q4" for h in plan.hand)


@pytest.mark.parametrize("printed, extra, asked", [
    (133e6, {}, []),  # a unit from the 132 of FY less nine months: rounding
    (134e6, {}, ["spec"]),  # two units: a person reads it
    (133e6, {"method": "derived"}, ["spec"]),  # a stored figure nobody printed has no rounding of its own
])
def test_an_owner_decided_printed_fourth_quarter_stands_within_rounding(printed, extra, asked):
    decided = [{**_row("segments", kpi, "Q4", "2025-12-31", value), "owner_decision": "confirmed", **more}
               for kpi, value, more in (("east", 775e6, {}), ("west", 626e6, {}), ("spec", printed, extra))]
    plan = _plan(values=_stored() + decided, releases=())
    assert [h.kpi_key for h in plan.hand if h.group_key == "segments" and h.fiscal_period == "Q4" and h.kind == "differs"] == asked
