"""Discovery identity integrity (Phase 3 Finalization §5): two readers' views are one observation only on positive
source equivalence, and candidate signatures and registry keys carry the context that makes a line what it is.

SYNTHETIC: the inline XBRL 10-Q below is hand-written for these tests (Example Corp, no real filing). Its segment note
tags Cloud and Devices revenue in the table cells (inline elements, a "$" in a cell of its own); the MD&A prints the same
block again untagged; a discontinued-operations table, an external-revenue table and a product-revenue table print a
"Cloud" row with the same figure. The real-source counterparts (MTCH, Alphabet) are in test_real_sources.py.
"""
from dataclasses import replace
from datetime import date

from kpi_extractor.discovery.equivalence import Cell, inline_cells, locate, proof, scope_words, total_scope
from kpi_extractor.discovery.establish import Establisher, printing_quote, view_after
from kpi_extractor.discovery.model import (Discovery, Known, Reading, context_digest, definition_terms, entity_key_of,
                                           metric_key_of)
from kpi_extractor.discovery.run import attach_printings
from kpi_extractor.discovery.tables import TableDiscovery
from kpi_extractor.documents.document import parse_document
from kpi_extractor.registry.view import RegistryView
from kpi_extractor.sources.documents import SourceDocument
from kpi_extractor.xbrl.evidence import facts_in, xbrl_evidence

URL = "https://example.test/excorp-20260630.htm"


def _context(cid: str, member: str | None, start: str, end: str) -> str:
    segment = (f'<xbrli:segment><xbrldi:explicitMember dimension="us-gaap:StatementBusinessSegmentsAxis">ex:{member}'
               f'</xbrldi:explicitMember></xbrli:segment>') if member else ""
    return (f'<xbrli:context id="{cid}"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">0000123456'
            f'</xbrli:identifier>{segment}</xbrli:entity><xbrli:period><xbrli:startDate>{start}</xbrli:startDate>'
            f'<xbrli:endDate>{end}</xbrli:endDate></xbrli:period></xbrli:context>')


def _fact(cid: str, fid: str, text: str) -> str:
    return (f'<ix:nonFraction name="us-gaap:Revenues" contextRef="{cid}" unitRef="usd" decimals="-6" scale="6" '
            f'format="ixt:num-dot-decimal" id="{fid}">{text}</ix:nonFraction>')


def _block(rows: list[tuple[str, str, str]], total: tuple[str, str, str], section: str = "Revenues:") -> str:
    head = ('<tr><td></td><td colspan="2">Three Months Ended June 30,</td><td colspan="2"></td></tr>'
            '<tr><td></td><td colspan="2">2026</td><td colspan="2">2025</td></tr>'
            '<tr><td>(In millions)</td><td></td><td></td><td></td><td></td></tr>'
            f'<tr><td>{section}</td><td></td><td></td><td></td><td></td></tr>')
    body = "".join(f"<tr><td>{label}</td><td>$</td><td>{now}</td><td>$</td><td>{then}</td></tr>" for label, now, then in rows)
    return f"<table>{head}{body}<tr><td>{total[0]}</td><td>$</td><td>{total[1]}</td><td>$</td><td>{total[2]}</td></tr></table>"


CONTEXTS = "".join(_context(*c) for c in (("c-cloud", "CloudMember", "2026-04-01", "2026-06-30"),
                                          ("c-cloud-py", "CloudMember", "2025-04-01", "2025-06-30"),
                                          ("c-dev", "DevicesMember", "2026-04-01", "2026-06-30"),
                                          ("c-dev-py", "DevicesMember", "2025-04-01", "2025-06-30")))
HTML = f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
      xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
      xmlns:us-gaap="http://fasb.org/us-gaap/2025" xmlns:ex="http://example.com/ex" xmlns:ixt="http://www.xbrl.org/inlineXBRL/transformation/2020"
      xmlns:iso4217="http://www.xbrl.org/2003/iso4217">
<head><title>Example Corp 10-Q (SYNTHETIC)</title></head>
<body>
<div style="display:none"><ix:header><ix:resources>{CONTEXTS}
<xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit></ix:resources></ix:header></div>
<h3>Note 5. Segment Information</h3>
<p>Revenue by segment was as follows:</p>
{_block([("Cloud", _fact("c-cloud", "f1", "500"), _fact("c-cloud-py", "f2", "450")),
         ("Devices", _fact("c-dev", "f3", "300"), _fact("c-dev-py", "f4", "280"))], ("Total revenues", "800", "730"))}
