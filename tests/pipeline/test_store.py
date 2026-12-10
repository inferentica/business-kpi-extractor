import ast
import glob
from datetime import date
from types import SimpleNamespace

import pytest

from kpi_extractor.sources.sec import FilingRef
from kpi_extractor.store import CompanyStore, FilingReading, failed_reading

# The only step files that may change rows or filings themselves: the KPI list changes its rows with the list, and the
# release flow records each reading while it holds the lock its readers share. Every other step hands its rows back.
_MAY_WRITE = {"kpi_list.py", "release_flow.py"}
_ROW_WRITES = {"write", "record", "record_or_fail", "carry"}


def _row(key="a", status="verified", accession="f1", method="ai", **fields):
    return {"group_key": "kpi_x", "kpi_key": key, "fiscal_year": "2026", "fiscal_period": "Q2", "value": 1.0, "method": method,
            "validation_status": status, "source_accession": accession, "source_url": "https://www.sec.gov/x.htm", **fields}


def _ref(accession="f1"):
    return FilingRef(accession, "8-K", date(2026, 7, 1), "earnings_release", "https://www.sec.gov/x.htm")


class Control:
    def __init__(self, failures=0):
        self.calls = []
        self.failures = failures

    def call(self, operation, **payload):
        if self.failures:
            self.failures -= 1
            raise RuntimeError("store failed")
        self.calls.append((operation, payload))
        return {}


def _store(control=None):
    result = SimpleNamespace(values=0, filings=0, needs_review=0, errors=[])
    return CompanyStore(control or Control(), "X", result, log=lambda *_: None)


def test_stored_rows_and_filings_cannot_be_changed_from_outside():
    store = _store()
    store.load([_row()], [{"accession": "f1", "status": "processed"}])
    row = store.values[("kpi_x", "a", "2026", "Q2")]
    with pytest.raises(TypeError):
        store.values[("kpi_x", "b", "2026", "Q2")] = _row("b")
    with pytest.raises(TypeError):
        row["value"] = 2.0
    with pytest.raises(TypeError):
        store.filings["f2"] = {}
    assert {**row, "value": 2.0}["value"] == 2.0 and row["value"] == 1.0


def test_a_stored_row_handed_back_goes_out_as_a_plain_record():
    control = Control()
    store = _store(control)
    store.load([_row()])
    store.write([store.values[("kpi_x", "a", "2026", "Q2")]])
    assert type(control.calls[0][1]["values"][0]) is dict


def test_a_long_write_goes_in_batches_and_nothing_empty_goes_at_all():
    control = Control()
    store = _store(control)
    store.write([])
    assert control.calls == []
    store.write([_row(str(number)) for number in range(401)])
    assert [len(payload["values"]) for _, payload in control.calls] == [400, 1]
    assert store.result.values == 401 and len(store.values) == 401


def test_a_filing_and_its_rows_go_in_one_call():
    control = Control()
    store = _store(control)
    store.record(FilingReading(_ref(), "processed", records=[_row(str(number)) for number in range(500)]))
    assert len(control.calls) == 1 and len(control.calls[0][1]["values"]) == 500
    assert store.filings["f1"]["value_count"] == 500 and store.result.filings == 1


def test_a_reading_that_cannot_be_stored_marks_its_filing_failed():
    control = Control(failures=1)
    store = _store(control)
    store.load([_row("kept")], [{"accession": "f1", "status": "processed", "attempts": 1}])
    store.record_or_fail(FilingReading(_ref(), "processed", records=[_row("new")]))
    assert store.filings["f1"]["status"] == "failed" and store.filings["f1"]["attempts"] == 2
    assert store.result.errors == ["f1: RuntimeError: store failed"]
    assert store.values[("kpi_x", "kept", "2026", "Q2")]["validation_status"] == "verified"
    assert ("kpi_x", "new", "2026", "Q2") not in store.values


