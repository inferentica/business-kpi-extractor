"""A release total that holds a row no line stores (GroupMapping.release_remainder).

Fox's release prints "Adjusted EBITDA" 1,641 under Cable 859, Television 934 and Corporate and Other (152); the owner stores
the two segments. Valero prints its segments as columns, with "Corporate and Other" beside them and "Total" in one row. The
lines plus the named rows tie to the printed total; the rows are never stored, and a row that cannot be read holds the
table for a person."""
from datetime import date

from kpi_extractor.documents.document import parse_document
from kpi_extractor.owner.derive import Evidence, derive_total
from kpi_extractor.owner.refresh import OwnerRefresh
from kpi_extractor.owner.sources import GroupMapping, parse_sources
from kpi_extractor.owner.validate import group_problems
from kpi_extractor.sources.base import FilingRef

END = date(2026, 9, 30)
RELEASE = FilingRef("acc-rel", "8-K", date(2026, 11, 2), "earnings_release", "https://www.sec.gov/rel.htm", period_end=END)


def _release(cable="859", tv="934", corporate="(152)", total="1,641", extra="", other_table=""):
    row = f"<tr><td>Corporate and Other</td><td>{corporate}</td><td>(134)</td></tr>" if corporate is not None else ""
    return f"""<html><body>
    <p>REVIEW OF OPERATING RESULTS</p>
    <table>
      <tr><td></td><td>Three Months Ended September 30, 2026</td><td>Three Months Ended September 30, 2025</td></tr>
      <tr><td></td><td>$ Millions</td><td></td></tr>
      <tr><td>Segment Revenues:</td><td></td><td></td></tr>
      <tr><td>Cable Network Programming</td><td>$1,803</td><td>$1,662</td></tr>
      <tr><td>Television</td><td>2,713</td><td>2,050</td></tr>
      <tr><td>Corporate and Other</td><td>246</td><td>89</td></tr>
      <tr><td>Total revenues</td><td>$4,571</td><td>$3,738</td></tr>
      <tr><td>Adjusted EBITDA:</td><td></td><td></td></tr>
      <tr><td>Cable Network Programming</td><td>${cable}</td><td>$800</td></tr>
      <tr><td>Television</td><td>{tv}</td><td>399</td></tr>
      {row}{extra}
      <tr><td>Adjusted EBITDA</td><td>${total}</td><td>$1,065</td></tr>
    </table>{other_table}</body></html>"""


def _source(row, section="Adjusted\\ EBITDA", **more):
    return {"kind": "table", "anchor": "REVIEW\\ OF\\ OPERATING", "section": section, "row": row, "scale": 1e6, **more}


TOTAL = _source("Adjusted\\ EBITDA")
CORPORATE = _source("Corporate\\ and\\ Other")


def _sources(remainder=(CORPORATE,), total=TOTAL):
    group = {"release_remainder": list(remainder), **({"release_total": total} if total else {})}
    return {"lines": {"segment_income.cable": {"release": _source("Cable\\ Network\\ Programming")},
                      "segment_income.tv": {"release": _source("Television")}},
            "groups": {"segment_income": group}}


def _row(kpi, label, period, end, value):
    return {"symbol": "FOXA", "group_key": "segment_income", "kpi_key": kpi, "fiscal_year": "2026", "fiscal_period": period,
            "period_end": end, "group_label": "Segment Adjusted EBITDA", "group_kind": "revenue_breakdown", "group_order": 0,
            "kpi_label": label, "kpi_order": 0, "unit": "currency", "currency": "USD", "value": value, "method": "xbrl",
            "validation_status": "verified", "owner_decision": "confirmed", "source_accession": f"acc-{period}",
            "source_url": "https://www.sec.gov/a.htm"}


def _stored():
    return [_row("cable", "Cable Network Programming", "Q2", "2026-06-30", 728e6),
            _row("tv", "Television", "Q2", "2026-06-30", 705e6)]


def _plan(html, sources=None):
    document = parse_document(html, RELEASE.source_url)
    document.set_period(END)
    spec = {"model": "owner", "version": 1, "sources": sources or _sources()}
    return OwnerRefresh("FOXA", spec, _stored(), {}, facts=lambda ref: None, document=lambda ref: document).plan([], [RELEASE])


