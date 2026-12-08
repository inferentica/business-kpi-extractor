"""Candidate mappings from verified readings (mappings/candidates.py): XBRL facts and members, table anchors, sentence
anchors; each rejection the context must allow (wrong period, similar names, units and currency, sections, scales,
coincidental equal values; SNOW: a count never maps to a per-share row; a zero never confirms a mapping).

XBRL cases are SYNTHETIC facts (co_syn); tables use the public Dell and Snowflake release fixtures of tests/owner."""
import gzip
from datetime import date
from pathlib import Path

from kpi_extractor.documents.document import parse_document
from kpi_extractor.mappings.candidates import VerifiedReading, generate
from kpi_extractor.owner.resolve import resolve_table
from kpi_extractor.owner.sources import TableSource, TextSource, XbrlSource
from tests.mappings.helpers import fact

FIXTURES = Path(__file__).resolve().parents[1] / "owner" / "fixtures"
FY25 = (date(2025, 1, 1), date(2025, 12, 31))
FY24 = (date(2024, 1, 1), date(2024, 12, 31))
P = ("ProductOrServiceAxis",)


def row(label, value, unit="currency", currency="USD", year="2025", period="FY", end="2025-12-31", key="subscriptions",
        group="revenue_by_type"):
    return {"group_key": group, "kpi_key": key, "kpi_label": label, "unit": unit, "currency": currency if unit == "currency" else None,
            "fiscal_year": year, "fiscal_period": period, "period_end": end, "value": value, "group_kind": "revenue_breakdown"}


def gen(reading):
    return generate(reading, company_id="co_syn", metric_key="subs:revenue", definition_ref="def:co_syn:r:s:1",
                    basis_ref="basis:co_syn:r:1", prefixes={"Revenues": "us-gaap"})


def xbrl(label, value, facts, **kw):
    return gen(VerifiedReading(row(label, value, **kw), "0000000000-26-000001", "10-K", "report", facts=facts))


def rev(member, value, span=FY25, unit="iso4217:USD", concept="Revenues"):
    return fact(concept, value, span[1], span[0], dims=[("ProductOrServiceAxis", member)], unit=unit)


def test_an_xbrl_member_becomes_a_candidate_with_its_context():
    result = xbrl("Subscriptions", 500e6, [rev("SubscriptionsMember", 500e6), rev("AdsMember", 900e6)])
    assert result.reason is None
    record = result.record
    assert isinstance(record.owner_source(), XbrlSource) and record.owner_source().members == {"ProductOrServiceAxis": "SubscriptionsMember"}
    assert (record.state, record.period_semantics, record.unit, record.locator["concept"]) == ("candidate", "year", "USD", "us-gaap:Revenues")
    assert record.context["from"]["accession"] == "0000000000-26-000001" and record.context["value"] == 500e6


def test_wrong_period_wrong_currency_and_share_units_are_rejected_with_why():
    # The same figure for the year before only: another period, never taken for this one.
    result = xbrl("Subscriptions", 500e6, [rev("SubscriptionsMember", 500e6, span=FY24)])
    assert result.record is None and "another period" in result.rejected[0].why
    # In euros for a dollar line.
    result = xbrl("Subscriptions", 500e6, [rev("SubscriptionsMember", 500e6, unit="iso4217:EUR")])
    assert result.record is None and "EUR" in result.rejected[0].why
    # A share count that equals the figure: no currency.
    shares = fact("WeightedAverageNumberOfSharesOutstandingBasic", 500e6, FY25[1], FY25[0], unit="shares")
    result = xbrl("Subscriptions", 500e6, [shares])
    assert result.record is None and "no currency" in result.rejected[0].why


def test_similar_names_and_coincidental_equal_values_never_make_a_candidate():
    # A member that names something else, equal by chance: refused by name.
    result = xbrl("Subscriptions", 500e6, [rev("OtherRevenuesMember", 500e6)])
    assert result.record is None and "names no word" in result.rejected[0].why
    # Two members that both could be the line and both equal the figure: ambiguous, none taken.
    result = xbrl("Subscriptions", 500e6, [rev("SubscriptionsMember", 500e6), rev("SubscriptionsAndDevicesMember", 500e6)])
    assert result.record is None and "2 different places" in result.reason


def test_an_empty_or_zero_figure_or_an_unverified_reading_never_confirms_a_mapping():
    assert "zero" in xbrl("Subscriptions", 0, [rev("SubscriptionsMember", 0)]).reason
    assert "zero" in xbrl("Subscriptions", None, []).reason
    reading = VerifiedReading(row("Subscriptions", 500e6), "a", "10-K", "report", facts=[rev("SubscriptionsMember", 500e6)],
                              verified=False)
    assert "not verified" in gen(reading).reason


