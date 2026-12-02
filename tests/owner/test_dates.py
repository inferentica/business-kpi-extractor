from datetime import date

import pytest

from kpi_extractor.owner.resolve import _dates


@pytest.mark.parametrize("text", [
    "Three Months Ended March 27,2021",  # Tractor Supply's releases since Q1 2021
    "Three Months Ended March 27, 2021",
    "Three Months Ended Mar. 27, 2021",
    "Three Months Ended March 27 2021",
])
def test_month_day_year(text):
    assert _dates(text) == [date(2021, 3, 27)]


@pytest.mark.parametrize("text", ["March 272021", "Note 27, 2021"])
def test_not_a_date(text):
    assert _dates(text) == []