<h3>Management's Discussion and Analysis</h3>
<p>Revenue by segment:</p>
{_block([("Cloud", "500", "450"), ("Devices", "300", "280")], ("Total revenues", "800", "730"))}
<h3>Note 9. Discontinued Operations</h3>
<p>The results of the disposed business:</p>
{_block([("Cloud", "500", "410"), ("Devices", "300", "260")], ("Total revenues", "800", "670"))}
<h3>Revenue by type</h3>
<p>External revenue:</p>
{_block([("Cloud", "500", "440"), ("Devices", "280", "270")], ("Total external revenues", "780", "710"), "External revenues:")}
<h3>Product revenue</h3>
<p>Revenue by product:</p>
{_block([("Cloud", "500", "430"), ("Licenses", "100", "90")], ("Total product revenues", "600", "520"))}
</body></html>""".encode()


def fiscal(end, months):
    return str(end.year), "FY" if months == 12 else f"Q{(end.month - 1) // 3 + 1}"


def source_of(raw: bytes = HTML, document: str = "excorp-20260630.htm", accession: str = "0000123456-26-000001",
              disclosed_at: str = "2026-08-05T11:07:49Z") -> SourceDocument:
    return SourceDocument.from_bytes(raw, company_id="co", cik="123456", document=document, document_type="10-Q", url=URL,
                                     capture="fixture", accession=accession, disclosed_at=disclosed_at,
                                     disclosed_precision="second", disclosed_basis="edgar_acceptance")


def xbrl_discoveries(raw: bytes = HTML, source: SourceDocument | None = None, labels=None) -> list[Discovery]:
    """XBRL new members as XbrlDiscovery states them (signature: concept and members), each reading with reproducible
    XBRL evidence and the cells its inline element sits in."""
    source = source or source_of(raw)
    cells = inline_cells(raw, source.document_ref)
    by_member: dict[str, Discovery] = {}
    for fact in facts_in(raw):
        member = fact.dimensions["us-gaap:StatementBusinessSegmentsAxis"].split(":")[-1]
        label = (labels or {}).get(member, member.replace("Member", ""))
        end = date.fromisoformat(fact.period["end"])
        evidence = xbrl_evidence(fact, source, raw)
        reading = Reading(*fiscal(end, 3), end.isoformat(), int(float(fact.printed_text) * 10 ** 6), (evidence,),
                          (source.payload(),), "current" if end.year == 2026 else "comparative", source.disclosed_at)
        reading.located = locate(reading, cells)
        discovery = by_member.setdefault(member, Discovery(
            "new_member", "co", {"source": "xbrl", "concept": "Revenues", "members": {"StatementBusinessSegmentsAxis": member}},
            label, "axis:StatementBusinessSegmentsAxis:Revenues", "revenue", "segment", source.document_ref))
        discovery.readings.append(reading)
    return list(by_member.values())


def table_discoveries(raw: bytes = HTML, source: SourceDocument | None = None) -> list[Discovery]:
    source = source or source_of(raw)
    found, _ = TableDiscovery("co", Known(), fiscal, source, raw, (source.payload(),)).discover(parse_document(raw, URL))
    return [d for d in found if d.kind == "new_table_metric"]


def establish(view: RegistryView, discoveries: list[Discovery], source: SourceDocument):
    quotes = {d.candidate_id: q for d in discoveries if (q := printing_quote(d, "co"))}
    return Establisher("co", view, Known()).establish(discoveries, run_id="r", job="j", filing=source.accession,
                                                      documents=[source.payload()], definition_quotes=quotes,
                                                      filing_currencies={source.accession: "USD"})


def _cloud(plans, scope=None):
    return [p for p in plans if p.discovery.label == "Cloud" and p.discovery.signature.get("scope") == scope]


# --- positive equivalence ---------------------------------------------------------------------------------------------

def test_inline_elements_are_placed_in_the_parsed_cells():
    document = parse_document(HTML, URL)
    cells = inline_cells(HTML)
    cloud = cells[("Revenues", "c-cloud", "usd")]
    assert cloud == [Cell(None, "T0", cloud[0].row, cloud[0].col)]                   # only the note's table is tagged
    table = document.tables["T0"]
    assert table.rows[cloud[0].row][0] == "Cloud" and table.rows[cloud[0].row][cloud[0].col] == "$500"
    assert table.rows[cells[("Revenues", "c-dev-py", "usd")][0].row][0] == "Devices"


def test_the_inline_fact_and_its_printed_cell_are_one_observation():
    source = source_of()
    found = xbrl_discoveries(source=source) + table_discoveries(source=source)
    result = establish(RegistryView("co"), found, source)
    plans = result.plans
    xbrl = next(p for p in plans if p.discovery.signature.get("source") == "xbrl" and p.discovery.label == "Cloud")
    assert xbrl.state == "established" and xbrl.proofs == ["inline"]
    assert [(d.signature["source"], d.signature.get("scope")) for d in xbrl.joined] == [("table", None)]
    note_and_mdna = xbrl.joined[0]
    # The MD&A prints the note's block again with the same full context: one candidate, both printings as evidence.
    current = next(r for r in note_and_mdna.readings if r.role == "current")
    assert sorted(e.payload()["locator"]["table"] for e in current.evidence) == ["T0", "T1"]
    observation = next(o for o in result.request["observations"]
                       if (o["group_key"], o["kpi_key"], o["fiscal_year"]) == ("segments", "cloud", "2026"))
    assert sorted(e["kind"] for e in observation["evidence"]) == ["table", "table", "xbrl"]
    assert xbrl.link_status == "established"


def test_label_period_and_value_alone_never_join():
    """Same label, value and period under other scopes: discontinued operations (identical labels and total row), external
    revenue (gross and external coincidentally equal) and another table's same-named row (product revenue)."""
    source = source_of()
    found = xbrl_discoveries(source=source) + table_discoveries(source=source)
    result = establish(RegistryView("co"), found, source)
    plans = result.plans
    xbrl = next(p for p in plans if p.discovery.signature.get("source") == "xbrl" and p.discovery.label == "Cloud")
    twins = [p for p in plans if p.discovery.label == "Cloud" and p is not xbrl]
    assert sorted(p.discovery.signature.get("scope") or ["-"] for p in twins) == [["-"], ["discontinued"], ["external"]]
    assert all(p.state == "established" and p.link_status == "provisional" and p.paired == [xbrl.discovery.candidate_id]
               and not p.joined for p in twins)
    series = {p.series for p in [xbrl, *twins]}
    metric_keys = {p.metric_key for p in [xbrl, *twins]}
    entity_keys = {p.entity_key for p in [xbrl, *twins]}
    assert len(series) == len(metric_keys) == len(entity_keys) == 4                  # never one aggregate, one identity
    assert ("revenue_discontinued", "cloud") in series and ("external_revenue", "cloud") in series
    links = {(l["group_key"], l["kpi_key"]): l["status"] for l in result.request["series_links"]}
    assert links[xbrl.series] == "established" and {links[p.series] for p in twins} == {"provisional"}
    # No evidence crosses: the XBRL line's observation cites the note and MD&A only, each twin its own table only.
    tables_of = {}
    for o in result.request["observations"]:
        if o["fiscal_year"] == "2026":
            tables_of[(o["group_key"], o["kpi_key"])] = sorted(e["locator"].get("table", "xbrl") for e in o["evidence"])
    assert tables_of[xbrl.series] == ["T0", "T1", "xbrl"]
    assert sorted(tables_of[p.series] for p in twins) == [["T2"], ["T3"], ["T4"]]
    # The comparative columns differ (410, 440, 430 against 450): each twin keeps its own history.
    assert {o["value"] for o in result.request["observations"] if o["fiscal_year"] == "2025" and o["kpi_key"].startswith("cloud")} \
        == {"450000000", "410000000", "440000000", "430000000"}