def _dell():
    return parse_document(gzip.open(FIXTURES / "dell_q3fy27_8k_ex991.htm.gz", "rt").read(), "https://www.sec.gov/x.htm")


def dell_row(group, key, label, value):
    return row(label, value, year="2027", period="Q3", end="2026-10-30", key=key, group=group)


def test_a_table_row_becomes_a_candidate_and_a_repeated_printing_stays_context():
    document = _dell()
    reading = VerifiedReading(dell_row("csg_lines", "csg_commercial", "Commercial", 11300e6), "0001571996-26-000050", "8-K",
                              "release", document=document)
    result = gen(reading)
    assert result.reason is None, result.reason
    source = result.record.owner_source()
    assert isinstance(source, TableSource) and source.scale == 1e6 and result.record.scale == 6
    assert result.record.filing_types == ("8-K",) and result.record.locator["row_label"] == source.row
    # The same row in the release's second table is one line printed twice, kept as context, not a second candidate.
    assert [p["anchor"] for p in result.record.context["also_printed"]] == [r"Segment\ Information"]


def test_a_row_repeated_in_two_sections_is_read_under_its_own_section():
    document = _dell()
    reading = VerifiedReading(dell_row("segments", "corporate_other", "Corporate and other", 77e6), "0001571996-26-000050",
                              "8-K", "release", document=document)
    source = gen(reading).record.owner_source()
    assert source.section == r"Reconciliation\ to\ consolidated\ net\ revenue"
    # Without its section the row is the operating income reconciliation's too: not one figure.
    unsectioned = source.model_copy(update={"section": None})
    assert resolve_table(document, unsectioned, date(2026, 10, 30), "quarter").status != "one"


def test_a_figure_at_a_scale_the_table_does_not_state_is_no_candidate():
    document = _dell()
    reading = VerifiedReading(dell_row("csg_lines", "csg_commercial", "Commercial", 11300), "0001571996-26-000050", "8-K",
                              "release", document=document)
    assert gen(reading).record is None


def test_snow_a_count_never_maps_to_a_per_share_row():
    document = parse_document(gzip.open(FIXTURES / "snow_q3fy27_8k_ex991_recon.htm.gz", "rt").read(), "https://www.sec.gov/x.htm")
    # A customer count that equals the non-GAAP EPS row at the table's thousands ($0.62 x 1,000): no candidate.
    label = "Customers with Trailing 12-month Product Revenue Greater than $1 Million"
    reading = VerifiedReading(row(label, 620, unit="count", year="2027", period="Q3", end="2026-10-31", key="m_1m",
                                  group="kpi_operating"), "x", "8-K", "release", document=document, balance=True)
    result = gen(reading)
    assert result.record is None
    assert not any("per share" in getattr(s, "row", "").lower() for s in result.pool)


HTML = ("<html><body><p>Revenue grew. We ended the third quarter with 1,234 paying customers, up from 1,100 a year ago.</p>"
        "<p>Non-GAAP net income per share was $1.23.</p></body></html>")


def text_reading(value, value_text, label="Paying customers", unit="count", html=HTML):
    document = parse_document(html, "https://example.test/release.htm")
    block = next(iter(document.blocks))
    return VerifiedReading(row(label, value, unit=unit, year="2026", period="Q3", end="2026-09-30", key="paying_customers",
                               group="kpi_operating"), "0000000000-26-000009", "8-K", "release", document=document,
                           sentence=(block, value_text))


def test_a_sentence_becomes_a_text_candidate_by_the_words_before_its_figure():
    result = gen(text_reading(1234, "1,234"))
    assert result.reason is None, result.reason
    source = result.record.owner_source()
    assert isinstance(source, TextSource) and source.phrase[-2:] == ["quarter", "with"] and source.unit == "count"
    assert result.record.locator["anchor"] == " ".join(source.phrase) and not source.enabled   # never enabled here


def test_a_count_read_from_a_per_share_sentence_or_an_ambiguous_phrase_is_refused():
    assert gen(text_reading(1.23, "1.23", label="Paying customers")).record is None
    twice = HTML.replace("</body>", "<p>We ended the third quarter with 1,234 paying customers in Europe.</p></body>")
    assert gen(text_reading(1234, "1,234", html=twice)).record is None
