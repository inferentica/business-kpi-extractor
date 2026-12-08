"""Cached-evidence real-issuer acceptance regressions (`P4-05`) for DPZ, LVS, META, GOOGL, GS, and ADBE.

Reopens actual cached SEC filings under `QUOTIVA_SOURCES` (skipping cleanly in offline CI when unset)
with strict Phase 4 temporal context (`strict=True`), explicit cutoff enforcement, and honest
assertions separating deterministically `DECIDED` cases from genuine evidence-backed abstentions
(`UNRESOLVED` / `PROPOSED`) and fail-closed `CONFLICTING` continuity guards.
"""
from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path

import pytest

from kpi_extractor.evals.identity_boundary import registry_request
from kpi_extractor.identity.candidates import NUMBERS_DIFFER, Printed
from kpi_extractor.identity.contracts import TemporalContext, TimestampValue, fiscal_window_for
from kpi_extractor.identity.passages import SourceText, reopen
from kpi_extractor.identity.proposals import parse_proposal
from kpi_extractor.identity.resolver import DECIDED, UNRESOLVED, Line, Overlap, Question, resolve
from kpi_extractor.identity.temporal import eligible_sources
from kpi_extractor.identity.validation import validate_v2

SOURCES_ENV = os.environ.get("QUOTIVA_SOURCES", "")
SOURCES_ROOT = Path(SOURCES_ENV) if SOURCES_ENV else None


def _cached_source(
    rel_path: str,
    key: str,
    disclosed_at: str,
    role: str,
    company_id: str,
    *,
    reporting_period: dict | None = None,
    fiscal_year_end: str = "1231",
) -> SourceText:
    if SOURCES_ROOT is None:
        pytest.skip("QUOTIVA_SOURCES not set (offline CI without local SEC cache)")
    path = SOURCES_ROOT / rel_path
    if not path.exists():
        pytest.skip(f"Local cached SEC source not present: {rel_path}")
    return SourceText(
        key,
        path.read_bytes(),
        f"file://{path}",
        disclosed_at=disclosed_at,
        meta={"company_id": company_id, "role": role},
        reporting_period=reporting_period,
        fiscal_year_end=fiscal_year_end,
    )


def _strict_tc(period_label: str, fye: str, cutoff: str) -> TemporalContext:
    return TemporalContext(target_period=fiscal_window_for(period_label, fye), cutoff=TimestampValue.parse(cutoff))


def _reopened_row(source: SourceText, label_substring: str, row_substring: str = "") -> tuple[int, int, str]:
    for table_idx, row_idx, label, text in source.rows():
        if label_substring.lower() in label.lower() and row_substring.lower() in text.lower():
            passage = source.row_passage(table_idx, row_idx)
            assert passage is not None and passage.reopened
            assert reopen(source, passage.locator, passage.text, "table")
            return table_idx, row_idx, text
    raise AssertionError(f"Expected row ({label_substring!r}, {row_substring!r}) not found in {source.key}")


def _reopened_sentence(source: SourceText, substring: str) -> str:
    for block_id, block_idx, sentence in source.sentences():
        if substring in sentence:
            passage = source.sentence_passage(block_id, block_idx, sentence)
            assert passage.reopened
            assert reopen(source, passage.locator, passage.text, "text")
            return sentence
    raise AssertionError(f"Expected sentence {substring!r} not found in {source.key}")


def _assert_same_blocked(q: Question, proposal_id: str, quote_source: str, quote_text: str) -> None:
    prop = parse_proposal({
        "proposal_id": proposal_id,
        "provenance": "synthetic",
        "type": "SAME",
        "quotations": [{"document": quote_source, "text": quote_text, "purpose": "continuity"}],
    })
    out, _ = validate_v2(prop, q, strict=True)
    assert out.outcome != DECIDED and out.type == "UNCERTAIN"


