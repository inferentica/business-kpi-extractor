import pytest
from kpi_extractor.domain.derive import derive_periods


def _value(period, kpi, value, *, method="xbrl", group="segments", status="verified", year="2026"):
    return {"symbol": "X", "group_key": group, "group_kind": "revenue_breakdown", "kpi_key": kpi, "fiscal_year": year,
            "fiscal_period": period, "period_end": {"Q1": "2026-03-31", "Q2": "2026-06-30", "Q3": "2026-09-30",
                                                     "Q4": "2026-12-31", "FY": "2026-12-31"}[period],
            "value": value, "method": method, "validation_status": status, "notes": [], "locator": None}


def test_q4_is_the_year_minus_three_quarters():
    values = [_value("FY", "a", 100), _value("FY", "b", 40)]
    for period, a, b in (("Q1", 20, 10), ("Q2", 25, 10), ("Q3", 30, 10)):
        values += [_value(period, "a", a), _value(period, "b", b)]
    derived = {(row["fiscal_period"], row["kpi_key"]): row for row in derive_periods(values)}
    assert derived[("Q4", "a")]["value"] == 25
    assert derived[("Q4", "b")]["value"] == 10
    assert derived[("Q4", "a")]["method"] == "derived"
    assert derived[("Q4", "a")]["validation_status"] == "verified"


def test_no_q4_when_segments_were_renamed_mid_year():
    values = [_value("FY", "a", 100), _value("FY", "b", 40)]
    values += [_value("Q1", "a", 20), _value("Q1", "c", 10), _value("Q2", "a", 25), _value("Q2", "b", 10),
               _value("Q3", "a", 30), _value("Q3", "b", 10)]
    assert derive_periods(values) == []


def test_a_q4_with_a_line_below_zero_is_not_worked_out():
    # TSMC's 2024: its annual report's "Others" (52.9 billion) is below its 10-Qs' nine months (72.3 billion).
    values = [_value("FY", "a", 50)]
    values += [_value(period, "a", 20) for period in ("Q1", "Q2", "Q3")]
    [q4] = derive_periods(values)
    assert q4["value"] == -10
    assert q4["validation_status"] == "rejected"
    assert q4["notes"] == ["the year's report groups these lines differently from its quarters"]


def test_full_year_from_four_release_quarters():
    values = [_value(period, "a", 10, method="ai", group="kpi_segments") for period in ("Q1", "Q2", "Q3", "Q4")]
    [annual] = derive_periods(values)
    assert annual["fiscal_period"] == "FY"
    assert annual["value"] == 40
    assert annual["period_end"] == "2026-12-31"


def test_derived_periods_reconcile_to_the_carried_total():
    values = [_value("FY", "a", 100) | {"locator": {"total": 140}}, _value("FY", "b", 40) | {"locator": {"total": 140}}]
    for period, a, b in (("Q1", 20, 10), ("Q2", 25, 10), ("Q3", 30, 10)):
        values += [_value(period, "a", a) | {"locator": {"total": a + b}}, _value(period, "b", b) | {"locator": {"total": a + b}}]
    derived = derive_periods(values)
    assert {row["locator"]["total"] for row in derived} == {35}
    assert all(row["reconciliation_error_pct"] == 0 for row in derived)


def test_q4_from_an_annual_report_read_by_the_ai():
    values = [_value("FY", "hpc", 100, method="ai", group="kpi_platform")]
    values += [_value(period, "hpc", 20, method="ai", group="kpi_platform") for period in ("Q1", "Q2", "Q3")]
    [q4] = derive_periods(values)
    assert (q4["fiscal_period"], q4["value"]) == ("Q4", 40)


def test_flagged_partial_readings_neither_block_nor_enter_a_derived_q4():
    values = [_value("FY", "a", 100, method="ai"), _value("FY", "b", 40, method="ai")]
    for period, a, b in (("Q1", 20, 10), ("Q2", 25, 10), ("Q3", 30, 10)):
        values += [_value(period, "a", a, method="ai"), _value(period, "b", b, method="ai"),
                   _value(period, "n3", 5, method="ai", status="needs_review")]
    values.append(_value("Q4", "n3", 6, method="ai", status="needs_review"))
    derived = {row["kpi_key"]: row["value"] for row in derive_periods(values) if row["fiscal_period"] == "Q4"}
    assert derived == {"a": 25, "b": 10}