def _basis(plan):
    assert plan.rows == []
    [entry] = [h for h in plan.hand if h.kind == "basis"]
    assert entry.group_key == "segment_income"
    return entry.reason


def test_the_lines_and_the_remainder_row_tie_to_the_printed_total():
    plan = _plan(_release())
    assert plan.hand == []
    rows = {r["kpi_key"]: r for r in plan.rows}
    assert {k: r["value"] for k, r in rows.items()} == {"cable": 859e6, "tv": 934e6}  # the remainder is no figure
    for row in rows.values():
        assert row["validation_status"] == "verified"
        assert row["locator"]["total"] == 1793e6  # what the stored lines add up to
        assert row["locator"]["total_printed"] == 1641e6
        [rest] = row["locator"]["total_remainder"]
        assert (rest["row_label"], rest["value"]) == ("Corporate and Other", -152e6)
        assert any("which no line stores" in note for note in row["notes"])


def test_without_the_remainder_the_total_does_not_tie():
    assert "add up to 1,793,000,000, the total is 1,641,000,000" in _basis(_plan(_release(), _sources(remainder=())))


def test_a_missing_remainder_row_holds_the_table_for_a_person():
    reason = _basis(_plan(_release(corporate=None, total="1,793")))  # even where the lines happen to add up
    assert "remainder row" in reason and "no row" in reason


def test_a_remainder_row_with_a_blank_cell_holds_the_table():
    assert "remainder row" in _basis(_plan(_release(corporate="", total="1,793")))


def test_a_dash_in_the_remainder_row_is_nothing_to_add():
    plan = _plan(_release(corporate="—", total="1,793"))
    assert [r["locator"]["total_remainder"][0]["value"] for r in plan.rows] == [0, 0]
    assert all(r["validation_status"] == "verified" for r in plan.rows)


def test_two_different_remainder_rows_are_ambiguous():
    extra = "<tr><td>Corporate and Other</td><td>(7)</td><td>(5)</td></tr>"
    assert "2 different cells match" in _basis(_plan(_release(extra=extra)))


def test_a_remainder_that_leaves_a_gap_holds_the_table():
    reason = _basis(_plan(_release(corporate="(52)")))
    assert "the total is 1,641,000,000 with Corporate and Other -52,000,000 beside them" in reason


def test_rounding_ties_within_half_a_digit_per_line_and_the_total():
    # Two lines and the total: 0.51 x 1,000,000 x 3 = 1.53 million.
    assert _plan(_release(total="1,642")).rows
    assert not _plan(_release(total="1,643")).rows


def test_the_remainder_is_read_from_the_totals_own_table_only():
    elsewhere = """<p>REVIEW OF OPERATING RESULTS</p><table>
      <tr><td></td><td>Three Months Ended September 30, 2026</td><td>Three Months Ended September 30, 2025</td></tr>
      <tr><td>Adjusted EBITDA:</td><td></td><td></td></tr>
      <tr><td>Corporate and Other</td><td>(152)</td><td>(134)</td></tr></table>"""
    assert "remainder row" in _basis(_plan(_release(corporate=None, other_table=elsewhere)))


def test_a_remainder_row_a_line_reads_is_not_counted_twice():
    sources = _sources(remainder=(_source("Television"),))
    assert "already counted" in _basis(_plan(_release(), sources))
    parsed, _ = parse_sources(sources)
    assert [side for _, side, _ in group_problems(parsed, set())] == ["remainder"]


def test_a_remainder_with_no_release_total_holds_the_table_and_is_flagged():
    sources = _sources(total=None)
    assert "no release table total" in _basis(_plan(_release(), sources))
    parsed, _ = parse_sources(sources)
    assert [(g, s) for g, s, _ in group_problems(parsed, {"segment_income"})] == [
        ("segment_income", "remainder"), ("segment_income", "release")]


