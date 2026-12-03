"""A fact on a member must be the line's measure, and a source found anew is proven on at least two quarters (owner/
validate.py, owner/derive.py). Lines, concepts and members are Con Edison's (ED, 2026-12-03): its segment revenue lines
on tagged members whose names say another thing, and the facts that equalled them by chance."""
from datetime import date

import pytest

from kpi_extractor.documents.document import Document, Table
from kpi_extractor.owner import derive
from kpi_extractor.owner.derive import Evidence, _anchors, _col_label, _prove
from kpi_extractor.owner.sources import XbrlSource
from kpi_extractor.owner.validate import source_problems


def _line(label, group_label, kind="revenue_breakdown", key="s_x", group="segments"):
    return {"symbol": "ED", "group_key": group, "kpi_key": key, "kpi_label": label, "group_label": group_label,
            "group_kind": kind, "unit": "currency", "fiscal_year": "2026", "fiscal_period": "Q3", "period_end": "2026-09-30",
            "value": 4073e6}


def _fact(concept, **members):
    return XbrlSource(concepts=[concept], members=members)


GAS = _line("CECONY Gas", "Revenues by Segment")
INCOME = _line("CECONY Electric Operating Income", "Operating Income by Segment", group="segment_income", key="i_ce_elec")


# --- bug 3: member facts are checked for their concept -------------------------------------------------------------------

@pytest.mark.parametrize("concept", ["SegmentExpenditureAdditionToLongLivedAssets", "AllowanceForBorrowedFundsUsedDuringConstruction",
                                     "EnvironmentalRemediationExpense", "IncomeTaxExpenseBenefit", "DepreciationAndAmortization"])
def test_a_member_fact_of_another_measure_is_no_revenue_line(concept):
    problems = source_problems(GAS, _fact(concept, StatementBusinessSegmentsAxis="ConsolidatedEdisonCompanyofNewYorkInc.Member"), concept=True)
    assert any("is not the measure of the line" in problem for problem in problems), problems


def test_a_mislabelled_member_still_passes_when_the_concept_is_the_lines_measure():
    # CECONY's gas revenue is tagged on OilAndGasPurchasedMember; Revenues on a revenue line is still its gas revenue.
    assert not source_problems(GAS, _fact("Revenues", ProductOrServiceAxis="OilAndGasPurchasedMember",
                                          LegalEntityAxis="ConsolidatedEdisonCompanyofNewYorkInc.Member"), concept=True)
    assert not source_problems(GAS, _fact("RevenueFromContractWithCustomerExcludingAssessedTax", ProductOrServiceAxis="GasMember"), concept=True)
    assert not source_problems(INCOME, _fact("OperatingIncomeLoss", StatementBusinessSegmentsAxis="ElectricMember"), concept=True)


def test_a_stored_source_is_not_judged_by_its_concept():
    # 157 owner stocks' stored member sources (KMI's ProfitLoss, MELI's Revenues, IBM's pre-tax income) must keep reading.
    assert not source_problems(GAS, _fact("SegmentExpenditureAdditionToLongLivedAssets", ProductOrServiceAxis="GasMember"))
    assert not source_problems(_line("Natural Gas Pipelines", "Segment EBDA", group="seg_eb"),
                               _fact("ProfitLoss", StatementBusinessSegmentsAxis="NaturalGasPipelinesMember"))


def test_a_measure_concept_passes_for_a_line_whose_label_names_another_measure():
    fintech = _line("Fintech Services and Financial Income", "Revenue by Type", group="revenue_type")
    assert not source_problems(fintech, _fact("Revenues", ProductOrServiceAxis="FintechMember"), concept=True)


def test_a_concept_that_names_the_line_or_its_group_passes():
    ebitda = _line("Nebius (AI Cloud)", "Segment Adjusted EBITDA", group="segment_income")
    assert not source_problems(ebitda, _fact("AdjustedEbitda", StatementBusinessSegmentsAxis="NebiusSegmentMember"), concept=True)
    capex = _line("CECONY Electric capital expenditures", "Capital Expenditures by Segment", kind="metric")
    assert not source_problems(capex, _fact("CapitalExpendituresIncurredButNotYetPaid", StatementBusinessSegmentsAxis="ElectricMember"), concept=True)
    assert not source_problems(GAS, _fact("SegmentExpenditureAdditionToLongLivedAssets", ProductOrServiceAxis="GasMember"), concept=True,
                               named="the owner's check")


def test_a_line_that_states_no_measure_takes_a_revenue_concept_only():
    other = _line("Corporate and All Other", "Key metrics", kind="metric", group="kpi_operating")
    assert not source_problems(other, _fact("RevenueFromContractWithCustomerExcludingAssessedTax",
                                            ConsolidationItemsAxis="CorporateAndReconcilingItemsMember"))
    assert source_problems(other, _fact("EnvironmentalRemediationExpense", ConsolidationItemsAxis="CorporateAndReconcilingItemsMember"), concept=True)


# --- bug 4: a source proven on the newest quarter alone is never kept ------------------------------------------------------

def _evidence(values):
    return [Evidence({"value": value, "fiscal_period": "Q3", "period_end": "2026-09-30", "unit": "currency"}, None) for value in values]


def _with_resolves(monkeypatch, good):
    """`good` is the set of stored values a source is taken to give."""
    monkeypatch.setattr(derive, "_resolves", lambda source, item: item.value in good)