def test_q4_is_the_year_less_the_third_quarters_nine_months():
    values = [_value("FY", "a", 100, method="xbrl"), _value("FY", "b", 40, method="xbrl")]
    for row in values:
        row["locator"] = {"total": 140}
    # Q1 was restated after its report, so its old figures no longer add up with the year; the nine months do.
    values += [_value("Q1", "a", 99), _value("Q1", "b", 1), _value("Q2", "a", 25), _value("Q2", "b", 10)]
    third = [_value("Q3", "a", 30), _value("Q3", "b", 10)]
    third[0]["locator"] = {"total": 40, "ytd": 70, "ytd_total": 100}
    third[1]["locator"] = {"total": 40, "ytd": 30, "ytd_total": 100}
    derived = {row["kpi_key"]: row for row in derive_periods(values + third) if row["fiscal_period"] == "Q4"}
    assert derived["a"]["value"] == 30 and derived["b"]["value"] == 10
    assert derived["a"]["locator"]["total"] == 40 and derived["a"]["reconciliation_error_pct"] == 0
    # It says what it was worked out from: the year and the third quarter's nine months.
    assert derived["a"]["locator"]["derived_as"] == "year less its first nine months"
    assert [source["period"] for source in derived["a"]["locator"]["derived_from"]] == ["2026 FY", "2026 Q3"]


def test_quarters_are_laid_out_like_their_year():
    values = [_value("FY", "us", 100), _value("FY", "other", 60)]
    for period in ("Q1", "Q2", "Q3"):
        values += [_value(period, "us", 20), _value(period, "other", 5), _value(period, "europe", 7),
                   _value(period, "tiny", 0.1)]
    derived = {row["kpi_key"]: row["value"] for row in derive_periods(values) if row["fiscal_period"] == "Q4"}
    assert derived == {"us": 40, "other": pytest.approx(60 - 3 * 12.1)}


def test_a_derived_q4_that_does_not_reconcile_is_not_verified():
    values = [_value("FY", "a", 120, method="xbrl"), _value("FY", "b", 30, method="xbrl")]
    for row in values:
        row["locator"] = {"total": 150}
    third = [_value("Q3", "a", 30), _value("Q3", "b", 10)]
    third[0]["locator"] = {"total": 40, "ytd": 30, "ytd_total": 100}  # a nine-month figure that lost a merged row
    third[1]["locator"] = {"total": 40, "ytd": 10, "ytd_total": 100}
    derived = [row for row in derive_periods(values + third) if row["fiscal_period"] == "Q4"]
    assert derived and all(row["validation_status"] == "needs_review" for row in derived)


def test_a_recast_year_takes_its_nine_months_from_next_years_third_quarter():
    values = [_value("FY", "a", 100, method="xbrl", year="2023"), _value("FY", "b", 60, method="xbrl", year="2023"),
              _value("FY", "c", 40, method="xbrl", year="2023")]
    for row in values:
        row["locator"] = {"total": 200}
    old = [_value("Q3", "a", 30, year="2023"), _value("Q3", "b", 30, year="2023")]  # before the recast: no "c"
    for row in old:
        row["locator"] = {"total": 60, "ytd": 70, "ytd_total": 150}
    later = [_value("Q3", k, 1, year="2024") for k in ("a", "b", "c")]
    for row, prior in zip(later, (70, 45, 35)):
        row["locator"] = {"total": 3, "prior_ytd": prior, "prior_ytd_total": 150}
    derived = {r["kpi_key"]: r["value"] for r in derive_periods(values + old + later) if r["fiscal_period"] == "Q4" and r["fiscal_year"] == "2023"}
    assert derived == {"a": 30, "b": 15, "c": 5}