def test_a_failure_that_cannot_be_stored_either_stops_the_company():
    store = _store(Control(failures=1))
    with pytest.raises(RuntimeError):
        store.record_or_fail(failed_reading(_ref(), ValueError("bad filing")))


def test_only_the_store_talks_to_the_control_plane_about_figures():
    for path in [*glob.glob("kpi_extractor/steps/*.py"), "kpi_extractor/pipeline.py"]:
        for node in ast.walk(ast.parse(open(path).read())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "call" and node.args:
                name = getattr(node.args[0], "value", "")
                assert not str(name).startswith("store"), f"{path}:{node.lineno} writes around the store"


def test_steps_hand_their_rows_back_instead_of_writing_them():
    for path in glob.glob("kpi_extractor/steps/*.py"):
        if path.rsplit("/", 1)[-1] in _MAY_WRITE:
            continue
        for node in ast.walk(ast.parse(open(path).read())):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _ROW_WRITES
                    and isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "store"):
                assert False, f"{path}:{node.lineno} writes rows itself"


def test_what_the_owner_decided_stands_here_as_it_does_in_the_control_plane():
    store = _store()
    store.load([_row("kept", owner_decision="confirmed")], [], [{"group_key": "kpi_x", "kpi_key": "gone", "fiscal_year": "2026", "fiscal_period": "Q2"}])
    store.write([{**_row("kept"), "validation_status": "rejected"}, _row("gone"), _row("new")])
    assert store.values[("kpi_x", "kept", "2026", "Q2")]["validation_status"] == "verified"
    assert ("kpi_x", "gone", "2026", "Q2") not in store.values and ("kpi_x", "new", "2026", "Q2") in store.values
    assert all("owner_decision" not in row for row in store.control.calls[0][1]["values"])


def test_a_re_read_keeps_a_period_the_owner_confirmed_held():
    # SpaceX: its Q2 2026 report re-read must not empty Q2 2025, or its year-ago lines come back under an old name.
    store = _store()
    store.load([_row("si", owner_decision="confirmed", method="xbrl", accession="f1")], [{"accession": "f1", "status": "processed"}])
    reading = FilingReading(FilingRef("f1", "10-Q", date(2026, 8, 4), "periodic_report", "https://www.sec.gov/x.htm"), "processed", records=[])
    store.record(reading)
    assert store.values[("kpi_x", "si", "2026", "Q2")]["validation_status"] == "verified"


def test_a_run_says_what_it_changed_among_the_figures_served():
    store = _store()
    store.load([_row("same"), _row("moved"), _row("gone"), _row("flagged", status="needs_review"), _row("named", kpi_label="Old")])
    assert store.served_changes() == {}
    store.write([{**_row("moved"), "value": 2.0}, {**_row("gone"), "validation_status": "rejected"}, _row("new"), _row("flagged"),
                 _row("named", kpi_label="New")])
    changes = store.served_changes()
    assert {key: changes[key] for key in ("added", "removed", "changed", "renamed")} == {"added": 2, "removed": 1, "changed": 1, "renamed": 1}
    assert {"change": "changed", "group": "kpi_x", "kpi": "moved", "year": "2026", "period": "Q2"} in changes["examples"]


def test_a_held_figure_flagged_and_stood_back_is_not_sent():
    # One step flags a breakdown line, a later one stands it back: the run's net change is none, so nothing is stored
    # (each was a dated version lasting seconds, KKR's 835 in a day).
    control = Control()
    store = _store(control)
    store.load([_row("a", notes=["confirmed by review"]), _row("b", value=5.0)])
    store.hold()
    store.write([_row("a", status="needs_review", notes=["parts differ from the total by 23.2%"])])
    store.write([_row("a", notes=["confirmed by review"])])
    store.write([_row("b", value=6.0, status="needs_review")])
    store.write([_row("b", value=6.0)])
    assert control.calls == []  # nothing goes out while held
    assert store.values[("kpi_x", "a", "2026", "Q2")]["validation_status"] == "verified"  # steps see each other's rows
    store.release()
    sent = [value for _operation, payload in control.calls for value in payload["values"]]
    assert [(value["kpi_key"], value["value"], value["validation_status"]) for value in sent] == [("b", 6.0, "verified")]
    store.release()  # a second release has nothing left
    assert len(control.calls) == 1