def test_a_source_proven_on_every_quarter_is_kept(monkeypatch):
    items = _evidence([4, 3, 2, 1])
    _with_resolves(monkeypatch, {4, 3, 2, 1})
    assert _prove(["a"], items, "fact", []) == ("a", 4)


def test_a_source_proven_on_the_newest_two_is_kept_with_a_note(monkeypatch):
    items, notes = _evidence([4, 3, 2, 1]), []
    _with_resolves(monkeypatch, {4, 3})
    assert _prove(["a"], items, "fact", notes) == ("a", 2)
    assert "newest 2 quarters only" in notes[0]


def test_a_source_proven_on_the_newest_quarter_alone_is_not_kept(monkeypatch):
    items, notes = _evidence([4, 3, 2, 1]), []
    _with_resolves(monkeypatch, {4})
    assert _prove(["a"], items, "fact", notes) == (None, 0)
    assert any("one quarter is not kept" in note and "read by hand" in note for note in notes), notes


def test_with_three_quarters_two_newest_prove_it_and_one_does_not(monkeypatch):
    _with_resolves(monkeypatch, {3, 2})
    assert _prove(["a"], _evidence([3, 2, 1]), "fact", [])[1] == 2
    _with_resolves(monkeypatch, {3})
    assert _prove(["a"], _evidence([3, 2, 1]), "fact", [])[0] is None


def test_a_new_source_is_no_proof_where_every_figure_is_the_same(monkeypatch):
    # ED's NYPA revenue (1 in each quarter) is equalled by Con Edison Transmission's.
    notes = []
    _with_resolves(monkeypatch, {1})
    assert _prove(["a"], _evidence([1, 1, 1]), "fact", notes, fresh=True) == (None, 0)
    assert "is the same" in notes[0]
    # A stored source is still proven on constant figures.
    assert _prove(["a"], _evidence([1, 1, 1]), "stored fact", [], fresh=False) == ("a", 3)


# --- the derivation reads Con Edison's captions and column names --------------------------------------------------------------

def test_a_sentence_caption_gives_its_table_name_without_its_period():
    table = Table("T72", "CECONY’s electric sales and deliveries for the three months ended September 30, 2026 compared "
                         "with the 2025 period were:", [["Description", "September 30, 2026"], ["Residential", "1"]])
    anchors = _anchors(table, Document(source_url="x", tables={"T72": table}, order=["T72"]))
    assert "CECONY’s electric sales and deliveries" in anchors


def test_the_page_number_before_a_caption_is_no_part_of_its_name():
    table = Table("T79", "ows: 61 O&R’s electric sales and deliveries for the three months ended June 30, 2026 compared "
                         "with the 2025 period were:", [["Description", "June 30, 2026"], ["Residential", "1"]])
    anchors = _anchors(table, Document(source_url="x", tables={"T79": table}, order=["T79"]))
    assert "O&R’s electric sales and deliveries" in anchors and not any(a[0].isdigit() for a in anchors)


def test_a_column_named_with_its_unit_is_a_column_label_but_a_scale_line_is_not():
    table = Table("T", "", [["", "Revenues in Millions (a)", "(in millions)"], ["", "September 30, 2026", "September 30, 2026"],
                            ["Residential", "1,806", "9"]])
    assert _col_label(table, 1) == "Revenues in Millions (a)"
    assert _col_label(table, 2) is None


def test_a_cell_printed_to_a_few_digits_is_no_proof_of_a_much_more_exact_figure():
    # "2" (millions) is within half a million of 1,650,000 but is not that figure.
    from kpi_extractor.owner.resolve import ONE, Found
    from kpi_extractor.owner.sources import TableSource
    table = Table("T", "", [["", "Income Tax Expense"], ["Con Edison Transmission", "2"]])
    document = Document(source_url="x", tables={"T": table}, order=["T"])
    got = Found(ONE, 2e6, locator={"table": "T", "row": 1, "col": 1})
    evidence = Evidence({"value": 1_650_000.0}, None)
    source = TableSource(anchor="x", row="Con Edison Transmission", scale=1e6)
    assert not derive._matches(got, evidence, source, document)
    assert derive._matches(Found(ONE, 1_650_000.0, locator={"table": "T", "row": 1, "col": 1}), evidence, source, document)


# --- a Q4 whose year or nine months give two figures -----------------------------------------------------------------------

def test_a_fourth_quarter_whose_year_gives_two_figures_is_not_derived_rather_than_held_without_a_figure():
    from types import SimpleNamespace

    from kpi_extractor.owner.periods import Period, Reading, _Docs
    from kpi_extractor.owner.refresh import OwnerRefresh
    from kpi_extractor.owner.resolve import MANY, NONE, Found
    from kpi_extractor.owner.sources import LineMapping, TableSource

    ref = SimpleNamespace(form="10-K", period_end=date(2025, 12, 31), role="periodic_report")
    q3 = SimpleNamespace(form="10-Q", period_end=date(2025, 9, 30), role="periodic_report")
    refresh = object.__new__(OwnerRefresh)
    many = Found(MANY, reason="2 different cells match: 1, 2", candidates=[1.0, 2.0])
    refresh._read = lambda source, ref, end, duration, origin: Reading(many, origin, ref, "a table")
    mapping = LineMapping(report=TableSource(anchor="a", row="b"))
    reading = refresh._fourth(mapping, Period("2025", "Q4", date(2025, 12, 31)), _Docs(report=ref, nine_months=q3))
    assert reading.found.status == NONE and "Q4 not derived" in reading.found.reason