# --- 1. DPZ: FY23 -> FY24 Supply Chain ASU 2023-07 basis transition + sr_elim evidence ---

def test_p4_05_dpz_fy24_supply_chain_basis_change_and_sr_elim():
    dpz23 = _cached_source(
        "identity/1286681/0000950170-24-019725/dpz-20231231.htm",
        "0000950170-24-019725",
        "2024-02-26",
        "old",
        "cik:1286681",
        reporting_period={"fiscal_year": "2023", "fiscal_period": "FY"},
    )
    dpz24 = _cached_source(
        "identity/1286681/0000950170-25-025223/dpz-20241229.htm",
        "0000950170-25-025223",
        "2025-02-24",
        "new",
        "cik:1286681",
        reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"},
    )
    # Reopen Note 1 ASU 2023-07 adoption, Note 11 intersegment description, and Note 11 sr_elim table rows.
    asu_sent = _reopened_sentence(dpz24, "adopted ASU 2023-07 and included the relevant disclosures within Note 11")
    assert "December 29, 2024" in asu_sent
    _reopened_sentence(dpz24, "Intersegment revenues are comprised of sales of food, and to a lesser extent, other products")
    _, _, fy24_gross = _reopened_row(dpz24, "Supply chain", "2,966,953")
    _, _, fy24_elim = _reopened_row(dpz24, "Supply chain - intersegment revenues", "(121,172)")
    _, _, fy23_elim = _reopened_row(dpz24, "Supply chain - intersegment revenues", "(114,215)")
    assert "2,966,953" in fy24_gross and "(121,172)" in fy24_elim and "(114,215)" in fy23_elim

    q = Question(
        "cik:1286681",
        Line.of("Supply Chain"),
        Line.of("Supply chain"),
        [],
        {"0000950170-24-019725": dpz23, "0000950170-25-025223": dpz24},
        ("0000950170-25-025223",),
        ("0000950170-24-019725",),
        measure="revenue",
        temporal=_strict_tc("FY2024-FY", "1231", "2025-02-24"),
        subject_kind="metric",
        fiscal_year_end="1231",
    )
    res = resolve(q, strict=True)
    # Breakdown-wide ASU 2023-07 adoption is detected as proposed BASIS_CHANGE and held fail-closed (never false SAME).
    assert res.outcome == UNRESOLVED and res.type == "UNCERTAIN" and res.proposed == "BASIS_CHANGE"
    assert any(p.reopened and "ASU 2023-07" in p.text for _, p in res.quotes)
    assert any("BASIS_CHANGE" in msg for msg in res.questions)

    _assert_same_blocked(q, "dpz-same", "0000950170-25-025223", "Supply chain Segment Income increased $35.2 million")


# --- 2. LVS: FY2024 ASU 2023-07 property & Ferry Operations and Other ---

def test_p4_05_lvs_fy24_asu_2023_07_and_ferry_operations():
    lvs21 = _cached_source(
        "identity/1300514/0001300514-22-000004/lvs_ex991x12312021.htm",
        "0001300514-22-000004",
        "2022-01-26",
        "old",
        "cik:1300514",
        reporting_period={"fiscal_year": "2021", "fiscal_period": "FY"},
    )
    lvs24 = _cached_source(
        "identity/1300514/0001300514-25-000040/lvs-20241231.htm",
        "0001300514-25-000040",
        "2025-02-07",
        "new",
        "cik:1300514",
        reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"},
    )
    _reopened_sentence(lvs24, "FASB issued ASU 2023-07, Segment Reporting (Topic 280)")
    _reopened_sentence(lvs24, "The Company adopted the new accounting pronouncement on January 1, 2024.")
    _reopened_sentence(lvs24, "Ferry Operations and Other (comprised primarily of the Company’s ferry operations")
    _reopened_sentence(lvs24, "Intersegment transactions, with the exception of intercompany royalties, are not eliminated")
    _reopened_row(lvs24, "Net revenues before intersegment eliminations", "11,587")
    _reopened_row(lvs24, "Ferry Operations and Other", "719")

    for label in ("The Venetian Macao", "Marina Bay Sands", "Ferry Operations and Other"):
        q = Question(
            "cik:1300514",
            Line.of(label),
            Line.of(label),
            [],
            {"0001300514-22-000004": lvs21, "0001300514-25-000040": lvs24},
            ("0001300514-25-000040",),
            ("0001300514-22-000004",),
            measure="operating_income",
            canonical_metric="adjusted_ebitda",
            temporal=_strict_tc("FY2024-FY", "1231", "2025-02-07"),
            subject_kind="metric",
            fiscal_year_end="1231",
        )
        res = resolve(q, strict=True)
        # Multi-sentence ASU 2023-07 disclosure does not name individual segments as changed; resolver genuinely abstains.
        assert res.outcome == UNRESOLVED and res.type == "UNCERTAIN" and res.proposed is None
        _assert_same_blocked(q, f"lvs-same-{label}", "0001300514-25-000040", "The Company adopted the new accounting pronouncement on January 1, 2024.")