def test_held_steps_that_fail_part_way_store_nothing():
    # The re-check's probe: quarters re-keyed or restated, then a failure before Q4 is derived from them. All of the
    # steps' results or none: the figures stay as loaded, in memory too, and nothing goes out.
    control = Control()
    store = _store(control)
    store.load([_row("q1", value=1.0), _row("q4", value=4.0)])
    store.hold()
    store.write([_row("q1", value=1.5), _row("new")])
    store.discard()
    assert control.calls == []
    assert store.values[("kpi_x", "q1", "2026", "Q2")]["value"] == 1.0 and ("kpi_x", "new", "2026", "Q2") not in store.values
    store.release()  # nothing held is left to send
    assert control.calls == []


def test_a_reading_recorded_while_held_goes_out_at_once():
    control = Control()
    store = _store(control)
    store.hold()
    store.record(FilingReading(_ref(), "processed", records=[_row("a")]))
    assert len(control.calls) == 1 and control.calls[0][1]["filings"][0]["accession"] == "f1"
    store.release()
    assert len(control.calls) == 1  # the recorded row is not sent again


def test_a_new_reading_that_changes_a_verified_figure_of_its_filing_goes_to_review():
    # The 2026-11-09 retrace: Salesforce's cRPO re-read as its total RPO ($12.8B → $25.9B), still verified.
    store = _store()
    store.load([_row("crpo", value=12_800_000_000.0), _row("same", value=5.0), _row("rounded", value=6_559.1),
                _row("other_filing", value=3.0), _row("owner", value=7.0, owner_decision="confirmed"),
                _row("flagged", value=1.0, status="needs_review")])
    store.write([_row("crpo", value=25_900_000_000.0), _row("same", value=5.0), _row("rounded", value=6_559.0),
                 _row("other_filing", value=4.0, accession="f2"), _row("flagged", value=2.0)])
    written = {row["kpi_key"]: row for row in store.reread_disagreements()}
    assert sorted(written) == ["crpo", "rounded"]
    held = written["crpo"]
    assert held["validation_status"] == "needs_review" and held["value"] == 25_900_000_000.0
    # 6,559 for 6,559.1 is the same figure rounded: the exact one is written back, verified, not held.
    assert written["rounded"]["value"] == 6_559.1 and written["rounded"]["validation_status"] == "verified"
    held = {"crpo": held}
    assert held["crpo"]["notes"][-1] == "a new reading of this filing differs from the figure served before: 12,800,000,000"


def _breakdown(key, value, group="products", accession="f1", **fields):
    return _row(key, value=value, accession=accession, group_key=group, group_kind="revenue_breakdown",
                group_label="Net sales by category", group_order=1, kpi_label=key.title(), **fields)


def test_a_re_read_keeps_the_group_its_earlier_reading_used():
    # Apple: its 2018 release lines were read under products; the KPI list since names the breakdown anew.
    store = _store()
    store.load([_breakdown("iphone", 61.0), _breakdown("mac", 6.8)], [{"accession": "f1", "status": "processed"}])
    renamed = [_breakdown("iphone", 61.0, group="kpi_revenue_by_product_type"),
               _breakdown("mac", 6.8, group="kpi_revenue_by_product_type")]
    store.record(FilingReading(_ref(), "processed", records=renamed))
    kept = {key: row for key, row in store.values.items() if row["validation_status"] == "verified"}
    assert {key[0] for key in kept} == {"products"} and len(kept) == 2
    assert all(row["group_label"] == "Net sales by category" for row in kept.values())


