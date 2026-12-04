"""P2-08 on real history: Workday's "Total subscription revenue backlog was $X billion" read by an owner `text` mapping
from nine original releases (Q3 FY2025 to Q3 FY2027), judged against readings verified by hand
(evals/text_replay_cases.json), with the negative cases kpi_extractor/evals/text_replay.py lists. The releases come from
the shared source cache; without them the replay skips and the committed cases are still checked offline."""
import re
from decimal import Decimal

import pytest

from kpi_extractor.evals.text_replay import cached_documents, load_cases, run

CASES = load_cases()
DOCUMENTS = cached_documents(CASES)


def test_the_committed_cases_are_self_consistent():
    """Each verified reading is the sentence's printed figure at the printed scale, for the release's own quarter."""
    quarters = CASES["quarters"]
    assert len(quarters) >= 6 and len({q["accession"] for q in quarters}) == len(quarters)
    for quarter in quarters:
        assert quarter["printed"] in quarter["sentence"] and re.fullmatch(r"[0-9a-f]{64}", quarter["sha256"])
        digits = re.search(r"[\d.]+", quarter["printed"]).group(0)
        assert Decimal(digits) * Decimal(10) ** 9 == Decimal(quarter["expected_value"])
        number = {"Q1": "First", "Q2": "Second", "Q3": "Third", "Q4": "Fourth"}[quarter["fiscal_period"]]
        assert quarter["release_headline"] == f"Fiscal {quarter['fiscal_year']} {number} Quarter"
        assert quarter["url"].startswith("https://www.sec.gov/Archives/edgar/data/1327811/")


@pytest.mark.skipif(len(DOCUMENTS) < len(CASES["quarters"]), reason="Workday's releases are not all in the source cache")
def test_the_real_replay_reads_every_quarter_right_and_every_negative_case_is_refused():
    report = run(CASES, DOCUMENTS)
    lines = {line["case"]: line for line in report["cases"]}
    counts = {name: (line["correct"], line["incorrect"], line["unresolved"], line["enabled"]) for name, line in lines.items()}
    assert counts == {
        "mapping as chosen": (9, 0, 0, True),
        "two matching sentences (shorter phrase also matches the 12-month sentence)": (0, 0, 9, False),
        "the sentence's second figure (a year-over-year percent)": (0, 0, 9, False),
        "wrong period: each quarter read from the previous quarter's release": (0, 8, 0, False),
        "comparative sentence, current figure": (2, 0, 0, True),
        "comparative sentence read at the prior-year figure": (0, 2, 0, False),
        "changed wording": (0, 0, 1, False),
        "scale change ($ billion to $ million)": (0, 0, 1, False),
        "currency change ($ to €)": (0, 0, 1, False),
        "sentence gone, an unrelated sentence prints the same value": (0, 0, 1, False),
        "figure changed, another sentence prints the verified value": (0, 1, 0, False),
    }
    # Every right reading's text evidence reopens in the release's downloaded bytes.
    assert lines["mapping as chosen"]["evidence"] == ["reproducible"] * 9
    # The same value printed elsewhere is never taken: the reading follows the words.
    changed = lines["figure changed, another sentence prints the verified value"]["quarters"][0]
    assert changed["read"] == "$27.600 billion"