# --- 3. META: Other Revenue breakout (Q4 2021) & FY2018 Rest of World ---

def test_p4_05_meta_q4_21_other_revenue_breakout_and_fy18_rest_of_world():
    # 3a. Other -> Other revenue (Q3 2021 -> Q4 2021 EX-99.1, cutoff 2022-02-02 excludes 2022-02-03 10-K)
    m_q3_21 = _cached_source(
        "1326801/0001326801-21-000062/fb-09302021xexhibit991.htm",
        "0001326801-21-000062",
        "2021-10-25",
        "old",
        "cik:1326801",
        reporting_period={"fiscal_year": "2021", "fiscal_period": "Q3"},
    )
    m_q4_21 = _cached_source(
        "1326801/0001326801-22-000015/fb-12312021xexhibit991.htm",
        "0001326801-22-000015",
        "2022-02-02",
        "new",
        "cik:1326801",
        reporting_period={"fiscal_year": "2021", "fiscal_period": "Q4"},
    )
    m_fy21 = _cached_source(
        "1326801/0001326801-22-000018/fb-20211231.htm",
        "0001326801-22-000018",
        "2022-02-03",
        "new",
        "cik:1326801",
        reporting_period={"fiscal_year": "2021", "fiscal_period": "FY"},
    )
    _reopened_sentence(m_q3_21, "plan to break out Facebook Reality Labs, or FRL, as a separate reporting segment")
    _reopened_sentence(m_q4_21, "Beginning in the fourth quarter of 2021, we report our financial results based on two reportable segments:")
    _reopened_row(m_q3_21, "Other", "734")
    _reopened_row(m_q4_21, "Other revenue", "176")
    _reopened_row(m_q4_21, "Reality Labs", "558")
    _reopened_sentence(m_fy21, "Other revenue consists of net fees we receive from developers using our Payments infrastructure")

    q_other = Question(
        "cik:1326801",
        Line.of("Other"),
        Line.of("Other revenue"),
        [Overlap("2021-Q3", Printed("734", Decimal("1e6")), Printed("176", Decimal("1e6")), "0001326801-21-000062", "0001326801-22-000015")],
        {"0001326801-21-000062": m_q3_21, "0001326801-22-000015": m_q4_21, "0001326801-22-000018": m_fy21},
        ("0001326801-22-000015", "0001326801-22-000018"),
        ("0001326801-21-000062",),
        measure="revenue",
        temporal=_strict_tc("FY2021-Q4", "1231", "2022-02-02"),
        subject_kind="metric",
        fiscal_year_end="1231",
    )
    # Strict cutoff 2022-02-02 excludes FY21 10-K filed 2022-02-03.
    elig = eligible_sources(q_other, strict=True)
    assert set(elig) == {"0001326801-21-000062", "0001326801-22-000015"}
    res_other = resolve(q_other, strict=True)
    assert res_other.outcome == UNRESOLVED and res_other.type == "UNCERTAIN"
    assert NUMBERS_DIFFER in res_other.candidate.signals
    _assert_same_blocked(
        q_other,
        "meta-other-same",
        "0001326801-22-000015",
        "Beginning in the fourth quarter of 2021, we report our financial results based on two reportable segments:",
    )

    # 3b. FY2018 Rest of World: FY17 Rest of the world ($22,919M all non-US) -> FY18 Rest of World ($3,541M Africa/LatAm/ME)
    m_fy17 = _cached_source(
        "identity/1326801/0001326801-18-000009/fb-12312017x10k.htm",
        "0001326801-18-000009",
        "2018-02-01",
        "old",
        "cik:1326801",
        reporting_period={"fiscal_year": "2017", "fiscal_period": "FY"},
    )
    m_fy18 = _cached_source(
        "identity/1326801/0001326801-19-000009/fb-12312018x10k.htm",
        "0001326801-19-000009",
        "2019-01-31",
        "new",
        "cik:1326801",
        reporting_period={"fiscal_year": "2018", "fiscal_period": "FY"},
    )
    _reopened_row(m_fy17, "Rest of the world(1)", "22,919")
    _reopened_row(m_fy18, "Rest of World(3)", "3,541")
    _reopened_sentence(m_fy18, "Europe includes Russia and Turkey, and Rest of World includes Africa, Latin America, and the Middle East.")

    q_row = Question(
        "cik:1326801",
        Line.of("Rest of the world"),
        Line.of("Rest of World"),
        [Overlap("2017-FY", Printed("22,919", Decimal("1e6")), Printed("3,541", Decimal("1e6")), "0001326801-18-000009", "0001326801-19-000009")],
        {"0001326801-18-000009": m_fy17, "0001326801-19-000009": m_fy18},
        ("0001326801-19-000009",),
        ("0001326801-18-000009",),
        measure="revenue",
        temporal=_strict_tc("FY2018-FY", "1231", "2019-01-31"),
        subject_kind="metric",
        fiscal_year_end="1231",
    )
    res_row = resolve(q_row, strict=True)
    assert res_row.outcome == UNRESOLVED and res_row.type == "UNCERTAIN"
    assert NUMBERS_DIFFER in res_row.candidate.signals
    _assert_same_blocked(
        q_row,
        "meta-row-same",
        "0001326801-19-000009",
        "(3) Europe includes Russia and Turkey, and Rest of World includes Africa, Latin America, and the Middle East.",
    )