def test_a_re_read_that_reads_other_figures_takes_its_own_group():
    store = _store()
    store.load([_breakdown("iphone", 61.0), _breakdown("mac", 6.8)], [{"accession": "f1", "status": "processed"}])
    store.record(FilingReading(_ref(), "processed", records=[_breakdown("iphone", 70.0, group="kpi_new")]))
    assert store.values[("kpi_new", "iphone", "2026", "Q2")]["validation_status"] == "verified"
    assert store.values[("products", "iphone", "2026", "Q2")]["validation_status"] == "rejected"


STATED = {"row_label": "Capital invested", "row_numbers": [9833], "scale": 1e6}


def test_a_re_read_keeps_a_verified_figure_its_filing_states_that_the_new_reading_missed():
    # KKR's Q4 2019 capital invested, $9.8B, read from its named row; a re-read on 2026-11-09 did not produce it.
    store = _store()
    store.windows = {("kpi_x", "capital_invested"): (None, None), ("kpi_x", "other"): (None, None)}
    store.load([_row("capital_invested", value=9_833e6, unit="currency", kpi_label="Capital Invested", locator=STATED),
                _row("other", value=5.0, unit="currency", kpi_label="Other", locator={})],
               [{"accession": "f1", "status": "processed"}])
    store.record(FilingReading(_ref(), "processed", records=[_row("fresh", value=1.0)]))
    assert store.values[("kpi_x", "capital_invested", "2026", "Q2")]["validation_status"] == "verified"
    assert store.values[("kpi_x", "other", "2026", "Q2")]["validation_status"] == "rejected"  # nothing shows it


def test_a_figure_read_again_elsewhere_or_dropped_from_the_list_is_replaced():
    store = _store()
    store.windows = {("kpi_x", "renamed"): (None, None)}
    store.load([_row("capital_invested", value=9_833e6, unit="currency", kpi_label="Capital Invested", locator=STATED)],
               [{"accession": "f1", "status": "processed"}])
    store.record(FilingReading(_ref(), "processed", records=[_row("renamed", value=9_833e6)]))
    assert store.values[("kpi_x", "capital_invested", "2026", "Q2")]["validation_status"] == "rejected"


def test_a_series_the_filing_also_fed_keeps_its_figures_when_a_re_read_feeds_only_the_other():
    # Apple's 2016-2018 releases fed both its AI breakdown and the XBRL products series; a re-read fed only the first.
    store = _store()
    store.windows = {("kpi_revenue_by_product_type", "iphone"): (None, None), ("products", "iphone"): (None, None)}
    stated = {"row_label": "iPhone", "row_numbers": [61.0], "scale": 1}
    store.load([_breakdown("iphone", 61.0, locator=stated, unit="currency"),
                _breakdown("iphone", 61.0, group="kpi_revenue_by_product_type", locator=stated, unit="currency")],
               [{"accession": "f1", "status": "processed"}])
    store.record(FilingReading(_ref(), "processed", records=[
        _breakdown("iphone", 61.0, group="kpi_revenue_by_product_type", locator=stated, unit="currency")]))
    assert store.values[("products", "iphone", "2026", "Q2")]["validation_status"] == "verified"
    assert store.values[("kpi_revenue_by_product_type", "iphone", "2026", "Q2")]["validation_status"] == "verified"


def test_a_re_read_keeps_the_exact_figure_over_its_rounding():
    # KKR's sum-holds re-read, 2026-11-10: the release's headline for the table's cell, and the other way round.
    store = _store()
    store.load([_row("uncalled", value=107_592_000_000.0), _row("credit", value=5.25), _row("infra", value=12.0),
                _row("raised_q3", value=25_171_000_000.0), _row("raised_q2", value=25_000_000_000.0)])
    store.write([_row("uncalled", value=108_000_000_000.0), _row("credit", value=5.0), _row("infra", value=11.7),
                 _row("raised_q3", value=25_000_000_000.0), _row("raised_q2", value=25_295_000_000.0)])
    written = {row["kpi_key"]: row["value"] for row in store.reread_disagreements()}
    # The rounded ones go back to the exact figures served before; a more exact new reading stands unheld.
    assert written == {"uncalled": 107_592_000_000.0, "credit": 5.25, "raised_q3": 25_171_000_000.0}


