"""Candidate establishment (§9.5) and duplicate prevention (§9.6): a repeated disclosure continues its established
metric, a linked series or a name match is held (never merged), unsupported candidates keep their state, and the request
carries the registry sections. Re-evaluation is bounded to the company's unresolved candidates (§9.7)."""
import sys
from pathlib import Path

from kpi_extractor.discovery.establish import Establisher, printing_quote, reevaluate, view_after
from kpi_extractor.discovery.model import Known, context_digest
from kpi_extractor.discovery.tables import TableDiscovery
from kpi_extractor.documents.document import parse_document
from kpi_extractor.registry.view import RegistryView
from kpi_extractor.sources.documents import SourceDocument

sys.path.insert(0, str(Path(__file__).parent))
from test_table_discovery import HTML, fiscal  # noqa: E402

KNOWN = Known.from_sources({"segments.seg_tinder": {"report": {"kind": "xbrl", "concepts": ["Revenues"],
                                                               "members": {"StatementBusinessSegmentsAxis": "TinderMember"}}}},
                           {"segments.seg_tinder": "Tinder"}, {"segments": {"section": "Revenue:"}})


def discover():
    source = SourceDocument.from_bytes(HTML, company_id="co", cik="1", document="doc.htm", document_type="10-Q",
                                       url="https://example.test/doc.htm", capture="fixture", accession="0000000001-26-000001",
                                       disclosed_at="2026-08-05T11:07:49Z", disclosed_precision="second",
                                       disclosed_basis="edgar_acceptance")
    found, _ = TableDiscovery("co", KNOWN, fiscal, source, HTML, (source.payload(),)).discover(
        parse_document(HTML, "https://example.test/doc.htm"))
    return found, source


def establish(view, found, source):
    quotes = {d.candidate_id: q for d in found if (q := printing_quote(d, "co"))}
    return Establisher("co", view, KNOWN).establish(found, run_id="r", job="j", filing="0000000001-26-000001",
                                                    documents=[source.payload()], definition_quotes=quotes,
                                                    filing_currencies={"0000000001-26-000001": "USD"})


def test_new_row_is_established_with_registry_sections_and_unsupported_ones_stay_visible():
    found, source = discover()
    result = establish(RegistryView("co"), found, source)
    request = result.request
    # The metric key is the series and a digest of the line's context (§5.2), never the label slug alone.
    assert [m["metric_key"] for m in request["metrics"]] == ["segments.everyone_everywhere~" + context_digest(
        next(d for d in found if d.label == "Everyone Everywhere" and d.status == "open"))]
    assert [(l["group_key"], l["kpi_key"]) for l in request["series_links"]] == [("segments", "everyone_everywhere")]
    assert [(o["fiscal_year"], o["value"]) for o in request["observations"]] == [("2025", "220504000"), ("2026", "181981000")]
    assert [e["reason_code"] for e in request["events"]] == ["backfill", "first_disclosure"]
    states = {s["state"] for s in request["candidate_states"]}
    assert states == {"established", "unsupported"}
    assert request["series_links"][0]["status"] == "established" and request["decision_evidence"][0]["completeness"] == "reproducible"
    assert result.mappings[0]["source_kind"] == "table" and result.mappings[0]["state"] == "candidate"


def test_a_repeated_disclosure_continues_its_metric_and_never_makes_another():
    found, source = discover()
    first = establish(RegistryView("co"), found, source)
    after = view_after(RegistryView("co"), first.request)
    again = establish(after, found, source)
    assert not again.request.get("metrics")
    plan = next(p for p in again.plans if p.discovery.label == "Everyone Everywhere")
    assert plan.state == "historical" and plan.metric_id == after.metric_of("segments", "everyone_everywhere")
    assert reevaluate(after, found) == [d for d in found if d.candidate_id in after.unresolved["candidates"]]


def test_a_linked_series_or_a_registry_name_is_held_for_issuer_evidence():
    found, source = discover()
    linked = RegistryView("co", links=[{"group_key": "segments", "kpi_key": "everyone_everywhere", "metric_id": "met_x",
                                        "status": "established"}])
    plan = next(p for p in Establisher("co", linked, KNOWN).plan(found) if p.discovery.label == "Everyone Everywhere")
    assert plan.state == "held" and plan.identities == ["met_x"] and "missing mapping" in plan.reason
    named = RegistryView("co", names=[{"subject_id": "met_y", "subject_kind": "metric", "name": "Everyone  everywhere"}])
    plan = next(p for p in Establisher("co", named, KNOWN).plan(found) if p.discovery.label == "Everyone Everywhere")
    assert plan.state == "held" and plan.identities == ["met_y"]