def test_continuing_and_discontinued_rows_with_identical_labels_stay_apart_without_xbrl():
    found = table_discoveries()
    cloud = [d for d in found if d.label == "Cloud"]
    # Note and MD&A (one context) are one candidate; discontinued, external and product revenue are three others.
    assert len(cloud) == 4 and len({d.candidate_id for d in cloud}) == 4
    plans = Establisher("co", RegistryView("co"), Known()).plan(found)
    continuing = next(p for p in plans if p.discovery.label == "Cloud" and p.discovery.signature["total"] == "total revenue"
                      and not p.discovery.signature.get("scope"))
    discontinued = next(p for p in plans if p.discovery.signature.get("scope") == ["discontinued"] and p.discovery.label == "Cloud")
    assert continuing.series != discontinued.series and continuing.metric_key != discontinued.metric_key
    assert continuing.entity_key != discontinued.entity_key
    assert not continuing.joined and not discontinued.joined                         # both table: never paired by label


def test_same_named_rows_in_different_financial_tables_are_different_candidates_and_groups():
    found = table_discoveries()
    revenue = next(d for d in found if d.label == "Cloud" and d.signature["total"] == "total revenue" and not d.signature.get("scope"))
    product = next(d for d in found if d.label == "Cloud" and d.signature["total"] == "total product revenue")
    assert revenue.signature["section"] == product.signature["section"] == "revenues"
    assert revenue.candidate_id != product.candidate_id and revenue.group_key != product.group_key
    licenses = next(d for d in found if d.label == "Licenses")
    assert licenses.group_key == product.group_key != revenue.group_key           # Licenses never joins the segment table


