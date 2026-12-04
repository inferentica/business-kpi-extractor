"""The cell-level verification (evals/docling_gates.py): one scalar figure, two independent OCR families that agree, the
sought period named by the header, the printed unit legible. Docling's and Quotiva's RapidOCR are one family."""
import pytest

from kpi_extractor.evals.docling_gates import CellCase, Reading, parse_period, verdict


def _case(deepseek="(1,574)", rapid="(1,574)", docling="(1,574)", header=("3Q25",), unit="R$ Million", **kw):
    readings = (Reading("deepseek", "deepseek-layout", deepseek), Reading("rapidocr", "rapidocr-x2", rapid), Reading("docling", "docling", docling))
    base = dict(readings=readings, column_header=header, unit_text=unit, expected_period="3Q25", expected_currency="BRL", expected_scale="million",
                scalar_cell=docling)
    base.update(kw)
    return CellCase(**base)


def test_two_families_with_a_legible_period_and_unit_verify():
    result = verdict(_case())
    assert result.verified and result.reasons == () and result.figure == ("1574", True, False)


def test_docling_and_quotivas_rapidocr_count_once():
    """Two RapidOCR-family readings agreeing with each other are one reading: without DeepSeek the figure has one family."""
    result = verdict(_case(deepseek=None))
    assert not result.verified and "single_family" in result.reasons


def test_a_rapidocr_family_that_disagrees_with_itself_has_no_reading():
    result = verdict(_case(rapid="(1.574)"))        # Quotiva's RapidOCR read a point, Docling a comma
    assert not result.verified and "digits_disagree" in result.reasons


def test_no_majority_vote_across_one_family():
    # Docling and RapidOCR (one family) agree on 480, DeepSeek reads 490: two readings against one, still a disagreement
    result = verdict(_case(deepseek="21,932,490", rapid="21,932,480", docling="21,932,480", header=("Q2 / 2026",), unit="(NT$ thousand)",
                           expected_period="Q2 2026", expected_currency="TWD", expected_scale="thousand"))
    assert not result.verified and "digits_disagree" in result.reasons and result.figure is None


@pytest.mark.parametrize("header,reason", [(("Q2/20261 182",), "period_header_unreadable"), (("004 2025",), "period_header_unreadable"),
                                           (("Q3 2026",), "period_mismatch"), ((), "period_header_unreadable")])
def test_an_unreadable_or_wrong_period_holds(header, reason):
    result = verdict(_case(header=header))
    assert not result.verified and reason in result.reasons


def test_a_heading_names_the_period_only_when_the_header_is_silent():
    silent = verdict(_case(header=("VOLUME",), context_text=("BUS PERFORMANCE 9M26",), expected_period="9M26", unit="", expected_currency=None, expected_scale=None))
    assert silent.verified
    garbled = verdict(_case(header=("004 2025",), context_text=("BUS PERFORMANCE 9M26",), expected_period="9M26", unit="", expected_currency=None, expected_scale=None))
    assert "period_header_unreadable" in garbled.reasons


def test_a_misread_currency_symbol_holds_the_unit():
    result = verdict(_case(unit="RS Million"))     # Docling read R$ as RS: the unit is not legible, and is never inferred
    assert not result.verified and "unit_unverified" in result.reasons
    assert "unit_conflict" in verdict(_case(unit="US$ Million")).reasons
    assert "unit_conflict" in verdict(_case(unit="R$ Thousand")).reasons


def test_a_merged_cell_is_not_scalar():
    result = verdict(_case(docling="+6.9% -30 BPS", scalar_cell="+6.9% -30 BPS", deepseek="-30 BPS", rapid="-30 BPS", header=("EBITDA MARGIN",),
                           unit="", expected_currency=None, expected_scale=None, expected_period=None, context_text=("9M26",)))
    assert not result.verified and "not_scalar" in result.reasons


def test_a_range_is_not_scalar():
    result = verdict(_case(deepseek="65.0%-67.0%", rapid="65.0%-67.0%", docling="65.0%-67.0%", scalar_cell="65.0%-67.0%", unit="", expected_currency=None, expected_scale=None))
    assert not result.verified and "not_scalar" in result.reasons


def test_sign_and_percent_are_part_of_the_figure():
    assert "digits_disagree" in verdict(_case(deepseek="1,574", rapid="(1,574)", docling="(1,574)")).reasons
    assert "digits_disagree" in verdict(_case(deepseek="6.9", rapid="6.9%", docling="6.9%", unit="", expected_currency=None, expected_scale=None, header=("3Q25",))).reasons


def test_periods_parse_generically_and_refuse_glued_digits():
    assert parse_period("3Q25") == parse_period("Q3 2025") == parse_period("Third Quarter 2025") == ("Q", 3, 2025)
    assert parse_period("First Nine Months 2026") == parse_period("9M26") == ("9M", None, 2026)
    assert parse_period("Q2/20261 182") is None and parse_period("004 2025") is None and parse_period("VOLUME") is None
