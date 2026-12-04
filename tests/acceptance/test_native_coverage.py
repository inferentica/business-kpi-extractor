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


def test_counts_per_path_keep_reproducible_partial_and_missing_evidence_apart():
    rows = [{"group_key": "g", "kpi_key": k, "fiscal_year": "2026", "fiscal_period": "Q3", "value": 1.234e9,
             "validation_status": "verified", "method": "xbrl", "locator": {"concept": "us-gaap:Revenues"}} for k in "abc"]
    rows.append({**rows[0], "kpi_key": "d", "validation_status": "needs_review"})
    readings = [SimpleNamespace(row=rows[0], evidence=(_evidence("partial", None),))]
    counts = coverage.tally("owner", rows, readings, [], truth={("g", "a", "2026", "Q3"): {"value": 1.234e9}})
    assert counts["owner:xbrl"]["readings"] == 3 and counts["owner:xbrl"]["held"] == 1
    assert counts["owner:xbrl"]["partial"] == 1 and counts["owner:xbrl"]["no evidence built"] == 2
    assert counts["owner:xbrl"]["agrees_with_stored"] == 1 and counts["owner:xbrl"]["differs_or_not_stored"] == 2
    assert any(key.startswith("partial: no registered bytes") for key in counts["owner:xbrl"])