def test_scope_words_and_total_scope():
    assert scope_words("Note 9. Discontinued Operations", "Revenues:") == ["discontinued"]
    assert scope_words("Total external revenues") == ["external"] and scope_words("Intersegment eliminations") == ["intersegment"]
    assert scope_words("Revenues:", "Three Months Ended June 30, 2026") == []
    assert total_scope("Total revenues") == total_scope("Total Revenue") == "total revenue"


def test_a_table_row_is_not_attached_to_a_fact_by_its_label_period_and_value():
    """attach_printings adds only the cell the inline element sits in, never another table's row with the same figure."""
    source = source_of()
    xbrl = xbrl_discoveries(source=source)

    class _Filing:
        registration, raw, parsed = source, HTML, parse_document(HTML, URL)

    attach_printings(xbrl, _Filing())
    cloud = next(d for d in xbrl if d.label == "Cloud")
    current = next(r for r in cloud.readings if r.role == "current")
    assert [e.payload()["locator"].get("table") for e in current.evidence] == [None, "T0"]


# --- signatures, keys and continuity ----------------------------------------------------------------------------------

def test_keys_are_readable_and_carry_their_context():
    xbrl = next(d for d in xbrl_discoveries() if d.label == "Cloud")
    digest = context_digest(xbrl)
    assert metric_key_of(xbrl, ("segments", "cloud")) == f"segments.cloud~{digest}"
    assert entity_key_of(xbrl).startswith("segment:cloud~")
    relabeled = replace(xbrl, label="Cloud and AI")
    assert entity_key_of(relabeled) != entity_key_of(xbrl) and context_digest(relabeled) != digest
    other_concept = replace(xbrl, signature={**xbrl.signature, "concept": "OperatingIncomeLoss"}, measure="operating_income")
    assert entity_key_of(other_concept) == entity_key_of(xbrl)                        # one entity, another measure
    assert context_digest(other_concept) != digest
    assert definition_terms(xbrl)["members"] == {"StatementBusinessSegmentsAxis": "CloudMember"}


def _first_filing():
    source = source_of()
    found = xbrl_discoveries(source=source) + table_discoveries(source=source)
    first = establish(RegistryView("co"), found, source)
    return source, found, first, view_after(RegistryView("co"), first.request)


Q3 = HTML.replace(b"2026-04-01", b"2026-07-01").replace(b"2026-06-30", b"2026-09-30").replace(b"June 30", b"September 30") \
    .replace(b"2025-04-01", b"2025-07-01").replace(b"2025-06-30", b"2025-09-30")


def test_a_repeated_candidate_whose_mapping_applies_continues_its_identity():
    _, _, first, after = _first_filing()
    established = {p.discovery.candidate_id: p for p in first.plans if p.state == "established"}
    source = source_of(Q3, "excorp-20260930.htm", "0000123456-26-000002", "2026-11-05T21:00:00Z")
    again = xbrl_discoveries(Q3, source) + table_discoveries(Q3, source)
    result = establish(after, again, source)
    plans = {p.discovery.candidate_id: p for p in result.plans}
    for cid, before in established.items():
        assert plans[cid].state == "historical" and plans[cid].series == before.series
        assert plans[cid].metric_id == after.metric_of(*before.series)
    assert not result.request.get("metrics") and not result.request.get("entities")  # no new identity
    # Another genuine disclosure of the established Cloud line: its Q3 figure is observed with the new filing's evidence.
    cloud = next(p for p in result.plans if p.discovery.signature.get("source") == "xbrl" and p.discovery.label == "Cloud")
    q3 = next(o for o in result.request["observations"] if (o["group_key"], o["kpi_key"], o["fiscal_period"]) == (*cloud.series, "Q3")
              and o["fiscal_year"] == "2026")
    assert {e["document_ref"] for e in q3["evidence"]} == {source.document_ref}
    # Idempotent: planning the same discoveries again gives the same plans and keys.
    assert [(p.state, p.series, p.metric_id) for p in Establisher("co", after, Known()).plan(again)] == \
        [(p.state, p.series, p.metric_id) for p in result.plans]