def test_a_layout_no_quarter_used_is_derived_on_next_years_restated_basis():
    year = [_value("FY", k, v, method="xbrl", year="2023") for k, v in (("a", 100), ("b", 60), ("d", 40))]
    for row in year:
        row["locator"] = {"total": 200}
    following = [_value("FY", k, v, method="xbrl", year="2024") for k, v in (("a", 110), ("e", 120))]
    for row, prior in zip(following, (95, 105)):
        row["locator"] = {"total": 230, "prior": prior}
    third = [_value("Q3", k, 1, year="2024") for k in ("a", "e")]
    for row, prior in zip(third, (70, 80)):
        row["locator"] = {"total": 2, "prior_ytd": prior, "prior_ytd_total": 150}
    derived = {r["kpi_key"]: r["value"] for r in derive_periods(year + following + third)
               if r["fiscal_period"] == "Q4" and r["fiscal_year"] == "2023"}
    assert derived == {"a": 25, "e": 25}


def test_a_q4_that_one_source_leaves_negative_is_derived_from_the_next():
    year = [_value("FY", "products", 44.8, method="xbrl", year="2025"), _value("FY", "services", 19.0, method="xbrl", year="2025")]
    for row in year:
        row["locator"] = {"total": 63.8}
    third = [_value("Q3", "products", 9.3, year="2025"), _value("Q3", "services", 6.7, year="2025")]
    third[0]["locator"] = {"total": 16.0, "ytd": 25.9, "ytd_total": 45.8}
    third[1]["locator"] = {"total": 16.0, "ytd": 19.9, "ytd_total": 45.8}  # more than the year: reclassified later
    later = [_value("Q3", "products", 1, year="2026"), _value("Q3", "services", 1, year="2026")]
    later[0]["locator"] = {"total": 2, "prior_ytd": 32.0, "prior_ytd_total": 45.8}
    later[1]["locator"] = {"total": 2, "prior_ytd": 13.8, "prior_ytd_total": 45.8}
    derived = {r["kpi_key"]: (round(r["value"], 1), r["validation_status"]) for r in derive_periods(year + third + later)
               if r["fiscal_period"] == "Q4" and r["fiscal_year"] == "2025"}
    assert derived == {"products": (12.8, "verified"), "services": (5.2, "verified")}


def test_a_quarter_without_the_years_unallocated_row_counts_it_as_zero():
    from kpi_extractor.domain.derive import derive_periods
    def row(period, key, value, end="2019-12-31", locator=None):
        return {"group_key": "segments", "group_kind": "revenue_breakdown", "kpi_key": key, "kpi_label": key, "fiscal_year": "2019",
                "fiscal_period": period, "period_end": end, "value": value, "method": "xbrl", "validation_status": "verified",
                "locator": locator or {}, "notes": []}
    values = [row("FY", "google", 160.0, locator={"total": 161.0}), row("FY", "otherbets", 0.6, locator={"total": 161.0}),
              row("FY", "unallocated", 0.4, locator={"total": 161.0})]
    for period, end in (("Q1", "2019-03-31"), ("Q2", "2019-06-30"), ("Q3", "2019-09-30")):
        values += [row(period, "google", 36.0, end, {"total": 36.15}), row(period, "otherbets", 0.15, end, {"total": 36.15})]
    q4 = {r["kpi_key"]: round(r["value"], 2) for r in derive_periods(values) if r["fiscal_period"] == "Q4"}
    assert q4 == {"google": 52.0, "otherbets": 0.15, "unallocated": 0.4}


def test_a_balancing_row_may_be_negative_in_a_derived_quarter():
    from kpi_extractor.domain.derive import _combine_year_to_date
    year = {key: {"kpi_key": key, "value": value, "validation_status": "verified", "locator": {"total": 182527.0}, "notes": []}
            for key, value in (("googleservices", 168635.0), ("googlecloud", 13059.0), ("otherbets", 657.0), ("unallocated", 176.0))}
    nine = {"googleservices": 115762.0, "googlecloud": 9228.0, "otherbets": 461.0, "unallocated": 178.0}
    rows = _combine_year_to_date(year, nine, 125629.0, year)
    assert all(row["validation_status"] == "verified" for row in rows)
    assert {row["kpi_key"]: row["value"] for row in rows}["unallocated"] == -2.0



def test_a_hedging_line_may_turn_negative_in_a_derived_quarter():
    from kpi_extractor.domain.derive import balancing
    assert balancing("hedginggains") and balancing("hedginggainslosses") and balancing("unallocated")
    assert not balancing("googlecloud")


