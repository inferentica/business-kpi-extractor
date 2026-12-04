"""Currency and measure (contract v2 section 8.3) in the extractor's mirror (kpi_extractor/evidence/printed.py): a record
establishes its observation's currency (XBRL by its resolved unit, the others by an ISO code or an unambiguous symbol; a
bare "$" or "¥" only through the filing's reporting currency), percent needs a percent marker, basis points are a ratio,
counts and ratios carry no currency marker. Synthetic records; the backend's shared cases will join them."""
import pytest

from kpi_extractor.evidence.printed import DEFER, markers, measure_problem, printed_value_problem


def table(printed="10,240", unit_text=None, scale_text="in millions"):
    return {"kind": "table", "printed_text": printed, "unit_text": unit_text, "scale_text": scale_text,
            "completeness": "reproducible"}


def xbrl(unit="iso4217:USD"):
    return {"kind": "xbrl", "printed_text": "21,701", "completeness": "reproducible",
            "locator": {"unit": unit, "ix": {"scale": "6"}}}


@pytest.mark.parametrize("record, currency", [
    (table(unit_text="€"), "EUR"), (table("€10,240"), "EUR"), (table(unit_text="NT$"), "TWD"), (table(unit_text="R$"), "BRL"),
    (table(unit_text="C$"), "CAD"), (table(unit_text="CA$"), "CAD"), (table(unit_text="A$"), "AUD"), (table(unit_text="AU$"), "AUD"),
    (table(unit_text="HK$"), "HKD"), (table(unit_text="S$"), "SGD"), (table(unit_text="RMB"), "CNY"), (table(unit_text="CN¥"), "CNY"),
    (table(unit_text="£"), "GBP"), (table(unit_text="₩"), "KRW"), (table(scale_text="EUR in millions"), "EUR"),
    (table(scale_text="in millions of USD"), "USD"), (table(unit_text="US$"), "USD"), (xbrl(), "USD"), (xbrl("iso4217:EUR"), "EUR"),
])
def test_an_iso_code_or_an_unambiguous_symbol_establishes_the_currency(record, currency):
    assert measure_problem(record, "currency", currency) is None
    assert measure_problem(record, "currency", "JPY") is not None   # never another currency, never converted


@pytest.mark.parametrize("filing, ok", [("USD", True), ("CAD", False), (None, False), (DEFER, True)])
def test_a_bare_dollar_sign_is_the_filings_reporting_currency_sign_only(filing, ok):
    """`$` is no currency: USD only when the cited filing reports in US dollars (DEFER: the caller does not know, the
    backend decides from the record's accession)."""
    problem = measure_problem(table(unit_text="$"), "currency", "USD", filing)
    assert (problem is None) is ok
    if not ok:
        assert "bare $" in problem


def test_a_bare_yen_sign_is_the_yen_or_the_yuan_by_the_filing():
    assert measure_problem(table(unit_text="¥"), "currency", "JPY", "JPY") is None
    assert measure_problem(table(unit_text="¥"), "currency", "CNY", "CNY") is None
    assert measure_problem(table(unit_text="¥"), "currency", "CNY", "JPY") is not None
    assert measure_problem(table(unit_text="¥"), "currency", "USD", "USD") is not None   # "$"'s currency, not "¥"'s


@pytest.mark.parametrize("record, why", [
    (table(), "establishes no currency"),                                     # "in millions" names no currency
    (table(unit_text="€", scale_text="in millions of USD"), "more than one currency"),
    (table(unit_text="$", scale_text="EUR in millions"), "more than one currency"),
    (xbrl("iso4217:EUR"), "establishes EUR, not USD"),
    (xbrl("shares"), "establishes no currency"),
])
def test_no_marker_another_currency_or_an_ambiguity_is_refused(record, why):
    assert why in measure_problem(record, "currency", "USD", "USD")


def test_percent_needs_a_percent_marker_and_basis_points_are_a_ratio():
    assert measure_problem(table("1.65%", scale_text=None), "percent", None) is None
    assert measure_problem({**table("1.65", scale_text=None), "unit_text": "percent"}, "percent", None) is None
    assert "no percent marker" in measure_problem(table("1.65", scale_text=None), "percent", None)
    bps = table("25", unit_text="bps", scale_text=None)
    assert measure_problem(bps, "ratio", None) is None
    assert "basis points" in measure_problem(bps, "percent", None)
    assert "basis points" in measure_problem({**bps, "unit_text": "basis points"}, "currency", "USD")
    assert "percent or basis-point" in measure_problem(table("12%", unit_text="$", scale_text=None), "currency", "USD", "USD")


@pytest.mark.parametrize("unit", ["count", "ratio"])
def test_counts_and_ratios_carry_no_currency_marker(unit):
    assert measure_problem(table("1,256", scale_text="in thousands"), unit, None) is None
    assert "currency marker" in measure_problem(table("1,256", unit_text="$", scale_text=None), unit, None)
    assert "currency marker" in measure_problem(xbrl(), unit, None)


def test_markers_take_prefixed_dollars_before_the_bare_sign():
    found = markers(table(unit_text="NT$"))
    assert found.currencies == {"TWD"} and not found.signs
    assert markers(table(unit_text="$")).signs == {"$"}
    assert markers(table(scale_text="in millions; USA and EUV")).currencies == frozenset()   # no ISO codes


def test_printed_value_problem_judges_currency_only_when_given_one():
    record = table()                                                          # prints 10,240 in millions, no currency
    assert printed_value_problem(record, "10240000000", "currency") is None   # section 5 alone (the shared cases)
    assert "establishes no currency" in printed_value_problem(record, "10240000000", "currency", "USD")
    assert "not 1 at the printed scale" in printed_value_problem(record, "1", "currency", "USD")   # section 5 first


def test_an_inline_xbrl_zero_dash_denotes_zero_and_any_other_dash_stays_no_number():
    for fmt in ("ixt:fixed-zero", "ixt-sec:numdash", "ixt:zerodash"):
        record = {"kind": "xbrl", "printed_text": "—", "completeness": "reproducible",
                  "locator": {"unit": "iso4217:USD", "ix": {"scale": "6", "format": fmt}}}
        assert printed_value_problem(record, "0", "currency") is None, fmt
        assert printed_value_problem(record, "1000000", "currency") is not None
    plain = {"kind": "xbrl", "printed_text": "—", "completeness": "reproducible",
             "locator": {"ix": {"scale": "6", "format": "ixt:num-dot-decimal"}}}
    assert printed_value_problem(plain, "0", "currency") is not None
    assert printed_value_problem({**table("—"), "locator": {"ix": {"format": "ixt:fixed-zero"}}}, "0", "currency") is not None