def test_group_problems_accepts_a_remainder_total_and_flags_a_release_it_does_not_resolve_in():
    parsed, error = parse_sources(_sources())
    assert error is None
    good, bad = (parse_document(html, RELEASE.source_url) for html in (_release(), _release(corporate=None)))
    assert group_problems(parsed, {"segment_income"}, [(good, END)]) == []
    [(group, side, why)] = group_problems(parsed, {"segment_income"}, [(good, END), (bad, END)])
    assert (group, side) == ("segment_income", "remainder") and "2026-09-30 does not resolve" in why


def test_an_empty_remainder_is_left_out_of_the_stored_sources():
    assert "release_remainder" not in GroupMapping().model_dump()
    parsed, _ = parse_sources(_sources())
    again, error = parse_sources(parsed.model_dump(exclude_none=True))
    assert error is None and again.group("segment_income") == parsed.group("segment_income")
    assert [s.row for s in again.group("segment_income").release_remainder] == [CORPORATE["row"]]


def test_derive_keeps_a_remainder_total_only_where_it_gives_the_stored_sums():
    document = parse_document(_release(), RELEASE.source_url)
    document.set_period(END)
    evidence = [Evidence(_row(kpi, label, "Q3", "2026-09-30", value), None, None, document)
                for kpi, label, value in (("cable", "Cable Network Programming", 859e6), ("tv", "Television", 934e6))]
    parts = {"segment_income.cable": evidence[:1], "segment_income.tv": evidence[1:]}
    existing = parse_sources(_sources())[0].group("segment_income")
    assert derive_total("segment_income", parts, [(evidence[0], 1793e6)], {}, "release", existing) == existing.release_total
    assert derive_total("segment_income", parts, [(evidence[0], 1641e6)], {}, "release", existing) is None


def test_a_section_ends_at_a_heading_whose_footnote_mark_follows_its_colon():
    # HP prints "Corporate Investments" in its revenue block and again in its earnings block.
    extra = "<tr><td>Total depreciation:(a)</td><td></td><td></td></tr><tr><td>Corporate and Other</td><td>34</td><td>42</td></tr>"
    html = _release().replace("</table>", extra + "</table>")
    plan = _plan(html)
    assert plan.hand == [] and {r["locator"]["total_remainder"][0]["value"] for r in plan.rows} == {-152e6}


def _pivot(corporate="$(334)", total="$9,073", below=""):
    # Segments as columns, one block of rows per year; the prior year's block repeats the row.
    block = """<tr><td>Three months ended September 30, {year}</td><td></td><td></td><td></td><td></td><td></td></tr>
      <tr><td>Total revenues</td><td>44,372</td><td>2,393</td><td>1,417</td><td>(2,084)</td><td>46,098</td></tr>
      <tr><td>Total cost of sales</td><td>35,598</td><td>2,040</td><td>1,145</td><td>(2,092)</td><td>36,691</td></tr>
      <tr><td>Operating income by segment</td><td>{a}</td><td>{b}</td><td>{c}</td><td>{d}</td><td>{e}</td></tr>
      {below}<tr><td>Revenues:</td><td></td><td></td><td></td><td></td><td></td></tr>"""
    core = f"<tr><td>Core total</td><td></td><td></td><td></td><td></td><td>{below}</td></tr>" if below else ""
    now = block.format(year=2026, a="$8,782", b="$353", c="$272", d=corporate, e=total, below=core)
    ago = block.format(year=2025, a="$1,610", b="$28", c="$183", d="$(256)", e="$1,565", below="")
    return f"""<html><body><p>FINANCIAL HIGHLIGHTS BY SEGMENT (millions of dollars)</p><table>
      <tr><td></td><td>Refining</td><td>Renewable Diesel</td><td>Ethanol</td><td>Corporate and Other</td><td>Total</td></tr>
      {now}{ago}</table></body></html>"""