# --- 4. GOOGL: FY2018 Nest transfer (donor & recipient) & FY2019 Cloud breakout ---

def test_p4_05_googl_fy18_nest_transfer_and_fy19_cloud_breakout():
    g17 = _cached_source(
        "identity/1652044/0001652044-18-000007/goog10-kq42017.htm",
        "0001652044-18-000007",
        "2018-02-05",
        "old",
        "cik:1652044",
        reporting_period={"fiscal_year": "2017", "fiscal_period": "FY"},
    )
    g18 = _cached_source(
        "identity/1652044/0001652044-19-000004/goog10-kq42018.htm",
        "0001652044-19-000004",
        "2019-02-04",
        "new",
        "cik:1652044",
        reporting_period={"fiscal_year": "2018", "fiscal_period": "FY"},
    )
    g19 = _cached_source(
        "identity/1652044/0001652044-20-000008/goog10-k2019.htm",
        "0001652044-20-000008",
        "2020-02-03",
        "new",
        "cik:1652044",
        reporting_period={"fiscal_year": "2019", "fiscal_period": "FY"},
    )
    # 4a. FY2018 Nest move: dated sentence ("In Q1 2018, Nest joined...") precedes undated consequence sentence.
    _reopened_sentence(g17, "Revenues from the Other Bets are derived primarily through the sales of internet and TV services through Fiber, sales of Nest products and services")
    _reopened_sentence(g18, "In Q1 2018, Nest joined Google’s hardware team.")
    _reopened_sentence(g18, "Consequently, the financial results of Nest are reported in the Google segment, with Nest revenues reflected in Google other revenues.")

    for line_label in ("Google other revenues", "Other Bets revenues"):
        q_nest = Question(
            "cik:1652044",
            Line.of(line_label),
            Line.of(line_label),
            [],
            {"0001652044-18-000007": g17, "0001652044-19-000004": g18},
            ("0001652044-19-000004",),
            ("0001652044-18-000007",),
            measure="revenue",
            temporal=_strict_tc("FY2018-FY", "1231", "2019-02-04"),
            subject_kind="metric",
            fiscal_year_end="1231",
        )
        res_nest = resolve(q_nest, strict=True)
        # Strict Tier 5 temporal guard refuses undated follow-on sentence rather than inheriting source period.
        assert res_nest.outcome == UNRESOLVED and res_nest.type == "UNCERTAIN"
        _assert_same_blocked(q_nest, f"googl-nest-same-{line_label}", "0001652044-19-000004", "In Q1 2018, Nest joined Google’s hardware team.")

    # 4b. FY2019 Google Cloud breakout: Google other revenues (2018: $19,906M) -> Google other (2018 recast: $14,063M) + Google Cloud ($5,838M)
    _reopened_row(g18, "Google other revenues", "19,906")
    _reopened_row(g19, "Google Cloud", "5,838")
    _reopened_row(g19, "Google other(1)", "14,063")
    _reopened_sentence(g19, "(1) YouTube non-advertising revenues are included in Google other revenues.")
    _reopened_sentence(g19, "YouTube non-advertising, including YouTube Premium and YouTube TV subscriptions")

    q_cloud = Question(
        "cik:1652044",
        Line.of("Google other revenues"),
        Line.of("Google other"),
        [Overlap("2018-FY", Printed("19,906", Decimal("1e6")), Printed("14,063", Decimal("1e6")), "0001652044-19-000004", "0001652044-20-000008")],
        {"0001652044-19-000004": g18, "0001652044-20-000008": g19},
        ("0001652044-20-000008",),
        ("0001652044-19-000004",),
        measure="revenue",
        temporal=_strict_tc("FY2019-FY", "1231", "2020-02-03"),
        subject_kind="metric",
        fiscal_year_end="1231",
    )
    res_cloud = resolve(q_cloud, strict=True)
    assert res_cloud.outcome == UNRESOLVED and res_cloud.type == "UNCERTAIN"
    assert NUMBERS_DIFFER in res_cloud.candidate.signals
    _assert_same_blocked(q_cloud, "googl-cloud-same", "0001652044-20-000008", "(1) YouTube non-advertising revenues are included in Google other revenues.")