def test_a_row_a_complete_quarter_does_not_list_was_nothing_then():
    # TSMC 2018: 7nm began in Q2, so Q1's table (adding up to its own total) has no 7nm row while the year has one.
    def v(period, kpi, value, total):
        return {**_value(period, kpi, value, method="ai", group="kpi_technology", year="2018"), "kpi_label": kpi, "locator": {"total": total}}
    values = [v("FY", "n7", 30, 130), v("FY", "n16", 100, 130),
              v("Q1", "n16", 25, 25),
              v("Q2", "n7", 5, 30), v("Q2", "n16", 25, 30),
              v("Q3", "n7", 10, 35), v("Q3", "n16", 25, 35)]
    q4 = {row["kpi_key"]: row["value"] for row in derive_periods(values) if row["fiscal_period"] == "Q4"}
    assert q4 == {"n7": 15, "n16": 25}
    # A quarter that does not add up to its own total does not stand in for zeros: no Q4.
    values[2] = v("Q1", "n16", 25, 40)
    assert not [row for row in derive_periods(values) if row["fiscal_period"] == "Q4" and row["validation_status"] == "verified"]


def test_a_segment_operating_loss_in_q4_is_not_held_for_review():
    from kpi_extractor.domain.derive import _combine
    def row(period, value):
        return {"group_key": "segment_income", "fiscal_year": "2025", "fiscal_period": period, "period_end": "2025-12-27",
                "value": value, "validation_status": "verified", "locator": {}}
    quarters = [{"other": row(q, v)} for q, v in (("Q1", 103), ("Q2", 69), ("Q3", 100))]
    derived = _combine({"other": row("FY", 264)}, quarters, "Q4")
    assert derived[0]["value"] == -8 and derived[0]["validation_status"] == "verified"


def test_a_derived_period_is_checked_on_its_top_level():
    # Apollo's management fees with their Credit and Equity lines: the year's lines are inside its fees.
    rows = []
    for period, (fees, credit, equity, other) in {"Q1": (600, 440, 160, 140), "Q2": (650, 470, 180, 150),
                                                   "Q3": (700, 500, 200, 160), "Q4": (720, 520, 200, 170)}.items():
        for key, value, parent in (("fees", fees, None), ("credit", credit, "fees"), ("equity", equity, "fees"), ("other", other, None)):
            row = _value(period, key, value, method="ai", group="kpi_am")
            row["locator"] = {"total": fees + other, **({"parent": parent} if parent else {})}
            rows.append(row)
    [*annual] = [row for row in derive_periods(rows) if row["fiscal_period"] == "FY"]
    assert {row["kpi_key"]: row["value"] for row in annual} == {"fees": 2670, "credit": 1930, "equity": 740, "other": 620}
    assert all(row["validation_status"] == "verified" for row in annual)


def test_a_q4_from_restated_quarters_and_the_year_as_first_reported_is_not_served():
    # Apple's 2018: quarters from 2019's year-ago columns (restated), the year from its own 10-K.
    values = [_value("FY", "a", 100), _value("FY", "b", 40)]
    for period, a, b in (("Q1", 20, 10), ("Q2", 25, 10), ("Q3", 30, 10)):
        values += [{**_value(period, "a", a), "locator": {"year_ago": True}}, {**_value(period, "b", b), "locator": {"year_ago": True}}]
    derived = {(row["fiscal_period"], row["kpi_key"]): row for row in derive_periods(values)}
    assert derived[("Q4", "a")]["validation_status"] == "rejected"
    assert any("later report restates" in note for note in derived[("Q4", "a")]["notes"])


def test_a_q4_with_the_year_and_quarters_from_the_same_later_reports_stands():
    # A first 10-K's comparative year and its first 10-Qs' year-ago quarters are on one basis.
    values = [{**_value("FY", "a", 100), "locator": {"year_ago": True}}, {**_value("FY", "b", 40), "locator": {"year_ago": True}}]
    for period, a, b in (("Q1", 20, 10), ("Q2", 25, 10), ("Q3", 30, 10)):
        values += [{**_value(period, "a", a), "locator": {"year_ago": True}}, {**_value(period, "b", b), "locator": {"year_ago": True}}]
    derived = {(row["fiscal_period"], row["kpi_key"]): row for row in derive_periods(values)}
    assert derived[("Q4", "a")]["validation_status"] == "verified" and derived[("Q4", "a")]["value"] == 25


