"""A split tagged beside one member of another axis, with a second split on that axis: ASML's 2025 20-F."""
import pandas as pd

from kpi_extractor.steps.continuing_group import continuing_group
from kpi_extractor.xbrl import extract_breakdowns
from kpi_extractor.xbrl.rounding import completing_rows

CONCEPT = "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"
PRODUCT, SEGMENT, CUSTOMER = ("dim_srt_ProductOrServiceAxis", "dim_us-gaap_StatementBusinessSegmentsAxis",
                              "dim_srt_MajorCustomersAxis")
TECHNOLOGIES = {"Nxe": 10_445.8, "ArfImmersion": 10_311.4, "Exe": 1_156.9, "Krf": 1_001.3, "Metrology": 824.6,
                "ArfDry": 427.0, "Iline": 307.3}


def fact(value, **dims):
    return {"concept": CONCEPT, "numeric_value": round(value * 1e6), "period_type": "duration", "period_start": "2025-01-01",
            "period_end": "2025-12-31", "currency": "EUR", PRODUCT: None, SEGMENT: None, CUSTOMER: None, **dims}


def report(new=23_898.6, used=575.7, product=24_474.3):
    rows = [fact(32_667.3), fact(product, **{PRODUCT: "us-gaap:ProductMember"}),
            fact(8_193.0, **{PRODUCT: "asml:ServiceMember"})]
    rows += [fact(value, **{PRODUCT: f"asml:{name}Member"}) for name, value in TECHNOLOGIES.items()]
    rows += [fact(new, **{PRODUCT: "us-gaap:ProductMember", SEGMENT: "asml:NewSystemsMember"}),
             fact(used, **{PRODUCT: "us-gaap:ProductMember", SEGMENT: "asml:UsedSystemsMember"})]
    return extract_breakdowns(pd.DataFrame(rows), {"document_period_end_date": "2025-12-31", "fiscal_year": "2025"}, "20-F")


def test_only_the_row_that_completes_the_split_joins_it():
    groups = {group.key: {group.elements[key]: value for key, _label, value in group.members} for group in report().groups}
    assert groups["segments"] == {"asml:NewSystemsMember": 23_898.6e6, "asml:UsedSystemsMember": 575.7e6,
                                  "asml:ServiceMember": 8_193e6}
    assert len(groups["products"]) == 8  # the technologies with the service sales, as before


def test_a_copy_of_the_other_split_is_no_split():
    # The two lines miss their member's figure: the technologies would add up without them, under the segments' name.
    assert "segments" not in {group.key for group in report(new=20_000.0, used=575.7).groups}


def test_completing_rows_needs_one_answer():
    alone = {"product": 60.0, "service": 40.0, "a": 35.0, "b": 25.0}
    assert completing_rows({"new": 50.0, "used": 10.0}, alone, "product", 100.0) == {"service": 40.0}
    others = {"service": 40.0, "a": 35.0, "b": 25.0}
    assert completing_rows({"new": 50.0, "used": 5.0}, alone, "product", 100.0) == others
    twice = {**alone, "a": 40.0}
    assert completing_rows({"new": 50.0, "used": 10.0}, twice, "product", 100.0) == {"service": 40.0, "a": 40.0, "b": 25.0}


def stored(**changes):
    rows = [("newsystems", "New Systems", "asml:NewSystemsMember"), ("usedsystems", "Used Systems", "asml:UsedSystemsMember"),
            ("serviceold", "Service", "asml:ServiceMember")]
    return [{"method": "xbrl", "validation_status": "verified", "group_kind": "revenue_breakdown", "group_key": "x_subsegments",
             "group_label": "Revenue by New and Used Systems", "group_order": 10, "kpi_key": key, "kpi_label": label,
             "period_end": "2024-12-31", "locator": {"member": member}, **changes} for key, label, member in rows]


def segments():
    return next(group for group in report().groups if group.key == "segments")


def test_a_split_moved_to_another_axis_stays_its_table():
    group = continuing_group(segments(), {"segments", "products"}, stored())
    assert (group.key, group.label, group.order) == ("x_subsegments", "Revenue by New and Used Systems", 10)
    assert {key: value for key, _label, value in group.members} == \
        {"newsystems": 23_898.6e6, "usedsystems": 575.7e6, "serviceold": 8_193e6}
    assert group.elements["serviceold"] == "asml:ServiceMember"


def test_a_split_keeps_its_own_key_where_the_table_is_not_plainly_the_same():
    own = segments()
    assert continuing_group(own, {"segments", "x_subsegments"}, stored()) is own            # the filing reads that table too
    assert continuing_group(own, {"segments"}, stored()[:2]) is own                         # other elements
    assert continuing_group(own, {"segments"}, stored(validation_status="rejected")) is own  # a retired table
    assert continuing_group(own, {"segments"}, stored() + stored(group_key="x_other")) is own  # two tables answer
    assert continuing_group(own, {"segments"}, stored() + stored(group_key="segments")[:1]) is own  # it has its own table
