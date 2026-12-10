"""steps.series_identity, step by step, on stored figures alone."""
from types import SimpleNamespace

from kpi_extractor.pipeline import SymbolPipeline


class Control:
    def call(self, operation, **payload):
        return {}


def run(values, names=None):
    pipeline = SymbolPipeline(Control(), "AAPL", quarters=4, force=False, log=lambda *_: None)
    pipeline.profile = SimpleNamespace(name="Apple", fiscal_year_end="0930", foreign=False)
    pipeline.values = {(v["group_key"], v["kpi_key"], v["fiscal_year"], v["fiscal_period"]): v for v in values}
    pipeline.names = names or {}
    return pipeline


def value(group, kpi, label, end, group_label="Revenue by product", year="2024", period="Q1"):
    return {"group_key": group, "kpi_key": kpi, "kpi_label": label, "group_label": group_label, "period_end": end,
            "fiscal_year": year, "fiscal_period": period, "method": "xbrl", "validation_status": "verified", "value": 1.0}


def test_an_xbrl_series_takes_one_name_across_periods_its_latest():
    old = value("products", "iphone", "iPhone (a)", "2023-12-30", group_label="Net sales by category", year="2023")
    new = value("products", "iphone", "iPhone", "2024-12-28")
    renamed = run([old, new])._harmonize_labels()
    assert [(v["fiscal_year"], v["group_label"], v["kpi_label"]) for v in renamed] == [("2023", "Revenue by product", "iPhone")]


def test_the_owners_name_wins_and_ai_groups_keep_their_own():
    xbrl = value("products", "iphone", "iPhone", "2024-12-28")
    ai = {**value("kpi_products", "iphone", "iPhone units", "2024-12-28"), "method": "ai"}
    renamed = run([xbrl, ai], names={"products": {"label": "Products", "members": {"iphone": "iPhone sales"}}})._harmonize_labels()
    assert [(v["group_key"], v["group_label"], v["kpi_label"]) for v in renamed] == [("products", "Products", "iPhone sales")]


def test_a_quarters_unnamed_line_is_the_one_line_its_year_lacks():
    # Alphabet 2018: the 10-K and Q2, Q3 list four lines; Q1's "Google other revenues", completed from the Google
    # segment's own figure (no XBRL element), is the one Q1 lacks, so the year's Q4 can be worked out.
    def line(key, label, period, member="goog:M", amount=1.0):
        row = {**value("products", key, label, "2018-03-31" if period == "Q1" else "2018-12-31", year="2018", period=period),
               "value": amount}
        return {**row, "locator": {"member": member} if member else {}}
    lines = [("googleproperties", "Google properties"), ("googlenetwork", "Google Network"),
             ("googlesubscriptionsplatformsanddevices", "Google subscriptions, platforms, and devices"), ("otherbets", "Other Bets")]
    rows = [line(k, n, p) for p in ("Q2", "Q3", "FY") for k, n in lines]
    rows.append(line("googleadvertisingrevenues", "Google advertising revenues", "FY"))  # a subtotal only the year adds
    rows += [line(k, n, "Q1") for k, n in lines if k != "googlesubscriptionsplatformsanddevices"]
    rows.append(line("googleotherrevenues", "Google other revenues", "Q1", member=None, amount=4_354e6))
    written = run(rows)._join_year_remainders()
    assert [(v["kpi_key"], v["validation_status"]) for v in written] == [
        ("googlesubscriptionsplatformsanddevices", "verified"), ("googleotherrevenues", "rejected")]
    # A line with its own element, or a year whose other periods disagree, is left alone.
    tagged = rows[:-1] + [line("googleotherrevenues", "Google other revenues", "Q1", member="goog:OtherMember")]
    assert run(tagged)._join_year_remainders() == []


def test_a_quarters_own_report_figure_joins_its_year_ago_reading():
    # Alphabet Q2 2018 after its own 10-Q was read again: the 2019 10-Q's year-ago column holds "Google Network" and
    # "subscriptions, platforms and devices"; the 2018 10-Q holds the same figures as "Google Network Members'
    # properties" and an untagged "Google other revenues". Each own figure takes the series' key in its place.
    def line(key, label, amount, member, year_ago):
        return {**value("products", key, label, "2018-06-30", year="2018", period="Q2"), "value": amount,
                "locator": {"member": member, **({"year_ago": True} if year_ago else {})}}

    rows = [line("googlenetwork", "Google Network", 4_825e6, "goog:NetworkMember", True),
            line("googlesubscriptionsplatformsanddevices", "Subscriptions, platforms and devices", 4_425e6, "goog:OtherMember", True),
            line("googlenetworkmembersproperties", "Google Network Members' properties", 4_825e6, "goog:NetworkMember", False),
            line("googleotherrevenues", "Google other revenues", 4_425e6, None, False),
            line("googleproperties", "Google properties", 23_262e6, "goog:PropertiesMember", False)]
    written = run(rows)._merge_own_report_duplicates()
    assert [(v["kpi_key"], v["validation_status"], v["value"]) for v in written] == [
        ("googlenetwork", "verified", 4_825e6), ("googlenetworkmembersproperties", "rejected", 4_825e6),
        ("googlesubscriptionsplatformsanddevices", "verified", 4_425e6), ("googleotherrevenues", "rejected", 4_425e6)]
    assert written[0]["locator"] == {"member": "goog:NetworkMember"}  # the own report's reading stands
    # A figure the own report gives twice, or that differs from the year-ago reading, is left alone.
    twice = rows + [line("otherbets", "Other Bets", 4_425e6, "goog:OtherBetsMember", False)]
    assert [v["kpi_key"] for v in run(twice)._merge_own_report_duplicates()] == [
        "googlenetwork", "googlenetworkmembersproperties"]
    differs = [rows[0], {**rows[2], "value": 4_826e6}]
    assert run(differs)._merge_own_report_duplicates() == []