def test_an_exact_figure_once_fitted_to_its_series_takes_its_scale_from_the_filings_rounding():
    # Visa's Q1 2021 processed transactions: 39,213 (millions) was put on its series' scale; the release's "39.2 billion"
    # states it.
    store = _store()
    store.load([_row("processed", value=39_213_000_000.0, notes=["read without its table's scale: 1e+06× to match the series"])])
    store.write([_row("processed", value=39_200_000_000.0, locator={"block": "A_P2", "value_text": "39.2 billion"})])
    [kept] = store.reread_disagreements()
    assert kept["value"] == 39_213_000_000.0
    assert kept["notes"] == ["its scale as the filing states it rounded: 39.2 billion"]


def test_a_found_row_on_a_listed_kpis_cell_is_set_aside_as_its_copy():
    from kpi_extractor.store import cell_copies
    record = lambda key, value, row=16: {"group_key": "kpi_customers", "kpi_key": key, "kpi_label": key, "fiscal_year": "2016",
        "fiscal_period": "Q2", "value": value, "validation_status": "verified", "notes": [], "locator": {"table": "A_T8", "row": row, "col": 1}}
    records = [record("employer_individual_domestic", 13_509.0), record("unitedhealthcareemployerandindividual", 13_509.0),
               record("medicare_retirement", 13_000.0, row=18)]
    listed = {("kpi_customers", "employer_individual_domestic"): (None, None), ("kpi_customers", "medicare_retirement"): (None, None)}
    out = {item["kpi_key"]: item for item in cell_copies(records, listed)}
    assert out["unitedhealthcareemployerandindividual"]["validation_status"] == "rejected"
    assert out["unitedhealthcareemployerandindividual"]["notes"] == ["the same cell as employer_individual_domestic"]
    assert out["employer_individual_domestic"]["validation_status"] == out["medicare_retirement"]["validation_status"] == "verified"
    assert cell_copies(records, {}) == records  # no list known: nothing is decided


def test_a_reports_registrant_name_is_sent_with_its_filing_as_stored_once():
    # Quotiva takes a company's legal name from its newest report's cover: the name goes with the filing's own record,
    # so nothing else of it changes, and only when new or changed. A report read in an earlier run is held as the
    # control plane lists it (no form, date or role), and the store refuses a filing without them: they come from the ref.
    control = Control()
    store = _store(control)
    store._filings.update({"r1": {"accession": "r1", "status": "processed", "attempts": 1, "notes": ["xbrl reader 48"],
                                  "value_count": 9, "spec_version": 3, "source_url": "u", "period_end": "2026-09-30"}})
    ref = FilingRef("r1", "10-Q", date(2026, 11, 4), "periodic_report", "u")
    store.name_registrant(ref, "Wells Fargo & Company")
    store.name_registrant(ref, "Wells Fargo & Company")
    store.name_registrant(FilingRef("unknown", "10-Q", date(2026, 11, 4), "periodic_report", "u"), "Someone")
    sent = [payload["filings"] for _operation, payload in control.calls if payload.get("filings")]
    assert sent == [[{"accession": "r1", "status": "processed", "attempts": 1, "notes": ["xbrl reader 48"], "value_count": 9,
                      "spec_version": 3, "source_url": "u", "period_end": "2026-09-30", "form": "10-Q",
                      "filed_at": "2026-11-04", "document_role": "periodic_report", "registrant_name": "Wells Fargo & Company"}]]

