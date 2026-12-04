import json
from datetime import date
from types import SimpleNamespace

from kpi_extractor import ai
from kpi_extractor.ai import KpiSpec, Spec
from kpi_extractor.ops.control import Reply
from kpi_extractor.documents.document import parse_document
from kpi_extractor.evals.evaluate import score
from kpi_extractor.readers.extract import read_values
from kpi_extractor.pipeline import SymbolPipeline
from kpi_extractor.store import FilingReading, failed_reading
from kpi_extractor.readers.replay import _template
from kpi_extractor.steps.kpi_list import apply_maintenance, without_xbrl_repeats
from kpi_extractor.xbrl import XbrlCandidate

RELEASE = """
<p>In the quarter, 3-nanometer accounted for 30% of wafer revenue; 5-nanometer accounted for 33%.</p>
<p>A year ago, 3-nanometer accounted for 20% of wafer revenue.</p>
<p>Other nodes: 37%.</p>
"""

SPEC = Spec.model_validate({"groups": [{"key": "technology", "label": "Revenue by Technology", "kind": "mix", "kpis": [
    {"key": "n3", "label": "3nm", "unit": "percent"}, {"key": "n5", "label": "5nm", "unit": "percent"},
    {"key": "other", "label": "Other", "unit": "percent"},
]}]})
EXPECTED = date(2026, 6, 30)


def _quote(document, kpi, needle, value):
    block = next(key for key, item in document.blocks.items() if needle in item.text)
    return {"kpi": kpi, "block": block, "quote": needle, "value_text": value}


def _answer(document, n3="3-nanometer accounted for 30%", n3_value="30%"):
    return {"period_end": "2026-06-30", "values": [
        _quote(document, "technology.n3", n3, n3_value),
        _quote(document, "technology.n5", "5-nanometer accounted for 33%", "33%"),
        _quote(document, "technology.other", "Other nodes: 37%", "37%"),
    ]}


class FakeControl:
    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def ai(self, symbol, purpose, system, user, thinking, model="flash", prompt_version=None):
        # Every call is Flash; a reasoning call (the second reading, a review) answers as "reasoning".
        reader = "reasoning" if thinking else model
        self.calls.append((purpose, reader))
        self.users = [*getattr(self, "users", []), (purpose, reader, user)]
        self.versions = [*getattr(self, "versions", []), prompt_version]
        return Reply(json.dumps(self.answers[(purpose, reader)]), f"call-{len(self.calls)}")

    def call(self, operation, **payload):
        self.calls.append((operation, None))
        return {}


def _pipeline(control, values=()):
    pipeline = SymbolPipeline(control, "TSM", quarters=4, force=False, log=lambda *_: None)
    pipeline.profile = SimpleNamespace(name="TSMC", fiscal_year_end="1231", foreign=True)
    pipeline.values = {(v["group_key"], v["kpi_key"], v["fiscal_year"], v["fiscal_period"]): v for v in values}
    return pipeline


def _history(document, answer, period_end="2026-03-31", fiscal_period="Q1"):
    """Last quarter's stored values, found in the same places as this quarter's answer (with different numbers)."""
    items, _ = read_values(document, SPEC, ai.Located.model_validate(answer), None)
    return [{"group_key": f"kpi_{item.group.key}", "kpi_key": item.kpi.key, "fiscal_year": "2026", "fiscal_period": fiscal_period,
             "period_end": period_end, "method": "ai", "validation_status": "verified", "value": item.value - 1,
             "locator": item.locator, "group_label": item.group.label, "kpi_label": item.kpi.label,
             "source_url": "https://www.sec.gov/x.htm"} for item in items]


def test_first_quarters_are_read_by_both_models():
    document = parse_document(RELEASE, "https://www.sec.gov/x.htm")
    control = FakeControl({("locate", "flash"): _answer(document), ("locate", "reasoning"): _answer(document)})
    read, _problems, _located = _pipeline(control)._read("prompt", document, SPEC, EXPECTED)
    assert {item.kpi.key: item.value for item in read} == {"n3": 30, "n5": 33, "other": 37}
    # The rest gets the second, reasoning reading; nothing needs a review.
    assert ("locate", "reasoning") in control.calls and not any(purpose == "review" for purpose, _model in control.calls)


def test_flash_alone_when_everything_is_where_it_was_last_quarter():
    document = parse_document(RELEASE, "https://www.sec.gov/x.htm")
    control = FakeControl({("locate", "flash"): _answer(document)})
    pipeline = _pipeline(control, _history(document, _answer(document)))
    read, _, _ = pipeline._read("prompt", document, SPEC, EXPECTED)
    assert len(read) == 3
    assert control.calls == [("locate", "flash")]
    assert pipeline.result.flash_only_reads == 1


def test_a_reading_in_a_new_place_brings_in_pro_and_the_checks_settle_it():
    document = parse_document(RELEASE, "https://www.sec.gov/x.htm")
    control = FakeControl({
        ("locate", "flash"): _answer(document, "3-nanometer accounted for 20%", "20%"),
        ("locate", "reasoning"): _answer(document),
        ("review", "reasoning"): {"choices": {"technology.n3": "B"}},
    })
    history = _history(document, _answer(document))
    history[0]["locator"] = {"block": "P9", "quote": "Leading-edge 3-nanometer share: 29%", "value_text": "29%"}
    read, _, _ = _pipeline(control, history)._read("prompt", document, SPEC, EXPECTED)
    values = {item.kpi.key: item for item in read}
    # Flash's 20% (the year-ago share) leaves the mix at 90%; Pro's 30% makes it whole: no review needed.
    assert values["n3"].value == 30 and "settled by the checks" in values["n3"].notes
    assert ("review", "reasoning") not in control.calls


def test_review_rejecting_both_readings_drops_the_kpi():
    document = parse_document(RELEASE, "https://www.sec.gov/x.htm")
    flash = {"period_end": "2026-06-30", "values": [_quote(document, "technology.n3", "3-nanometer accounted for 20%", "20%")]}
    control = FakeControl({
        ("locate", "flash"): flash,
        ("locate", "reasoning"): {"period_end": "2026-06-30", "values": []},
        ("review", "reasoning"): {"choices": {"technology.n3": "none"}},
    })
    read, problems, _ = _pipeline(control)._read("prompt", document, SPEC, EXPECTED)
    assert read == []
    assert any("kept neither" in problem for problem in problems)


def test_figures_keep_the_ai_calls_that_read_and_reviewed_them():
    document = parse_document(RELEASE, "https://www.sec.gov/x.htm")
    control = FakeControl({
        ("locate", "flash"): _answer(document, "3-nanometer accounted for 20%", "20%"),
        ("locate", "reasoning"): {"period_end": "2026-06-30", "values": [_quote(document, "technology.n3", "3-nanometer accounted for 20%", "20%")]},
        ("review", "reasoning"): {"choices": {"technology.n3": "A"}},
    })
    history = _history(document, _answer(document))
    history[0]["locator"] = {"block": "P9", "quote": "Leading-edge 3-nanometer share: 29%", "value_text": "29%"}
    read, _, _ = _pipeline(control, history)._read("prompt", document, SPEC, EXPECTED)
    assert all(item.locator.get("ai_call", "").startswith("call-") for item in read)
    assert control.versions[0] == ai.prompt_version("locate") and len(control.versions[0]) == 12
    assert ai.prompt_version("locate") != ai.prompt_version("review")


def test_quote_templates_ignore_numbers_and_period_words():
    assert _template("DAP was 3.60 billion on average for June 2026") == _template("DAP was 3.54 billion on average for March 2026")
    assert _template("DAP was 3.60 billion") != _template("MAP was 3.60 billion")


def test_audit_adds_kpis_and_retires_only_what_exists():
    updated = apply_maintenance(SPEC, ai.Maintenance.model_validate({
        "add_kpis": {"technology": [{"key": "n2", "label": "2nm", "unit": "percent"},
                                    {"key": "n3", "label": "duplicate", "unit": "percent"},
                                    {"key": "bad", "label": "Amount", "unit": "currency"}]},
        "add_groups": [{"key": "operating", "label": "Operating Metrics", "kind": "metric",
                        "kpis": [{"key": "wafers", "label": "Wafer Shipments", "unit": "count"}]}],
        "retire": ["technology.other", "technology.missing"],
    }))
    keys = {group.key: [kpi.key for kpi in group.kpis] for group in updated.groups}
    assert keys == {"technology": ["n3", "n5", "n2"], "operating": ["wafers"]}
    assert apply_maintenance(SPEC, ai.Maintenance()) is None


def test_ai_chosen_xbrl_rows_must_add_up_to_revenue():
    candidate = XbrlCandidate("geography", "Revenue by Geography", 2, "us-gaap:Revenues", 200.0, "USD", {
        "uscanada": ("US & Canada", 80.0), "europe": ("Europe", 70.0), "rest": ("Rest of World", 50.0), "us": ("U.S.", 75.0),
    })
    group = candidate.group(["uscanada", "europe", "rest"])
    assert [key for key, _label, _value in group.members] == ["uscanada", "europe", "rest"]
    assert candidate.group(["uscanada", "europe", "us"]) is None


def test_curation_asks_once_for_the_same_rows():
    candidate = XbrlCandidate("geography", "Revenue by Geography", 2, "us-gaap:Revenues", 200.0, "USD", {
        "uscanada": ("US & Canada", 80.0), "europe": ("Europe", 70.0), "rest": ("Rest of World", 50.0), "us": ("U.S.", 75.0),
    })
    control = FakeControl({("curate", "reasoning"): {"members": ["uscanada", "europe", "rest"]}})
    pipeline = _pipeline(control)
    assert pipeline._curate(candidate) is not None and pipeline._curate(candidate) is not None
    assert control.calls.count(("curate", "reasoning")) == 1


def test_furnished_filings_are_classified_once():
    ref = SimpleNamespace(confirmed=False, accession="0001-26-1", exhibits=[], form="6-K", filed=date(2026, 7, 16),
                          role="earnings_release", source_url="https://www.sec.gov/x.htm")
    control = FakeControl({("classify", "flash"): {"kind": "other"}})
    pipeline = _pipeline(control)
    assert pipeline._is_earnings_document(ref) is False
    assert pipeline._is_earnings_document(ref) is False  # the stored verdict is reused
    assert control.calls.count(("classify", "flash")) == 1


def test_titles_that_say_what_a_filing_is_need_no_ai(monkeypatch):
    control = FakeControl({("classify", "flash"): {"kind": "earnings"}})
    pipeline = _pipeline(control)
    for accession, title, expected in (("0001-26-2", "TSMC Reports June 2026 Net Revenue", False),
                                       ("0001-26-3", "TSMC Reports Second Quarter EPS of NT$15.36", True)):
        ref = SimpleNamespace(confirmed=False, accession=accession, exhibits=[], form="6-K", filed=date(2026, 7, 16),
                              role="earnings_release", source_url="https://www.sec.gov/x.htm")
        monkeypatch.setattr(pipeline.source, "classification_excerpt",
                            lambda ref, title=title: f"Form 6-K filed 2026-07-16\nEX-99.1 a.htm (): {title}")
        assert pipeline._is_earnings_document(ref) is expected
    assert ("classify", "flash") not in control.calls


def test_large_documents_are_narrowed_to_the_sections_flash_picks():
    html = "<p>Quarter ended June 30, 2026</p>" + "".join(f"<p>Note {i}: leases and other matters.</p>" * 40 for i in range(60))
    html += "<table><tr><td>Platform</td><td>2026</td></tr><tr><td>HPC</td><td>830,369</td></tr></table>"
    document = parse_document(html, "https://www.sec.gov/x.htm")
    table_id = next(iter(document.tables))
    control = FakeControl({("select", "flash"): {"ids": [table_id, "made_up"]}})
    pipeline = _pipeline(control)
    from kpi_extractor.steps import ai_reading as module
    limit, module.MAX_DOCUMENT_CHARS = module.MAX_DOCUMENT_CHARS, 5_000
    try:
        text = pipeline._prompt_document(document, SPEC)
    finally:
        module.MAX_DOCUMENT_CHARS = limit
    assert "HPC" in text and "Quarter ended June 30, 2026" in text and len(text) < 5_000


def test_golden_scoring():
    base = {"group_key": "kpi_t", "fiscal_year": "2026", "fiscal_period": "Q2", "period_end": "2026-06-30",
            "unit": "percent", "validation_status": "verified"}
    captured = {"TSM": [{**base, "kpi_key": "n3", "value": 30, "kpi_label": "3nm"},
                        {**base, "kpi_key": "n5", "value": 31, "kpi_label": "5nm"}]}
    golden = [
        {"symbol": "TSM", "period_end": "2026-06-30", "label": r"^3\s*nm", "unit": "percent", "value": 30},
        {"symbol": "TSM", "period_end": "2026-06-30", "label": r"^5\s*nm", "unit": "percent", "value": 33},
        {"symbol": "TSM", "period_end": "2026-06-30", "label": r"^7\s*nm", "unit": "percent", "value": 11},
        {"symbol": "TSM", "period_end": "2026-06-30", "label": r"headcount", "unit": "count", "value": 1, "optional": True},
    ]
    report = score(golden, captured)
    assert (report["correct"], report["wrong"], report["missing"], report["total"]) == (1, 1, 1, 3)


BREAKDOWN_RELEASE = """
<p>Revenue by segment (in millions)</p>
<table>
  <tr><td></td><td colspan="2">Q2 2026</td><td colspan="2">Q2 2025</td></tr>
  <tr><td>Cloud</td><td>$</td><td>700</td><td>$</td><td>500</td></tr>
  <tr><td>Devices</td><td>$</td><td>300</td><td>$</td><td>250</td></tr>
  <tr><td>Total revenue</td><td>$</td><td>1,000</td><td>$</td><td>750</td></tr>
</table>
"""
BREAKDOWN_SPEC = Spec.model_validate({"groups": [{"key": "segments", "label": "Revenue by Segment", "kind": "revenue_breakdown",
    "total_kpi": "total", "kpis": [{"key": "cloud", "label": "Cloud", "unit": "currency"},
                                   {"key": "devices", "label": "Devices", "unit": "currency"},
                                   {"key": "total", "label": "Total revenue", "unit": "currency"}]}]})


def _breakdown_answer():
    return {"period_end": "2026-06-30", "values": [
        {"kpi": "segments.cloud", "table": "T0", "row": 1, "col": 1, "scale": 1000000},
        {"kpi": "segments.devices", "table": "T0", "row": 2, "col": 1, "scale": 1000000},
        {"kpi": "segments.total", "table": "T0", "row": 3, "col": 1, "scale": 1000000},
    ]}


def test_breakdown_totals_do_not_block_flash_alone():
    document = parse_document(BREAKDOWN_RELEASE, "https://www.sec.gov/x.htm")
    items, _ = read_values(document, BREAKDOWN_SPEC, ai.Located.model_validate(_breakdown_answer()), "USD")
    history = [{"group_key": "kpi_segments", "kpi_key": item.kpi.key, "fiscal_year": "2026", "fiscal_period": "Q1",
                "period_end": "2026-03-31", "method": "ai", "validation_status": "verified", "value": item.value * 0.9,
                "locator": item.locator, "source_url": "https://www.sec.gov/x.htm"}
               for item in items if item.kpi.key != "total"]
    control = FakeControl({("locate", "flash"): _breakdown_answer()})
    pipeline = _pipeline(control, history)
    pipeline._replay_groups = lambda *args: ([], None, set())  # the AI's own reading, as when code cannot replay it
    read, _, _ = pipeline._read("prompt", document, BREAKDOWN_SPEC, EXPECTED)
    assert control.calls == [("locate", "flash")] and len(read) == 3


def test_a_breakdown_replayed_part_by_part_takes_the_total_its_filing_states():
    # Totals are never stored, so last quarter's reading gives no place for "Total revenue": it is the row of the same
    # table and column that holds the parts added up (ASML's "Total net sales" under its two lines).
    document = parse_document(BREAKDOWN_RELEASE, "https://www.sec.gov/x.htm")
    items, _ = read_values(document, BREAKDOWN_SPEC, ai.Located.model_validate(_breakdown_answer()), "USD")
    history = [{"group_key": "kpi_segments", "kpi_key": item.kpi.key, "fiscal_year": "2026", "fiscal_period": "Q1",
                "period_end": "2026-03-31", "method": "ai", "validation_status": "verified", "value": item.value * 0.9,
                "locator": item.locator, "source_url": "https://www.sec.gov/x.htm"}
               for item in items if item.kpi.key != "total"]
    control = FakeControl({})
    read, _, _ = _pipeline(control, history)._read("prompt", document, BREAKDOWN_SPEC, EXPECTED)
    assert control.calls == []
    assert {item.kpi.key: item.value for item in read} == {"cloud": 700e6, "devices": 300e6, "total": 1_000e6}


def test_a_document_adding_up_to_full_year_revenue_is_annual():
    document = parse_document(BREAKDOWN_RELEASE, "https://www.sec.gov/x.htm")
    items, _ = read_values(document, BREAKDOWN_SPEC, ai.Located.model_validate(_breakdown_answer()), "USD")
    annual = {"group_key": "geography", "kpi_key": "us", "fiscal_year": "2026", "fiscal_period": "FY",
              "period_end": "2026-06-30", "method": "xbrl", "value": 1, "locator": {"total": 1_000_000_000}}
    assert _pipeline(FakeControl({}), [annual])._reports_full_year(items, EXPECTED) is True
    annual["locator"] = {"total": 4_000_000_000}
    assert _pipeline(FakeControl({}), [annual])._reports_full_year(items, EXPECTED) is False


def test_an_unavailable_ai_does_not_cost_the_filing_or_the_company():
    from kpi_extractor.ops.control import ControlError

    class DownControl(FakeControl):
        def ai(self, *args, **kwargs):
            raise ControlError("ai failed (500): DeepSeek API error: 402")

    ref = SimpleNamespace(confirmed=False, accession="0001-26-2", exhibits=[], form="6-K", filed=date(2026, 7, 16),
                          role="earnings_release", source_url="https://www.sec.gov/x.htm")
    control = DownControl({})
    pipeline = _pipeline(control)
    assert pipeline._is_earnings_document(ref) is False
    assert ("store", None) not in control.calls  # not recorded, so the next run classifies it again
    candidate = XbrlCandidate("geography", "Revenue by Geography", 2, "us-gaap:Revenues", 200.0, "USD",
                              {"a": ("A", 80.0), "b": ("B", 70.0), "c": ("C", 60.0)})
    try:
        pipeline._curate(candidate)
    except ControlError:
        pass
    else:
        raise AssertionError("curation must surface the outage so the filing is retried")


def test_a_text_block_cited_as_a_table_is_retried_with_how_to_quote_it():
    from kpi_extractor.steps.ai_reading import _explain_pointer
    document = parse_document(RELEASE, "https://www.sec.gov/x.htm")
    block = next(iter(document.blocks))
    message = _explain_pointer(f"technology.n3: unknown table {block}", document)
    assert f'"block": "{block}"' in message and "not a table" in message
    assert _explain_pointer("technology.n3: unknown table A_T9", document).endswith("the document's tables are none")


def test_a_re_read_withdraws_what_the_earlier_reading_of_that_filing_had():
    from kpi_extractor.sources.sec import FilingRef
    control = FakeControl({})
    old = {"group_key": "kpi_revenue_by_product", "kpi_key": "systems", "fiscal_year": "2026", "fiscal_period": "Q2",
           "period_end": "2026-06-30", "method": "ai", "validation_status": "verified", "value": 5.0,
           "source_accession": "a1", "group_label": "x", "kpi_label": "x"}
    pipeline = _pipeline(control, [old])
    ref = FilingRef("a1", "6-K", date(2026, 7, 15), "earnings_release", "https://www.sec.gov/x.htm")
    new = {**old, "group_key": "kpi_revenue_by_product_line", "value": 6.0}
    pipeline.store.record(FilingReading(ref, "processed", records=[new]))
    assert pipeline.values[("kpi_revenue_by_product", "systems", "2026", "Q2")]["validation_status"] == "rejected"
    assert pipeline.values[("kpi_revenue_by_product_line", "systems", "2026", "Q2")]["validation_status"] == "verified"
    assert pipeline.filings["a1"]["value_count"] == 1


def test_a_quarter_is_compared_with_the_last_quarter_not_the_full_year():
    base = {"group_key": "kpi_product", "kpi_key": "systems", "method": "ai", "validation_status": "verified"}
    pipeline = _pipeline(FakeControl({}), [
        {**base, "fiscal_year": "2025", "fiscal_period": "Q3", "period_end": "2025-09-28", "value": 5553.8},
        {**base, "fiscal_year": "2025", "fiscal_period": "FY", "period_end": "2025-12-31", "value": 24474.3},
    ])
    assert pipeline._previous(date(2026, 3, 29)) == {}  # Q3 is outside the quarter window; FY never counts
    assert pipeline._previous(date(2025, 12, 31)) == {"product.systems": 5553.8}
    assert pipeline._previous(date(2026, 12, 31), annual=True) == {"product.systems": 24474.3}


def test_a_re_proposed_list_keeps_the_groups_it_dropped():
    from kpi_extractor.steps.kpi_list import keep_current_groups
    current = Spec.model_validate({"groups": [
        {"key": "technology", "label": "Revenue by Technology", "kind": "mix", "kpis": [{"key": "n3", "label": "3nm", "unit": "percent"}]},
        {"key": "platform", "label": "Revenue by Platform", "kind": "mix", "kpis": [{"key": "hpc", "label": "HPC", "unit": "percent"}]},
    ]})
    proposed = Spec.model_validate({"groups": [
        {"key": "tech", "label": "Revenue by technology", "kind": "mix", "kpis": [{"key": "n3", "label": "3nm", "unit": "percent"}]},
    ]})
    assert [group.key for group in keep_current_groups(proposed, current).groups] == ["tech", "platform"]


def test_the_audit_never_adds_a_mix_of_a_breakdown_tracked_as_amounts():
    spec = Spec.model_validate({"groups": [{"key": "technology", "label": "Revenue by Technology", "kind": "revenue_breakdown",
                                            "kpis": [{"key": "n3", "label": "3nm", "unit": "currency"}]}]})
    answer = ai.Maintenance.model_validate({"add_groups": [
        {"key": "technology_mix", "label": "Revenue by Technology Mix", "kind": "mix",
         "kpis": [{"key": "n3", "label": "3nm", "unit": "percent"}]}]})
    assert apply_maintenance(spec, answer) is None


