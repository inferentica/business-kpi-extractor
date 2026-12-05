"""Non-routine disclosure selection (§10.1): Items 7.01/8.01 with 9.01 exhibits are read whatever releases exist."""
from kpi_extractor.sources.nonroutine import candidates, history_exhibits

SUBMISSIONS = {"filings": {"recent": {
    "form": ["8-K", "8-K", "10-Q", "8-K", "6-K", "10-K/A", "8-K"],
    "accessionNumber": ["a1", "a2", "a3", "a4", "a5", "a6", "a7"],
    "filingDate": ["2026-10-28", "2026-10-28", "2026-10-28", "2026-09-02", "2026-09-01", "2026-08-01", "2026-11-05"],
    "acceptanceDateTime": [None] * 7,
    "items": ["8.01,9.01", "2.02,9.01", "", "7.01,9.01", "", "", "5.02"],
    "primaryDocument": ["x.htm"] * 7}}}


def test_selection_keeps_supplemental_8ks_beside_the_release():
    chosen = candidates(SUBMISSIONS, "2026-07-01")
    assert [c.accession for c in chosen] == ["a1", "a4", "a5", "a6"]
    assert "8.01" in chosen[0].reason


def test_history_exhibits_by_description_or_the_filings_own_words():
    exhibits = [{"type": "EX-99.1", "description": "EX-99.1", "document": "d1.htm"},
                {"type": "EX-23.1", "description": "Consent", "document": "c.htm"},
                {"type": "EX-99.2", "description": "Recast segment information", "document": "d2.htm"}]
    assert [e["document"] for e in history_exhibits(exhibits)] == ["d2.htm"]
    assert [e["document"] for e in history_exhibits(exhibits, "announcing a change in reportable segments")] == ["d1.htm", "d2.htm"]