# --- 5. GS: Q2 2022 AUS inflows, 2019 IB realignment, 2025 Platform Solutions realignment ---

def test_p4_05_gs_aus_inflows_2019_ib_and_2025_platform_solutions():
    # 5a. Q2 2022 -> Q2 2023 Total AUS net inflows / (outflows): 300 -> (5) after NNIP $305B acquisitions breakout
    gs_q2_22 = _cached_source(
        "identity/886982/0001193125-22-195706/d322190dex991.htm",
        "0001193125-22-195706",
        "2022-07-18",
        "old",
        "cik:886982",
        reporting_period={"fiscal_year": "2022", "fiscal_period": "Q2"},
    )
    gs_q2_23 = _cached_source(
        "identity/886982/0001193125-23-189212/d523443dex991.htm",
        "0001193125-23-189212",
        "2023-07-19",
        "new",
        "cik:886982",
        reporting_period={"fiscal_year": "2023", "fiscal_period": "Q2"},
    )
    _reopened_row(gs_q2_22, "Total AUS net inflows / (outflows)", "300")
    _reopened_row(gs_q2_22, "5.", "NN Investment Partners")
    _reopened_row(gs_q2_23, "Total AUS net inflows / (outflows)", "(5)")
    _reopened_row(gs_q2_23, "Acquisitions / (dispositions)", "305")

    q_aus = Question(
        "cik:886982",
        Line.of("Total AUS net inflows / (outflows)"),
        Line.of("Total AUS net inflows / (outflows)"),
        [Overlap("2022-Q2", Printed("300", Decimal("1e9")), Printed("(5)", Decimal("1e9")), "0001193125-22-195706", "0001193125-23-189212")],
        {"0001193125-22-195706": gs_q2_22, "0001193125-23-189212": gs_q2_23},
        ("0001193125-23-189212",),
        ("0001193125-22-195706",),
        measure="other_kpi",
        canonical_metric="aus_net_inflows",
        temporal=_strict_tc("FY2023-Q2", "1231", "2023-07-19"),
        subject_kind="metric",
        fiscal_year_end="1231",
    )
    res_aus = resolve(q_aus, strict=True)
    assert res_aus.outcome == UNRESOLVED and res_aus.type == "UNCERTAIN"
    assert NUMBERS_DIFFER in res_aus.candidate.signals

    # 5b. 2019 Investment Banking realignment (FY18 10-K -> 2020-01-06 8-K)
    gs18 = _cached_source(
        "identity/886982/0001193125-19-050198/d669877d10k.htm",
        "0001193125-19-050198",
        "2019-02-26",
        "old",
        "cik:886982",
        reporting_period={"fiscal_year": "2018", "fiscal_period": "FY"},
    )
    gs20_8k = _cached_source(
        "identity/886982/0001193125-20-002365/d860810d8k.htm",
        "0001193125-20-002365",
        "2020-01-06",
        "new",
        "cik:886982",
        reporting_period={"fiscal_year": "2019", "fiscal_period": "FY"},
    )
    _reopened_sentence(gs20_8k, "made certain changes to its business segments, commencing with the fourth quarter of 2019.")
    ib_bullet = _reopened_sentence(gs20_8k, "Investment Banking additionally includes the results from lending to corporate clients")
    _reopened_sentence(gs20_8k, "previously reported in Investment Banking.")

    q_ib = Question(
        "cik:886982",
        Line.of("Investment Banking"),
        Line.of("Investment Banking"),
        [],
        {"0001193125-19-050198": gs18, "0001193125-20-002365": gs20_8k},
        ("0001193125-20-002365",),
        ("0001193125-19-050198",),
        measure="revenue",
        temporal=_strict_tc("FY2019-FY", "1231", "2020-01-06"),
        subject_kind="metric",
        fiscal_year_end="1231",
    )
    res_ib = resolve(q_ib, strict=True)
    # Undated bullet sentence is held by Tier 5 strict temporal binding rather than inheriting filing period.
    assert res_ib.outcome == UNRESOLVED and res_ib.type == "UNCERTAIN"
    _assert_same_blocked(q_ib, "gs-ib-same", "0001193125-20-002365", ib_bullet)

    # 5c. 2025 Platform Solutions realignment (FY24 10-K -> FY25 10-K)
    gs24 = _cached_source(
        "identity/886982/0000886982-25-000005/gs-20241231.htm",
        "0000886982-25-000005",
        "2025-02-26",
        "old",
        "cik:886982",
        reporting_period={"fiscal_year": "2024", "fiscal_period": "FY"},
    )
    gs25 = _cached_source(
        "identity/886982/0000886982-26-000091/gs-20251231.htm",
        "0000886982-26-000091",
        "2026-02-25",
        "new",
        "cik:886982",
        reporting_period={"fiscal_year": "2025", "fiscal_period": "FY"},
    )
    _reopened_sentence(gs25, "Beginning with the fourth quarter of 2025, we made certain changes to our segments")
    ps_bullet = _reopened_sentence(gs25, "results from our transaction banking business, which are reported in Other (previously reported in Platform Solutions).")

    q_ps = Question(
        "cik:886982",
        Line.of("Platform Solutions"),
        Line.of("Platform Solutions"),
        [],
        {"0000886982-25-000005": gs24, "0000886982-26-000091": gs25},
        ("0000886982-26-000091",),
        ("0000886982-25-000005",),
        measure="revenue",
        temporal=_strict_tc("FY2025-FY", "1231", "2026-02-25"),
        subject_kind="metric",
        fiscal_year_end="1231",
    )
    res_ps = resolve(q_ps, strict=True)
    assert res_ps.outcome == UNRESOLVED and res_ps.type == "UNCERTAIN"
    _assert_same_blocked(q_ps, "gs-ps-same", "0000886982-26-000091", ps_bullet)


