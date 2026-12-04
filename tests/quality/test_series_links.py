"""quality.series_links: links that weak signals suggest are noted, never applied; a period that would count a figure
twice is held; rows the owner decided are never touched."""
from types import SimpleNamespace

from kpi_extractor.pipeline import SymbolPipeline
from kpi_extractor.quality.reasons import IDENTITY_HOLDS, IDENTITY_UNPROVEN, OTHER_PART_NOTE, has, is_
from kpi_extractor.quality.series_links import held, link_note, proposed, same_reading_twice
from kpi_extractor.readers.segment_income import GROUP_KEY as INCOME_GROUP, LEFT_OVER_KEY


class Control:
    def call(self, operation, **payload):
        return {}


def row(key, value, accession="a", locator=None, status="verified", **extra):
    return {"group_key": "products", "group_kind": "revenue_breakdown", "kpi_key": key, "kpi_label": key,
            "fiscal_year": "2024", "fiscal_period": "Q2", "period_end": "2024-06-30", "method": "xbrl",
            "validation_status": status, "value": value, "source_accession": accession,
            "locator": {"member": f"x:{key}Member"} if locator is None else locator, "notes": [], **extra}


def by_key(values):
    return {(v["group_key"], v["kpi_key"], v["fiscal_year"], v["fiscal_period"]): v for v in values}


def test_the_notes_are_an_aside_and_a_hold_no_later_filing_proves():
    assert is_(link_note("search", "a shared XBRL member"), "link_proposed")
    assert has([IDENTITY_UNPROVEN], "identity_unproven") and IDENTITY_UNPROVEN in IDENTITY_HOLDS


def test_a_proposal_keeps_the_row_once_and_never_touches_the_owners():
    plain, owned = row("a", 1.0), row("b", 2.0, owner_decision="confirmed")
    noted = proposed([plain, owned], "c", "equal figures")
    assert noted == [{**plain, "notes": ["may continue as c (equal figures)"]}]
    assert proposed(noted, "c", "equal figures") == []


def test_a_held_period_holds_every_other_verified_row_but_the_owners():
    twin, other, owned = row("a", 1.0), row("b", 2.0), row("c", 3.0, owner_decision="confirmed")
    out = held([twin], [twin, other, owned], "z", "equal figures")
    assert [(v["kpi_key"], v["validation_status"], v["notes"]) for v in out] == [
        ("a", "needs_review", [IDENTITY_UNPROVEN, "may continue as z (equal figures)"]),
        ("b", "needs_review", [OTHER_PART_NOTE])]


def test_a_link_applied_before_is_held_once_its_reading_is_stored_again_beside_it():
    # An earlier run moved Q2's "Google other revenues" to the year's key; a re-read of the 10-Q stores the original
    # again. The same filing's cell under two keys would count 4,425 twice: the period is held, nothing rejected.
    cell = {"member": None, "total": 32_000e6}
    original = row("googleotherrevenues", 4_425e6, accession="q2", locator=cell)
    moved = row("googlesubscriptionsplatformsanddevices", 4_425e6, accession="q2", locator=cell)
    network = row("googlenetwork", 4_825e6, accession="q2")
    out = by_key(same_reading_twice(by_key([original, moved, network])))
    assert {k[1]: v["validation_status"] for k, v in out.items()} == {
        "googleotherrevenues": "needs_review", "googlesubscriptionsplatformsanddevices": "needs_review",
        "googlenetwork": "needs_review"}
    assert has(out[("products", "googleotherrevenues", "2024", "Q2")]["notes"], "identity_unproven")
    assert out[("products", "googlenetwork", "2024", "Q2")]["notes"] == [OTHER_PART_NOTE]
    # Held already, or the earlier row rejected as the link left it: nothing to hold.
    assert same_reading_twice(by_key([*out.values()])) == []
    assert same_reading_twice(by_key([original, {**moved, "validation_status": "rejected"}, network])) == []
    # Two lines that only happen to be equal, read from different cells, are not one reading.
    assert same_reading_twice(by_key([original, {**moved, "locator": {"member": "x:OtherMember"}}])) == []
    # ASML's slide: two slices of one pie at 3% share an image, a share and a total, and are two lines.
    pie = {"image": "https://www.sec.gov/x009.jpg", "share": 3, "total": 8_373.2e6}
    slices = [row(key, 251.196e6, accession="r", locator=pie, method="chart") for key in ("arfdry", "metrologyandinspection")]
    assert same_reading_twice(by_key(slices)) == []


def test_a_worked_out_remainder_the_years_lines_add_up_to_is_held_not_retired():
    pipeline = SymbolPipeline(Control(), "SPCX", quarters=4, force=False, log=lambda *_: None)
    pipeline.profile = SimpleNamespace(name="SpaceX", fiscal_year_end="1231", foreign=False)
    base = {"group_key": INCOME_GROUP, "group_kind": "revenue_breakdown", "fiscal_year": "2025", "fiscal_period": "Q2",
            "period_end": "2025-06-30", "method": "xbrl", "validation_status": "verified", "notes": []}
    left = {**base, "kpi_key": LEFT_OVER_KEY, "value": -300.0, "locator": {}}
    lines = [{**base, "kpi_key": key, "value": value, "locator": {"line": True}} for key, value in (("rd", -200.0), ("sga", -100.0))]
    pipeline.values = by_key([left, *lines])
    out = pipeline._retire_named_remainders()
    assert [(v["kpi_key"], v["validation_status"]) for v in out] == [(LEFT_OVER_KEY, "needs_review")]
    assert has(out[0]["notes"], "identity_unproven")
    pipeline.store.write(out)
    assert pipeline._retire_named_remainders() == []