def test_a_series_name_drops_a_footnote_marker_its_latest_label_was_stored_with():
    # BAM: the newest quarter, owner-locked before labels lost their markers, kept "Infrastructure(a)" and every run
    # gave it back to the other periods.
    old = value("segments", "infrastructure", "Infrastructure", "2026-03-31", group_label="Revenue by product", year="2026")
    new = value("segments", "infrastructure", "Infrastructure(a)", "2026-09-30", group_label="Revenue by product", year="2026")
    renamed = run([old, new])._harmonize_labels()
    assert [(v["period_end"], v["kpi_label"]) for v in renamed] == [("2026-09-30", "Infrastructure")]
    # A name the owner's list gives with a marker is shown without it; a label already right is left alone.
    named = run([new], names={"segments": {"members": {"infrastructure": "Infrastructure (1)"}}})._harmonize_labels()
    assert [v["kpi_label"] for v in named] == ["Infrastructure"]
    assert run([old], names={"segments": {"members": {"infrastructure": "Infrastructure (1)"}}})._harmonize_labels() == []


def test_an_owner_locked_row_is_never_continued_beside_itself():
    # Nvidia 2026-12-10: "otheramericas" and "other" share the element nvda:OtherAmericasMember, and the series takes
    # its latest key, "other". FY2017 Q2's otheramericas was locked by the owner ('corrected'), so a run cannot reject
    # it: writing "other" beside it served 103 twice (geography 7,396 against revenue 6,910). The continuation is held
    # for the owner instead; an unlocked row continues as before.
    from kpi_extractor.quality.reasons import has
    from kpi_extractor.store import CompanyStore

    def line(key, year, period, amount, decision=None):
        end = {"2017": "2016-07-31", "2018": "2017-07-30", "2026": "2025-07-27"}[year]
        return {**value("geography", key, key, end, group_label="Revenue by geography", year=year, period=period),
                "value": amount, "locator": {"member": "nvda:OtherAmericasMember"},
                **({"owner_decision": decision} if decision else {})}

    locked = line("otheramericas", "2017", "Q2", 103e6, decision="corrected")
    unlocked = line("otheramericas", "2018", "Q2", 199e6)
    rows = [locked, unlocked, line("other", "2026", "Q2", 1_000e6)]
    pipeline = run(rows)
    written = pipeline._unify_series()
    assert [(v["kpi_key"], v["fiscal_year"], v["validation_status"]) for v in written] == [
        ("other", "2017", "needs_review"), ("other", "2018", "verified"), ("otheramericas", "2018", "rejected")]
    held = written[0]
    assert has(held["notes"], "owner_kept_key") and "geography.otheramericas" in held["notes"][-1]
    assert "owner_decision" not in held

    # Through the store, as a run writes it: the owner's row stands, and each cell serves one figure.
    store = CompanyStore(Control(), "NVDA", SimpleNamespace(values=0), log=lambda *_: None)
    store.load(rows)
    store.write(written)
    served = [(v["fiscal_year"], v["kpi_key"]) for v in store.values.values() if v["validation_status"] == "verified"]
    assert sorted(served) == [("2017", "otheramericas"), ("2018", "other"), ("2026", "other")]

    # The next run sees the held row as the owner's row again, not a second business: nothing more changes.
    again = run(list(store.values.values()))._unify_series()
    assert [(v["kpi_key"], v["fiscal_year"], v["validation_status"]) for v in again] == [("other", "2017", "needs_review")]
    assert store.values[("geography", "other", "2017", "Q2")]["value"] == again[0]["value"]  # the same row: no new version


def test_an_owner_locked_row_keeps_its_line_in_every_continuing_step():
    # The same guard in the other steps that move a stored row to another line (shared.continued): a year's remainder.
    def line(key, label, period, member="goog:M", amount=1.0, decision=None):
        row = {**value("products", key, label, "2018-03-31" if period == "Q1" else "2018-12-31", year="2018", period=period),
               "value": amount}
        return {**row, "locator": {"member": member} if member else {}, **({"owner_decision": decision} if decision else {})}
    lines = [("googleproperties", "Google properties"), ("googlenetwork", "Google Network"),
             ("googlesubscriptionsplatformsanddevices", "Google subscriptions, platforms, and devices")]
    rows = [line(k, n, p) for p in ("Q2", "Q3", "FY") for k, n in lines]
    rows += [line(k, n, "Q1") for k, n in lines if k != "googlesubscriptionsplatformsanddevices"]
    rows.append(line("googleotherrevenues", "Google other revenues", "Q1", member=None, amount=4_354e6, decision="confirmed"))
    written = run(rows)._join_year_remainders()
    assert [(v["kpi_key"], v["validation_status"]) for v in written] == [("googlesubscriptionsplatformsanddevices", "needs_review")]