def test_a_year_of_later_basis_quarters_takes_the_year_its_following_10k_restates():
    # Bank of America's 2018: Q1-Q3 from its 2019 10-Qs' comparatives, the year from its own 2018 10-K. That year less
    # those quarters mixes two bases, so the year as the 2019 10-K restates it is used.
    def later(period, kpi, value, total):
        return {**_value(period, kpi, value, year="2018"), "locator": {"year_ago": True, "total": total}}
    values = [{**_value("FY", "a", 61, year="2018"), "locator": {"total": 100}},
              {**_value("FY", "b", 39, year="2018"), "locator": {"total": 100}}]
    for period, a, b in (("Q1", 14, 10), ("Q2", 15, 10), ("Q3", 16, 10)):
        values += [later(period, "a", a, a + b), later(period, "b", b, a + b)]
    # The 2019 10-K: 2019's own figures, 2018 restated beside them (a 60, b 40: the same 100).
    values += [{**_value("FY", "a", 70, year="2019"), "locator": {"prior": 60, "total": 110}},
               {**_value("FY", "b", 40, year="2019"), "locator": {"prior": 40, "total": 110}}]
    derived = {(row["fiscal_year"], row["fiscal_period"], row["kpi_key"]): row for row in derive_periods(values)}
    assert derived[("2018", "Q4", "a")]["value"] == 15 and derived[("2018", "Q4", "b")]["value"] == 10
    assert derived[("2018", "Q4", "a")]["validation_status"] == "verified"



def test_a_restated_year_adds_up_to_its_own_restated_total():
    # Bank of America's 2019 10-K restates 2018 (lines add up to 91,630), first reported at 91,857.
    def later(period, kpi, value, total):
        return {**_value(period, kpi, value, year="2018"), "locator": {"year_ago": True, "total": total}}
    values = [{**_value("FY", "a", 62, year="2018"), "locator": {"total": 101}},
              {**_value("FY", "b", 39, year="2018"), "locator": {"total": 101}}]
    for period, a, b in (("Q1", 14, 10), ("Q2", 15, 10), ("Q3", 16, 10)):
        values += [later(period, "a", a, a + b), later(period, "b", b, a + b)]
    values += [{**_value("FY", "a", 70, year="2019"), "locator": {"prior": 60, "prior_total": 100, "total": 110}},
               {**_value("FY", "b", 40, year="2019"), "locator": {"prior": 40, "prior_total": 100, "total": 110}}]
    derived = {(row["fiscal_year"], row["fiscal_period"], row["kpi_key"]): row for row in derive_periods(values)}
    assert derived[("2018", "Q4", "a")]["value"] == 15 and derived[("2018", "Q4", "a")]["validation_status"] == "verified"


def _broadcom_fy2017(prior_q3=(735, 237, 2_208, 1_283)):
    """Broadcom's FY2017 on its four segments (FY2018 10-K's prior-year column), its Q3 (the Q3 FY2018 10-Q's prior-year
    quarter), and the Q3 FY2018 rows the owner rejected at the 2019 recast, with that 10-Q's prior-year nine months."""
    keys = ("enterprisestorage", "industrialandother", "wiredinfrastructure", "wirelesscommunications")
    year = [{**_value("FY", k, v, year="2017"), "period_end": "2017-10-29", "source_accession": "K18",
             "locator": {"total": 17_636, "year_ago": True}} for k, v in zip(keys, (2_799, 884, 8_549, 5_404))]
    third = [{**_value("Q3", k, v, year="2017"), "period_end": "2017-07-30", "source_accession": "Q318",
              "locator": {"total": 4_463, "year_ago": True}} for k, v in zip(keys, (735, 237, 2_208, 1_283))]
    rejected = [{"group_key": "segments", "kpi_key": k, "fiscal_year": "2018", "fiscal_period": "Q3", "period_end": "2018-08-05",
                 "method": "xbrl", "source_accession": "Q318",
                 "locator": {"prior": p, "prior_ytd": n, "prior_ytd_total": 12_792, "total": 5_063}}
                for k, p, n in zip(keys, prior_q3, (2_154, 627, 6_403, 3_608))]
    return year + third, rejected