def test_a_fast_growers_real_q4_is_not_taken_for_a_year():
    base = {"group_key": "kpi_product", "kpi_key": "a", "method": "ai", "validation_status": "verified", "value": 1.0,
            "group_label": "x", "kpi_label": "x", "source_accession": "x"}
    history = [{**base, "fiscal_year": str(2021 + i // 4), "fiscal_period": f"Q{i % 4 + 1}", "period_end": end,
                "locator": {"total": total}}
               for i, (end, total) in enumerate([("2021-03-31", 100), ("2021-06-30", 100), ("2021-09-30", 100),
                                                 ("2026-03-31", 270), ("2026-06-30", 280), ("2026-09-30", 290)])]
    history.append({**base, "fiscal_year": "2026", "fiscal_period": "Q4", "period_end": "2026-12-31",
                    "source_accession": "q4", "locator": {"total": 300}})
    pipeline = _pipeline(FakeControl({}), history)
    pipeline.store.write(pipeline._unfile_quarters())
    pipeline.store.write(pipeline._refile_annuals())
    assert pipeline.values[("kpi_product", "a", "2026", "Q4")]["validation_status"] == "verified"


def test_keys_a_reused_element_and_equal_prior_figure_link_keep_their_rows_and_note_the_link():
    # Microsoft's Search moved between two elements and back. A reused member and an equal prior-year figure only suggest
    # one business (Meta reused its members across the Reality Labs breakout): every key keeps its rows, the older key's
    # rows note the key they may continue, and nothing is rejected.
    def row(year, period, end, key, value, element, prior=None):
        return {"group_key": "products", "kpi_key": key, "fiscal_year": year, "fiscal_period": period, "period_end": end,
                "method": "xbrl", "validation_status": "verified", "value": value, "source_accession": f"{year}{period}",
                "group_label": "Revenue by Product", "kpi_label": key, "group_kind": "revenue_breakdown",
                "locator": {"member": element, "prior": prior}}
    history = [
        row("2021", "FY", "2021-06-30", "searchadvertising", 9.0, "msft:SearchAdvertisingMember"),
        row("2025", "Q3", "2025-03-31", "searchandnewsadvertising", 3504.0, "msft:SearchAndNewsAdvertisingMember"),
        row("2026", "Q2", "2025-12-31", "searchandnewsadvertising", 3810.0, "msft:SearchAndNewsAdvertisingMember"),
        row("2026", "Q3", "2026-03-31", "searchadvertising", 3808.0, "msft:SearchAdvertisingMember", prior=3504.0),
        row("2026", "Q3", "2026-03-31", "linkedin", 4832.0, "msft:LinkedInCorporationMember"),
    ]
    pipeline = _pipeline(FakeControl({}), history)
    pipeline.store.write(pipeline._unify_series())
    live = {(v["fiscal_year"], v["fiscal_period"]): v for v in pipeline.values.values()
            if v["validation_status"] != "rejected" and v["kpi_key"] != "linkedin"}
    assert {period: v["kpi_key"] for period, v in live.items()} == {
        ("2021", "FY"): "searchadvertising", ("2025", "Q3"): "searchandnewsadvertising",
        ("2026", "Q2"): "searchandnewsadvertising", ("2026", "Q3"): "searchadvertising"}
    assert all(v["validation_status"] == "verified" for v in live.values())
    proposal = "may continue as searchadvertising (a shared XBRL member or an equal prior-year figure)"
    assert [period for period, v in live.items() if proposal in v.get("notes", [])] == [("2025", "Q3"), ("2026", "Q2")]
    # A second run notes nothing again.
    assert pipeline._unify_series() == []


def test_a_breakdown_that_can_never_reconcile_becomes_metrics():
    spec = Spec.model_validate({"groups": [
        {"key": "product_line", "label": "Revenue by Product Line", "kind": "revenue_breakdown",
         "kpis": [{"key": "ai_semiconductor", "label": "AI Semiconductor", "unit": "currency"}]},
        {"key": "segments", "label": "Revenue by Segment", "kind": "revenue_breakdown", "total_kpi": "total",
         "kpis": [{"key": "a", "label": "A", "unit": "currency"}, {"key": "b", "label": "B", "unit": "currency"},
                  {"key": "total", "label": "Total", "unit": "currency"}]},
    ]})
    normalized = ai.normalize_spec(spec)
    kinds = {group.key: (group.kind, [kpi.key for kpi in group.kpis]) for group in normalized.groups}
    assert kinds == {"segments": ("revenue_breakdown", ["a", "b", "total"]),
                     "operating": ("metric", ["ai_semiconductor"])}


def test_stored_whole_table_rows_move_to_the_listed_keys():
    spec = Spec.model_validate({"groups": [{"key": "technology", "label": "Revenue by Technology", "kind": "revenue_breakdown",
                                            "total_kpi": "wafer", "kpis": [
        {"key": "nm3", "label": "3nm", "unit": "currency"}, {"key": "nm5", "label": "5nm", "unit": "currency"},
        {"key": "wafer", "label": "Wafer revenue", "unit": "currency"}]}]})
    base = {"group_key": "kpi_technology", "fiscal_year": "2026", "fiscal_period": "Q2", "period_end": "2026-06-30",
            "method": "ai", "group_kind": "revenue_breakdown", "group_label": "Revenue by Technology", "source_accession": "r"}
    rows = [{**base, "kpi_key": "r3nanometer", "kpi_label": "3-nanometer", "value": 320.0, "validation_status": "verified"},
            {**base, "kpi_key": "nm3", "kpi_label": "3nm", "value": 30.0, "validation_status": "needs_review",
             "source_accession": "release"}]
    pipeline = _pipeline(FakeControl({}), rows)
    pipeline.store.write(pipeline._adopt_listed_keys(spec))
    assert pipeline.values[("kpi_technology", "nm3", "2026", "Q2")]["value"] == 320.0
    assert pipeline.values[("kpi_technology", "r3nanometer", "2026", "Q2")]["validation_status"] == "rejected"


def test_an_audit_that_only_adds_is_recognized():
    from kpi_extractor.steps.shared import only_adds
    added = apply_maintenance(SPEC, ai.Maintenance.model_validate({
        "add_kpis": {"technology": [{"key": "n2", "label": "2nm", "unit": "percent"}]}}))
    retired = apply_maintenance(SPEC, ai.Maintenance.model_validate({"retire": ["technology.other"]}))
    assert only_adds(SPEC, added) and not only_adds(SPEC, retired)


def test_a_failed_re_read_keeps_the_filings_good_values():
    from kpi_extractor.sources.sec import FilingRef
    good = {"group_key": "kpi_segments", "kpi_key": "cloud", "fiscal_year": "2026", "fiscal_period": "Q2",
            "period_end": "2026-06-30", "method": "ai", "validation_status": "verified", "value": 5.0,
            "source_accession": "a1", "group_label": "x", "kpi_label": "x"}
    pipeline = _pipeline(FakeControl({}), [good])
    ref = FilingRef("a1", "8-K", date(2026, 7, 15), "earnings_release", "https://www.sec.gov/x.htm")
    pipeline.store.record(failed_reading(ref, RuntimeError("AI unavailable")))
    assert pipeline.values[("kpi_segments", "cloud", "2026", "Q2")]["validation_status"] == "verified"


def test_a_big_q4_is_never_moved_to_the_year_by_size_alone():
    base = {"group_key": "kpi_product", "kpi_key": "a", "method": "ai", "validation_status": "verified", "value": 1.0,
            "group_label": "x", "kpi_label": "x", "group_kind": "revenue_breakdown"}
    rows = [{**base, "fiscal_year": "2026", "fiscal_period": "Q3", "period_end": "2026-09-30", "source_accession": "q3",
             "locator": {"total": 100, "header": "three months ended @ # #"}},
            {**base, "fiscal_year": "2026", "fiscal_period": "Q4", "period_end": "2026-12-31", "source_accession": "q4",
             "locator": {"total": 260, "header": "three months ended @ # #"}}]
    pipeline = _pipeline(FakeControl({}), rows)
    pipeline.store.write(pipeline._unfile_quarters())
    pipeline.store.write(pipeline._refile_annuals())
    assert pipeline.values[("kpi_product", "a", "2026", "Q4")]["validation_status"] == "verified"




def test_carried_checkpoints_are_complete_for_the_request_check():
    from kpi_extractor.sources.sec import FilingRef
    sent = []

    class Capture(FakeControl):
        def call(self, operation, **payload):
            sent.append(payload)
            return {}
    pipeline = _pipeline(Capture({}), [])
    pipeline.filings = {"a1": {"accession": "a1", "status": "processed", "attempts": 0, "value_count": 3, "notes": [],
                               "period_end": "2025-06-30", "spec_version": 4}}
    ref = FilingRef("a1", "6-K", date(2025, 7, 17), "earnings_release", "https://www.sec.gov/x.htm")
    pipeline._carry_to_version(ref, 5)
    filing = sent[-1]["filings"][0]
    assert {"form", "filed_at", "document_role", "status"} <= filing.keys() and filing["attempts"] >= 1
    assert filing["document_role"] in ("periodic_report", "earnings_release") and filing["spec_version"] == 5


def test_one_flagged_part_flags_the_whole_breakdown():
    from kpi_extractor.readers.extract import ReadValue
    from kpi_extractor.sources.sec import FilingRef
    group = SPEC.groups[0]
    read = [ReadValue(group, group.kpis[0], 30.0, None, {}), ReadValue(group, group.kpis[1], 33.0, None, {}),
            ReadValue(group, group.kpis[2], 37.0, None, {}, status="needs_review", notes=["moved 31 points"])]
    pipeline = _pipeline(FakeControl({}), [])
    ref = FilingRef("a1", "6-K", date(2026, 7, 16), "earnings_release", "https://www.sec.gov/x.htm")
    document = parse_document(RELEASE, "https://www.sec.gov/x.htm")
    records = pipeline._release_records(read, SPEC, ref, document, "2026", "Q2", EXPECTED, None)
    assert {record["validation_status"] for record in records} == {"needs_review"}


def test_the_split_the_quarters_use_is_kept():
    from kpi_extractor.xbrl import XbrlGroup
    base = {"group_key": "geography", "fiscal_year": "2025", "fiscal_period": "Q3", "period_end": "2025-08-03",
            "method": "xbrl", "validation_status": "verified", "value": 1.0, "source_accession": "q3"}
    pipeline = _pipeline(FakeControl({}), [{**base, "kpi_key": k} for k in ("americas", "asiapacific", "emea")])
    group = XbrlGroup("geography", "Revenue by Geography", 2, [("china", "China", 11.0), ("singapore", "Singapore", 10.8),
                                                               ("unitedstates", "United States", 16.5), ("other", "Other", 25.6)],
                      63.9, 0.0, "USD", "c", alternative=[("americas", "Americas", 20.0), ("asiapacific", "Asia Pacific", 34.9),
                                                          ("emea", "EMEA", 9.0)])
    chosen = pipeline._continuing_split(group, date(2025, 11, 2))
    assert [key for key, _l, _v in chosen.members] == ["americas", "asiapacific", "emea"]


def test_a_region_keeps_its_quarters_name():
    from kpi_extractor.xbrl import XbrlGroup
    base = {"group_key": "geography", "fiscal_year": "2025", "fiscal_period": "Q3", "period_end": "2025-08-29",
            "method": "xbrl", "validation_status": "verified", "value": 1.0, "source_accession": "q3"}
    pipeline = _pipeline(FakeControl({}), [{**base, "kpi_key": k, "kpi_label": l, "locator": {"member": m}} for k, l, m in (
        ("americas", "Americas", "srt:AmericasMember"), ("emea", "EMEA", "us-gaap:EMEAMember"),
        ("apac", "APAC", "srt:AsiaPacificMember"))] + [
        {**base, "fiscal_year": "2024", "fiscal_period": "FY", "period_end": "2024-11-29", "kpi_key": k, "kpi_label": k,
         "locator": {"member": k}} for k in ("unitedstates", "emea", "apac", "other")])
    group = XbrlGroup("geography", "Revenue by Geography", 2,
                      [("unitedstates", "United States", 12529.0), ("emea", "EMEA", 6289.0), ("apac", "APAC", 3360.0),
                       ("other", "Other Americas", 1591.0)], 23769.0, 0.0, "USD", "c",
                      prior={"totalamericas": 12891.0},
                      elements={"totalamericas": "srt:AmericasMember", "emea": "us-gaap:EMEAMember",
                                "apac": "srt:AsiaPacificMember"},
                      alternative=[("totalamericas", "Total Americas", 14120.0), ("emea", "EMEA", 6289.0), ("apac", "APAC", 3360.0)])
    chosen = pipeline._continuing_split(group, date(2025, 11, 28))
    assert chosen.members[0] == ("americas", "Americas", 14120.0) and chosen.prior == {"americas": 12891.0}


def test_a_year_before_any_regional_quarter_follows_the_latest_quarters():
    from kpi_extractor.xbrl import XbrlGroup
    base = {"group_key": "geography", "fiscal_year": "2019", "fiscal_period": "Q1", "period_end": "2019-03-01",
            "method": "xbrl", "validation_status": "verified", "value": 1.0, "source_accession": "q"}
    pipeline = _pipeline(FakeControl({}), [{**base, "kpi_key": k, "kpi_label": l, "locator": {"member": m}} for k, l, m in (
        ("americas", "Americas", "srt:AmericasMember"), ("emea", "EMEA", "us-gaap:EMEAMember"), ("apac", "APAC", "srt:AsiaMember"))])
    group = XbrlGroup("geography", "Revenue by Geography", 2,
                      [("unitedstates", "United States", 4632.0), ("emea", "EMEA", 2550.0), ("otherasia", "Other Asia", 754.0),
                       ("japan", "Japan", 609.0), ("otheramericas", "Other Americas", 484.0)], 9030.0, 0.0, "USD", "c",
                      elements={"america": "us-gaap:AmericasMember", "emea": "us-gaap:EMEAMember", "asia": "us-gaap:AsiaMember"},
                      alternative=[("america", "America", 5117.0), ("emea", "EMEA", 2550.0), ("asia", "Asia", 1363.0)])
    chosen = pipeline._continuing_split(group, date(2018, 11, 30))
    assert [key for key, _l, _v in chosen.members] == ["americas", "emea", "apac"]


def test_an_ai_breakdown_must_total_a_reported_figure():
    base = {"fiscal_year": "2026", "fiscal_period": "Q2", "period_end": "2026-06-27", "group_label": "x", "kpi_label": "x",
            "group_kind": "revenue_breakdown", "source_accession": "a"}
    xbrl = [{**base, "group_key": "segments", "kpi_key": "clientandgaming", "method": "xbrl", "value": 3841.0,
             "validation_status": "verified", "locator": {"total": 11563.0}}]
    good = [{**base, "group_key": "kpi_cg", "kpi_key": k, "method": "ai", "value": v, "validation_status": "verified",
             "locator": {"total": 3841.0}} for k, v in (("client", 3062.0), ("gaming", 779.0))]
    bad = [{**base, "group_key": "kpi_wrong", "kpi_key": k, "method": "ai", "value": v, "validation_status": "verified",
            "locator": {"total": 9000.0}} for k, v in (("a", 5000.0), ("b", 4000.0))]
    pipeline = _pipeline(FakeControl({}), xbrl + good + bad)
    pipeline.store.write(pipeline._anchor_ai_breakdowns())
    assert pipeline.values[("kpi_cg", "client", "2026", "Q2")]["validation_status"] == "verified"
    assert pipeline.values[("kpi_wrong", "a", "2026", "Q2")]["validation_status"] == "needs_review"


def test_the_year_ago_column_confirms_a_reading_in_a_new_place():
    html = """<table><tr><td></td><td>Three Months Ended June 30, 2026</td><td>Three Months Ended June 30, 2025</td></tr>
      <tr><td>Client</td><td>3,062</td><td>2,499</td></tr><tr><td>Gaming</td><td>779</td><td>1,122</td></tr></table>"""
    document = parse_document(html, "https://www.sec.gov/x.htm")
    table = next(iter(document.tables))
    spec = Spec.model_validate({"groups": [{"key": "ops", "label": "Operating Metrics", "kind": "metric", "kpis": [
        {"key": "client", "label": "Client", "unit": "count"}, {"key": "gaming", "label": "Gaming", "unit": "count"}]}]})
    located = ai.Located.model_validate({"period_end": "2026-06-30", "values": [
        {"kpi": "ops.client", "table": table, "row": 1, "col": 1}, {"kpi": "ops.gaming", "table": table, "row": 2, "col": 1}]})
    read, _ = read_values(document, spec, located, "USD")
    base = {"group_key": "kpi_ops", "fiscal_year": "2025", "fiscal_period": "Q2", "period_end": "2025-06-28", "method": "ai",
            "validation_status": "verified"}
    pipeline = _pipeline(FakeControl({}), [{**base, "kpi_key": "client", "value": 2499.0}, {**base, "kpi_key": "gaming", "value": 1122.0}])
    assert pipeline._year_ago_confirms(read, document, EXPECTED)
    pipeline = _pipeline(FakeControl({}), [{**base, "kpi_key": "client", "value": 2499.0}, {**base, "kpi_key": "gaming", "value": 999.0}])
    assert not pipeline._year_ago_confirms(read, document, EXPECTED)


def test_quarters_a_filer_mislabelled_are_held_with_the_mapping_later_comparatives_give():
    def row(year, period, end, key, value, prior=None, label=None):
        return {"group_key": "segments", "kpi_key": key, "kpi_label": label or key, "fiscal_year": year, "fiscal_period": period,
                "period_end": end, "method": "xbrl", "validation_status": "verified", "value": value, "source_accession": f"{year}{period}",
                "group_label": "Revenue by Segment", "group_kind": "revenue_breakdown", "locator": {"prior": prior}}
    # AMD's 2024 10-Qs: Data Center's figures tagged Client, Client's Gaming, Gaming's Data Center.
    tagged = {"Q1": ("2024-03-30", 2337, 922, 1368, 846), "Q2": ("2024-06-29", 2834, 648, 1492, 861),
              "Q3": ("2024-09-28", 3549, 462, 1881, 927)}
    history = []
    for period, (end, client, datacenter, gaming, embedded) in tagged.items():
        history += [row("2024", period, end, "client", client), row("2024", period, end, "datacenter", datacenter),
                    row("2024", period, end, "gaming", gaming), row("2024", period, end, "embedded", embedded)]
    history += [row("2024", "FY", "2024-12-28", k, v) for k, v in (("client", 7054), ("datacenter", 12579), ("gaming", 2595), ("embedded", 3557))]
    # The 2025 10-Qs restate Data Center and Embedded correctly (Client and Gaming are combined by then).
    later = {"Q1": ("2025-03-29", 2337, 846), "Q2": ("2025-06-28", 2834, 861), "Q3": ("2025-09-27", 3549, 927)}
    for period, (end, datacenter, embedded) in later.items():
        history += [row("2025", period, end, "datacenter", 1, prior=datacenter), row("2025", period, end, "embedded", 1, prior=embedded)]
    pipeline = _pipeline(FakeControl({}), history)
    for rows in pipeline._fix_mislabelled_quarters():
        pipeline.store.write(rows)
    # Equal figures under other members prove no relabelling: every row keeps its key and figure, the year is held so
    # swapped names are never served, and each moved row notes the key the comparatives give it.
    q1 = {k: v for (g, k, y, p), v in pipeline.values.items() if y == "2024" and p == "Q1"}
    assert {k: v["value"] for k, v in q1.items()} == {"client": 2337, "datacenter": 922, "gaming": 1368, "embedded": 846}
    assert {v["validation_status"] for k, v in q1.items()} == {"needs_review"}
    assert "may continue as datacenter (later filings' comparatives)" in q1["client"]["notes"]
    assert [n for n in q1["embedded"]["notes"] if n.startswith("may continue")] == []
    # Run again, nothing changes.
    assert list(pipeline._fix_mislabelled_quarters()) == []


def test_a_total_pointing_at_no_kpi_does_not_discard_the_list():
    spec = Spec.model_validate({"groups": [{"key": "product", "label": "Revenue by Product", "kind": "revenue_breakdown",
                                            "total_kpi": "total_revenues", "kpis": [
        {"key": "search", "label": "Search", "unit": "currency"}, {"key": "youtube", "label": "YouTube ads", "unit": "currency"}]}]})
    assert spec.groups[0].total_kpi is None and len(spec.groups[0].kpis) == 2


def test_parts_held_for_another_part_are_released_once_it_clears():
    base = {"group_key": "kpi_technology", "group_kind": "revenue_breakdown", "fiscal_year": "2024", "fiscal_period": "FY",
            "period_end": "2024-12-31", "method": "ai", "source_accession": "annual", "group_label": "x", "kpi_label": "x",
            "locator": {"total": 100.0, "whole_table": True}}
    rows = [{**base, "kpi_key": "nm3", "value": 18.0, "validation_status": "verified", "notes": ["the year's breakdown reconciles"]},
            {**base, "kpi_key": "nm5", "value": 82.0, "validation_status": "needs_review",
             "notes": ["another part of this breakdown needs review"]}]
    pipeline = _pipeline(FakeControl({}), rows)
    pipeline.store.write(pipeline._release_held_breakdowns())
    assert pipeline.values[("kpi_technology", "nm5", "2024", "FY")]["validation_status"] == "verified"


def test_the_year_ago_check_needs_every_value_and_a_column_of_the_same_length():
    html = """<table><tr><td></td><td>Three Months Ended June 30, 2026</td><td>Six Months Ended June 30, 2026</td>
      <td>Three Months Ended June 30, 2025</td></tr>
      <tr><td>Client</td><td>3,062</td><td>5,947</td><td>2,499</td></tr><tr><td>Gaming</td><td>779</td><td>1,499</td><td>1,122</td></tr>
      <tr><td>Embedded</td><td>977</td><td>1,850</td><td>824</td></tr></table>"""
    document = parse_document(html, "https://www.sec.gov/x.htm")
    table = next(iter(document.tables))
    spec = Spec.model_validate({"groups": [{"key": "ops", "label": "Operating Metrics", "kind": "metric", "kpis": [
        {"key": k, "label": k.title(), "unit": "count"} for k in ("client", "gaming", "embedded")]}]})
    def reading(col):
        located = ai.Located.model_validate({"period_end": "2026-06-30", "values": [
            {"kpi": f"ops.{k}", "table": table, "row": r, "col": col} for k, r in (("client", 1), ("gaming", 2), ("embedded", 3))]})
        return read_values(document, spec, located, "USD")[0]
    base = {"group_key": "kpi_ops", "fiscal_year": "2025", "fiscal_period": "Q2", "period_end": "2025-06-28", "method": "ai",
            "validation_status": "verified"}
    stored = [{**base, "kpi_key": "client", "value": 2499.0}, {**base, "kpi_key": "gaming", "value": 1122.0}]
    # Embedded has no stored year-ago figure and no place last quarter: not accounted for.
    assert not _pipeline(FakeControl({}), stored)._year_ago_confirms(reading(1), document, EXPECTED)
    stored.append({**base, "kpi_key": "embedded", "value": 824.0})
    assert _pipeline(FakeControl({}), stored)._year_ago_confirms(reading(1), document, EXPECTED)
    # The six-month column's row also holds last year's quarter, but in a column of another length.
    assert not _pipeline(FakeControl({}), stored)._year_ago_confirms(reading(2), document, EXPECTED)


def test_a_breakdown_of_one_segment_is_titled_for_it():
    base = {"fiscal_year": "2026", "fiscal_period": "Q2", "period_end": "2026-06-27", "kpi_label": "x",
            "group_kind": "revenue_breakdown", "source_accession": "a"}
    xbrl = [{**base, "group_key": "segments", "group_label": "Revenue by Segment", "kpi_key": "clientandgaming",
             "kpi_label": "Client and Gaming", "method": "xbrl", "value": 3841.0, "validation_status": "verified",
             "locator": {"total": 11563.0}}]
    ai_rows = [{**base, "group_key": "kpi_cg", "group_label": "Revenue by Product", "kpi_key": k, "method": "ai", "value": v,
                "validation_status": "verified", "locator": {"total": 3841.0}} for k, v in (("client", 3062.0), ("gaming", 779.0))]
    pipeline = _pipeline(FakeControl({}), xbrl + ai_rows)
    pipeline.store.write(pipeline._anchor_ai_breakdowns())
    assert pipeline.values[("kpi_cg", "client", "2026", "Q2")]["group_label"] == "Client and Gaming Revenue by Product"


def _flagged_fixture(html, flagged):
    """A pipeline holding this year's verified readings of a release table and last year's flagged values."""
    document = parse_document(html, "https://www.sec.gov/x.htm")
    table = next(iter(document.tables))
    common = {"group_key": "kpi_ops", "group_kind": "metric", "group_label": "Ops", "unit": "count", "method": "ai"}
    later = [{**common, "kpi_key": key, "kpi_label": key, "fiscal_year": "2026", "fiscal_period": "Q2", "period_end": "2026-06-30",
              "validation_status": "verified", "source_accession": "later", "value": value,
              "locator": {"table": table, "row": row, "col": 1}} for key, row, value in (("client", 1, 3062.0), ("gaming", 2, 779.0))]
    earlier = [{**common, "kpi_key": key, "kpi_label": key, "fiscal_year": "2025", "fiscal_period": "Q2", "period_end": "2025-06-28",
                "validation_status": "needs_review", "source_accession": "earlier", "value": value, "notes": ["changed 3x in a quarter"]}
               for key, value in flagged.items()]
    pipeline = _pipeline(FakeControl({}), later + earlier)
    pipeline._document = lambda ref: document
    pipeline.store.write(pipeline._prove_flagged([SimpleNamespace(accession="later")]))
    pipeline.store.write(pipeline._release_held_breakdowns())
    return {k: v for (g, k, y, p), v in pipeline.values.items() if y == "2025"}


def test_the_next_years_release_confirms_or_restates_a_flagged_value():
    html = """<table><tr><td></td><td>Three Months Ended June 30, 2026</td><td>Three Months Ended June 30, 2025</td></tr>
      <tr><td>Client</td><td>3,062</td><td>2,499</td></tr><tr><td>Gaming</td><td>779</td><td>1,122</td></tr></table>"""
    settled = _flagged_fixture(html, {"client": 2499.0, "gaming": 1100.0})
    assert settled["client"]["validation_status"] == "verified"
    assert settled["gaming"]["validation_status"] == "verified" and settled["gaming"]["value"] == 1122.0
    # A figure far from the flagged one is another column (a year beside a quarter), not a restatement.
    assert _flagged_fixture(html, {"client": 2499.0, "gaming": 500.0})["gaming"]["validation_status"] == "needs_review"


def test_a_restatement_is_read_only_from_the_later_releases_column_for_that_quarter():
    # Truist's 2025 Q3 total deposits were "restated" from a later supplement's 2Q26 column ($409,379M for $394,907M).
    html = """<table><tr><td>(Dollars in millions)</td><td>2Q26</td><td>1Q26</td></tr>
      <tr><td>Client</td><td>3,062</td><td>2,900</td></tr><tr><td>Gaming</td><td>779</td><td>760</td></tr></table>"""
    settled = _flagged_fixture(html, {"client": 2499.0, "gaming": 700.0})
    assert settled["gaming"]["validation_status"] == "needs_review" and settled["gaming"]["value"] == 700.0
    assert settled["gaming"]["notes"][-1] == "checked against later"
    named = html.replace("1Q26", "2Q25").replace("2,900", "2,499").replace(">760<", ">720<")
    settled = _flagged_fixture(named, {"client": 2499.0, "gaming": 700.0})
    assert settled["client"]["validation_status"] == "verified"
    assert settled["gaming"]["validation_status"] == "verified" and settled["gaming"]["value"] == 720.0


def test_a_flagged_value_no_column_of_the_next_years_release_shows_stays_held():
    html = """<table><tr><td></td><td>Three Months Ended June 30, 2026</td><td>Three Months Ended March 31, 2026</td>
      <td>Three Months Ended June 30, 2025</td></tr>
      <tr><td>Client</td><td>3,062</td><td>2,900</td><td>2,499</td></tr><tr><td>Gaming</td><td>779</td><td>700</td><td>1,122</td></tr></table>"""
    settled = _flagged_fixture(html, {"client": 2499.0, "gaming": 1000.0})
    assert settled["client"]["validation_status"] == "verified"
    # Its own filing decides: held for review with the later figures, never set aside on another filing's word.
    assert settled["gaming"]["validation_status"] == "needs_review"
    assert any(note.startswith("the next year's release gives") for note in settled["gaming"]["notes"])


def test_a_flagged_value_equal_to_an_official_figure_is_proven_only_when_precise():
    xbrl = {"group_key": "segments", "group_kind": "revenue_breakdown", "method": "xbrl", "validation_status": "verified",
            "fiscal_year": "2025", "fiscal_period": "Q2", "period_end": "2025-06-28", "locator": {}}
    ai_row = {"group_key": "kpi_product", "group_kind": "revenue_breakdown", "method": "ai", "validation_status": "needs_review",
              "fiscal_year": "2025", "fiscal_period": "Q2", "period_end": "2025-06-28", "unit": "currency",
              "notes": ["no total revenue to reconcile against"], "source_accession": "r"}
    pipeline = _pipeline(FakeControl({}), [
        {**xbrl, "kpi_key": "datacenter", "value": 3_859_000_000.0}, {**xbrl, "kpi_key": "round", "value": 60_000_000_000.0},
        {**ai_row, "kpi_key": "datacenter", "value": 3_859_000_000.0}, {**ai_row, "group_key": "kpi_other", "kpi_key": "round",
                                                                         "value": 60_000_000_000.0}])
    pipeline.store.write(pipeline._prove_flagged([]))
    pipeline.store.write(pipeline._release_held_breakdowns())
    assert pipeline.values[("kpi_product", "datacenter", "2025", "Q2")]["validation_status"] == "verified"
    assert pipeline.values[("kpi_other", "round", "2025", "Q2")]["validation_status"] == "needs_review"


def test_a_split_of_part_of_a_reported_line_is_proven_by_nearly_filling_it():
    # Adobe's Q4 FY2025 customer groups: $1.72 + $4.25 billion, "Total Customer Group subscription revenue" $5.96 billion,
    # of $5,989 million subscription revenue.
    xbrl = {"group_key": "products", "group_kind": "revenue_breakdown", "method": "xbrl", "validation_status": "verified",
            "fiscal_year": "2025", "fiscal_period": "Q4", "period_end": "2025-11-28", "locator": {}}
    group = {"group_key": "kpi_customer", "group_kind": "revenue_breakdown", "method": "ai", "validation_status": "needs_review",
             "fiscal_year": "2025", "fiscal_period": "Q4", "period_end": "2025-11-28", "unit": "currency",
             "source_accession": "r", "notes": ["total matches no figure the company reported in XBRL"],
             "locator": {"total": 5_960_000_000.0}}
    rows = [{**xbrl, "kpi_key": "subscription", "value": 5_989_000_000.0},
            {**group, "kpi_key": "business", "value": 1_720_000_000.0}, {**group, "kpi_key": "creative", "value": 4_250_000_000.0}]
    pipeline = _pipeline(FakeControl({}), rows)
    pipeline.store.write(pipeline._prove_flagged([]))
    pipeline.store.write(pipeline._release_held_breakdowns())
    assert pipeline.values[("kpi_customer", "business", "2025", "Q4")]["validation_status"] == "verified"
    exact = _pipeline(FakeControl({}), [rows[0], *({**row, "notes": ["the 10-Q's exact figure; the release gave $1.72 billion",
                                                                      *row["notes"]]} for row in rows[1:])])
    exact.store.write(exact._prove_flagged([]))
    exact.store.write(exact._release_held_breakdowns())
    assert exact.values[("kpi_customer", "creative", "2025", "Q4")]["validation_status"] == "verified"
    short = _pipeline(FakeControl({}), [rows[0], {**rows[1], "value": 1_500_000_000.0}, rows[2]])
    short.store.write(short._prove_flagged([]))
    short.store.write(short._release_held_breakdowns())
    assert short.values[("kpi_customer", "business", "2025", "Q4")]["validation_status"] == "needs_review"


def test_reports_reach_ten_years_while_releases_keep_the_runs_window():
    pipeline = SymbolPipeline(FakeControl({}), "NVDA", quarters=20, force=False, today=date(2026, 10, 2),
                              log=lambda *_: None, report_quarters=40)
    assert pipeline.since.year == 2021 and pipeline.reports_since.year == 2016
    assert SymbolPipeline(FakeControl({}), "NVDA", quarters=6, force=False, today=date(2026, 10, 2),
                          log=lambda *_: None).reports_since == date(2026, 10, 2) - __import__("datetime").timedelta(days=92 * 6 + 120)


def test_an_early_custom_axis_notes_the_standard_group_it_may_have_become():
    def row(group, key, year, period, end, value):
        return {"group_key": group, "kpi_key": key, "kpi_label": key, "fiscal_year": year, "fiscal_period": period,
                "period_end": end, "method": "xbrl", "validation_status": "verified", "value": value,
                "group_label": "Revenue by Product" if group == "products" else "Revenue by Major Market",
                "group_kind": "revenue_breakdown", "group_order": 1, "locator": {}}
    old = [row("x_revenuebymajormarket", key, "2018", "Q1", "2017-04-30", value)
           for key, value in (("gaming", 1027.0), ("datacenter", 409.0), ("automotive", 140.0))]
    new = [row("products", key, "2019", "Q1", "2018-04-29", value)
           for key, value in (("gaming", 1723.0), ("datacenter", 701.0), ("automotive", 145.0), ("oemandip", 387.0))]
    pipeline = _pipeline(FakeControl({}), old + new)
    pipeline.store.write(pipeline._join_custom_axes())
    # Shared keys are no proof that the axis kept its scope: both groups keep their rows, the axis notes the link.
    assert not any(g == "products" and y == "2018" for (g, k, y, p) in pipeline.values)
    axis = [v for (g, *_), v in pipeline.values.items() if g == "x_revenuebymajormarket"]
    assert {v["validation_status"] for v in axis} == {"verified"}
    assert all(any(n.startswith("may continue as products (") for n in v["notes"]) for v in axis)
    assert pipeline._join_custom_axes() == []


def test_a_report_read_by_an_older_xbrl_reader_is_read_again():
    from kpi_extractor.steps.shared import _XBRL_READER
    pipeline = _pipeline(FakeControl({}))
    ref = SimpleNamespace(accession="a", role="periodic_report")
    pipeline.filings = {"a": {"status": "processed", "attempts": 1, "notes": []}}
    assert pipeline._pending(ref)
    pipeline.filings = {"a": {"status": "processed", "attempts": 1, "notes": [_XBRL_READER]}}
    assert not pipeline._pending(ref)
    pipeline.filings = {"a": {"status": "processed", "attempts": 1, "notes": []}}
    assert not pipeline._pending(SimpleNamespace(accession="a", role="earnings_release"))


def test_a_part_equal_to_xbrl_is_not_proven_in_a_breakdown_that_misses_its_total():
    xbrl = {"group_key": "segments", "group_kind": "revenue_breakdown", "method": "xbrl", "validation_status": "verified",
            "fiscal_year": "2025", "fiscal_period": "Q4", "period_end": "2025-12-31", "locator": {}}
    part = {"group_key": "kpi_segment", "group_kind": "revenue_breakdown", "method": "ai", "fiscal_year": "2025",
            "fiscal_period": "Q4", "period_end": "2025-12-31", "unit": "currency", "source_accession": "r",
            "locator": {"total": 113_215_000_000.0}}
    pipeline = _pipeline(FakeControl({}), [
        {**xbrl, "kpi_key": "uhc", "value": 87_113_000_000.0}, {**xbrl, "kpi_key": "optumrx", "value": 41_456_000_000.0},
        {**part, "kpi_key": "uhc", "value": 87_113_000_000.0, "validation_status": "needs_review", "notes": ["parts differ"]},
        {**part, "kpi_key": "optumrx", "value": 41_456_000_000.0, "validation_status": "verified",
         "notes": ["equals a figure reported in XBRL"]}])
    pipeline.store.write(pipeline._prove_flagged([]))
    pipeline.store.write(pipeline._release_held_breakdowns())
    assert pipeline.values[("kpi_segment", "uhc", "2025", "Q4")]["validation_status"] == "needs_review"
    assert pipeline.values[("kpi_segment", "optumrx", "2025", "Q4")]["validation_status"] == "needs_review"


def test_a_renamed_release_line_is_noted_not_joined_by_the_year_ago_cell():
    html = """<table><tr><td></td><td>Three Months Ended December 31, 2023</td><td>Three Months Ended December 31, 2022</td></tr>
      <tr><td>Google subscriptions, platforms, and devices</td><td>10,794</td><td>8,796</td></tr>
      <tr><td>Google Cloud</td><td>9,192</td><td>7,315</td></tr></table>"""
    document = parse_document(html, "https://www.sec.gov/x.htm")
    table = next(iter(document.tables))
    def row(key, year, period, end, value, accession="old", locator=None):
        return {"group_key": "kpi_product", "group_kind": "revenue_breakdown", "group_label": "Revenue by Product",
                "kpi_key": key, "kpi_label": key, "fiscal_year": year, "fiscal_period": period, "period_end": end,
                "method": "ai", "validation_status": "verified", "value": value, "source_accession": accession,
                "locator": locator or {}, "unit": "currency"}
    rows = [row("googleother", "2022", "Q4", "2022-12-31", 8_796.0), row("googleother", "2023", "Q3", "2023-09-30", 8_005.0),
            row("cloud", "2022", "Q4", "2022-12-31", 7_315.0), row("cloud", "2023", "Q4", "2023-12-31", 9_192.0, "new"),
            row("subscriptions", "2023", "Q4", "2023-12-31", 10_794.0, "new", {"table": table, "row": 1, "col": 1})]
    pipeline = _pipeline(FakeControl({}), rows)
    pipeline._document = lambda ref: document
    pipeline.store.write(pipeline._unify_release_series([SimpleNamespace(accession="new")]))
    renamed = {(y, p) for (g, k, y, p), v in pipeline.values.items() if k == "subscriptions" and v["validation_status"] == "verified"}
    assert renamed == {("2023", "Q4")}
    old = [v for (g, k, y, p), v in pipeline.values.items() if k == "googleother"]
    assert [v["validation_status"] for v in old] == ["verified", "verified"]
    assert all("may continue as subscriptions (the release's year-ago cell equals its figure)" in v["notes"] for v in old)


def test_a_quarter_on_an_older_layout_keeps_its_rows_and_an_empty_one_takes_the_restatement():
    def row(key, year, period, end, value, prior=None, total=None, accession="a"):
        return {"group_key": "products", "group_kind": "revenue_breakdown", "group_label": "Revenue by Product", "kpi_key": key,
                "kpi_label": key, "fiscal_year": year, "fiscal_period": period, "period_end": end, "method": "xbrl",
                "validation_status": "verified", "value": value, "source_accession": accession,
                "locator": {"total": total, **({"prior": prior} if prior is not None else {})}}
    values = [row("search", "2019", "FY", "2019-12-31", 98.0, total=120.0), row("youtube", "2019", "FY", "2019-12-31", 22.0, total=120.0),
              row("properties", "2019", "Q2", "2019-06-30", 30.0, total=30.0),  # Search and YouTube together
              row("search", "2020", "Q2", "2020-06-30", 26.0, prior=24.5, total=32.0, accession="b"),
              row("youtube", "2020", "Q2", "2020-06-30", 6.0, prior=5.5, total=32.0, accession="b")]
    pipeline = _pipeline(FakeControl({}), values)
    pipeline.store.write(pipeline._adopt_restated_quarters())
    # A restatement that adds up is no proof that Google properties is Search and YouTube: the quarter keeps its row.
    q2 = {k: v for (g, k, y, p), v in pipeline.values.items() if y == "2019" and p == "Q2"}
    assert {k: (v["value"], v["validation_status"]) for k, v in q2.items()} == {"properties": (30.0, "verified")}
    assert any(n.startswith("may continue as the following year's restated layout") for n in q2["properties"]["notes"])
    # A quarter with no rows of its own takes the restated figures, which replace nothing (its revenue from the
    # restating report).
    empty = _pipeline(FakeControl({}), [{**v, "locator": {**v["locator"], "prior_total": 30.0}} if v["fiscal_year"] == "2020" else v
                                        for v in values if v["kpi_key"] != "properties"])
    empty.store.write(empty._adopt_restated_quarters())
    q2 = {k: v["value"] for (g, k, y, p), v in empty.values.items() if y == "2019" and p == "Q2" and v["validation_status"] == "verified"}
    assert q2 == {"search": 24.5, "youtube": 5.5}


def test_a_business_added_the_following_year_does_not_block_the_restatement():
    def row(key, year, period, end, value, prior=None, total=None, accession="a"):
        return {"group_key": "products", "group_kind": "revenue_breakdown", "group_label": "Revenue by Product", "kpi_key": key,
                "kpi_label": key, "fiscal_year": year, "fiscal_period": period, "period_end": end, "method": "xbrl",
                "validation_status": "verified", "value": value, "source_accession": accession,
                "locator": {"total": total, **({"prior": prior} if prior is not None else {})}}
    # Amazon's 2016 10-Q split media from merchandise; its Q3 2017 10-Q restates Q3 2016 by store type, with physical
    # stores (Whole Foods, bought in August 2017) at nothing a year earlier.
    values = [row("online", "2016", "FY", "2016-12-31", 91.0, total=136.0), row("aws", "2016", "FY", "2016-12-31", 45.0, total=136.0),
              row("media", "2016", "Q3", "2016-09-30", 6.0, total=32.0), row("merchandise", "2016", "Q3", "2016-09-30", 26.0, total=32.0),
              row("online", "2017", "Q3", "2017-09-30", 26.0, prior=29.0, total=44.0, accession="b"),
              row("aws", "2017", "Q3", "2017-09-30", 5.0, prior=3.0, total=44.0, accession="b"),
              row("physical", "2017", "Q3", "2017-09-30", 13.0, prior=0.0, total=44.0, accession="b")]
    pipeline = _pipeline(FakeControl({}), values)
    pipeline.store.write(pipeline._adopt_restated_quarters())
    q3 = {k: v["value"] for (g, k, y, p), v in pipeline.values.items() if y == "2016" and p == "Q3" and v["validation_status"] == "verified"}
    assert q3 == {"media": 6.0, "merchandise": 26.0}  # kept: only noted
    empty = _pipeline(FakeControl({}), [{**v, "locator": {**v["locator"], "prior_total": 32.0}} if v["fiscal_year"] == "2017" else v
                                        for v in values if v["kpi_key"] not in ("media", "merchandise")])
    empty.store.write(empty._adopt_restated_quarters())
    q3 = {k: v["value"] for (g, k, y, p), v in empty.values.items() if y == "2016" and p == "Q3" and v["validation_status"] == "verified"}
    assert q3 == {"online": 29.0, "aws": 3.0}


def test_a_quarter_finer_than_its_year_keeps_its_own_rows():
    def row(key, year, period, end, value, prior=None, total=None, accession="a"):
        return {"group_key": "geography", "group_kind": "revenue_breakdown", "group_label": "Revenue by Geography", "kpi_key": key,
                "kpi_label": key, "fiscal_year": year, "fiscal_period": period, "period_end": end, "method": "xbrl",
                "validation_status": "verified", "value": value, "source_accession": accession,
                "locator": {"total": total, **({"prior": prior} if prior is not None else {})}}
    values = [row("us", "2026", "FY", "2026-01-25", 60.0, total=100.0), row("other", "2026", "FY", "2026-01-25", 40.0, total=100.0),
              row("us", "2026", "Q1", "2025-04-27", 15.0, total=25.0), row("singapore", "2026", "Q1", "2025-04-27", 4.0, total=25.0),
              row("other", "2026", "Q1", "2025-04-27", 6.0, total=25.0),
              row("us", "2027", "Q1", "2026-04-26", 20.0, prior=15.0, total=30.0, accession="b"),
              row("other", "2027", "Q1", "2026-04-26", 10.0, prior=10.0, total=30.0, accession="b")]
    pipeline = _pipeline(FakeControl({}), values)
    pipeline.store.write(pipeline._adopt_restated_quarters())
    assert pipeline.values[("geography", "singapore", "2026", "Q1")]["validation_status"] == "verified"


def test_an_overlong_kpi_key_is_repaired_instead_of_discarding_the_list():
    from kpi_extractor.ai import KpiSpec
    assert KpiSpec(key="global_corporate_banking_global_investment_banking", label="x", unit="currency").key == \
        "global_corporate_banking_global_investment_banki"
    assert KpiSpec(key="3nm Share", label="x", unit="percent").key == "k_3nm_share"


def test_a_group_confirmed_on_its_own_stands_and_the_second_reading_reads_only_the_rest():
    html = RELEASE + "<p>Employees at quarter end: 76,000.</p>"
    document = parse_document(html, "https://www.sec.gov/x.htm")
    spec = Spec.model_validate({"groups": [SPEC.groups[0].model_dump(), {"key": "ops", "label": "Operating", "kind": "metric",
                                "kpis": [{"key": "headcount", "label": "Employees", "unit": "count"}]}]})
    block = next(key for key, item in document.blocks.items() if "Employees" in item.text)
    headcount = {"kpi": "ops.headcount", "block": block, "quote": "Employees at quarter end: 76,000", "value_text": "76,000"}
    flash = {**_answer(document), "values": _answer(document)["values"] + [headcount]}
    control = FakeControl({("locate", "flash"): flash,
                           ("locate", "reasoning"): {"period_end": "2026-06-30", "values": [headcount]}})
    history = _history(document, _answer(document))  # the mix was found here last quarter; headcount is new
    read, _, _ = _pipeline(control, history)._read(lambda subset=None: "prompt", document, spec, EXPECTED)
    assert {item.kpi.key for item in read} == {"n3", "n5", "other", "headcount"}
    assert ("locate", "reasoning") in control.calls and ("review", "reasoning") not in control.calls


def test_code_finds_the_sections_naming_every_kpi():
    html = """<table><tr><td>Data Center</td><td>4,100</td></tr><tr><td>Gaming</td><td>2,900</td></tr></table>
      <table><tr><td>Total assets</td><td>99,000</td></tr></table>"""
    document = parse_document(html, "https://www.sec.gov/x.htm")
    spec = Spec.model_validate({"groups": [{"key": "segments", "label": "Revenue by Segment", "kind": "revenue_breakdown", "kpis": [
        {"key": "datacenter", "label": "Data Center", "unit": "currency"}, {"key": "gaming", "label": "Gaming", "unit": "currency"}]}]})
    pipeline = _pipeline(FakeControl({}))
    assert pipeline._sections_with_every_kpi(document, spec) == {next(iter(document.tables))}
    missing = Spec.model_validate({"groups": [{"key": "ops", "label": "Ops", "kind": "metric", "kpis": [
        {"key": "dap", "label": "Daily Active People", "unit": "count"}]}]})
    assert pipeline._sections_with_every_kpi(document, missing) is None


def test_a_group_that_never_verifies_is_not_read_again():
    spec = Spec.model_validate({"groups": [SPEC.groups[0].model_dump(), {"key": "lines", "label": "Revenue lines", "kind": "metric",
                                "kpis": [{"key": "nii", "label": "Net interest income", "unit": "currency"}]}]})
    rows = [{"group_key": "kpi_lines", "kpi_key": "nii", "fiscal_year": str(2020 + q // 4), "fiscal_period": f"Q{q % 4 + 1}",
             "period_end": f"{2020 + q // 4}-0{q % 4 * 3 + 3}-28", "method": "ai", "validation_status": "needs_review", "value": 1.0}
            for q in range(8)]
    assert [g.key for g in _pipeline(FakeControl({}), rows)._readable(spec).groups] == ["technology"]
    assert [g.key for g in _pipeline(FakeControl({}), rows[:7])._readable(spec).groups] == ["technology", "lines"]


def test_an_older_quarter_read_after_newer_ones_is_compared_with_the_nearest_reading():
    def row(end, value):
        return {"group_key": "kpi_ops", "kpi_key": "users", "fiscal_year": end[:4], "fiscal_period": "Q2", "period_end": end,
                "method": "ai", "validation_status": "verified", "value": value, "source_url": "https://www.sec.gov/x.htm",
                "locator": {"row_label": "Users"}}
    pipeline = _pipeline(FakeControl({}), [row("2026-06-30", 10.0), row("2025-12-31", 9.0)])
    history = pipeline._ai_history(date(2025, 9, 30), "x.htm")
    assert history["ops.users"]["period_end"] == "2025-12-31"  # nothing before: the nearest later quarter
    assert pipeline._ai_history(date(2026, 3, 31), "x.htm")["ops.users"]["period_end"] == "2025-12-31"


def test_quarters_read_side_by_side_are_checked_against_each_other_in_date_order():
    def row(end, value, period):
        return {"group_key": "kpi_ops", "group_kind": "metric", "kpi_key": "users", "unit": "count", "fiscal_year": end[:4],
                "fiscal_period": period, "period_end": end, "method": "ai", "validation_status": "verified", "value": value,
                "notes": []}
    # A repeat of the quarter before's significant figure is held (the tell of its column); a jump is not (owner's rule).
    values = [row("2026-03-31", 100.0, "Q1"), row("2026-06-30", 900.0, "Q2"),
              {**row("2026-03-31", 12_345e6, "Q1"), "kpi_key": "fees", "unit": "currency"},
              {**row("2026-06-30", 12_345e6, "Q2"), "kpi_key": "fees", "unit": "currency"},
              {**row("2026-09-30", 12_345e6, "Q3"), "kpi_key": "fees", "unit": "currency"}]
    pipeline = _pipeline(FakeControl({}), values)
    pipeline.store.write(pipeline._check_read_series({("kpi_ops", "users", "2026", "Q2"), ("kpi_ops", "fees", "2026", "Q2")}))
    assert pipeline.values[("kpi_ops", "users", "2026", "Q2")]["validation_status"] == "verified"
    assert pipeline.values[("kpi_ops", "fees", "2026", "Q2")]["validation_status"] == "needs_review"
    assert pipeline.values[("kpi_ops", "fees", "2026", "Q3")]["validation_status"] == "verified"  # not read now


def test_a_kpi_list_is_kept_to_the_cap_by_trimming_metrics_first():
    from kpi_extractor.ai import MAX_LISTED_KPIS, normalize_spec
    def breakdown(key):
        return {"key": key, "label": key, "kind": "revenue_breakdown",
                "kpis": [{"key": f"{key}{i}", "label": f"{key} {i}", "unit": "currency"} for i in range(20)]}
    metrics = {"key": "operating", "label": "Operating Metrics", "kind": "metric",
               "kpis": [{"key": f"m{i}", "label": f"M{i}", "unit": "count"} for i in range(24)]}
    spec = normalize_spec(Spec.model_validate({"groups": [breakdown("segments"), breakdown("products"), metrics]}))
    assert sum(len(g.kpis) for g in spec.groups) == MAX_LISTED_KPIS
    assert [len(g.kpis) for g in spec.groups[:2]] == [20, 20]  # breakdowns, checked by their sums, are kept whole


def test_the_cap_never_drops_a_breakdown():
    from kpi_extractor.ai import normalize_spec
    def breakdown(key, n):
        return {"key": key, "label": key, "kind": "revenue_breakdown",
                "kpis": [{"key": f"{key}{i}", "label": f"{key}{i}", "unit": "currency"} for i in range(n)]}
    metrics = {"key": "operating", "label": "Operating Metrics", "kind": "metric",
               "kpis": [{"key": f"m{i}", "label": f"M{i}", "unit": "count"} for i in range(8)]}
    spec = normalize_spec(Spec.model_validate({"groups": [breakdown("nodes", 12), breakdown("platforms", 7), metrics,
                                                          breakdown("geography", 5)]}))
    assert [g.key for g in spec.groups] == ["nodes", "platforms", "operating", "geography"]
    assert len(spec.groups[2].kpis) == 8  # fewer than the kept minimum: none trimmed


def test_a_list_the_owner_edited_is_never_capped():
    # Apollo v8 and KKR v2: the owner's eleventh metric in a group of a list over 24 lines was dropped by the cap
    # minutes after the edit. An owner's list keeps every line and every group; only a one-part breakdown still
    # becomes metrics.
    from kpi_extractor.ai import MAX_GROUPS, normalize_spec
    def group(key, n, kind="metric"):
        return {"key": key, "label": key, "kind": kind,
                "kpis": [{"key": f"{key}{i}", "label": f"{key} {i}", "unit": "count" if kind == "metric" else "currency"}
                         for i in range(n)]}
    owner = Spec.model_validate({"groups": [group("flows", 23), *(group(f"g{i}", 4) for i in range(MAX_GROUPS - 2)),
                                            group("lone", 1, "revenue_breakdown")]})
    lines = sum(len(g.kpis) for g in owner.groups)
    kept = normalize_spec(owner, cap=False)
    assert sum(len(g.kpis) for g in kept.groups) == lines and len(kept.groups) == len(owner.groups)
    assert next(g for g in kept.groups if g.key == "lone").kind == "metric"  # kept in place, read as a metric
    capped = normalize_spec(owner)
    assert sum(len(g.kpis) for g in capped.groups) < lines
    pipeline = _pipeline(FakeControl({}), [])
    stored = []
    pipeline._store_spec = lambda spec, names, version, accession: stored.append(version)
    spec, version, _ = pipeline._spec({"groups": [g.model_dump() for g in owner.groups if g.key != "lone"], "version": 8,
                                       "owner_edited_at": "2026-11-06T04:23:09Z"}, [])
    assert version == 8 and not stored and sum(len(g.kpis) for g in spec.groups) == lines - 1
    # The audit's additions to an owner's list are not capped either.
    answer = ai.Maintenance.model_validate({"add_kpis": {"flows": [{"key": "pga", "label": "Pension Group Annuities Inflows",
                                                                    "unit": "currency"}]}})
    added = apply_maintenance(spec, answer, cap=False)
    assert any(k.key == "pga" for g in added.groups for k in g.kpis) and len(added.groups) == len(spec.groups)


def test_a_jump_alone_never_settles_a_dispute():
    from kpi_extractor.readers.extract import ReadValue
    spec = Spec.model_validate({"groups": [{"key": "ops", "label": "Ops", "kind": "metric",
                                            "kpis": [{"key": "users", "label": "Users", "unit": "count"}]}]})
    group, kpi = spec.groups[0], spec.groups[0].kpis[0]
    pipeline = _pipeline(FakeControl({}), [{"group_key": "kpi_ops", "kpi_key": "users", "fiscal_year": "2026", "fiscal_period": "Q1",
                                            "period_end": "2026-03-31", "method": "ai", "validation_status": "verified", "value": 100.0}])
    disputed = {"ops.users": (ReadValue(group, kpi, 450.0, None, {}, []), ReadValue(group, kpi, 100.0, None, {}, []))}
    agreed: list = []
    pipeline._settle_by_checks(agreed, disputed, date(2026, 6, 30))
    assert agreed == [] and "ops.users" in disputed  # the real move goes to the review, not to last quarter's figure


def test_a_breakdown_reading_that_repeats_an_earlier_period_loses():
    from kpi_extractor.readers.extract import ReadValue
    spec = Spec.model_validate({"groups": [{"key": "seg", "label": "Revenue by Segment", "kind": "revenue_breakdown", "total_kpi": "total",
                                            "kpis": [{"key": "a", "label": "A", "unit": "currency"}, {"key": "b", "label": "B", "unit": "currency"},
                                                     {"key": "total", "label": "Total", "unit": "currency"}]}]})
    group = spec.groups[0]
    a, b, total = group.kpis
    earlier = [{"group_key": "kpi_seg", "kpi_key": "a", "fiscal_year": "2026", "fiscal_period": "Q1", "period_end": "2026-03-31",
                "method": "ai", "validation_status": "verified", "value": 60.0}]
    pipeline = _pipeline(FakeControl({}), earlier)
    agreed = [ReadValue(group, b, 40.0, None, {}, []), ReadValue(group, total, 100.0, None, {}, [], is_total=True)]
    disputed = {"seg.a": (ReadValue(group, a, 60.0, None, {}, []), ReadValue(group, a, 55.0, None, {}, []))}
    pipeline._settle_by_checks(agreed, disputed, date(2026, 6, 30))
    # One adds up only by repeating last quarter's 60, the other does not add up: neither is sound, Pro reviews.
    assert "seg.a" in disputed and agreed[-1].kpi.key != "a"


def test_a_release_an_older_reader_left_incomplete_is_read_again():
    from kpi_extractor.steps.shared import _NOT_REPORTED
    from kpi_extractor.steps.release_flow import _RELEASE_READER, release_reread_due

    incomplete = {"status": "processed", "notes": ["read by AI", "release reader 0", f"{_NOT_REPORTED}revenue_by_product.net_system_sales"]}
    assert release_reread_due(incomplete) is True
    # Read by the current reader, complete, never stamped (read before stamping began) or not finished: left alone.
    assert release_reread_due({**incomplete, "notes": ["read by AI", _RELEASE_READER, incomplete["notes"][2]]}) is False
    assert release_reread_due({**incomplete, "notes": ["read by AI", "release reader 1", incomplete["notes"][2]]}) is False
    assert release_reread_due({**incomplete, "notes": ["read by AI", "release reader 0"]}) is False
    assert release_reread_due({**incomplete, "notes": ["read by AI", incomplete["notes"][2]]}) is False
    assert release_reread_due({**incomplete, "status": "skipped"}) is False
    assert release_reread_due(None) is False


def test_release_statements_go_to_the_newest_release_presenting_each_quarter():
    from datetime import date as day

    from kpi_extractor.documents.document import Document, TextBlock
    from kpi_extractor.sources.sec import FilingRef
    from test_release_statements import BALANCE

    class Recorder(FakeControl):
        def call(self, operation, **payload):
            self.calls.append((operation, payload))
            return {}

    def release(accession: str, filed: day, period_end: day, text: str) -> tuple[FilingRef, Document]:
        document = Document("https://www.sec.gov/x.htm")
        document.blocks["P0"] = TextBlock("P0", text)
        document.order.append("P0")
        return FilingRef(accession, "6-K", filed, "earnings_release", "https://www.sec.gov/x.htm", period_end), document

    # The newer release presents Jun 2025 to Jun 2026; the older one's five quarters end a quarter earlier.
    older_text = (BALANCE.replace("Jun 29, Sep 28, Dec 31, Mar 29, Jun 28,", "Mar 30, Jun 29, Sep 28, Dec 31, Mar 29,")
                  .replace("2025 2025 2025 2026 2026", "2025 2025 2025 2025 2026"))
    newer, newer_document = release("new", day(2026, 7, 15), day(2026, 6, 28), BALANCE)
    older, older_document = release("old", day(2026, 4, 15), day(2026, 3, 29), older_text)
    control = Recorder({})
    pipeline = _pipeline(control)
    pipeline.offset = 0
    pipeline._statement_owners = {}
    pipeline._document = lambda ref: newer_document if ref.accession == "new" else older_document
    annual = FilingRef("annual", "20-F", day(2026, 2, 25), "periodic_report", "https://www.sec.gov/y.htm")
    pipeline._store_release_statements([annual], [older, newer])
    stored = {payload["accession"]: sorted({line["period_end"] for line in payload["lines"]})
              for operation, payload in control.calls if operation == "store_statements"}
    # Balance sheets carry no income statement, so the older release is opened too; it keeps only the quarter the
    # newer one does not present.
    assert stored == {"new": ["2025-06-29", "2025-09-28", "2025-12-31", "2026-03-29", "2026-06-28"], "old": ["2025-03-30"]}
    # A filer with 10-Qs has its quarters in XBRL: its releases are never read for statements.
    control.calls.clear()
    quarterly = FilingRef("q", "10-Q", day(2026, 5, 1), "periodic_report", "https://www.sec.gov/z.htm")
    pipeline._statement_owners = {}
    pipeline._store_release_statements([annual, quarterly], [older, newer])
    assert control.calls == []


def test_chart_slides_become_revenue_breakdowns_and_unit_metrics_checked_against_the_quarter():
    from datetime import date as day

    from kpi_extractor.steps import chart_slides as module
    from kpi_extractor.readers.charts import Word
    from kpi_extractor.sources.sec import FilingRef
    from test_charts import SLIDE

    class Recorder(FakeControl):
        def call(self, operation, **payload):
            self.calls.append((operation, payload))
            return {}

    def stored(kpi_label, fiscal_period, period_end, value, unit="currency", group="kpi_revenue_by_product"):
        return {"group_key": group, "kpi_key": kpi_label.lower().replace(" ", "_"), "kpi_label": kpi_label, "fiscal_year": "2026",
                "fiscal_period": fiscal_period, "period_end": period_end, "unit": unit, "value": value, "currency": "EUR",
                "method": "ai", "validation_status": "verified", "group_label": "x", "source_url": "https://www.sec.gov/x.htm"}

    exhibit = SimpleNamespace(url="https://www.sec.gov/Archives/edgar/data/1/2/deck.htm")
    html = ('<IMG src="deck008.jpg" title="slide8"> <DIV><FONT size="1">Page 8 Net system sales breakdown (quarterly)</FONT></DIV>')
    q2 = FilingRef("q2", "6-K", day(2026, 7, 15), "earnings_release", exhibit.url, day(2026, 6, 28), exhibits=[exhibit])
    q1 = FilingRef("q1", "6-K", day(2026, 4, 15), "earnings_release", exhibit.url, day(2026, 3, 29), exhibits=[])
    control = Recorder({})
    pipeline = _pipeline(control, [
        stored("Net system sales", "Q2", "2026-06-28", 6_564_800_000),
        stored("Net system sales", "Q1", "2026-03-29", 6_279_400_000),
        # Q2's reported units (new and used) are 91, as the bars add up to; Q1's are not known.
        stored("New Lithography Systems Sold", "Q2", "2026-06-28", 85, unit="count", group="kpi_operating"),
        stored("Used Lithography Systems Sold", "Q2", "2026-06-28", 6, unit="count", group="kpi_operating"),
    ])
    pipeline.offset = 0
    pipeline._exhibit = lambda _exhibit: SimpleNamespace(result=lambda: html)
    fetched: list[str] = []
    original = (module._fetch_image, module.ocr_words)
    module._fetch_image = lambda link: fetched.append(link) or b""
    module.ocr_words = lambda _image, *_region: [Word(*word) for word in SLIDE]
    try:
        for rows in pipeline._read_chart_breakdowns([q1, q2]):
            pipeline.store.write(rows)
        pipeline.store.write(pipeline._bare_shares())
        values = [value for operation, payload in control.calls if operation == "store" for value in payload["values"]]
        # The Q2 slide gives its own quarter and, since the Q1 release had no slide, the quarter before.
        assert {(value["fiscal_period"], value["period_end"]) for value in values} == {("Q2", "2026-06-28"), ("Q1", "2026-03-29")}
        euv = next(value for value in values if value["kpi_label"] == "EUV" and value["fiscal_period"] == "Q2")
        # A pie is a revenue breakdown: 57% of the quarter's net system sales, in its currency.
        assert (euv["group_key"], euv["group_label"], euv["group_kind"], euv["unit"], euv["currency"], euv["method"], euv["kpi_order"]) == (
            "kpi_net_system_sales_by_technology", "Net system sales by technology", "revenue_breakdown", "currency", "EUR", "chart", 0)
        assert euv["value"] == round(6_564_800_000 * 0.57, 2) and euv["locator"]["share"] == 57
        technology = [value for value in values if value["group_key"] == euv["group_key"] and value["fiscal_period"] == "Q2"]
        assert abs(sum(value["value"] for value in technology) - 6_564_800_000) < 1
        korea = next(value for value in values if value["kpi_label"] == "South Korea" and value["fiscal_period"] == "Q1")
        assert korea["group_label"] == "Net system sales by region" and korea["value"] == round(6_279_400_000 * 0.45, 2)
        # Units by technology are operating metrics.
        units = {value["kpi_label"]: value["value"] for value in values
                 if value["group_key"] == "kpi_lithography_units_sold" and value["fiscal_period"] == "Q2"}
        assert units == {"EUV units sold": 16, "ArFi units sold": 23, "ArF Dry units sold": 8, "KrF units sold": 35, "I-line units sold": 9}
        assert {value["group_kind"] for value in values if value["group_key"] == "kpi_lithography_units_sold"} == {"metric"}
        assert fetched == ["https://www.sec.gov/Archives/edgar/data/1/2/deck008.jpg"]
        # Stored quarters are not read again.
        control.calls.clear()
        for rows in pipeline._read_chart_breakdowns([q1, q2]):
            pipeline.store.write(rows)
        pipeline.store.write(pipeline._bare_shares())
        assert control.calls == [] and len(fetched) == 1
    finally:
        module._fetch_image, module.ocr_words = original


def test_units_that_do_not_add_up_to_the_quarter_are_left_out_and_one_unread_bar_is_filled():
    from datetime import date as day

    from kpi_extractor.readers.charts import ChartUnits
    from kpi_extractor.sources.sec import FilingRef

    def reported(label, value):
        return {"group_key": "kpi_operating", "kpi_key": label.lower().replace(" ", "_"), "kpi_label": label, "fiscal_year": "2025",
                "fiscal_period": "Q3", "period_end": "2025-09-28", "unit": "count", "value": value, "method": "ai",
                "validation_status": "verified", "group_label": "Operating Metrics"}

    pipeline = _pipeline(FakeControl({}), [reported("New Lithography Systems Sold", 66), reported("Used Lithography Systems Sold", 6)])
    ref = FilingRef("q3", "6-K", day(2025, 10, 15), "earnings_release", "https://www.sec.gov/x.htm", day(2025, 9, 28))
    read = {"EUV": 9, "ArFi": 38, "KrF": 11, "I-line": 10}
    # The picture gave no count for the sliver of a bar: it is the quarter's 72 units less the other four.
    link = "https://www.sec.gov/s.jpg"
    pipeline._document = lambda _ref: (_ for _ in ()).throw(ValueError("no statements exhibit"))
    filled = pipeline._unit_records(ChartUnits("2025", "Q3", read, "ArF Dry", frozenset(read)), ref, day(2025, 9, 28), link)
    assert {record["kpi_label"]: record["value"] for record in filled}["ArF Dry units sold"] == 4
    assert "72 units less the other technologies" in next(r for r in filled if r["kpi_label"] == "ArF Dry units sold")["notes"][0]
    # Every bar read, but a count misread: the bars no longer add up to the reported units.
    wrong = pipeline._unit_records(ChartUnits("2025", "Q3", {**read, "ArF Dry": 9}), ref, day(2025, 9, 28), link)
    assert wrong == []
    # A fill would take whatever the total leaves, hiding a misread among the bars that were read (an 8 taken for a
    # 0): so it is made only when two readings agree on each of them.
    once = pipeline._unit_records(ChartUnits("2025", "Q3", read, "ArF Dry", frozenset({"ArFi", "KrF", "I-line"})), ref, day(2025, 9, 28), link)
    assert once == []


def test_a_pie_a_point_off_100_is_stored_only_once_a_second_slide_shows_the_same():
    from datetime import date as day

    from kpi_extractor.steps import chart_slides as module
    from kpi_extractor.readers.charts import Word
    from kpi_extractor.sources.sec import FilingRef
    from test_charts import SLIDE

    class Recorder(FakeControl):
        def call(self, operation, **payload):
            self.calls.append((operation, payload))
            return {}

    def stored(fiscal_period, period_end, value):
        return {"group_key": "kpi_revenue_by_product", "kpi_key": "net_system_sales", "kpi_label": "Net system sales",
                "fiscal_year": "2026", "fiscal_period": fiscal_period, "period_end": period_end, "unit": "currency", "value": value,
                "currency": "EUR", "method": "ai", "validation_status": "verified", "group_label": "x",
                "source_url": "https://www.sec.gov/x.htm"}

    # Q2's end-use pie reads 51% + 48%: a slice may have been lost, or a digit misread.
    position = next(index for index, word in enumerate(SLIDE) if word[4] == "Memory")
    short = [list(word) for word in SLIDE]
    share = next(word for word in short if word[4] == "49%" and abs(word[0] - short[position][0]) < 40 and 0 < word[1] - short[position][1] < 40)
    share[4] = "48%"
    exhibit = SimpleNamespace(url="https://www.sec.gov/Archives/edgar/data/1/2/deck.htm")
    html = ('<IMG src="deck008.jpg" title="slide8"> <DIV><FONT size="1">Page 8 Net system sales breakdown (quarterly)</FONT></DIV>')
    q1 = FilingRef("q1", "6-K", day(2026, 4, 15), "earnings_release", exhibit.url, day(2026, 3, 29), exhibits=[])
    q2 = FilingRef("q2", "6-K", day(2026, 7, 15), "earnings_release", exhibit.url, day(2026, 6, 28), exhibits=[exhibit])
    q3 = FilingRef("q3", "6-K", day(2026, 10, 14), "earnings_release", exhibit.url, day(2026, 9, 27), exhibits=[exhibit])

    def run(releases):
        control = Recorder({})
        pipeline = _pipeline(control, [stored("Q2", "2026-06-28", 6_564_800_000), stored("Q1", "2026-03-29", 6_279_400_000)])
        pipeline.offset = 0
        pipeline._exhibit = lambda _exhibit: SimpleNamespace(result=lambda: html)
        original = (module._fetch_image, module.ocr_words)
        module._fetch_image = lambda link: b""
        module.ocr_words = lambda _image, *_region: [Word(*word) for word in short]
        try:
            for rows in pipeline._read_chart_breakdowns(releases):
                pipeline.store.write(rows)
            pipeline.store.write(pipeline._bare_shares())
        finally:
            module._fetch_image, module.ocr_words = original
        values = [value for operation, payload in control.calls if operation == "store" for value in payload["values"]]
        return {(value["group_key"], value["fiscal_period"]) for value in values}

    once = run([q1, q2])
    assert ("kpi_net_system_sales_by_end_use", "Q2") not in once and ("kpi_net_system_sales_by_technology", "Q2") in once
    # The next quarter's slide shows Q2 again with the same shares: the rounding is the company's, and it is stored.
    assert ("kpi_net_system_sales_by_end_use", "Q2") in run([q1, q2, q3])


def test_a_pie_missing_from_a_slides_reading_is_taken_from_a_closer_one():
    from types import SimpleNamespace as Pie
    from kpi_extractor.steps.chart_slides import fill_pies, missing_pies

    q3 = [Pie(axis="end-use", fiscal_year="2026", fiscal_period="Q3"), Pie(axis="region", fiscal_year="2026", fiscal_period="Q3")]
    q2 = [Pie(axis=axis, fiscal_year="2026", fiscal_period="Q2") for axis in ("technology", "end-use", "region")]
    assert missing_pies([*q3, *q2]) and not missing_pies(q2) and not missing_pies([])
    closer = [Pie(axis="technology", fiscal_year="2026", fiscal_period="Q3"), *q3, *q2]
    assert [(pie.axis, pie.fiscal_period) for pie in fill_pies([*q3, *q2], closer)] == [("technology", "Q3")]


def test_a_release_whose_quote_from_a_bullet_table_was_dropped_is_read_again_once():
    from kpi_extractor.steps.release_flow import _RELEASE_READER, release_reread_due

    dropped = {"status": "skipped", "notes": ["read by AI", "not reported: operating.dap", "flash operating.dap: unknown text block A_T3"]}
    assert release_reread_due(dropped) is True
    assert release_reread_due({**dropped, "status": "processed", "notes": [*dropped["notes"], "release reader 1"]}) is True
    assert release_reread_due({**dropped, "notes": [*dropped["notes"], _RELEASE_READER]}) is False
    assert release_reread_due({**dropped, "status": "failed"}) is False


def test_a_report_without_xbrl_is_judged_once_and_never_counts_past_the_store():
    from kpi_extractor import pipeline
    from kpi_extractor.sources.sec import FilingRef
    from kpi_extractor.steps.shared import _XBRL_READER

    stored = []

    class Control:
        def call(self, operation, **payload):
            stored.extend(payload.get("filings") or [])
            return {}

    run = pipeline.SymbolPipeline(Control(), "TSM", 20, False, log=lambda *_: None)
    ref = FilingRef("0001193125-17-122097", "20-F", date(2017, 4, 13), "periodic_report", "https://www.sec.gov/x.htm",
                    period_end=date(2016, 12, 31))
    run.store._filings[ref.accession] = {"status": "skipped", "attempts": 100, "notes": ["no XBRL"]}
    assert run._pending(ref)  # an unstamped judgement: read again
    run.store.record(FilingReading(ref, "skipped", notes=["no XBRL", _XBRL_READER], counted=False))
    assert stored[-1]["attempts"] == 100
    run.store._filings[ref.accession] = stored[-1]
    assert not run._pending(ref)


def test_a_group_repeating_a_breakdown_still_tagged_in_xbrl_is_never_added():
    from kpi_extractor import ai
    from kpi_extractor.steps.kpi_list import apply_maintenance, without_xbrl_repeats

    spec = Spec.model_validate({"groups": [{"key": "operating", "label": "Operating", "kind": "metric",
                                             "kpis": [{"key": "dap", "label": "DAP", "unit": "count"}]}]})
    segments = {"key": "revenue_by_segment", "label": "Revenue by Segment", "kind": "metric",
                "kpis": [{"key": "family_of_apps", "label": "Family of Apps", "unit": "currency"},
                         {"key": "reality_labs", "label": "Reality Labs", "unit": "currency"}]}
    answer = ai.Maintenance.model_validate({"add_groups": [segments], "add_kpis": {}, "retire": []})
    covered = [{"familyofapps", "realitylabs"}]
    assert apply_maintenance(spec, answer, covered) is None
    assert [group.key for group in apply_maintenance(spec, answer, []).groups] == ["operating", "revenue_by_segment"]
    proposed = Spec.model_validate({"groups": [spec.groups[0].model_dump(), segments]})
    assert [group.key for group in without_xbrl_repeats(proposed, covered).groups] == ["operating"]
    assert [group.key for group in without_xbrl_repeats(proposed, covered, keep=proposed).groups] == ["operating", "revenue_by_segment"]



def test_a_group_repeating_xbrl_with_a_subtotal_beside_its_parts_is_still_a_repeat():
    from kpi_extractor.steps.kpi_list import repeats_xbrl

    group = ai.GroupSpec.model_validate({"key": "segments", "label": "Revenue by Segment", "kind": "revenue_breakdown", "kpis": [
        {"key": k, "label": label, "unit": "currency"} for k, label in
        [("uhc", "UnitedHealthcare"), ("health", "Optum Health"), ("rx", "Optum Rx"), ("optum", "Total Optum")]]})
    assert repeats_xbrl(group, [{"unitedhealthcare", "optumhealth", "optumrx", "optuminsight", "optumeliminations"}])


def test_every_call_is_flash_and_reasoning_runs_at_the_profiles_effort(monkeypatch):
    from kpi_extractor.ops.control import ai_profile
    monkeypatch.delenv("KPI_AI_PROFILE", raising=False)
    assert ai_profile("flash", True) == ("flash", True, "high")
    assert ai_profile("flash", False) == ("flash", False, None)  # the first reading stays without reasoning
    monkeypatch.setenv("KPI_AI_PROFILE", "flash-max")
    assert ai_profile("flash", True) == ("flash", True, "max")
    monkeypatch.setenv("KPI_AI_PROFILE", "flash-max-all")
    assert ai_profile("flash", False) == ("flash", True, "max")
    monkeypatch.setenv("KPI_AI_PROFILE", "flash-low")
    assert ai_profile("flash", True) == ("flash", True, "low")
    assert ai_profile("flash", False) == ("flash", False, None)


def test_a_group_dropped_for_repeating_xbrl_has_its_figures_set_aside():
    # Amazon's list carried "Revenue by Product Type" (net product and service sales), which XBRL tags every quarter.
    def row(key, value):
        return {"group_key": "kpi_product_type", "group_kind": "revenue_breakdown", "group_label": "Revenue by Product Type",
                "kpi_key": key, "kpi_label": key, "fiscal_year": "2026", "fiscal_period": "Q2", "period_end": "2026-06-30",
                "method": "ai", "validation_status": "verified", "value": value, "locator": {}, "unit": "currency"}
    control = FakeControl({})
    pipeline = _pipeline(control, [row("net_product_sales", 77.6), row("net_service_sales", 123.0)])
    pipeline.profile = SimpleNamespace(name="Amazon", fiscal_year_end="1231", foreign=False)
    pipeline._current_xbrl_members = lambda: [{"netproductsales", "netservicesales"}]
    before = Spec.model_validate({"groups": [
        {"key": "product_type", "label": "Revenue by Product Type", "kind": "revenue_breakdown", "kpis": [
            {"key": "net_product_sales", "label": "Net Product Sales", "unit": "currency"},
            {"key": "net_service_sales", "label": "Net Service Sales", "unit": "currency"}]},
        {"key": "ops", "label": "Operating", "kind": "metric", "kpis": [{"key": "employees", "label": "Employees", "unit": "count"}]}]})
    after = without_xbrl_repeats(before, pipeline._current_xbrl_members())
    assert [group.key for group in after.groups] == ["ops"]
    pipeline.store.write(pipeline._set_aside_dropped(before, after))
    statuses = {v["kpi_key"]: v["validation_status"] for v in pipeline.values.values()}
    assert statuses == {"net_product_sales": "rejected", "net_service_sales": "rejected"}


def test_a_breakdown_part_restated_alone_returns_to_its_filed_figure():
    # TSMC's Q3 2018: nine nodes restated by the Q3 2019 release, 16/20nm (split in two there) not, so the quarter
    # added up to neither total. It goes back to the figures as filed.
    def row(key, value, notes=()):
        return {"group_key": "kpi_technology", "group_kind": "revenue_breakdown", "group_label": "Technology", "kpi_key": key,
                "kpi_label": key, "fiscal_year": "2018", "fiscal_period": "Q3", "period_end": "2018-09-30", "method": "ai",
                "validation_status": "needs_review", "value": value, "locator": {"total": 100.0}, "unit": "currency",
                "notes": list(notes)}
    values = [row("n7", 25.4, ["restated in the next year's release (was 25.3)"]), row("n16", 74.7)]
    pipeline = _pipeline(FakeControl({}), values)
    pipeline.store.write(pipeline._prove_flagged([]))
    pipeline.store.write(pipeline._release_held_breakdowns())
    assert {v["kpi_key"]: v["value"] for v in pipeline.values.values()} == {"n7": 25.3, "n16": 74.7}


def test_a_6k_named_for_its_form_is_never_assumed_empty_like_an_earlier_one():
    # TSMC's 2017 financial statements (no technology table) and its 2018 ones shared a file-name shape.
    pipeline = _pipeline(FakeControl({}))
    pipeline.filings = {"a": {"spec_version": 3, "status": "skipped", "notes": ["read by AI"], "value_count": 0, "period_end": "2017-09-30",
                              "source_url": "https://www.sec.gov/Archives/edgar/data/1046179/000119312517344732/d495393d6k.htm"}}
    document = SimpleNamespace(source_url="https://www.sec.gov/Archives/edgar/data/1046179/000119312518153715/d582139d6k.htm")
    assert pipeline._kind_reports_nothing(document, date(2018, 3, 31), 3) is False


def test_a_table_naming_a_listed_kpi_is_always_shown_to_the_reader():
    # TSMC's Q1 2018 statements: technology under an "Application Type" table, with no row for every listed node.
    from kpi_extractor.documents.document import parse_document
    html = ("<table><tr><td>Application Type</td><td>Three Months Ended March 31, 2018</td></tr>"
            "<tr><td>Communication</td><td>136,894,555</td></tr><tr><td>Resolution</td><td></td></tr>"
            "<tr><td>10-nanometer</td><td>40,853,554</td></tr></table><table><tr><td>Leases</td><td>5</td></tr></table>")
    document = parse_document(html, "https://www.sec.gov/x/d582139d6k.htm")
    spec = Spec.model_validate({"groups": [{"key": "technology", "label": "Technology", "kind": "revenue_breakdown", "kpis": [
        {"key": "n10", "label": "10-nanometer", "unit": "currency"}, {"key": "n3", "label": "3nm", "unit": "currency"}]}]})
    pipeline = _pipeline(FakeControl({}))
    found = pipeline._sections_naming_kpis(document, spec)
    assert len(found) == 1 and "10-nanometer" in document.tables[next(iter(found))].render()


def test_a_reserved_section_fits_before_earlier_choices_fill_the_budget():
    from kpi_extractor.documents.document import parse_document
    html = "".join(f"<p>{'filler ' * 40}{i}</p>" for i in range(30)) + "<table><tr><td>10-nanometer</td><td>40,853,554</td></tr></table>"
    document = parse_document(html, "https://www.sec.gov/x.htm")
    table = next(iter(document.tables))
    everything = set(document.order)
    text = document.render_ids(everything, 2_000, first={table})
    assert "40,853,554" in text and len(text) <= 2_100


def test_a_year_ago_cell_keeps_its_release_unit_beside_a_restated_figure():
    # Bank of America's Q4 2019 equities: $1,015 million stored (restated a year later), $1,018 million in that release.
    # Its year-ago cell, $1,071 million, was scaled by 1,015/1,018 into $1,067,843,811.39.
    from kpi_extractor.documents.document import parse_document
    from kpi_extractor.steps.shared import _year_ago_cells
    html = ("<table><tr><td></td><td>Three Months Ended</td><td>Three Months Ended</td></tr>"
            "<tr><td></td><td>December 31, 2019</td><td>December 31, 2018</td></tr>"
            "<tr><td>Equities</td><td>1,018</td><td>1,071</td></tr></table>")
    document = parse_document(html, "https://www.sec.gov/x.htm")
    locator = {"table": next(iter(document.tables)), "row": 2, "col": 1}
    assert _year_ago_cells(document, locator, 1015e6) == [1071e6]
    assert _year_ago_cells(document, locator, 3.5) == []  # not the row's figure in any unit


def test_a_restatement_with_a_fraction_of_a_dollar_returns_to_its_filed_figure():
    def row(key, value, was):
        return {"group_key": "kpi_trading", "group_kind": "revenue_breakdown", "group_label": "Trading", "kpi_key": key,
                "kpi_label": key, "fiscal_year": "2018", "fiscal_period": "Q4", "period_end": "2018-12-31", "method": "ai",
                "validation_status": "verified", "value": value, "locator": {}, "unit": "currency",
                "notes": [f"restated in the next year's release (was {was})"]}
    pipeline = _pipeline(FakeControl({}), [row("equities", 1_067_843_811.39, 1065000000), row("ficc", 1_516_135_612.54, 1491000000)])
    pipeline.store.write(pipeline._prove_flagged([]))
    assert {v["kpi_key"]: (v["value"], v["validation_status"], v["notes"]) for v in pipeline.values.values()} == {
        "equities": (1065e6, "needs_review", []), "ficc": (1491e6, "needs_review", [])}


def test_a_restated_figure_keeps_the_filed_one_exactly():
    # TSMC's Q3 2018 7nm: 25,336,977 thousand came back as 25,337,000 from a note written to six digits.
    assert f"{25_336_977_000.0:.15g}" == "25336977000"


def test_a_listed_group_the_next_report_tags_goes_from_the_stored_list():
    # Microsoft's FY27 Q1 release was read an hour before its 10-Q: the audit listed its two new segments as KPIs
    # ("Agents and Infra Revenue"), which the 10-Q then tagged as "Agents and Infra". The next run drops the group.
    def row(key, value):
        return {"group_key": "kpi_segment_revenue", "group_kind": "metric", "group_label": "Segment Revenue",
                "kpi_key": key, "kpi_label": key, "fiscal_year": "2027", "fiscal_period": "Q1", "period_end": "2026-09-30",
                "method": "ai", "validation_status": "verified", "value": value, "locator": {}, "unit": "currency"}
    control = FakeControl({})
    pipeline = _pipeline(control, [row("agents_and_infra", 76_795.0), row("devices_and_consumer", 15_484.0)])
    pipeline.profile = SimpleNamespace(name="Microsoft", fiscal_year_end="0630", foreign=False)
    pipeline._current_xbrl_members = lambda: [{"agentsandinfra", "devicesandconsumer"}]
    stored = []
    pipeline._store_spec = lambda spec, names, version, accession: stored.append((spec, version))
    groups = [{"key": "operating", "label": "Operating", "kind": "metric",
               "kpis": [{"key": "microsoft_cloud_revenue", "label": "Microsoft Cloud Revenue", "unit": "currency"}]},
              {"key": "segment_revenue", "label": "Segment Revenue", "kind": "metric", "kpis": [
                  {"key": "agents_and_infra", "label": "Agents and Infra Revenue", "unit": "currency"},
                  {"key": "devices_and_consumer", "label": "Devices and Consumer Revenue", "unit": "currency"}]}]
    spec, version, proposed = pipeline._spec({"groups": groups, "version": 3, "source_accession": "a"}, [])
    assert [group.key for group in spec.groups] == ["operating"] and version == 4 and not proposed
    assert stored and stored[0][1] == 4
    assert {v["validation_status"] for v in pipeline.values.values()} == {"rejected"}
    # An owner's list keeps it.
    spec, version, _ = pipeline._spec({"groups": groups, "version": 3, "owner_edited_at": "2026-10-01"}, [])
    assert len(spec.groups) == 2 and version == 3


def test_a_group_of_lines_beside_their_segment_total_repeats_xbrl():
    from kpi_extractor.steps.kpi_list import repeats_xbrl
    group = ai.GroupSpec.model_validate({"key": "si", "label": "SI revenue", "kind": "revenue_breakdown", "kpis": [
        {"key": k, "label": label, "unit": "currency"} for k, label in
        [("ads", "Advertising revenues"), ("infra", "SI solutions & infrastructure revenues"), ("si", "SI revenues")]]})
    products = {"advertising", "sisolutionsinfrastructure", "consumer", "launchservices"}  # labels as _identity_text gives them
    assert repeats_xbrl(group, [products, {"space", "connectivity", "si"}])
    assert not repeats_xbrl(group, [products])



def test_a_held_years_mapping_holds_the_year_before_and_its_operating_income():
    members = {"client": "amd:ClientMember", "datacenter": "amd:DataCenterMember", "gaming": "amd:GamingMember",
               "embedded": "amd:EmbeddedMember", "unallocated": "us-gaap:MaterialReconcilingItemsMember"}

    def row(group, year, period, end, key, value, prior=None):
        return {"group_key": group, "kpi_key": key, "kpi_label": key, "fiscal_year": year, "fiscal_period": period,
                "period_end": end, "method": "xbrl", "validation_status": "verified", "value": value,
                "source_accession": f"{year}{period}", "group_label": group, "group_kind": "revenue_breakdown",
                "locator": {"prior": prior, "member": members[key]}}
    ends = {"2023": ("2023-04-01", "2023-07-01", "2023-09-30"), "2024": ("2024-03-30", "2024-06-29", "2024-09-28"),
            "2025": ("2025-03-29", "2025-06-28", "2025-09-27")}
    # True (datacenter, client, gaming, embedded); AMD tagged Data Center's as Client, Client's as Gaming, Gaming's as
    # Data Center in 2023 and 2024, and its 2024 10-Qs restate 2023 the same way.
    true = {"2023": [(1295, 739, 1757, 1562), (1321, 998, 1581, 1459), (1598, 1453, 1506, 1243)],
            "2024": [(2337, 1368, 922, 846), (2834, 1492, 648, 861), (3549, 1881, 462, 927)]}
    history = []
    for year in ("2023", "2024"):
        for index, period in enumerate(("Q1", "Q2", "Q3")):
            dc, client, gaming, embedded = true[year][index]
            before = true["2023"][index] if year == "2024" else None
            tagged = {"client": (dc, before and before[0]), "gaming": (client, before and before[1]),
                      "datacenter": (gaming, before and before[2]), "embedded": (embedded, before and before[3])}
            history += [row("segments", year, period, ends[year][index], k, v, p) for k, (v, p) in tagged.items()]
    history += [row("segments", "2023", "FY", "2023-12-30", k, v) for k, v in (("client", 4651), ("datacenter", 6496), ("gaming", 6212), ("embedded", 5321))]
    history += [row("segments", "2024", "FY", "2024-12-28", k, v) for k, v in (("client", 7054), ("datacenter", 12579), ("gaming", 2595), ("embedded", 3557))]
    for index, period in enumerate(("Q1", "Q2", "Q3")):
        dc, _client, _gaming, embedded = true["2024"][index]
        history += [row("segments", "2025", period, ends["2025"][index], "datacenter", 1, dc),
                    row("segments", "2025", period, ends["2025"][index], "embedded", 1, embedded)]
    # Operating income in Q1 2024, tagged the same way (Data Center 541, Client 86, Gaming 151), with 2025's comparatives.
    for index, (period, income) in enumerate((("Q1", (541, 86, 151, 342)), ("Q2", (743, 89, 77, 345)), ("Q3", (1041, 276, 12, 372)))):
        dc, client, gaming, embedded = income
        end = ends["2024"][index]
        history += [row("segment_income", "2024", period, end, "client", dc), row("segment_income", "2024", period, end, "gaming", client),
                    row("segment_income", "2024", period, end, "datacenter", gaming), row("segment_income", "2024", period, end, "embedded", embedded),
                    row("segment_income", "2024", period, end, "unallocated", -1000)]
        history += [row("segment_income", "2025", period, ends["2025"][index], "datacenter", 1, dc),
                    row("segment_income", "2025", period, ends["2025"][index], "embedded", 1, embedded)]
    pipeline = _pipeline(FakeControl({}), history)
    for rows in pipeline._fix_mislabelled_quarters():
        pipeline.store.write(rows)

    def quarter(group, year):
        return {k: v for (g, k, y, p), v in pipeline.values.items() if g == group and y == year and p == "Q1"}

    def proposals(rows):
        return {k: n[len("may continue as "):].split(" (")[0] for k, v in rows.items() for n in v.get("notes") or []
                if n.startswith("may continue as ")}
    # 2023 is judged against the mapping 2024's held quarters would take, and the income takes revenue's mapping; all
    # are held with what the comparatives say, and no row moves.
    for group, year in (("segments", "2023"), ("segments", "2024"), ("segment_income", "2024")):
        assert {v["validation_status"] for v in quarter(group, year).values()} == {"needs_review"}, (group, year)
    assert {k: v["value"] for k, v in quarter("segments", "2023").items()} == {
        "client": 1295, "gaming": 739, "datacenter": 1757, "embedded": 1562}
    assert proposals(quarter("segments", "2023")) == {"client": "datacenter", "gaming": "client", "datacenter": "gaming"}
    assert proposals(quarter("segment_income", "2024")) == {"client": "datacenter", "gaming": "client", "datacenter": "gaming"}


def test_a_quarter_moved_to_the_year_with_its_release_goes_back_to_q4():
    # Apple's FY2019 Q4 release: its product-type table ("three months ended") was re-filed as the year.
    base = {"group_key": "kpi_product_type", "group_label": "Revenue by Product Type", "group_kind": "revenue_breakdown",
            "fiscal_year": "2019", "period_end": "2019-09-28", "method": "ai", "source_accession": "q4",
            "validation_status": "verified", "locator": {"header": "three months ended @ # #", "total": 64_040e6}}
    rows = [{**base, "kpi_key": "products", "kpi_label": "Products", "fiscal_period": "FY", "value": 51_529e6,
             "notes": ["full-year figures, re-filed from Q4"]},
            {**base, "kpi_key": "products", "kpi_label": "Products", "fiscal_period": "Q4", "value": 51_529e6,
             "validation_status": "rejected", "notes": ["full-year figures filed as Q4; see FY"]}]
    pipeline = _pipeline(FakeControl({}), rows)
    pipeline.store.write(pipeline._unfile_quarters())
    pipeline.store.write(pipeline._refile_annuals())
    assert pipeline.values[("kpi_product_type", "products", "2019", "Q4")]["validation_status"] == "verified"
    assert pipeline.values[("kpi_product_type", "products", "2019", "FY")]["validation_status"] == "rejected"


def test_flags_todays_checks_no_longer_raise_are_cleared():
    # ASML: used systems sold 10 then 3 (flagged as a 0.3x jump before small counts moved by units); its Q1 2023 product
    # lines once flagged 100% off the total (each line read twice under two keys), now adding up to the stated total.
    def row(group, kpi, period, end, value, status, notes, unit="count", kind="metric", total=None):
        return {"group_key": group, "kpi_key": kpi, "fiscal_year": end[:4], "fiscal_period": period, "period_end": end,
                "method": "ai", "validation_status": status, "value": value, "unit": unit, "group_kind": kind,
                "source_accession": f"r{end}", "notes": notes, "locator": {"total": total} if total else {}}
    values = [
        row("kpi_operating", "used", "Q4", "2021-12-31", 10, "verified", []),
        row("kpi_operating", "used", "Q1", "2022-03-31", 3, "needs_review", ["changed 0.3x in a quarter", "checked against r2023"]),
        row("kpi_operating", "new", "Q4", "2021-12-31", 200, "verified", []),
        row("kpi_operating", "new", "Q1", "2022-03-31", 60, "needs_review", ["changed 0.3x in a quarter"]),
        *(row("kpi_product", kpi, "Q1", "2023-03-31", value, "needs_review",
              ["confirmed by review", "parts differ from the total by 100.0%", "checked against r2024"], "currency",
              "revenue_breakdown", 6_746.2e6) for kpi, value in (("systems", 5_341.8e6), ("service", 1_404.4e6))),
        *(row("kpi_other", kpi, "Q1", "2023-03-31", value, "needs_review", ["parts differ from the total by 30.0%"], "currency",
              "revenue_breakdown", 10e6) for kpi, value in (("a", 5e6), ("b", 8e6))),
    ]
    cleared = {(v["kpi_key"], v["validation_status"]) for v in _pipeline(None, values)._outdated_flags()}
    # No jump holds a figure now, a small count's or another's; parts still off their total stay flagged.
    assert cleared == {("used", "verified"), ("new", "verified"), ("systems", "verified"), ("service", "verified")}


def test_a_note_is_stored_once():
    # JPM: a part confirmed by the next year's release each run, held back with its breakdown, gained the note every run.
    control = FakeControl({})
    stored = []
    control.call = lambda operation, **payload: stored.extend(payload.get("values") or [])
    pipeline = _pipeline(control)
    note = "confirmed by the next year's release"
    pipeline.store.write([{"group_key": "kpi_x", "kpi_key": "a", "fiscal_year": "2020", "fiscal_period": "Q4", "value": 1,
                             "validation_status": "needs_review", "notes": ["total matches no figure", note, note, note]}])
    assert stored[0]["notes"] == ["total matches no figure", note]


def test_a_metrics_missing_quarters_come_from_the_releases_quarterly_tables():
    # ASML's slides give five quarters of lithography systems sold; the KPI was read only from its first and latest
    # releases. Each table is taken only where another column equals a figure held, and a filled quarter proves the next.
    from datetime import date as day

    from kpi_extractor.documents.document import parse_document
    slides = {
        "q2": "Q4 2020 Q1 2021 Q2 2021 Net sales 1 2 3 Lithography systems sold (units) 1 80 76 72 Net bookings 2 9 9 9",
        "q3": "Q1 2021 Q2 2021 Q3 2021 New lithography systems sold (units) 70 66 75 Lithography systems sold (units) 1 76 72 79",
        "q4": "Q2 2021 Q3 2021 Q4 2021 Sale of lithography systems (in units) 1 72 79 82 1",
        "x": "Q2 2021 Q3 2021 Q4 2021 Lithography systems sold (units) 1 5 6 7",  # matches nothing held: never used
    }
    ends = {"q1": day(2021, 3, 31), "q2": day(2021, 6, 30), "q3": day(2021, 9, 30), "q4": day(2021, 12, 31), "x": day(2021, 12, 31)}
    releases = [SimpleNamespace(accession=a, period_end=ends[a], source_url=f"https://www.sec.gov/{a}.htm", filed=ends[a])
                for a in ("q1", "q2", "q3", "q4")]
    held = {"group_key": "kpi_operating", "kpi_key": "systems", "group_kind": "metric", "fiscal_year": "2021", "fiscal_period": "Q1",
            "period_end": "2021-03-31", "method": "ai", "validation_status": "verified", "value": 76, "unit": "count",
            "locator": {"quote": "Lithography systems sold (units) 1 57 61 60 80 76", "value_text": "76"}}
    renamed = {**held, "fiscal_year": "2016", "locator": {"row_label": "Sale of lithography systems (in units) 1"}, "value": 44}
    pipeline = _pipeline(None, [held, renamed, {**held, "fiscal_year": "2020", "fiscal_period": "Q4", "period_end": "2020-12-31", "value": 80}])
    pipeline.profile = SimpleNamespace(name="ASML", fiscal_year_end="1231", foreign=True)
    pipeline.offset = 0
    pipeline._document = lambda ref: parse_document(f"<p>{slides.get(ref.accession, '')}</p>", ref.source_url)
    stored = []
    pipeline.store.write = stored.extend
    pipeline.log = lambda *_: None
    pipeline.store.write(pipeline._fill_quarter_tables(releases))
    assert {(v["fiscal_period"], v["value"], v["source_accession"]) for v in stored} == {
        ("Q2", 72, "q2"), ("Q3", 79, "q3"), ("Q4", 82, "q4")}


def test_a_breakdown_adding_up_to_a_reported_figure_to_its_rounding_is_proven():
    # Unity's Q3 2024: $298 + $132 + $17 million, $447 million in all; its XBRL revenue $446,523 thousand.
    xbrl = {"group_key": "segments", "group_kind": "revenue_breakdown", "method": "xbrl", "validation_status": "verified",
            "fiscal_year": "2024", "fiscal_period": "Q3", "period_end": "2024-09-30", "locator": {}}
    group = {"group_key": "kpi_segment", "group_kind": "revenue_breakdown", "method": "ai", "validation_status": "needs_review",
             "fiscal_year": "2024", "fiscal_period": "Q3", "period_end": "2024-09-30", "unit": "currency", "source_accession": "r",
             "notes": ["total matches no figure the company reported in XBRL"], "locator": {"total": 447_000_000.0, "scale": 1e6}}
    lines = [{**group, "kpi_key": key, "value": value} for key, value in (("grow", 298e6), ("create", 132e6), ("other", 17e6))]
    pipeline = _pipeline(FakeControl({}), [{**xbrl, "kpi_key": "total", "value": 446_523_000.0}, *lines])
    pipeline.store.write(pipeline._prove_flagged([]))
    pipeline.store.write(pipeline._release_held_breakdowns())
    assert pipeline.values[("kpi_segment", "grow", "2024", "Q3")]["validation_status"] == "verified"
    # A real gap is not rounding.
    off = _pipeline(FakeControl({}), [{**xbrl, "kpi_key": "total", "value": 440_000_000.0}, *lines])
    off.store.write(off._prove_flagged([]))
    off.store.write(off._release_held_breakdowns())
    assert off.values[("kpi_segment", "grow", "2024", "Q3")]["validation_status"] == "needs_review"


def test_parts_add_up_only_to_their_own_total_line_to_their_own_places():
    from kpi_extractor.steps.shared import adds_up_to_reported, printed_half
    official = {False: [("2026-09-30", 5_940e6, "Wealth"), ("2026-09-30", 1_723e6, "Retail Banking"),
                        ("2026-09-30", 14_240e6, "Asset & Wealth Management")]}
    millions = {"scale": 1e6}
    # The re-check's probe: parts summing to 5,917 are no proof by an unrelated 5,940, 0.4% off.
    assert not adds_up_to_reported(official, "2026-09-30", False, [(3_000e6, millions), (2_917e6, millions)], 5_917e6)
    # PNC's revenue by type, 1,724 stated, beside its Retail Banking's 1,723: two roundings of one figure never differ by
    # both their half places.
    assert not adds_up_to_reported(official, "2026-09-30", False, [(1_000e6, millions), (724e6, millions)], 1_724e6)
    # With no total stated, only a sum equal to the line to its place: JPM's AWM businesses and its segment.
    assert adds_up_to_reported(official, "2026-09-30", False, [(10_000e6, millions), (4_240e6, millions)], None)
    assert not adds_up_to_reported(official, "2026-09-30", False, [(1_000e6, millions), (722e6, millions)], None)
    # An XBRL figure's trailing zeros are no place beyond the million: a round 2,000 million proves no 2,479.
    assert not adds_up_to_reported({False: [("2026-09-30", 2_000e6, "Corporate")]}, "2026-09-30", False,
                                   [(1_060e6, millions), (921e6, millions), (498e6, millions)], 2_479e6)
    # A place is the printed one: 1,200 in millions is to the million, "$302 million" too, "$5.9" billion to 100 million.
    assert printed_half(1_200e6, millions) == 5e5 and printed_half(302e6, {"value_text": "$302 million"}) == 5e5
    assert printed_half(5.9e9, {"scale": 1e9}) == 5e7


def test_a_breakdown_an_earlier_rule_proved_against_another_line_goes_back_to_review():
    xbrl = {"group_key": "segments", "group_kind": "revenue_breakdown", "method": "xbrl", "validation_status": "verified",
            "fiscal_year": "2021", "fiscal_period": "Q4", "period_end": "2021-12-31", "locator": {}, "kpi_key": "cib",
            "kpi_label": "Corporate & Institutional Banking", "value": 2_264e6}
    group = {"group_key": "kpi_revenue_by_type", "group_kind": "revenue_breakdown", "method": "ai", "validation_status": "verified",
             "fiscal_year": "2021", "fiscal_period": "Q4", "period_end": "2021-12-31", "unit": "currency", "source_accession": "r",
             "notes": ["parts add up to a figure reported in XBRL"], "locator": {"total": 2_265e6, "scale": 1e6}}
    lines = [{**group, "kpi_key": key, "value": value} for key, value in (("fees", 1_265e6), ("interest", 1_000e6))]
    pipeline = _pipeline(FakeControl({}), [xbrl, *lines])
    pipeline.store.write(pipeline._prove_flagged([]))
    row = pipeline.values[("kpi_revenue_by_type", "fees", "2021", "Q4")]
    assert row["validation_status"] == "needs_review" and "parts add up to a figure reported in XBRL" not in row["notes"]


def test_a_metrics_gaps_come_from_rows_the_releases_repeat_in_a_learned_layout():
    # TSMC's management report: "Shipment (Kpcs, 12"-equiv. Wafer) <quarter> <quarter before> <year before> <QoQ> <YoY>".
    from datetime import date as day

    from kpi_extractor.documents.document import parse_document
    label = 'Shipment (Kpcs, 12"-equiv. Wafer)'

    def reading(year, period, end, value, quote):
        return {"group_key": "kpi_operating", "kpi_key": "wafers", "group_kind": "metric", "fiscal_year": year, "fiscal_period": period,
                "period_end": end, "method": "ai", "validation_status": "verified", "value": value, "unit": "count",
                "source_accession": f"r{year}{period}", "locator": {"quote": quote, "value_text": f"{value:,}"}}
    values = [
        reading("2022", "Q2", "2022-06-30", 3799, f"{label} 3,799 3,580 3,323 +6.1% +14.3%"),
        reading("2022", "Q3", "2022-09-30", 3974, f"{label} 3,974 3,799 3,580 +4.6% +11.0%"),
        reading("2022", "Q4", "2022-12-31", 3702, f"{label} 3,702 3,974 3,522 -6.8% +5.1%"),
        reading("2023", "Q2", "2023-06-30", 2916, f"{label} 2,916 3,227 3,799 -9.6% -23.2%"),
        reading("2023", "Q3", "2023-09-30", 2902, f"{label} 2,902 2,916 3,974 -0.5% -27.0%"),
        reading("2024", "Q1", "2024-03-31", 3030, f"{label} 3,030 2,957 3,227 +2.5% -6.1%"),
    ]
    slides = {"r2023Q4": f"EPS 9.21 {label} 2,957 2,902 3,702 +1.9% -20.1% Average Exchange Rate 31.44",
              "x2023Q4": f"{label} 9,999 1 1 +0% +0%"}  # a row whose earlier columns match nothing held: not used
    ends = {"2022Q2": day(2022, 6, 30), "2022Q3": day(2022, 9, 30), "2022Q4": day(2022, 12, 31), "2023Q1": day(2023, 3, 31), "2023Q2": day(2023, 6, 30), "2023Q3": day(2023, 9, 30),
            "2023Q4": day(2023, 12, 31), "2024Q1": day(2024, 3, 31)}
    releases = [SimpleNamespace(accession=f"{prefix}{q}", period_end=end, source_url=f"https://www.sec.gov/{prefix}{q}.htm", filed=end)
                for q, end in ends.items() for prefix in ("x", "r")]
    pipeline = _pipeline(None, values)
    pipeline.profile = SimpleNamespace(name="TSMC", fiscal_year_end="1231", foreign=True)
    pipeline.offset = 0
    pipeline._document = lambda ref: parse_document(f"<p>{slides.get(ref.accession, '')}</p>", ref.source_url)
    stored = []
    pipeline.store.write = stored.extend
    pipeline.log = lambda *_: None
    pipeline.store.write(pipeline._fill_quoted_rows(releases))
    by = {(v["fiscal_year"], v["fiscal_period"]): (v["value"], v["source_accession"]) for v in stored}
    # Q1 2023 from Q2 2023's column a quarter before (and Q1 2024's a year before); Q4 2023 from its own release.
    assert by == {("2023", "Q1"): (3227, "r2023Q2"), ("2023", "Q4"): (2957, "r2023Q4")}


def test_a_filled_figure_links_the_exhibit_its_row_is_in():
    # TSMC's Q1 2023 filing: the earnings release comes first, the management report giving the row second. ASML's
    # press release comes before the slides with the quarterly table. A filled figure links the exhibit it was read from.
    from datetime import date as day

    from kpi_extractor.documents.document import parse_document

    def filing(ref, release_text, report_text):
        document = parse_document(f"<p>{release_text}</p>", ref.source_url, prefix="A_")
        document.extend(parse_document(f"<p>{report_text}</p>", ref.source_url.replace(".htm", "-report.htm"), prefix="B_"))
        return document

    label = 'Shipment (Kpcs, 12"-equiv. Wafer)'

    def reading(year, period, end, value, quote):
        return {"group_key": "kpi_operating", "kpi_key": "wafers", "group_kind": "metric", "fiscal_year": year, "fiscal_period": period,
                "period_end": end, "method": "ai", "validation_status": "verified", "value": value, "unit": "count",
                "source_accession": f"r{year}{period}", "locator": {"quote": quote, "value_text": f"{value:,}"}}
    values = [reading("2022", "Q2", "2022-06-30", 3799, f"{label} 3,799 3,580 3,323 +6.1% +14.3%"),
              reading("2022", "Q3", "2022-09-30", 3974, f"{label} 3,974 3,799 3,580 +4.6% +11.0%"),
              reading("2022", "Q4", "2022-12-31", 3702, f"{label} 3,702 3,974 3,522 -6.8% +5.1%")]
    ends = {"2022Q2": day(2022, 6, 30), "2022Q3": day(2022, 9, 30), "2022Q4": day(2022, 12, 31), "2023Q1": day(2023, 3, 31)}
    releases = [SimpleNamespace(accession=f"r{q}", period_end=end, source_url=f"https://www.sec.gov/r{q}.htm", filed=end)
                for q, end in ends.items()]
    pipeline = _pipeline(None, values)
    pipeline.profile = SimpleNamespace(name="TSMC", fiscal_year_end="1231", foreign=True)
    pipeline.offset = 0
    pipeline._document = lambda ref: filing(ref, "Net revenue 508.63 EPS 7.98", f"{label} 3,227 3,702 3,580 -12.8% -9.9%"
                                            if ref.accession == "r2023Q1" else "")
    stored = []
    pipeline.store.write = stored.extend
    pipeline.log = lambda *_: None
    pipeline.store.write(pipeline._fill_quoted_rows(releases))
    assert [(v["fiscal_period"], v["value"], v["source_url"]) for v in stored] == [
        ("Q1", 3227, "https://www.sec.gov/r2023Q1-report.htm")]

    held = {"group_key": "kpi_operating", "kpi_key": "systems", "group_kind": "metric", "fiscal_year": "2021", "fiscal_period": "Q1",
            "period_end": "2021-03-31", "method": "ai", "validation_status": "verified", "value": 76, "unit": "count",
            "locator": {"quote": "Lithography systems sold (units) 1 57 61 60 80 76", "value_text": "76"}}
    ends = {"q1": day(2021, 3, 31), "q2": day(2021, 6, 30)}
    releases = [SimpleNamespace(accession=a, period_end=end, source_url=f"https://www.sec.gov/{a}.htm", filed=end) for a, end in ends.items()]
    pipeline = _pipeline(None, [held])
    pipeline.profile = SimpleNamespace(name="ASML", fiscal_year_end="1231", foreign=True)
    pipeline.offset = 0
    pipeline._document = lambda ref: filing(ref, "ASML reports net sales of 4.0 billion", "Q1 2021 Q2 2021 Lithography systems sold "
                                            "(units) 1 76 72" if ref.accession == "q2" else "")
    stored = []
    pipeline.store.write = stored.extend
    pipeline.log = lambda *_: None
    pipeline.store.write(pipeline._fill_quarter_tables(releases))
    assert [(v["fiscal_period"], v["value"], v["source_url"]) for v in stored] == [("Q2", 72, "https://www.sec.gov/q2-report.htm")]


def test_a_worked_out_remainder_takes_the_name_the_reports_table_gives_it():
    # Salesforce's Q2 FY2027 10-Q tags no "Hedging gains", which its table lists beside its regions.
    from kpi_extractor.documents.document import parse_document
    from kpi_extractor.steps.reports import _row_named
    from kpi_extractor.readers.release_breakdowns import line_key
    document = parse_document(
        "<p>Revenues by geographical region consisted of the following (in millions):</p><table>"
        "<tr><td></td><td>2026</td><td>2025</td></tr><tr><td>Americas</td><td>$ 7,404</td><td>$ 6,736</td></tr>"
        "<tr><td>Europe</td><td>2,764</td><td>2,429</td></tr><tr><td>Asia Pacific</td><td>1,168</td><td>1,071</td></tr>"
        "<tr><td>Hedging gains</td><td>9</td><td>0</td></tr><tr><td>Total Revenue</td><td>$ 11,345</td><td>$ 10,236</td></tr></table>",
        "https://www.sec.gov/x.htm")
    regions = {line_key(name) for name in ("Americas", "Europe", "Asia Pacific")}
    assert _row_named(document, 9e6, regions) == "Hedging gains"
    assert _row_named(document, 10e6, regions) is None  # no row of that amount
    # Any column: Alphabet's 10-Qs print the year-ago column first ("Google other revenues | 3,207 | 4,354", Q1 2018).
    from kpi_extractor.documents.document import Document, Table
    q1 = Document(source_url="https://www.sec.gov/goog10-q.htm")
    q1.tables["T46"] = Table("T46", "(in millions)", [["", "2017", "2018"], ["Google properties", "$17,403", "$21,998"],
                                                    ["Google Network Members' properties", "4,008", "4,644"],
                                                    ["Google other revenues", "3,207", "4,354"], ["Other Bets revenues", "132", "150"]])
    q1.order.append("T46")
    assert _row_named(q1, 4_354e6, {"googleproperties", "googlenetworkmembersproperties"}) == "Google other revenues"
    assert _row_named(document, 9e6, {line_key("Americas"), line_key("Japan")}) is None  # not this breakdown's table


def test_a_figure_from_outside_sec_filings_is_never_rewritten():
    # Unity's segment figures entered from its investor site's spreadsheet: the control plane takes only SEC sources.
    from types import SimpleNamespace

    from kpi_extractor.pipeline import SymbolPipeline
    pipeline = SymbolPipeline(None, "U", quarters=4, force=False, log=lambda *_: None)
    calls = []
    pipeline.store.control = SimpleNamespace(call=lambda name, **payload: calls.append(payload))
    base = {"symbol": "U", "group_key": "kpi_seg", "kpi_key": "grow", "fiscal_year": "2025", "fiscal_period": "Q1",
            "value": 1.0, "notes": [], "validation_status": "verified"}
    owner = {**base, "method": "ai", "source_url": "https://s205.q4cdn.com/x.xlsx"}
    derived = {**base, "fiscal_period": "FY", "method": "derived", "source_url": "https://s205.q4cdn.com/x.xlsx"}
    filed = {**base, "kpi_key": "create", "method": "xbrl", "source_url": "https://www.sec.gov/Archives/x.htm"}
    pipeline.store.write([owner, derived, filed])
    stored = calls[0]["values"]
    assert [(v["kpi_key"], v["fiscal_period"], v["source_url"]) for v in stored] == [
        ("grow", "FY", None), ("create", "Q1", "https://www.sec.gov/Archives/x.htm")]
    pipeline.store.write([owner])
    assert len(calls) == 1  # nothing left to write


def test_lines_confirmed_one_by_one_do_not_prove_a_breakdown_missing_a_line():
    # Goldman's Q3 2024: every line read repeats in the next year's release, but a line it missed leaves it far short.
    from kpi_extractor.steps.series_checks import _CONFIRMED_LATER
    def row(key, value, notes, year="2024", **fields):
        return {"group_key": "kpi_product", "group_kind": "revenue_breakdown", "group_label": "Revenue", "kpi_key": key, "kpi_label": key,
                "unit": "currency", "value": value, "method": "ai", "validation_status": "verified", "fiscal_year": year, "fiscal_period": "Q3",
                "period_end": f"{year}-09-30", "source_accession": "a", "locator": {"total": 100e6}, "notes": notes, **fields}
    short = _pipeline(FakeControl({}), [row("a", 40e6, [_CONFIRMED_LATER]), row("b", 30e6, []), row("c", 10e6, [_CONFIRMED_LATER], owner_decision="confirmed")])
    changed = {v["kpi_key"]: v for v in short._prove_flagged([])}
    assert changed["a"]["validation_status"] == "needs_review" and _CONFIRMED_LATER in changed["a"]["notes"]
    assert changed["b"]["notes"] == ["another part of this breakdown needs review"] and "c" not in changed
    whole = _pipeline(FakeControl({}), [row("a", 60e6, [_CONFIRMED_LATER]), row("b", 40e6, [])])
    assert whole._prove_flagged([]) == []
    entered = _pipeline(FakeControl({}), [row("a", 60e6, [_CONFIRMED_LATER]), row("b", 40e6, ["entered by the owner"], source_accession="q", locator={}, owner_decision="corrected")])
    assert entered._prove_flagged([]) == []


def test_a_figure_the_owner_rejected_still_suggests_a_link_but_moves_nothing():
    # Microsoft: the quarters tying "Search advertising" to the element it moved to were rejected for a later recast.
    def row(key, member, year, value):
        return {"group_key": "products", "group_kind": "revenue_breakdown", "group_label": "Products", "kpi_key": key, "kpi_label": key,
                "unit": "currency", "value": value, "method": "xbrl", "validation_status": "verified", "fiscal_year": year, "fiscal_period": "FY",
                "period_end": f"{year}-06-30", "source_accession": "a", "locator": {"member": member}, "notes": []}
    values = [row("search", "SearchMember", "2021", 1.0), row("searchnews", "SearchNewsMember", "2024", 2.0)]
    apart = _pipeline(FakeControl({}), values)
    assert apart._unify_series() == []
    joined = _pipeline(FakeControl({}), values)
    joined.store.owner_rejected = [row("search", "SearchNewsMember", "2026", 3.0), row("search", "SearchMember", "2020", 4.0)]
    written = joined._unify_series()
    assert [(v["kpi_key"], v["fiscal_year"], v["validation_status"], v["notes"]) for v in written] == [
        ("searchnews", "2024", "verified", ["may continue as search (a shared XBRL member or an equal prior-year figure)"])]


def test_a_figure_that_must_not_be_served_scores_wrong_when_it_is():
    golden = [{"symbol": "X", "period_end": "2026-06-30", "label": "^AI$", "group": "^Revenue$", "unit": "currency", "absent": True}]
    row = {"group_key": "g", "kpi_key": "ai", "fiscal_year": "2026", "fiscal_period": "Q2", "unit": "currency", "validation_status": "verified",
           "period_end": "2026-06-30", "kpi_label": "AI", "group_label": "Revenue", "value": 5.0, "method": "xbrl"}
    assert score(golden, {"X": []})["results"][0]["outcome"] == "correct"
    served = score(golden, {"X": [row]})
    assert served["results"][0]["outcome"] == "wrong" and served["results"][0]["methods"] == ["xbrl"] and served["wrong"] == 1
    assert score(golden, {"X": [{**row, "group_label": "Costs"}]})["results"][0]["outcome"] == "correct"


def test_a_wrong_value_served_again_scores_wrong_and_any_other_is_not_scored():
    golden = [{"symbol": "X", "period_end": "2026-06-30", "fiscal_period": "Q2", "label": "^United States$", "unit": "currency",
               "wrong_value": 3_281_000_000.0}]
    row = {"group_key": "g", "kpi_key": "us", "fiscal_year": "2026", "fiscal_period": "Q2", "unit": "currency", "validation_status": "verified",
           "period_end": "2026-06-30", "kpi_label": "United States", "group_label": "Revenue by Country", "value": 3_281_000_000.0, "method": "ai"}
    again = score(golden, {"X": [row]})
    assert again["results"][0]["outcome"] == "wrong" and again["wrong"] == 1
    other = score(golden, {"X": [{**row, "value": 1_700_000_000.0}]})
    assert other["results"][0]["outcome"] == "optional" and other["wrong"] == other["correct"] == other["missing"] == 0


def test_a_release_that_left_out_a_group_now_read_is_read_again_once():
    from types import SimpleNamespace

    from kpi_extractor.steps.release_flow import ReleaseFlow, _GROUPS_NOT_READ

    spec = Spec.model_validate({"groups": [
        {"key": "revenue_by_product", "label": "Revenue by Product", "kind": "metric", "kpis": [{"key": "nii", "label": "Net Interest Income", "unit": "currency"}]},
        {"key": "operating", "label": "Operating Metrics", "kind": "metric", "kpis": [{"key": "branches", "label": "Branches", "unit": "count"}]}]})
    held = {"a": {"group_key": "kpi_operating", "source_accession": "A1"}}
    flow = SimpleNamespace(values=held, _dead=set())
    due = lambda notes, accession="A1", dead=None: ReleaseFlow._skipped_groups_due(
        SimpleNamespace(values=held, _dead=dead or set()), {"notes": notes}, accession, spec)
    # Reader 4 records what it left out: read again once that group is read.
    assert due(["read by AI", "release reader 4", _GROUPS_NOT_READ + "revenue_by_product"]) is True
    assert due(["read by AI", "release reader 4", _GROUPS_NOT_READ + "revenue_by_product"], dead={"revenue_by_product"}) is False
    assert due(["read by AI", "release reader 4"]) is False
    # An older stamp: a listed group with nothing stored from this release and not named as unreported was left out.
    assert due(["read by AI", "release reader 2"]) is True
    assert due(["read by AI", "release reader 2", "not reported: revenue_by_product.nii"]) is False
    assert due(["read by AI", "release reader 2"], dead={"revenue_by_product"}) is False
    flow.values = {**held, "b": {"group_key": "kpi_revenue_by_product", "source_accession": "A1"}}
    assert ReleaseFlow._skipped_groups_due(flow, {"notes": ["read by AI", "release reader 2"]}, "A1", spec) is False
    # Never stamped (read before stamping began): left alone, as for every other re-read.
    assert due(["read by AI"]) is False


def test_a_re_read_row_keeps_the_listed_series_its_label_was_stored_under():
    # JPMorgan's 2016 "Middle Market Banking" row was stored as Commercial & Specialized Industries; a re-read that read
    # the table whole labelled it by its own name and split the series.
    from types import SimpleNamespace

    from kpi_extractor.readers.extract import ReadValue
    from kpi_extractor.steps.release_flow import ReleaseFlow

    spec = Spec.model_validate({"groups": [{"key": "coverage", "label": "Banking & Payments Revenue by Client Coverage Segment",
                                             "kind": "revenue_breakdown", "kpis": [
        {"key": "commercial_specialized_industries", "label": "Commercial & Specialized Industries", "unit": "currency"},
        {"key": "corporate_client_banking", "label": "Corporate Client Banking", "unit": "currency"},
        {"key": "other", "label": "Other", "unit": "currency"}]}]})
    group = spec.groups[0]
    stored = {
        "a": {"method": "ai", "group_key": "kpi_coverage", "kpi_key": "commercial_specialized_industries", "locator": {"row_label": "Middle Market Banking"}},
        "b": {"method": "ai", "group_key": "kpi_coverage", "kpi_key": "other", "locator": {"row_label": "Other"}},
        "c": {"method": "ai", "group_key": "kpi_coverage", "kpi_key": "corporate_client_banking", "locator": {"row_label": "Shared Line"}},
        "d": {"method": "ai", "group_key": "kpi_coverage", "kpi_key": "other", "locator": {"row_label": "Shared Line"}},
    }
    def row(label, key):
        return ReadValue(group, KpiSpec(key=key, label=label, unit="currency"), 1.0, "USD", {"row_label": label, "whole_table": True})
    read = [row("Middle Market Banking", "middlemarketbanking"), row("Shared Line", "sharedline"), row("Brand New Line", "brandnewline"),
            ReadValue(group, group.kpis[1], 2.0, "USD", {"row_label": "Corporate Client Banking"})]
    ReleaseFlow._keep_listed_series(SimpleNamespace(values=stored), read)
    assert [item.kpi.key for item in read] == ["commercial_specialized_industries", "sharedline", "brandnewline", "corporate_client_banking"]


def test_reader_5_re_reads_a_release_whose_change_was_explained_by_another_sentence():
    from kpi_extractor.steps.release_flow import stored_reading_fails

    explained = {"method": "ai", "validation_status": "verified", "unit": "currency", "value": 577e6, "kpi_label": "Other Spread Products Inflows",
                 "locator": {"quote": "Other Spread Products 577", "value_text": "577"},
                 "notes": ["changed 3.9x in a quarter", "change explained: Pension Group Annuities: Closed one transaction during the quarter"]}
    assert stored_reading_fails(explained)
    good = {**explained, "notes": ["change explained: Other Spread Products: Record new markets activity, including stable value"]}
    assert not stored_reading_fails(good)
    forecast = {"method": "ai", "validation_status": "verified", "unit": "currency", "value": 12e9, "kpi_label": "AI Semiconductor Revenue",
                "locator": {"quote": "We expect revenue from AI to be $12 billion for fiscal year 2024", "value_text": "$12 billion"}}
    assert stored_reading_fails(forecast)


def test_reason_codes_are_kept_and_unknown_ones_marked_unstated():
    located = ai.Located.model_validate({"missing": ["a.b", "a.c"], "missing_reasons": {"a.b": "related_only", "a.c": "lost"}})
    assert located.missing_reasons == {"a.b": "related_only", "a.c": "unstated"}
    review = ai.Review.model_validate({"choices": {"a.b": "none"}, "reasons": {"a.b": "year_to_date", "a.c": 3}})
    assert review.reasons == {"a.b": "year_to_date", "a.c": "unstated"}
    assert ai.Located.model_validate({"missing": []}).missing_reasons == {}


def test_second_reads_and_reviews_record_why():
    document = parse_document(RELEASE, "https://www.sec.gov/x.htm")
    flash = {"period_end": "2026-06-30", "values": [_quote(document, "technology.n3", "3-nanometer accounted for 20%", "20%")],
             "missing": ["technology.n5"], "missing_reasons": {"technology.n5": "elsewhere"}}
    control = FakeControl({
        ("locate", "flash"): flash,
        ("locate", "reasoning"): {"period_end": "2026-06-30", "values": [], "missing": ["technology.n3"],
                                  "missing_reasons": {"technology.n3": "not_reported", "technology.n5": "not_reported"}},
        ("review", "reasoning"): {"choices": {"technology.n3": "none"}, "reasons": {"technology.n3": "prior_period"}},
    })
    pipeline = _pipeline(control)
    _read, problems, located = pipeline._read("prompt", document, SPEC, EXPECTED)
    assert pipeline.result.second_read_reasons == {"checks_failed": 1}
    assert any("kept neither (prior_period)" in problem for problem in problems)
    # The standing reading's reason wins; the other reader's fills the KPIs it gave none for.
    assert located.missing_reasons == {"technology.n3": "not_reported", "technology.n5": "elsewhere"}


def test_the_second_reader_reads_without_the_first_readings_hints():
    document = parse_document(RELEASE, "https://www.sec.gov/x.htm")
    control = FakeControl({("locate", "flash"): _answer(document), ("locate", "reasoning"): _answer(document)})
    pipeline = _pipeline(control)
    pipeline._read(lambda subset=None, hints=True: f"prompt hints={hints}", document, SPEC, EXPECTED)
    locates = [(reader, user) for purpose, reader, user in control.users if purpose == "locate"]
    assert [reader for reader, _ in locates] == ["flash", "reasoning"]
    assert "hints=True" in locates[0][1] and "hints=False" in locates[1][1]


def test_a_first_quarter_goes_to_the_second_reader_as_not_placed():
    document = parse_document(RELEASE, "https://www.sec.gov/x.htm")
    control = FakeControl({("locate", "flash"): _answer(document), ("locate", "reasoning"): _answer(document)})
    pipeline = _pipeline(control)
    pipeline._read("prompt", document, SPEC, EXPECTED)
    assert pipeline.result.second_read_reasons == {"not_placed": 1}


def test_a_missing_kpi_named_in_a_left_out_part_is_marked_by_code():
    from kpi_extractor.steps.ai_reading import MAX_DOCUMENT_CHARS
    filler = "".join(f"<p>Filler passage {i} {'x' * 900}</p>" for i in range(MAX_DOCUMENT_CHARS // 900 + 5))
    document = parse_document(RELEASE + filler + "<p>Last of all, 5-nanometer accounted for 33%.</p>", "https://www.sec.gov/x.htm")
    pipeline = _pipeline(FakeControl({}))
    first = [key for key in document.order[:3]]
    pipeline._prompt_documents[str(id(document))] = document.render_ids(set(first), MAX_DOCUMENT_CHARS, opening=3)
    spec = Spec.model_validate({"groups": [{"key": "technology", "label": "Revenue by Technology", "kind": "mix", "kpis": [
        {"key": "n5", "label": "5-nanometer accounted", "unit": "percent"}, {"key": "n9", "label": "9-nanometer share", "unit": "percent"}]}]})
    assert pipeline._left_out_naming(document, spec, ["technology.n5", "technology.n9"]) == {"technology.n5"}
    whole = parse_document(RELEASE, "https://www.sec.gov/x.htm")
    pipeline._prompt_documents[str(id(whole))] = whole.render()
    assert pipeline._left_out_naming(whole, spec, ["technology.n5"]) == set()


YEAR_TABLE = """
<p>Results for the quarter ended June 30, 2026.</p>
<table><tr><td></td><td>Three Months Ended June 30,</td><td></td></tr>
<tr><td></td><td>2026</td><td>2025</td></tr>
<tr><td>3nm</td><td>30%</td><td>20%</td></tr><tr><td>5nm</td><td>33%</td><td>40%</td></tr><tr><td>Other</td><td>37%</td><td>40%</td></tr></table>
"""


def test_a_year_ago_column_is_dropped_by_its_header_and_read_again():
    from kpi_extractor.readers.extract import header_contradicts
    document = parse_document(YEAR_TABLE, "https://www.sec.gov/x.htm")
    table = next(iter(document.tables.values()))
    assert header_contradicts(table, 2, 2, EXPECTED).startswith("column headed 2025-06-30")
    assert header_contradicts(table, 2, 1, EXPECTED) is None
    cells = lambda col: {"period_end": "2026-06-30", "values": [
        {"kpi": f"technology.{key}", "table": table.id, "row": row, "col": col, "scale": 1} for key, row in (("n3", 2), ("n5", 3), ("other", 4))]}
    control = FakeControl({("locate", "flash"): cells(2), ("locate", "reasoning"): cells(1)})
    read, problems, _ = _pipeline(control)._read("prompt", document, SPEC, EXPECTED)
    assert {item.kpi.key: item.value for item in read} == {"n3": 30, "n5": 33, "other": 37}
    assert any("column headed 2025-06-30" in problem for problem in problems)


def test_fiscal_years_named_ahead_of_the_calendar_never_contradict():
    from kpi_extractor.readers.extract import header_contradicts
    html = "<table><tr><td></td><td>Q1 FY2027</td><td>Q1 FY2026</td></tr><tr><td>iPhone</td><td>80</td><td>70</td></tr></table>"
    table = next(iter(parse_document(html, "https://www.sec.gov/x.htm").tables.values()))
    assert header_contradicts(table, 1, 1, date(2026, 12, 26)) is None
    assert header_contradicts(table, 1, 2, date(2026, 12, 26)) is None  # FY2026 is the quarter's calendar year: not proof


def test_row_labels_are_read_back_against_the_cell():
    from kpi_extractor.readers.extract import labels_agree
    assert labels_agree("Wafer", "Wafer revenue") and labels_agree("High Performance Computing", "High performance computing (1)")
    assert labels_agree(None, "Wafer") and labels_agree("Wafer", "")
    assert not labels_agree("5nm", "3nm") and not labels_agree("Smartphone", "Internet of Things")
    document = parse_document(YEAR_TABLE, "https://www.sec.gov/x.htm")
    table = next(iter(document.tables.values()))
    located = ai.Located.model_validate({"period_end": "2026-06-30", "values": [
        {"kpi": "technology.n3", "table": table.id, "row": 3, "col": 1, "scale": 1, "row_label": "3nm"},
        {"kpi": "technology.n5", "table": table.id, "row": 3, "col": 1, "scale": 1, "row_label": "5nm"}]})
    read, problems = read_values(document, SPEC, located, None)
    assert [item.kpi.key for item in read] == ["n5"]
    assert any("row mismatch" in problem and "'5nm'" in problem for problem in problems)
    whole = ai.Located.model_validate({"period_end": "2026-06-30", "tables": [
        {"group": "technology", "table": table.id, "col": 1, "first_row": 2, "last_row": 4, "first_label": "5nm", "last_label": "Other"}]})
    read, problems = read_values(document, SPEC, whole, None)
    assert read == [] and any("row mismatch" in problem for problem in problems)


def test_prompt_scores_count_what_production_would_keep():
    from kpi_extractor.evals.prompt_eval import summarize
    summary = summarize({
        "review": [{"wrong_kind": "year-ago column", "outcome": "right"}, {"wrong_kind": "another row", "outcome": "planted"}],
        "select": [{"needed": 3, "select_kept": 2, "with_names_kept": 3}]})
    assert summary["review"]["right"] == 1 and summary["review"]["planted"] == 1
    assert summary["select"]["documentsComplete"] == 1


def test_an_explanation_must_give_a_cause_and_not_show_a_small_change():
    from kpi_extractor.readers.extract import explanation_supports, previous_from_jump
    assert previous_from_jump("changed 1.9x in a quarter", 190) == 100
    assert previous_from_jump("moved +3.0 points in a quarter", 40) == 37
    restated = "AUM was $233.8 billion as of September 30, 2020 compared to $221.8 billion as of June 30, 2020."
    assert not explanation_supports(restated, "Assets Under Management (AUM)", 233.8e9, 123e9)
    assert explanation_supports(restated, "Assets Under Management (AUM)", 233.8e9, 123e9, strict=False)  # reader 5's rule
    cause = "In real estate, we raised $7.1 billion of capital, including $5.9 billion for the fifth vintage of our flagship fund."
    assert explanation_supports(cause, "Real Estate Fundraising", 7.1e9, 2.0e9)
    assert not explanation_supports("Unit case volume declined 1% for the quarter.", "Unit Case Volume Growth", -1, -5)


def test_fresh_lists_are_scored_against_the_owners():
    from kpi_extractor.evals.evaluate import score_lists
    owner = {"X": {"groups": [{"key": "g", "kpis": [{"key": "a", "label": "Cloud"}, {"key": "b", "label": "Devices"}]}]}}
    fresh = {"X": {"groups": [{"key": "g", "kpis": [{"key": "a", "label": "Cloud (in millions)"}, {"key": "c", "label": "Operating income"}]}]}}
    lists = score_lists(fresh, owner)
    assert lists["precision"] == 0.5 and lists["recall"] == 0.5 and lists["byCompany"]["X"]["notKept"] == ["Operating income"]


def test_a_scale_must_be_stated_by_the_document():
    from kpi_extractor.readers.extract import SCALE_NOT_STATED
    html = """<table><tr><td></td><td>GDV (Bil.)</td><td>Purchase Trans. (Mil.)</td><td>Volume</td></tr>
    <tr><td>Worldwide</td><td>2,952</td><td>59,480</td><td>2,483</td></tr></table>"""
    document = parse_document(html, "https://www.sec.gov/x.htm")
    first = next(iter(document.tables))
    other = parse_document("<table><tr><td>($ millions)</td><td>3Q 2026</td></tr><tr><td>Advisory</td><td>$887</td></tr></table>",
                           "https://www.sec.gov/y.htm")
    second = next(iter(other.tables))
    spec = Spec.model_validate({"groups": [{"key": "ops", "label": "Operating", "kind": "metric", "kpis": [
        {"key": "gdv", "label": "GDV", "unit": "currency"}, {"key": "trans", "label": "Purchase Transactions", "unit": "count"},
        {"key": "pv", "label": "Purchase Volume", "unit": "currency"}, {"key": "pv2", "label": "Volume", "unit": "currency"},
        {"key": "adv", "label": "Advisory", "unit": "currency"}]}]})
    located = ai.Located.model_validate({"period_end": "2026-09-30", "values": [
        {"kpi": "ops.gdv", "table": first, "row": 1, "col": 1, "scale": 1e6},  # the column says billions: code wins
        {"kpi": "ops.trans", "table": first, "row": 1, "col": 2, "scale": 1},
        {"kpi": "ops.pv", "table": first, "row": 1, "col": 3, "scale": 1e9},  # no words state it
        {"kpi": "ops.pv2", "table": first, "row": 1, "col": 3, "scale": 1e9, "scale_text": "(Bil.)"}]})  # quoted, in the table
    read, _ = read_values(document, spec, located, "USD")
    values = {item.kpi.key: item for item in read}
    advisory, _ = read_values(other, spec, ai.Located.model_validate({"period_end": "2026-09-30", "values": [
        {"kpi": "ops.adv", "table": second, "row": 1, "col": 1, "scale": 1}]}), "USD")
    assert values["gdv"].value == 2952e9 and values["trans"].value == 59480e6 and advisory[0].value == 887e6
    assert values["pv"].status == "needs_review" and SCALE_NOT_STATED in values["pv"].notes
    assert values["pv2"].status == "verified" and values["pv2"].value == 2483e9


def test_a_removed_group_proposed_again_is_counted():
    from kpi_extractor.evals.evaluate import proposed_again
    removed = [{"symbol": "X", "key": "seg", "label": "Revenue by Segment", "kpis": ["Optum Health", "Optum Insight", "Optum Rx"]}]
    owner = {"X": {"groups": [{"label": "Revenue by Customer Type", "kpis": []}]}}
    again = {"X": {"groups": [{"label": "Segment Revenue", "kpis": [{"label": "Optum Health"}, {"label": "Optum Rx"}]}]}}
    kept = {"X": {"groups": [{"label": "Revenue by Customer Type", "kpis": [{"label": "Optum Health"}, {"label": "Optum Rx"}]}]}}
    assert proposed_again(again, owner, removed) == ["X: Segment Revenue (removed Revenue by Segment)"]
    assert proposed_again(kept, owner, removed) == []


def test_a_kpi_retires_only_after_three_quarters_without_a_figure():
    def stored(kpi, period_end, status="verified"):
        return {"group_key": "kpi_operating", "kpi_key": kpi, "fiscal_year": "2026", "fiscal_period": "Q1", "period_end": period_end,
                "method": "ai", "validation_status": status, "value": 1.0}
    pipeline = _pipeline(FakeControl({}), [stored("recent", "2026-03-31"), stored("old", "2025-06-30"),
                                           stored("rejected_only", "2026-03-31", "rejected")])
    kept = pipeline._long_absent(["operating.recent", "operating.old", "operating.never", "operating.rejected_only"], "2026-09-30")
    assert kept == ["operating.old", "operating.never", "operating.rejected_only"]


def test_a_kpi_is_looked_for_and_kept_only_in_its_reported_periods():
    from kpi_extractor.steps.kpi_list import OUTSIDE_REPORTED_PERIODS
    spec = Spec.model_validate({"groups": [{"key": "operating", "label": "Operating", "kind": "metric", "kpis": [
        {"key": "advisors", "label": "Client Advisors", "unit": "count", "since": "2023-03-31"},
        {"key": "asia", "label": "Asia", "unit": "currency", "until": "2017-12-31"}]}]})
    assert [k.key for g in ai.for_period(spec, date(2016, 12, 31)).groups for k in g.kpis] == ["asia"]
    assert [k.key for g in ai.for_period(spec, date(2024, 3, 31)).groups for k in g.kpis] == ["advisors"]
    assert ai.for_period(spec, date(2020, 6, 30)).groups == []

    def row(kpi, end, status="verified", notes=(), decision=None):
        return {"group_key": "kpi_operating", "kpi_key": kpi, "fiscal_year": end[:4], "fiscal_period": "Q4", "period_end": end,
                "method": "ai", "validation_status": status, "value": 1.0, "notes": list(notes), "owner_decision": decision,
                "source_url": "https://www.sec.gov/x.htm"}
    stored = [row("advisors", "2022-12-31"), row("advisors", "2023-03-31"), row("advisors", "2021-12-31", decision="confirmed"),
              row("asia", "2018-12-31", "rejected", [OUTSIDE_REPORTED_PERIODS])]
    pipeline = _pipeline(FakeControl({}), stored)
    sent = []
    pipeline.store.write = sent.extend
    wider = Spec.model_validate({"groups": [{"key": "operating", "label": "Operating", "kind": "metric", "kpis": [
        {"key": "advisors", "label": "Client Advisors", "unit": "count", "since": "2023-03-31"},
        {"key": "asia", "label": "Asia", "unit": "currency", "until": "2018-12-31"}]}]})
    pipeline._apply_windows(wider)
    by = {(v["kpi_key"], v["period_end"]): v["validation_status"] for v in sent}
    # Before its definition: set aside (the owner's own decision stays); a period opened again comes back to review.
    assert by == {("advisors", "2022-12-31"): "rejected", ("asia", "2018-12-31"): "needs_review"}
    assert pipeline.store._in_window(row("advisors", "2023-03-31")) and not pipeline.store._in_window(row("advisors", "2022-06-30"))


def test_a_trial_scores_what_a_new_company_would_store():
    from kpi_extractor.pipeline import SymbolResult
    from kpi_extractor.evals.trial import audit_sample, company_report, summarize

    def value(kpi, period, status, notes=()):
        return {"group_key": "kpi_operating", "group_label": "Operating", "kpi_key": kpi, "kpi_label": kpi, "fiscal_year": "2026",
                "fiscal_period": period, "period_end": "2026-06-30", "validation_status": status, "value": 1.0, "method": "ai",
                "notes": list(notes), "locator": {"quote": "q"}, "source_url": "https://www.sec.gov/x.htm"}
    values = [value("a", "Q1", "verified"), value("b", "Q1", "verified"), value("a", "Q2", "verified"),
              value("b", "Q2", "needs_review", ["changed 1.9x in a quarter"]), value("c", "Q2", "rejected"),
              {**value("seg", "Q2", "verified"), "group_key": "products"}]
    filings = [{"accession": "1", "status": "processed", "notes": ["read by AI", "missing reasons: operating.d=elsewhere, operating.e=not_reported",
                                                                   "second read: not_placed"]}]
    spec = {"groups": [{"label": "Operating", "kpis": [{"key": "a"}, {"key": "b"}]}]}
    report = company_report("X", SymbolResult("X", ai_calls=7, replayed_reads=2, flash_only_reads=1, second_reads=1), values, filings, spec)
    assert report["reads"] == {"code": 2, "oneAi": 1, "twoAi": 1}
    assert report["aiFigures"] == {"verified": 3, "needs_review": 1, "rejected": 1} and report["xbrlFigures"] == 1
    assert report["autoAccepted"] == 0.75 and report["quarters"] == 2 and report["reviewItemsPerQuarter"] == 0.5
    assert report["reviewReasons"] == {"changed # in a quarter": 1}
    assert report["missingReasons"] == {"elsewhere": 1, "not_reported": 1} and report["secondReadReasons"] == {"not_placed": 1}
    summary = summarize([report])
    assert summary["autoAccepted"] == 0.75 and summary["companyQuarters"] == 2 and summary["aiCalls"] == 7
    assert summary["codeShare"] == 0.5 and summary["aiCallsPerCompany"] == 7 and summary["aiCallsPerQuarter"] == 3.5
    from kpi_extractor.evals.trial import reading_patterns
    patterns = reading_patterns({"X": values})
    assert len(patterns) == sum(1 for v in values if v["group_key"].startswith("kpi_") and v["validation_status"] == "verified"
                                and v.get("method") == "ai")
    sample = audit_sample({"X": values}, 2, seed=1)
    assert len(sample) == 2 and all(item["symbol"] == "X" and item["where"] == "q" for item in sample)


def test_a_percentage_takes_its_sign_from_a_heading_row_above_it():
    html = """<table><tr><td></td><td>12 Weeks Ended 6/14/2025</td><td></td></tr><tr><td></td><td>PFNA</td><td>Total</td></tr>
    <tr><td>Organic Revenue % Change</td><td>(2)</td><td>2</td></tr><tr><td>Impact on % Change of:</td><td></td><td></td></tr>
    <tr><td>Organic volume change (d)</td><td>(1.5)</td><td>(1.5)</td></tr></table>"""
    from kpi_extractor.readers.extract import column_dates
    document = parse_document(html, "https://www.sec.gov/x.htm")
    table = next(iter(document.tables.values()))
    spec = Spec.model_validate({"groups": [{"key": "ops", "label": "Operating", "kind": "metric", "kpis": [
        {"key": "volume", "label": "Organic Volume Change (PFNA)", "unit": "percent"}]}]})
    located = ai.Located.model_validate({"period_end": "2025-06-14", "values": [
        {"kpi": "ops.volume", "table": table.id, "row": 4, "col": 1, "scale": 1, "row_label": "Organic volume change (d)"}]})
    read, problems = read_values(document, spec, located, None)
    assert [item.value for item in read] == [-1.5] and not problems
    assert column_dates(table, 4, 1)[0] == [date(2025, 6, 14)]


def test_an_amount_no_filing_words_scale_is_held_whatever_its_size():
    # Unilever's Q3 segment turnover, printed in millions without saying so, was read as EUR 3,477: once held for being
    # far from its other periods, now held because nothing in the filing states its scale (owner, 2026-11-16). An
    # amount in a table that states its scale stands, however far it is from its past.
    from kpi_extractor.ai import Located, Locator
    from kpi_extractor.rules.scale import SCALE_NOT_STATED
    spec = Spec.model_validate({"groups": [{"key": "segments", "label": "Revenue by Segment", "kind": "metric",
                                            "kpis": [{"key": "beauty", "label": "Beauty", "unit": "currency"}]}]})
    for html, scale, held in (("<table><tr><td></td><td>Q3 2026</td></tr><tr><td>Beauty</td><td>3,477</td></tr></table>", 1, True),
                              ("<table><tr><td>(in millions)</td><td>Q3 2026</td></tr><tr><td>Beauty</td><td>3,477</td></tr></table>",
                               1e6, False)):
        document = parse_document(html, "https://www.sec.gov/x.htm")
        table = next(iter(document.tables))
        located = Located(period_end="2026-09-30", values=[Locator(kpi="segments.beauty", table=table, row=1, col=1,
                                                                   row_label="Beauty", scale=1)])
        [item], _ = read_values(document, spec, located, "EUR")
        assert item.value == 3477.0 * scale and (SCALE_NOT_STATED in item.notes) == held

def test_a_breakdown_its_year_ago_column_confirms_needs_no_xbrl_total():
    def row(kpi, value, agrees, group="kpi_streaming", method="ai", kind="revenue_breakdown", total=5486e6, label="Subscription"):
        return {"group_key": group, "group_label": "Streaming", "group_kind": kind, "kpi_key": kpi, "kpi_label": label, "fiscal_year": "2026",
                "fiscal_period": "Q2", "period_end": "2026-03-28", "method": method, "validation_status": "verified", "value": value,
                "notes": [], "locator": {"total": total, **({"year_ago_agrees": True} if agrees else {})}}
    revenue = row("total", 23.6e9, False, group="segments", method="xbrl", total=23.6e9, label="Entertainment")
    held = _pipeline(FakeControl({}), [revenue, row("subs", 4708e6, False), row("ads", 778e6, False)])._anchor_ai_breakdowns()
    assert len(held) == 2 and all(v["validation_status"] == "needs_review" for v in held)
    agreed = _pipeline(FakeControl({}), [revenue, row("subs", 4708e6, True), row("ads", 778e6, True)])._anchor_ai_breakdowns()
    assert agreed == []


def test_a_figure_the_next_years_release_gives_otherwise_is_held_not_set_aside():
    # Goldman's 2022 Q1 Equity underwriting, $261 million as its release stated it, recast to $276 million a year later.
    from kpi_extractor.steps.shared import held_for_later
    row = {"kpi_key": "equity_underwriting", "value": 261e6, "validation_status": "needs_review", "notes": ["parts differ from the total by 30.6%"]}
    held = held_for_later(row, [276e6, 183e6], "checked against b")
    assert held["validation_status"] == "needs_review" and held["value"] == 261e6
    assert held["notes"][1:] == ["the next year's release gives 2.76e+08, 1.83e+08 for this line: restated, or misread", "checked against b"]


def test_qwen_profiles_choose_the_model_per_call(monkeypatch):
    from kpi_extractor.ops.control import ai_provider
    monkeypatch.setenv("KPI_AI_PROFILE", "flash-high")
    assert (ai_provider(False), ai_provider(True)) == ("deepseek", "deepseek")
    monkeypatch.setenv("KPI_AI_PROFILE", "qwen")
    assert (ai_provider(False), ai_provider(True)) == ("qwen", "qwen")
    monkeypatch.setenv("KPI_AI_PROFILE", "mixed")  # DeepSeek reads first; Qianwen reads again and reviews
    assert (ai_provider(False), ai_provider(True)) == ("deepseek", "qwen")


def test_a_row_whose_year_ago_cell_contradicts_last_years_figure_is_not_the_kpis_place():
    """Uber's Q1 2026 release: "Freight" under Revenue (1,260 a year ago) sits where Q4's release, with one table more, had
    "Freight" under Gross Bookings; the bookings stored for Q1 2025 (1,259) rule the row out. A rounded cell ($28.4
    billion) does not contradict the exact figure stored for it (28,354 million)."""
    from kpi_extractor.readers.replay import chosen_by_number
    from kpi_extractor.steps.replay_reading import ReplayReading
    html = ("<table><tr><td></td><td>Three Months Ended March 31,</td><td></td></tr>"
            "<tr><td>(In millions)</td><td>2025</td><td>2026</td></tr>"
            "<tr><td>Revenue:</td><td></td><td></td></tr>"
            "<tr><td>Freight</td><td>1,260</td><td>1,337</td></tr></table>"
            "<table><tr><td></td><td>Three Months Ended March 31,</td><td></td></tr>"
            "<tr><td>(In billions)</td><td>2025</td><td>2026</td></tr>"
            "<tr><td>Remaining performance obligations</td><td>$28.4</td><td>$30.1</td></tr></table>")
    document = parse_document(html, "https://www.sec.gov/x.htm")
    first, second = list(document.tables)
    freight = SimpleNamespace(value=1_337e6, locator={"table": first, "row": 3, "col": 2, "row_label": "Freight"})
    rpo = SimpleNamespace(value=30.1e9, locator={"table": second, "row": 2, "col": 2})
    # Asked only of a place taken by last quarter's table number alone (a row restated since is otherwise the KPI's).
    assert not ReplayReading._year_ago_contradicts(freight, document, 1_259e6)
    chosen_by_number(document).update({(first, 3, 2), (second, 2, 2)})
    assert ReplayReading._year_ago_contradicts(freight, document, 1_259e6)
    assert not ReplayReading._year_ago_contradicts(freight, document, 1_260e6)
    assert not ReplayReading._year_ago_contradicts(freight, document, None)
    assert not ReplayReading._year_ago_contradicts(rpo, document, 28_354e6)
    assert ReplayReading._year_ago_contradicts(rpo, document, 27_900e6)


def test_two_listed_metrics_read_from_one_cell_are_both_held():
    """Exxon: six listed metrics each read from the capital expenditure table's "Worldwide" row (7,159). A found row on a
    listed metric's cell is its copy and holds nothing."""
    from kpi_extractor.ai import GroupSpec
    from kpi_extractor.quality.checks import SHARED_CELL, validate_groups
    group = GroupSpec.model_validate({"key": "operating", "label": "Operating", "kind": "metric", "kpis": [
        {"key": "crude", "label": "Crude production", "unit": "count"}, {"key": "throughput", "label": "Refinery throughput", "unit": "count"},
        {"key": "chemicals", "label": "Chemical sales", "unit": "count"}]})
    kpis = {kpi.key: kpi for kpi in group.kpis}
    item = lambda key, row, kpi=None: SimpleNamespace(group=group, kpi=kpi or kpis[key], value=7159.0, is_total=False,
                                                      status="verified", notes=[],
                                                      locator={"table": "A_T32", "row": row, "col": 0})
    crude, throughput, chemicals = item("crude", 19), item("throughput", 19), item("chemicals", 12)
    validate_groups([crude, throughput, chemicals], {})
    assert (crude.status, throughput.status, chemicals.status) == ("needs_review", "needs_review", "verified")
    assert crude.notes == [SHARED_CELL]
    # A found row (not on the list) on a listed metric's cell is its copy.
    from kpi_extractor.ai import KpiSpec
    listed, copy_ = item("crude", 7), item("x", 7, KpiSpec(key="worldwide", label="Worldwide", unit="count"))
    validate_groups([listed, copy_], {})
    assert listed.status == "verified" and copy_.status == "verified"


def test_a_rounded_cell_read_in_full_elsewhere_still_holds_the_other_metric_read_there():
    """Truist: its summary's "Deposits" row is the average; average and period-end deposits were both read from it. The
    average, read in full on its own row, leaves the cell; the period-end figure left there is held."""
    from kpi_extractor.ai import GroupSpec
    from kpi_extractor.quality.checks import SHARED_CELL, validate_groups
    group = GroupSpec.model_validate({"key": "operating", "label": "Operating", "kind": "metric", "kpis": [
        {"key": "average_deposits", "label": "Average Deposits", "unit": "currency"},
        {"key": "total_deposits", "label": "Total Deposits", "unit": "currency"}]})
    kpis = {kpi.key: kpi for kpi in group.kpis}
    average = SimpleNamespace(group=group, kpi=kpis["average_deposits"], value=396_600e6, is_total=False, status="verified",
                              notes=[], locator={"table": "A_T13", "row": 6, "col": 1,
                                                 "rounded_from": {"table": "A_T1", "row": 32, "col": 1, "figure": "397"}})
    total = SimpleNamespace(group=group, kpi=kpis["total_deposits"], value=397e9, is_total=False, status="verified",
                            notes=[], locator={"table": "A_T1", "row": 32, "col": 1})
    validate_groups([average, total], {})
    assert (average.status, total.status) == ("verified", "needs_review") and total.notes == [SHARED_CELL]


def test_loose_lines_join_operating_metrics_not_a_metric_breakdown():
    from kpi_extractor.ai import normalize_spec
    aum = {"key": "aum_by_asset_class", "label": "AUM by Asset Class", "kind": "metric",
           "kpis": [{"key": "credit", "label": "Credit", "unit": "currency"}, {"key": "equity", "label": "Equity", "unit": "currency"}]}
    operating = {"key": "operating", "label": "Operating Metrics", "kind": "metric", "kpis": [{"key": "aum", "label": "AUM", "unit": "currency"}]}
    lone = {"key": "ai_revenue", "label": "AI Revenue", "kind": "revenue_breakdown", "kpis": [{"key": "ai", "label": "AI Revenue", "unit": "currency"}]}
    spec = normalize_spec(Spec.model_validate({"groups": [aum, operating, lone]}))
    assert [(g.key, [k.key for k in g.kpis]) for g in spec.groups] == [("aum_by_asset_class", ["credit", "equity"]), ("operating", ["aum", "ai"])]


def test_rates_named_like_an_xbrl_breakdown_measure_something_else():
    # Caterpillar's Construction Industries dealer retail sales growth, by the regions its XBRL sales are tagged by.
    from kpi_extractor.steps.kpi_list import repeats_xbrl
    regions = [("north_america", "North America"), ("latin_america", "Latin America"), ("eame", "EAME"), ("asia_pacific", "Asia/Pacific")]
    covered = [{"northamerica", "latinamerica", "eame", "asiapacific"}]

    def group(kind, unit):
        return ai.GroupSpec.model_validate({"key": "ci", "label": "Construction Industries Retail Sales Growth", "kind": kind,
                                            "kpis": [{"key": k, "label": label, "unit": unit} for k, label in regions]})

    assert not repeats_xbrl(group("metric", "percent"), covered)
    assert repeats_xbrl(group("metric", "currency"), covered)
    assert repeats_xbrl(group("mix", "percent"), covered)  # shares of the tagged breakdown add nothing
