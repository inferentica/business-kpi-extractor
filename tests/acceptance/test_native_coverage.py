"""The coverage replay's generic pieces (kpi_extractor/evals/native_coverage.py), offline and on synthetic rows: what it
counts per path, how it orders a release's exhibits, where it caches a fetch, and that the snapshot read quotes its
parameters. Its real runs need the local read-only snapshot and write their report outside the repository."""
from types import SimpleNamespace

from kpi_extractor.evals import native_coverage as coverage
from kpi_extractor.evidence import Evidence, XbrlLocator


def test_exhibits_take_the_places_their_stored_rows_name():
    values = [{"source_url": "https://x/ex992.htm", "locator": {"table": "B_T15"}},
              {"source_url": "https://x/ex993.htm", "locator": {"block": "C_P2"}}]
    ordered = coverage._in_exhibit_order(["https://x/ex991.htm", "https://x/ex993.htm", "https://x/ex992.htm"], values)
    assert ordered == ["https://x/ex991.htm", "https://x/ex992.htm", "https://x/ex993.htm"]


def test_a_fetch_is_cached_under_the_filers_accession():
    path = coverage.Fetcher().path("https://www.sec.gov/Archives/edgar/data/1327811/000132781126000057/wday-10312026x991.htm")
    assert path.parts[-3:] == ("1327811", "0001327811-26-000057", "wday-10312026x991.htm")
    assert coverage.submission_url("0000320193", "0000320193-26-000020").endswith("/320193/000032019326000020/0000320193-26-000020.txt")


def test_the_snapshot_read_is_read_only_and_quotes_its_parameters(monkeypatch):
    seen = {}

    def fake_run(argv, **kwargs):
        seen["sql"], seen["env"] = argv[-1], kwargs["env"]
        return SimpleNamespace(stdout="[]")

    monkeypatch.setattr(coverage.subprocess, "run", fake_run)
    coverage.Snapshot().rows("select * from t where symbol = %s", "O'X")
    assert "symbol = 'O''X'" in seen["sql"] and seen["env"]["PGOPTIONS"] == "-c default_transaction_read_only=on"


def _evidence(completeness: str, document_ref: str | None) -> Evidence:
    locator = XbrlLocator(concept="us-gaap:Revenues", dimensions={}, period={"start": "2026-07-01", "end": "2026-09-30"},
                          context_ref="c1", unit_ref="usd", unit="iso4217:USD", decimals="-6", entity="1", fact_id="f1",
                          ix={"scale": "6", "sign": None, "format": None})
    return Evidence(locator=locator, printed_text="1,234", reader="xbrl", reader_version="t", reader_config="sha256:" + "0" * 64,
                    source_published_at=None, completeness=completeness, document_ref=document_ref)


def test_the_summary_is_the_publish_steps_own_with_why_evidence_stayed_partial():
    row = {"group_key": "g", "kpi_key": "a", "fiscal_year": "2026", "fiscal_period": "Q3", "value": 1.234e9}
    outcome = {"filing": "f", "slot": "g.a.2026.Q3", "path": "owner_xbrl", "decision": "v1_only", "reason": "evidence_partial",
               "detail": "", "role": "served", "evidence": "partial", "reopened": False, "in_request": False}
    published = {**outcome, "slot": "g.b.2026.Q3", "decision": "published", "reason": "", "evidence": "reproducible",
                 "reopened": True, "in_request": True}
    readings = [SimpleNamespace(row=row, evidence=(_evidence("partial", None),))]
    summary = coverage.summarize([outcome, published], readings, {"g.a.2026.Q3": 1.234e9, "g.b.2026.Q3": 5.0},
                                 {"g.a.2026.Q3": 1.234e9})
    path = summary["owner_xbrl"]
    assert (path["readings"], path["evidence_complete"], path["reopened"], path["request_built"]) == (2, 1, 1, 1)
    assert path["decisions"] == {"v1_only": 1, "published": 1} and path["reasons"] == {"evidence_partial": 1}
    assert list(path["partial_why"]) == ["no registered bytes (none captured, or they do not decode to the text read)"]
    assert (path["agrees_with_stored"], path["differs_or_not_stored"]) == (1, 1)


def test_each_built_request_keeps_its_observations_paths():
    request = {"observations": [{"ref": "o1", "group_key": "g", "kpi_key": "b", "fiscal_year": "2026", "fiscal_period": "Q3"}]}
    results = [{"filing": "f", "status": "sent", "request": request,
                "outcomes": [{"slot": "g.b.2026.Q3", "path": "xbrl", "in_request": True, "role": "served"}]}]
    (record,) = coverage.request_records("auto", "SYM", "co_x", results)
    assert record["observation_paths"] == {"o1": "xbrl"} and record["company_id"] == "co_x"
