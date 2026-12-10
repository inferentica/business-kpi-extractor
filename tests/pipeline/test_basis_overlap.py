"""Two bases of one breakdown never served together. Adobe's Q4 FY2026 release printed its customer groups on the old
basis (Business Professionals & Consumers, Creative & Marketing Professionals) and on the next year's (Productivity, a
rename; Creativity and CXO, a split): the five lines stored for one quarter made the table twice its total (2026-12-10).
The owner fixed the list with `since`/`until`, relabelled the renamed line and took `productivity` off. Every write is
kept to the list's periods, from the start of a run; a new figure whose period's served lines then overshoot their
total is held, whichever step wrote it; an audit never adds back a key the owner took off."""
from types import SimpleNamespace

from kpi_extractor import ai
from kpi_extractor.ai import Spec
from kpi_extractor.pipeline import SymbolPipeline
from kpi_extractor.store import CompanyStore

G = "kpi_revenue_by_customer_group"
TOTAL = 6_650_000_000.0

# The list as the owner left it (business_kpi_specs ADBE v4, 2026-12-10).
SPEC = Spec.model_validate({"groups": [{"key": "revenue_by_customer_group", "label": "Revenue by Customer Group",
                                        "kind": "revenue_breakdown", "total_kpi": "total_customer_group_subscription_revenue",
                                        "kpis": [
    {"key": "business_professionals_consumers", "label": "Productivity (formerly Business Professionals & Consumers)",
     "unit": "currency"},
    {"key": "creative_marketing_professionals", "label": "Creative & Marketing Professionals", "unit": "currency",
     "until": "2026-08-28"},
    {"key": "total_customer_group_subscription_revenue", "label": "Total Customer Group Subscription Revenue",
     "unit": "currency"},
    {"key": "creativity", "label": "Creativity", "unit": "currency", "since": "2026-11-27"},
    {"key": "cxo", "label": "CXO", "unit": "currency", "since": "2026-11-27"}]}]})


def _row(kpi, value, status="verified", decision=None, period=("2026", "Q4", "2026-11-27"), **extra):
    return {"group_key": G, "kpi_key": kpi, "fiscal_year": period[0], "fiscal_period": period[1], "period_end": period[2],
            "group_label": "Revenue by Customer Group", "group_kind": "revenue_breakdown", "kpi_label": kpi, "unit": "currency",
            "currency": "USD", "value": value, "method": "ai", "validation_status": status, "owner_decision": decision,
            "source_accession": "0000796343-26-000177", "source_url": "https://www.sec.gov/adbe.htm",
            "locator": {"total": TOTAL}, "notes": [], **extra}


# Q4 FY2026 as repaired in production: Productivity (formerly BP&C), Creativity and CXO served; C&MP and the `productivity`
# duplicate set aside.
REPAIRED = [_row("business_professionals_consumers", 1_950_000_000.0),
            _row("creative_marketing_professionals", 4_700_000_000.0, "rejected", "rejected"),
            _row("creativity", 3_010_000_000.0, decision="corrected"), _row("cxo", 1_690_000_000.0, decision="corrected"),
            _row("productivity", 1_950_000_000.0, "rejected")]


class Control:
    def __init__(self):
        self.calls = []

    def call(self, operation, **payload):
        self.calls.append((operation, payload))
        return {}


def _store(values=REPAIRED):
    store = CompanyStore(Control(), "ADBE", SimpleNamespace(values=0, filings=0, needs_review=0, errors=[]), log=lambda *_: None)
    store.load([dict(v) for v in values])
    pipeline = SimpleNamespace(store=store)
    SymbolPipeline._list_bounds(pipeline, SPEC)
    return store


def _sent(store):
    return {(v["kpi_key"], v["fiscal_period"]): v for _, payload in store.control.calls for v in payload.get("values", [])}


def test_a_new_line_of_the_other_basis_is_held_not_served():
    store = _store()
    # A later step writes the renamed line again under its own key (the year-ago column, an audit's re-added key).
    store.write([_row("productivity", 1_950_000_000.0)])
    sent = _sent(store)[("productivity", "Q4")]
    assert sent["validation_status"] == "needs_review"
    assert "parts differ from the total by 29.3%" in sent["notes"]
    # The served lines stay as the owner left them.
    assert store.values[(G, "creativity", "2026", "Q4")]["validation_status"] == "verified"