def test_a_q4_keeps_its_nine_months_when_the_owner_rejects_next_years_row_for_its_own_period():
    # Broadcom 2026-12-10: FY2017 Q4 = FY2017 less the nine months the Q3 FY2018 10-Q printed beside its quarter. The
    # owner rejected those Q3 FY2018 rows when 2018 moved to the 2019 segments; their prior-year columns are still the
    # issuer's FY2017 figures on FY2017's basis, so the Q4 stands, citing the rejected row as its input.
    rows, rejected = _broadcom_fy2017()
    assert [r for r in derive_periods(rows) if r["fiscal_period"] == "Q4"] == []  # without them: nothing to derive from
    q4 = {r["kpi_key"]: r for r in derive_periods(rows, rejected) if r["fiscal_period"] == "Q4"}
    assert {k: (r["value"], r["validation_status"]) for k, r in q4.items()} == {
        "enterprisestorage": (645, "verified"), "industrialandother": (257, "verified"),
        "wiredinfrastructure": (2_146, "verified"), "wirelesscommunications": (1_796, "verified")}
    assert q4["enterprisestorage"]["locator"]["total"] == 4_844
    assert q4["enterprisestorage"]["locator"]["derived_from"] == [
        {"period": "2017 FY", "method": "xbrl", "accession": "K18"},
        {"period": "2018 Q3", "method": "xbrl", "accession": "Q318", "own_period_rejected": True}]


def test_a_rejected_rows_columns_are_not_used_when_its_reading_is_contradicted():
    # Its prior-year quarter is not the year's stored Q3: the reading itself is in doubt, not only its own period.
    rows, rejected = _broadcom_fy2017(prior_q3=(735, 237, 2_208, 1_000))
    assert [r for r in derive_periods(rows, rejected) if r["fiscal_period"] == "Q4"] == []
    # Nor without the filing it was read from.
    rows, rejected = _broadcom_fy2017()
    assert [r for r in derive_periods(rows, [{**r, "source_accession": None} for r in rejected]) if r["fiscal_period"] == "Q4"] == []


def test_segment_income_q4_takes_the_printed_nine_months_whatever_total_an_older_reading_kept():
    # Nvidia FY2018 segment income: the Q3 10-Q prints nine months (GPU 2,342, Tegra 206), and its stored reading kept
    # the consolidated 2,137 as their total from before segment income became the segments alone. FY less the printed
    # nine months (GPU 1,165) is the Q4 every run gives, not the year less its rounded quarters (1,166, 2026-12-10).
    def row(period, key, value, locator):
        return {**_value(period, key, value, group="segment_income", year="2018"), "locator": locator}
    values = [row("FY", "gpu", 3_507, {"total": 3_810}), row("FY", "tegraprocessor", 303, {"total": 3_810}),
              row("Q1", "gpu", 602, {"total": 649}), row("Q1", "tegraprocessor", 47, {"total": 649}),
              row("Q2", "gpu", 761, {"total": 832}), row("Q2", "tegraprocessor", 71, {"total": 832}),
              row("Q3", "gpu", 978, {"total": 1_066, "ytd": 2_342, "ytd_total": 2_137, "prior_total": 639}),
              row("Q3", "tegraprocessor", 88, {"total": 1_066, "ytd": 206, "ytd_total": 2_137, "prior_total": 639})]
    q4 = {r["kpi_key"]: r for r in derive_periods(values) if r["fiscal_period"] == "Q4"}
    assert {k: (r["value"], r["validation_status"]) for k, r in q4.items()} == {"gpu": (1_165, "verified"),
                                                                              "tegraprocessor": (97, "verified")}
    assert q4["gpu"]["locator"]["derived_as"] == "year less its first nine months"
    # Read again today, the nine months' total is the segments' own sum: the same Q4.
    for r in values[-2:]:
        r["locator"]["ytd_total"] = 2_548
    assert {r["kpi_key"]: r["value"] for r in derive_periods(values) if r["fiscal_period"] == "Q4"} == {"gpu": 1_165, "tegraprocessor": 97}