def test_a_repeated_candidate_whose_definition_changed_is_held_for_a_new_decision():
    _, _, first, after = _first_filing()
    source = source_of(Q3, "excorp-20260930.htm", "0000123456-26-000002", "2026-11-05T21:00:00Z")
    # The issuer relabels the member (same concept and member: the same candidate ID) — its scope may have changed.
    relabeled = xbrl_discoveries(Q3, source, labels={"CloudMember": "Cloud and AI"})
    cloud = next(d for d in relabeled if d.signature["members"]["StatementBusinessSegmentsAxis"] == "CloudMember")
    established = next(p for p in first.plans if p.discovery.candidate_id == cloud.candidate_id)
    plan = next(p for p in Establisher("co", after, Known()).plan(relabeled) if p.discovery is cloud)
    assert plan.state == "held" and plan.identities == [after.metric_of(*established.series)]
    assert "definition terms changed (entity" in plan.reason and "new identity decision" in plan.reason


def test_a_repeated_candidate_whose_basis_or_link_ended_is_held():
    _, _, first, after = _first_filing()
    source = source_of(Q3, "excorp-20260930.htm", "0000123456-26-000002", "2026-11-05T21:00:00Z")
    again = [d for d in xbrl_discoveries(Q3, source) if d.label == "Cloud"]
    link = next(l for l in after.links if l["kpi_key"] == "cloud" and l["group_key"] == "segments")
    ended_basis = replace(after, bases=[{**b, "effective_to": {"fiscal_year": "2026", "fiscal_period": "Q2"}}
                                        if b["basis_ref"] == link["basis_ref"] else b for b in after.bases])
    plan = Establisher("co", ended_basis, Known()).plan(again)[0]
    assert plan.state == "held" and "basis" in plan.reason and "ended before 2026-Q3" in plan.reason
    ended_link = replace(after, links=[{**l, "effective_to": {"fiscal_year": "2026", "fiscal_period": "Q2"}}
                                       if l is link else l for l in after.links])
    plan = Establisher("co", ended_link, Known()).plan(again)[0]
    assert plan.state == "held" and "not linked to it for 2026-Q3" in plan.reason
    no_definition = replace(after, definitions=[])
    plan = Establisher("co", no_definition, Known()).plan(again)[0]
    assert plan.state == "held" and "no definition" in plan.reason


def test_the_same_registry_identity_with_its_definition_is_another_disclosure():
    """A discovery whose metric key (its context's content address) is the series' established metric, with its
    definition and basis applying, adds its evidence to that identity even where the registry lists no candidate state."""
    _, _, first, after = _first_filing()
    without_candidates = replace(after, candidates=[], unresolved={})
    source = source_of(Q3, "excorp-20260930.htm", "0000123456-26-000002", "2026-11-05T21:00:00Z")
    cloud = next(d for d in xbrl_discoveries(Q3, source) if d.label == "Cloud")
    plan = Establisher("co", without_candidates, Known()).plan([cloud])[0]
    assert plan.state == "historical" and plan.metric_id == after.metric_of("segments", "cloud")
    assert "another disclosure" in plan.reason


def test_one_reproducible_location_is_proof_and_a_differing_period_refutes_it():
    cloud = next(d for d in xbrl_discoveries() if d.label == "Cloud")
    same_place = replace(cloud, signature={"source": "other"}, readings=[replace(r, located=()) for r in cloud.readings])
    assert proof(cloud, same_place) == "location"
    other = replace(same_place, readings=[replace(r, value=r.value + 1) if r.role == "comparative" else r
                                          for r in same_place.readings])
    assert proof(cloud, other) is None