def test_a_remainder_column_beside_the_total_in_its_row():
    def column(header):
        return {"kind": "table", "anchor": "HIGHLIGHTS\\ BY\\ SEGMENT", "section": "Total\\ cost\\ of\\ sales",
                "row": "Operating\\ income(?:\\ \\(loss\\))?\\ by\\ segment", "column_header": header, "scale": 1e6}

    names = {"ref": ("Refining", "^Refining$"), "rd": ("Renewable Diesel", "Renewable"), "eth": ("Ethanol", "^Ethanol$")}
    sources = {"lines": {f"segment_income.{kpi}": {"release": column(header)} for kpi, (_, header) in names.items()},
               "groups": {"segment_income": {"release_total": column("^Total$"),
                                             "release_remainder": [column("Corporate")]}}}
    stored = [_row(kpi, label, "Q2", "2026-06-30", 100e6) for kpi, (label, _) in names.items()]
    document = parse_document(_pivot(), RELEASE.source_url)
    document.set_period(END)
    spec = {"model": "owner", "version": 1, "sources": sources}
    plan = OwnerRefresh("VLO", spec, stored, {}, facts=lambda ref: None, document=lambda ref: document).plan([], [RELEASE])
    assert plan.hand == []
    assert {r["kpi_key"]: r["value"] for r in plan.rows} == {"ref": 8782e6, "rd": 353e6, "eth": 272e6}
    assert all(r["validation_status"] == "verified" and r["locator"]["total"] == 9407e6
               and r["locator"]["total_printed"] == 9073e6 for r in plan.rows)


def test_a_reprints_year_ago_column_ties_with_its_remainder():
    # The two segments replace one old line: the release's year-ago column (800 + 399 - 134 = 1,065) reprints them.
    names = {"segment_income": {"label": "Segment Adjusted EBITDA", "members": {},
                                "replaced": [{"since": "2026-Q1", "lines": ["old"], "by": ["cable", "tv"]}]}}
    stored = _stored() + [{**_row("old", "Segments", "Q3", "2025-09-30", 1199e6), "fiscal_year": "2025"}]
    document = parse_document(_release(), RELEASE.source_url)
    document.set_period(END)
    spec = {"model": "owner", "version": 1, "sources": _sources(), "names": names}
    plan = OwnerRefresh("FOXA", spec, stored, {}, facts=lambda ref: None, document=lambda ref: document).plan([], [RELEASE])
    reprint = {r["kpi_key"]: r for r in plan.rows if r["fiscal_year"] == "2025"}
    assert {k: r["value"] for k, r in reprint.items()} == {"cable": 800e6, "tv": 399e6}
    assert all(r["locator"]["total"] == 1199e6 and r["locator"]["total_printed"] == 1065e6 for r in reprint.values())
    assert [r["kpi_key"] for r in plan.retire] == ["old"]


def test_a_named_remainder_column_may_end_a_row_above_the_total():
    # CBRE prints "Corporate" on the segment profit row and the total a row below, under "Total Core".
    column = {"kind": "table", "anchor": "HIGHLIGHTS\\ BY\\ SEGMENT", "scale": 1e6}
    profit = {**column, "section": "Total\\ cost\\ of\\ sales", "row": "Operating\\ income\\ by\\ segment"}
    names = {"ref": ("Refining", "^Refining$"), "rd": ("Renewable Diesel", "Renewable"), "eth": ("Ethanol", "^Ethanol$")}
    sources = {"lines": {f"segment_income.{kpi}": {"release": {**profit, "column_header": header}}
                         for kpi, (_, header) in names.items()},
               "groups": {"segment_income": {"release_total": {**column, "row": "Core\\ total", "column_header": "^Total$"},
                                             "release_remainder": [{**profit, "column_header": "Corporate"}]}}}
    document = parse_document(_pivot(total="", below="$9,073"), RELEASE.source_url)
    document.set_period(END)
    stored = [_row(kpi, label, "Q2", "2026-06-30", 100e6) for kpi, (label, _) in names.items()]
    spec = {"model": "owner", "version": 1, "sources": sources}
    plan = OwnerRefresh("CBRE", spec, stored, {}, facts=lambda ref: None, document=lambda ref: document).plan([], [RELEASE])
    assert plan.hand == [] and len(plan.rows) == 3
    assert all(r["validation_status"] == "verified" and r["locator"]["total_printed"] == 9073e6 for r in plan.rows)