def test_held_writes_are_sent_when_a_later_step_fails():
    from types import SimpleNamespace
    from kpi_extractor.pipeline import SymbolPipeline
    sent = []

    class Control:
        def call(self, operation, **payload):
            sent.extend(payload.get("values") or [])
            return {}
    pipeline = SymbolPipeline(Control(), "TSM", quarters=4, force=False, log=lambda *_: None)
    pipeline.profile = SimpleNamespace(name="TSMC", fiscal_year_end="1231", foreign=True)
    row = {"group_key": "kpi_nodes", "kpi_key": "n3", "fiscal_year": "2026", "fiscal_period": "Q1", "period_end": "2026-03-31",
           "method": "ai", "validation_status": "verified", "value": 1.0, "notes": [], "locator": {}}

    def steps(releases, spec):
        pipeline.store.write([row])  # a step settled this figure
        raise RuntimeError("a later step failed")
    pipeline._cross_period = steps
    pipeline.store.hold()
    try:
        try:
            pipeline._cross_period([], None)
        finally:
            pipeline.store.release()
    except RuntimeError:
        pass
    assert [value["kpi_key"] for value in sent] == ["n3"]


def test_a_reports_amounts_take_the_place_of_a_slides_shares_served_or_held():
    # TSMC's Q3 2026 nodes: the results slide's pie shares (verified, percent) kept the report's amounts out while the
    # report's reading was held, so the quarter served percentages under the amounts' keys.
    share = _row("nm3", accession="slide", value=33.0, unit="percent", method="chart",
                 locator={"image": "x.jpg", "share": 33.0, "share_of": "wafer revenue"})
    for status in ("needs_review", "verified"):
        store = _store()
        store.load([share])
        store.write([_row("nm3", status=status, accession="report", value=396_618_245_000.0, unit="currency")])
        stored = store.values[("kpi_x", "nm3", "2026", "Q2")]
        assert stored["unit"] == "currency" and stored["validation_status"] == status
    # Another filing's unchecked reading still never replaces a verified amount.
    store = _store()
    store.load([_row("nm3", accession="report", value=396_618_245_000.0, unit="currency")])
    store.write([_row("nm3", status="needs_review", accession="later", value=1.0, unit="currency")])
    assert store.values[("kpi_x", "nm3", "2026", "Q2")]["value"] == 396_618_245_000.0


def test_a_re_read_picks_the_reports_of_quarters_a_slides_shares_stand_in_for():
    from kpi_extractor.ops.reread import picked_filings
    share = _row("nm3", accession="slide", value=33.0, unit="percent", method="chart", locator={"share_of": "wafer revenue"})
    rows = [share, _row("nm20", accession="report", value=774_630_000.0, unit="currency"),
            _row("china", accession="report", value=8.1e10, unit="currency"), _row("q1", accession="other")]
    rows[3]["fiscal_period"] = "Q1"
    assert picked_filings("chart-share-quarters", dict(enumerate(rows))) == {"report"}


def test_a_re_read_giving_a_stored_exact_figure_rounded_keeps_it_without_a_new_version():
    # Adobe's Q4 FY2025 customer group, run of 2026-12-10: the release read again gave "$1.72 billion" for the 1,718 the
    # 10-K's year less its quarters had made exact; the reading was stored and refined again later in the run, leaving
    # 1,718 → 1,720 → 1,718 in the figure's history. The exact figure stays, and nothing about it is sent.
    control = Control()
    store = _store(control)
    exact = _row("bpc", value=1_718e6, notes=["the 10-K's exact year less its three quarters; the release gave $1.72 billion"])
    store.load([exact], [{"accession": "f1", "status": "processed"}])
    store.record(FilingReading(_ref(), "processed", records=[_row("bpc", value=1_720e6), _row("cmp", value=4_250e6)]))
    assert store.values[("kpi_x", "bpc", "2026", "Q2")]["value"] == 1_718e6
    sent = [row for operation, payload in control.calls for row in payload.get("values", [])]
    assert [(row["kpi_key"], row["value"]) for row in sent] == [("cmp", 4_250e6)]
    # A reading that differs by more than its rounding is a new reading, as before.
    store.record(FilingReading(_ref(), "processed", records=[_row("bpc", value=1_800e6)]))
    assert store.values[("kpi_x", "bpc", "2026", "Q2")]["value"] == 1_800e6