# --- 6. ADBE: Recipient-side Publishing -> Publishing and Advertising paired with donor Digital Experience ---

def test_p4_05_adbe_recipient_publishing_paired_with_donor_digital_experience():
    adbe19 = _cached_source(
        "identity/796343/0000796343-20-000013/adbe10kfy19.htm",
        "0000796343-20-000013",
        "2020-01-21",
        "old",
        "cik:796343",
        reporting_period={"fiscal_year": "2019", "fiscal_period": "FY"},
        fiscal_year_end="1130",
    )
    adbe20 = _cached_source(
        "identity/796343/0000796343-21-000004/adbe-20201127.htm",
        "0000796343-21-000004",
        "2021-01-15",
        "new",
        "cik:796343",
        reporting_period={"fiscal_year": "2020", "fiscal_period": "FY"},
        fiscal_year_end="1130",
    )
    sources = {"0000796343-20-000013": adbe19, "0000796343-21-000004": adbe20}
    tc = _strict_tc("FY2020-Q4", "1130", "2021-01-15")

    q_recipient = Question(
        "cik:796343",
        Line.of("Publishing"),
        Line.of("Publishing and Advertising"),
        [],
        sources,
        ("0000796343-21-000004",),
        ("0000796343-20-000013",),
        measure="revenue",
        temporal=tc,
        subject_kind="metric",
        fiscal_year_end="1130",
    )
    res_rec = resolve(q_recipient, strict=True)
    assert res_rec.outcome == DECIDED and res_rec.type == "REDEFINED"
    assert res_rec.complete and len(res_rec.quotes) >= 3 and all(p.reopened for _, p in res_rec.quotes)
    assert any(
        s.kind == "entity" and s.type == "RECLASSIFIED"
        and "Advertising Cloud" in s.subject
        and s.from_lines == ("Digital Experience",)
        and s.to_lines == ("Publishing and Advertising",)
        for s in res_rec.subjects
    )
    assert any(s.kind == "metric" and s.type == "REDEFINED" and s.subject == "Digital Experience" for s in res_rec.subjects)

    q_donor = Question(
        "cik:796343",
        Line.of("Digital Experience"),
        Line.of("Digital Experience"),
        [],
        sources,
        ("0000796343-21-000004",),
        ("0000796343-20-000013",),
        measure="revenue",
        temporal=tc,
        subject_kind="metric",
        fiscal_year_end="1130",
    )
    res_don = resolve(q_donor, strict=True)
    assert res_don.outcome == DECIDED and res_don.type == "REDEFINED"
    assert res_don.complete and all(p.reopened for _, p in res_don.quotes)

    req_rec = registry_request("adbe-pub-recipient", res_rec, q_recipient, "0000796343")
    req_don = registry_request("adbe-dx-donor", res_don, q_donor, "0000796343")
    assert req_rec["relationships"][0]["type"] == "REDEFINED"
    assert req_don["relationships"][0]["type"] == "REDEFINED"
