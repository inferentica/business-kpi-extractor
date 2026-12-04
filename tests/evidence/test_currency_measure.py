"""Currency and measure (contract v2 sections 8.3 and 8.7) in the extractor's mirror (kpi_extractor/evidence/printed.py),
beyond the shared cases: every unambiguous symbol, a bare sign only through the filing's reporting currency (or left to
the backend with DEFER, never claimed for another currency), zero dashes only for Inline XBRL zero transforms.
Synthetic records."""
import pytest

from kpi_extractor.evidence.printed import DEFER, printed_currencies, printed_value_problem


def table(printed="10,240", unit_text=None, scale_text="in millions"):
    return {"kind": "table", "printed_text": printed, "unit_text": unit_text, "scale_text": scale_text,
            "completeness": "reproducible"}


@pytest.mark.parametrize("record, currency", [
    (table(unit_text="€"), "EUR"), (table("€10,240"), "EUR"), (table(unit_text="NT$"), "TWD"), (table(unit_text="R$"), "BRL"),
    (table(unit_text="C$"), "CAD"), (table(unit_text="CA$"), "CAD"), (table(unit_text="A$"), "AUD"), (table(unit_text="AU$"), "AUD"),
    (table(unit_text="HK$"), "HKD"), (table(unit_text="S$"), "SGD"), (table(unit_text="RMB"), "CNY"), (table(unit_text="CN¥"), "CNY"),
    (table(unit_text="£"), "GBP"), (table(unit_text="₩"), "KRW"), (table(scale_text="EUR in millions"), "EUR"),
    (table(unit_text="US$"), "USD"), (table("US$10,240"), "USD"),
])
def test_an_iso_code_or_an_unambiguous_symbol_establishes_the_currency(record, currency):
    assert printed_value_problem(record, "10240000000", "currency", currency) is None
    assert "does not establish JPY" in printed_value_problem(record, "10240000000", "currency", "JPY", "JPY")


@pytest.mark.parametrize("filing, currency, ok", [(DEFER, "USD", True), (DEFER, "CAD", True), (DEFER, "EUR", False),
                                                  ("USD", "USD", True), (None, "USD", False), ("CAD", "USD", False)])
def test_a_bare_dollar_is_left_to_the_backend_only_for_a_currency_it_can_be(filing, currency, ok):
    problem = printed_value_problem(table(unit_text="$"), "10240000000", "currency", currency, filing)
    assert (problem is None) is ok, problem


def test_a_bare_sign_is_never_a_currency_for_a_count():
    found, unresolved = printed_currencies(table(unit_text="$"), DEFER, None)
    assert not found and unresolved
    assert "currency amount, not count" in printed_value_problem(table("1,256", unit_text="$", scale_text=None), "1256",
                                                                 "count", None, DEFER)


def test_an_inline_xbrl_zero_dash_denotes_zero_and_any_other_dash_stays_no_number():
    for fmt in ("ixt:fixed-zero", "ixt-sec:numdash", "ixt:zerodash"):
        record = {"kind": "xbrl", "printed_text": "—", "completeness": "reproducible",
                  "locator": {"unit": "iso4217:USD", "ix": {"scale": "6", "format": fmt}}}
        assert printed_value_problem(record, "0", "currency", "USD") is None, fmt
        assert printed_value_problem(record, "1000000", "currency", "USD") is not None
    plain = {"kind": "xbrl", "printed_text": "—", "completeness": "reproducible",
             "locator": {"unit": "iso4217:USD", "ix": {"scale": "6", "format": "ixt:num-dot-decimal"}}}
    assert printed_value_problem(plain, "0", "currency", "USD") is not None
    record = {**table("—", unit_text="USD"), "locator": {"ix": {"format": "ixt:fixed-zero"}}}
    assert printed_value_problem(record, "0", "currency", "USD") is not None