def test_a_line_outside_its_reported_periods_is_not_kept_even_before_the_list_is_settled():
    store = _store()
    store.write([_row("creative_marketing_professionals", 4_700_000_000.0)])  # Q4 is after its `until`
    store.write([_row("creativity", 2_900_000_000.0, period=("2026", "Q1", "2026-02-27"))])  # before its `since`
    assert not _sent(store)


def test_figures_that_tie_to_their_total_are_written_as_read():
    store = _store([])
    store.write([_row("business_professionals_consumers", 1_950_000_000.0), _row("creativity", 3_010_000_000.0),
                 _row("cxo", 1_690_000_000.0)])
    assert {k: v["validation_status"] for k, v in _sent(store).items()} == {
        ("business_professionals_consumers", "Q4"): "verified", ("creativity", "Q4"): "verified", ("cxo", "Q4"): "verified"}


def test_the_repaired_quarter_replays_unchanged():
    # The production repair written again as it stands (a re-read of the release): nothing is held or set aside.
    store = _store([])
    store.write([dict(v) for v in REPAIRED])
    sent = _sent(store)
    assert {k: v["validation_status"] for k, v in sent.items()} == {
        (v["kpi_key"], "Q4"): v["validation_status"] for v in REPAIRED}


def test_the_list_total_line_and_parents_are_not_parts():
    store = _store([])
    store.write([_row("total_customer_group_subscription_revenue", TOTAL), _row("business_professionals_consumers", 1_950_000_000.0),
                 _row("creativity", 3_010_000_000.0), _row("cxo", 1_690_000_000.0)])
    assert all(v["validation_status"] == "verified" for v in _sent(store).values())


def test_an_audit_never_adds_back_a_key_the_owner_took_off():
    pipeline = SimpleNamespace(values={(v["group_key"], v["kpi_key"], v["fiscal_year"], v["fiscal_period"]): v for v in REPAIRED},
                               symbol="ADBE", log=lambda *_: None)
    pipeline._leave_out = lambda lines: pipeline.__dict__.setdefault("left", []).extend(lines)
    answer = ai.Maintenance.model_validate({"add_kpis": {"revenue_by_customer_group": [
        {"key": "productivity", "label": "Productivity", "unit": "currency"},
        {"key": "digital_experience", "label": "Digital Experience", "unit": "currency"}]}})
    kept = SymbolPipeline._not_taken_off(pipeline, SPEC, answer.add_kpis)
    assert [k.key for k in kept["revenue_by_customer_group"]] == ["digital_experience"]
    assert [(line["key"], line["source"]) for line in pipeline.left] == [("productivity", "audit")]


def test_lines_read_against_a_subtotal_are_not_parts_of_the_total():
    # JPMorgan's revenue by product: fee lines carry their parent's total (noninterest revenue), net interest income the
    # whole: replayed over every served AI breakdown in production (11,688 rows, 2026-12-10), none was held.
    spec = Spec.model_validate({"groups": [{"key": "revenue_by_product", "label": "Revenue", "kind": "revenue_breakdown",
                                            "total_kpi": "total_net_revenue", "kpis": [
        {"key": "noninterest_revenue", "label": "Noninterest Revenue", "unit": "currency"},
        {"key": "fees", "label": "Fees", "unit": "currency", "parent": "noninterest_revenue"},
        {"key": "trading", "label": "Trading", "unit": "currency", "parent": "noninterest_revenue"},
        {"key": "net_interest_income", "label": "Net Interest Income", "unit": "currency"},
        {"key": "total_net_revenue", "label": "Total Net Revenue", "unit": "currency"}]}]})
    store = CompanyStore(Control(), "JPM", SimpleNamespace(values=0, filings=0, needs_review=0, errors=[]), log=lambda *_: None)
    SymbolPipeline._list_bounds(SimpleNamespace(store=store), spec)
    group = "kpi_revenue_by_product"
    rows = [{**_row(k, v), "group_key": group, "locator": loc} for k, v, loc in [
        ("noninterest_revenue", 24.0, {}), ("fees", 10.0, {"total": 24.0}), ("trading", 14.0, {"total": 24.0}),
        ("net_interest_income", 26.0, {"total": 50.0})]]
    store.write(rows)
    assert all(v["validation_status"] == "verified" for v in _sent(store).values())
