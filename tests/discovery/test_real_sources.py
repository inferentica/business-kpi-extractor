"""Discovery and backfill over real public filings in the local source cache (QUOTIVA_SOURCES; skipped without them):
MTCH's cold transition (§14.1), Alphabet's Case C and golden lines (§14.2), Microsoft's supplemental backfill (§10.3), and
the backend fixtures built from them (tests/fixtures/discovery/registry_requests)."""
import json
from datetime import date
from pathlib import Path

import pytest

from kpi_extractor.discovery.run import cached

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "discovery" / "registry_requests"
NEEDED = [("891103", "0000891103-26-000073", "0000891103-26-000073.txt"),
          ("891103", "0000891103-26-000130", "0000891103-26-000130.txt"),
          ("891103", "0000891103-26-000163", "mtch-20260930.htm"),
          ("1652044", "0001652044-26-000071", "0001652044-26-000071.txt"),
          ("1652044", "0001652044-25-000062", "0001652044-25-000062.txt"),
          ("789019", "0001193125-26-380280", "d291965dex991.htm"),
          ("789019", "0001193125-26-436149", "msft-ex99_1.htm")]
pytestmark = pytest.mark.skipif(any(cached(*item) is None for item in NEEDED),
                                reason="public filings not in the local source cache (QUOTIVA_SOURCES)")


@pytest.fixture(scope="module")
def mtch():
    from kpi_extractor.discovery import case_mtch
    return case_mtch.run()


def test_mtch_cold_transition_from_the_predecessor_state(mtch):
    pre = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "discovery" / "mtch_pre_transition.json").read_text())
    assert not any("everyone" in key or "ee_all" in key for key in pre["lines"])          # no successor template
    q2 = mtch["q2"]
    assert (q2["expected"], q2["supported"], q2["verified"], q2["unsupported"], q2["missing"], q2["incorrect"]) == (25, 17, 17, 8, 0, 0)
    assert q2["published_ready"] == 8                                       # Everyone Everywhere: 4 groups x (Q2 2026, recast Q2 2025)
    assert "held" in mtch["q2_outcome"].not_refreshed[("revenue_brand", "br_ee")]
    assert [r["type"] for r in mtch["request"]["relationships"]] == ["MERGED"] * 4
    q3 = mtch["q3"]
    assert (q3["verified"], q3["unsupported"], q3["missing"], q3["incorrect"]) == (13, 8, 0, 0)
    assert mtch["q3_new_identities"] == 0


def test_alphabet_case_c_and_golden_lines():
    from kpi_extractor.discovery import case_googl
    case = case_googl.case_c()
    assert not case["outcome"].not_refreshed and len(case["outcome"].refreshed) == 6      # every known line refreshes
    established = {p.series for p in case["result"].plans if p.state == "established"}
    assert {("products", "youtube_ads"), ("products", "google_search_and_other"), ("segments", "hedging_gains_losses")} <= established
    held = {p.discovery.label: p.reason for p in case["result"].plans if p.state == "held"}
    assert "subtotal" in held["Google advertising"] and "consolidation item" in held["Alphabet-level activities"]
    assert [g["outcome"] for g in case_googl.golden()] == ["verified"] * 5


def test_microsoft_backfill_availability_and_selection():
    from kpi_extractor.discovery import case_msft
    chosen = {c.accession for c in case_msft.selection()}
    assert {"0001193125-26-380280", "0001193125-26-436149"} <= chosen and "0001193125-26-436122" not in chosen
    result = case_msft.backfill()
    assert result["availability"]["2024-FY"] == "2026-10-28T20:11:03Z"
    assert result["availability"]["2025-FY"] == result["availability"]["2026-FY"] == "2026-09-02T20:30:24Z"
    azure = {f"{o['fiscal_year']}-{o['fiscal_period']}": o for o in result["request"]["observations"] if o["kpi_key"] == "azure"}
    assert (azure["2024-FY"]["value"], azure["2025-FY"]["value"], azure["2026-FY"]["value"]) == ("54070000000", "72610000000", "101938000000")
    assert [e["document"] for e in azure["2025-FY"]["evidence"]] == ["d291965dex991.htm", "msft-ex99_1.htm"]
    assert {o["basis_ref"] for o in result["request"]["observations"] if o["kpi_key"] != "azure"} == {"basis:co_fixture:products:original"}
    deck_only = case_msft.backfill(with_recast=False)
    assert "2024-FY" not in deck_only["availability"]                                  # never inferred from September


def test_backend_fixtures_are_reproduced_from_the_sources():
    from kpi_extractor.discovery.fixtures import build
    for name, document in build().items():
        assert json.loads(json.dumps(document, default=str)) == json.loads((FIXTURES / name).read_text()), name


def test_googl_report_step_reads_the_five_golden_figures_offline():
    """The deterministic report step (SymbolPipeline._read_report) over the two 10-Qs gives the five golden figures as
    verified XBRL rows: the misses are not in source bytes, readers, breakdown discovery or the hedging line."""
    from kpi_extractor.evals.native_drive import LocalSource, RecordingControl, pipeline_for, publication_on, read_report
    from kpi_extractor.sources.base import FilingRef
    docs, subs, refs = {}, {}, []
    for accession, document, end, filed in (("0001652044-26-000071", "goog-20260630.htm", "2026-06-30", "2026-07-23"),
                                             ("0001652044-25-000062", "goog-20250630.htm", "2025-06-30", "2025-07-24")):
        url = f"https://www.sec.gov/Archives/edgar/data/1652044/{accession.replace('-', '')}/{document}"
        docs[url] = cached("1652044", accession, document).read_bytes()
        subs[accession] = cached("1652044", accession, f"{accession}.txt").read_bytes()
        refs.append(FilingRef(accession, "10-Q", date.fromisoformat(filed), "periodic_report", url, date.fromisoformat(end)))
    with publication_on():
        pipeline = pipeline_for(LocalSource(documents=docs, submissions=subs), RecordingControl("co_fixture", "1652044", "r"),
                                symbol="GOOGL", company_id="co_fixture", cik="1652044", fiscal_year_end="1231",
                                today=date(2026, 12, 4))
        for ref in refs:
            read_report(pipeline, ref)
    rows = {(v["group_key"], v["kpi_key"], v["period_end"]): v for v in dict(pipeline.store.values).values()}
    for key, value in ((("products", "youtubeads", "2026-06-30")), 11055000000), ((("segments", "googlecloud", "2026-06-30")), 24768000000), \
            ((("products", "googlesearchandother", "2026-06-30")), 63271000000), \
            ((("products", "googlesubscriptionsplatformsanddevices", "2025-06-30")), 11203000000), \
            ((("products", "hedginggains", "2025-06-30")), -112000000):
        assert rows[key]["validation_status"] == "verified" and rows[key]["value"] == value
