"""steps.listing_history's year-ago quarters, on stored figures alone."""
from kpi_extractor.pipeline import SymbolPipeline

ENDS = {"Q1": "2016-05-01", "Q2": "2016-07-31", "Q3": "2016-10-30", "FY": "2017-01-29"}


def row(key, period, amount, *, locator, decision=None, year="2017", method="xbrl", status="verified"):
    return {"group_key": "geography", "kpi_key": key, "kpi_label": key, "fiscal_year": year, "fiscal_period": period,
            "period_end": ENDS[period], "method": method, "validation_status": status, "value": amount, "unit": "currency",
            "locator": locator, **({"owner_decision": decision} if decision else {})}


def run(rows):
    pipeline = SymbolPipeline(None, "NVDA", quarters=4, force=False, log=lambda *_: None)
    pipeline.values = {(v["group_key"], v["kpi_key"], v["fiscal_year"], v["fiscal_period"]): v for v in rows}
    return pipeline._year_ago_quarters()


def first_quarter():
    # Nvidia's FY2017 Q1 10-Q, read by the extractor: its year-ago column is kept with each line.
    return [row("china", "Q1", 247e6, locator={"prior": 173e6, "prior_total": 276e6, "total": 403e6}),
            row("taiwan", "Q1", 156e6, locator={"prior": 103e6, "prior_total": 276e6, "total": 403e6})]


def test_one_year_ago_quarter_does_not_open_a_year_the_company_reported_in_full():
    # Nvidia 2026-12-10: FY2017 Q2 and Q3 were filled by hand (locator {source, total}, no year-ago column), so only Q1
    # gave a year-ago quarter: FY2016 came back with Q1 alone and Review counted its other quarters missing.
    hand = [row(key, period, amount, locator={"source": f"2017{period}_q", "total": 1.0}, decision="corrected")
            for period in ("Q2", "Q3") for key, amount in (("china", 1.0), ("taiwan", 2.0))]
    assert run(first_quarter() + hand) == []


def test_a_first_reports_year_ago_quarters_still_open_the_year_before():
    # A recent listing whose quarters each carry their year-ago column (Brookfield Asset Management's first 10-Qs).
    second = [row(k, "Q2", 1.0, locator={"prior": p, "prior_total": 276e6, "total": 2.0}) for k, p in (("china", 173e6), ("taiwan", 103e6))]
    added = run(first_quarter() + second)
    assert sorted((v["fiscal_year"], v["fiscal_period"], v["kpi_key"]) for v in added) == [
        ("2016", "Q1", "china"), ("2016", "Q1", "taiwan"), ("2016", "Q2", "china"), ("2016", "Q2", "taiwan")]


def test_a_year_already_open_takes_each_missing_quarter():
    # Once the year holds a quarter, a year-ago quarter fills its own place, as before.
    earlier = [row(k, "Q2", v, year="2016", locator={"total": 2.0, "year_ago": True}) for k, v in (("china", 1.0), ("taiwan", 1.0))]
    hand = [row(k, "Q2", 1.0, locator={"source": "2017Q2_q", "total": 2.0}, decision="corrected") for k in ("china", "taiwan")]
    added = run(first_quarter() + hand + earlier)
    assert sorted((v["fiscal_year"], v["fiscal_period"]) for v in added) == [("2016", "Q1"), ("2016", "Q1")]


def test_the_owners_history_is_never_written_over():
    # The repaired state: FY2016 filled by hand for every quarter. Nothing is added, changed or withdrawn.
    history = [row(k, p, 1.0, year="2016", locator={"total": 2.0, "member": "m", "year_ago": True}, decision="corrected")
               for p in ("Q1", "Q2", "Q3") for k in ("china", "taiwan")]
    assert run(first_quarter() + history) == []


def test_a_year_ago_quarter_never_leaves_a_missing_quarter_inside_the_history():
    # Oracle 2026-12-15: FY2015 Q3 was held, Q1 FY2016's report gave Q1 FY2015 back, but no report gave Q2 FY2015 (its
    # year-ago column is in a report on another basis): Q1 would leave Q2 missing between Q1 and Q3.
    earlier = [row(k, "Q3", v, year="2016", locator={"total": 2.0, "year_ago": True}) for k, v in (("china", 1.0), ("taiwan", 1.0))]
    assert run(first_quarter() + earlier) == []
    # With Q2 FY2016 held too, Q1 extends the history without a hole and comes back.
    q2 = [row(k, "Q2", v, year="2016", locator={"total": 2.0, "year_ago": True}) for k, v in (("china", 1.0), ("taiwan", 1.0))]
    assert sorted((v["fiscal_year"], v["fiscal_period"]) for v in run(first_quarter() + earlier + q2)) == [("2016", "Q1"), ("2016", "Q1")]
