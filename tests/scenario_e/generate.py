"""Scenario E, Phase 3 portion (Manual-to-Automated Handoff), built from real public SEC bytes by the extractor's own code.

Case: Alphabet's "Google other" revenue line, renamed "Google subscriptions, platforms, and devices" in the Q4 2023
earnings release (footnote "(1) Formerly “Google other.”"), with a matching XBRL member change (goog:OtherRevenuesMember
-> goog:SubscriptionsPlatformsAndDevicesRevenueMember). Chosen because it is a real, issuer-stated rename with a member
change that silently breaks the old mapping, and its later 10-Ks (FY2024, FY2025) are comparable filings in the same form.

Timeline (filing dates; documents cached under $QUOTIVA_SOURCES; each registration in the fixtures carries its sha256):
  D22  10-K FY2022  0001652044-23-000016  2023-02-03  "Google other" FY2020-FY2022 (old member)
  R23  8-K EX-99.1  0001652044-24-000014  2024-01-30  Q4 2023 release: the rename footnote
  D23  10-K FY2023  0001652044-24-000022  2024-01-31  new label and member, FY2023
  H24  10-K FY2024  0001652044-25-000014  2025-02-05  HELD OUT: the replay target (cutoff 2025-12-31)
  L25  10-K FY2025  0001652044-26-000018  2026-02-05  LATER: read by the automated path through the test-active mapping

Outputs (tests/fixtures/mappings/scenario_e/, copied to quotiva-co/quotiva supabase/tests/contracts/scenario-e/):
  manual_onboarding.json  the owner's proposal for the skill's registry_v2.py (identities, names, definitions with terms,
                          basis, the RENAMED relationship with its quotations, links, the V1 owner mapping with its Phase 2
                          fingerprint, and the historical observations with typed XBRL evidence)
  candidate.json          the extractor's candidate mapping, generated from the verified FY2023 reading in D23
  replay.json             the held-out replay over H24 with independent expectations (expectations.json) and its state
  test_active.json        the isolated local test authority's activation (not production promotion)
  automated_fy2025.json   L25 read through the test-active mapping with no model call, built into an L5 request by the
                          ordinary publication step (steps/publish.py)
  held.json               what stays held: the old member mapping over H24/L25, a deliberately changed unit, a changed
                          definition
Nothing here is typed in by hand except the owner's choices (which facts and quotations) and the independent
expectations, which the replay reads only after every case is planned.

Regenerate: UPDATE_SCENARIO_E=1 QUOTIVA_SOURCES=<the shared source cache> pytest tests/scenario_e"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from pathlib import Path

from kpi_extractor.documents.document import parse_document
from kpi_extractor.mappings import authority
from kpi_extractor.mappings.candidates import VerifiedReading, facts_from_xbrl, generate
from kpi_extractor.mappings.fingerprint import owner_mapping_ref
from kpi_extractor.mappings.record import MappingRecord, from_owner_line
from kpi_extractor.mappings.replay import Expectation, Filing, PriorState, ReplayCase, replay
from kpi_extractor.mappings.reuse import read_later
from kpi_extractor.ops.publication import Observation, PublicationRequest
from kpi_extractor.owner.evidence import owner_evidence
from kpi_extractor.owner.sources import LineMapping
from kpi_extractor.readers.text_evidence import block_sha256, block_text
from kpi_extractor.registry.requests import stable_uuid
from kpi_extractor.registry.view import RegistryView
from kpi_extractor.sources.documents import SourceDocument
from kpi_extractor.steps import publish as step
from kpi_extractor.xbrl.evidence import facts_in, reopen_xbrl

HERE = Path(__file__).resolve().parent
OUT = HERE.parents[0] / "fixtures" / "mappings" / "scenario_e"
COMPANY, CIK, OWNER = "co_sce0000001", "1652044", "owner:scenario-e"
RUN_ID = "5e5e5e5e-0000-4000-8000-00000000000e"
GROUP, OLD, NEW = "revenue_by_type", "google_other", "google_subscriptions_platforms_devices"
METRIC, ENTITY = "google_subscriptions_platforms_devices:revenue", "product_group:google_subscriptions_platforms_devices"
DEF_OLD, DEF_NEW = f"def:{COMPANY}:{GROUP}:{OLD}:1", f"def:{COMPANY}:{GROUP}:{NEW}:1"
BASIS = f"basis:{COMPANY}:{GROUP}:1"
CONCEPT = "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax"
SEGMENT = ("us-gaap:StatementBusinessSegmentsAxis", "goog:GoogleServicesMember")
OLD_MEMBER, NEW_MEMBER = "goog:OtherRevenuesMember", "goog:SubscriptionsPlatformsAndDevicesRevenueMember"
P = lambda year, period: {"fiscal_year": str(year), "fiscal_period": period}  # noqa: E731

DOCS = {  # key: (relative path under $QUOTIVA_SOURCES, accession, form, document type, filed)
    "D22": ("identity/1652044/0001652044-23-000016/goog-20221231.htm", "0001652044-23-000016", "10-K", "10-K", "2023-02-03"),
    "R23": ("identity/1652044/0001652044-24-000014/googexhibit991q42023.htm", "0001652044-24-000014", "8-K", "EX-99.1", "2024-01-30"),
    "D23": ("identity/1652044/0001652044-24-000022/goog-20231231.htm", "0001652044-24-000022", "10-K", "10-K", "2024-01-31"),
    "H24": ("mappings/1652044/0001652044-25-000014/goog-20241231.htm", "0001652044-25-000014", "10-K", "10-K", "2025-02-05"),
    "L25": ("mappings/1652044/0001652044-26-000018/goog-20251231.htm", "0001652044-26-000018", "10-K", "10-K", "2026-02-05"),
}
CUTOFF = date(2025, 12, 31)
LABELS = {OLD: "Google other", NEW: "Google subscriptions, platforms, and devices"}
TEMPLATE = {"group_key": GROUP, "group_label": "Revenues by Type", "group_kind": "revenue_breakdown", "group_order": 1,
            "kpi_order": 3, "unit": "currency", "currency": "USD"}


class Sources:
    def __init__(self, root: Path, allowed: set[str]):
        self.root, self.allowed, self._raw = root, allowed, {}

    def raw(self, key: str) -> bytes:
        if key not in self.allowed:
            raise PermissionError(f"{key} is not available at this step (genuine cutoff)")
        if key not in self._raw:
            self._raw[key] = (self.root / DOCS[key][0]).read_bytes()
        return self._raw[key]

    def registration(self, key: str) -> SourceDocument:
        path, accession, form, kind, filed = DOCS[key]
        name = path.rsplit("/", 1)[1]
        return SourceDocument.from_bytes(self.raw(key), company_id=COMPANY, cik=CIK, document=name, document_type=kind,
                                         url=f"https://www.sec.gov/Archives/edgar/data/{CIK}/{accession.replace('-', '')}/{name}",
                                         capture="download", accession=accession, form=form, disclosed_at=filed,
                                         disclosed_precision="date", disclosed_basis="filing_date")

    def filing(self, key: str) -> Filing:
        return Filing(DOCS[key][1], DOCS[key][2], date.fromisoformat(DOCS[key][4]))


def _fact(raw: bytes, member: str, year: int):
    wanted = {"srt:ProductOrServiceAxis": member, SEGMENT[0]: SEGMENT[1]}
    found = [f for f in facts_in(raw) if f.concept == CONCEPT and f.dimensions == wanted
             and f.period == {"start": f"{year}-01-01", "end": f"{year}-12-31"}]
    assert len({f.printed_text for f in found}) == 1, (member, year, found)
    return found[0]


def _quote(src: Sources, key: str, ref: str, purpose: str, text: str, after: str | None = None) -> dict:
    """An issuer quotation, located in the parsed document (its block's index and SHA-256) and found there again. A
    passage printed more than once is taken in the block right after the quotation `after` (its heading)."""
    document = parse_document(src.raw(key).decode("utf-8", errors="replace"), src.registration(key).url)
    hits = [(i, block_text(b.text)) for i, b in enumerate(document.blocks.values()) if block_text(b.text).count(text) == 1]
    if after is not None:
        start = next(i for i, b in enumerate(document.blocks.values()) if after in block_text(b.text))
        hits = [hit for hit in hits if hit[0] == start + 1]
    assert len(hits) == 1, (key, text, len(hits))
    index, block = hits[0]
    again = list(parse_document(src.raw(key).decode("utf-8", errors="replace"), "").blocks.values())[index]
    reopened = block_sha256(again.text) == block_sha256(block) and text in block_text(again.text)
    return {"ref": ref, "company_id": COMPANY, "kind": "text", "purpose": purpose,
            "document_ref": src.registration(key).document_ref, "quote": text,
            "locator": {"block_index": index, "block_sha256": block_sha256(block)},
            "completeness": "reproducible" if reopened else "partial",
            "verification": {"reopened": reopened, "reader": "text-anchor"}, "reader": "registry_v2", "reader_version": "1"}


def _table_quote(src: Sources, key: str, ref: str, purpose: str, label: str, heading: str) -> dict:
    document = parse_document(src.raw(key).decode("utf-8", errors="replace"), src.registration(key).url)
    hits = [(position, table_id, row_index) for position, (table_id, table) in enumerate(document.tables.items())
            for row_index, row in enumerate(table.rows) if row and row[0] == label and heading in table.context]
    position, table_id, row_index = hits[0]
    return {"ref": ref, "company_id": COMPANY, "kind": "table", "purpose": purpose,
            "document_ref": src.registration(key).document_ref, "quote": " | ".join(document.tables[table_id].rows[row_index]),
            "locator": {"table_index": position, "table": table_id, "row_label": label, "row_index": row_index},
            "completeness": "reproducible", "verification": {"reopened": True, "reader": "html-table"},
            "reader": "registry_v2", "reader_version": "1"}


OWNER_SPEC_VERSION = 1
OLD_LINE = {"report": {"kind": "xbrl", "concepts": ["RevenueFromContractWithCustomerExcludingAssessedTax"],
                       "members": {"ProductOrServiceAxis": "OtherRevenuesMember", "StatementBusinessSegmentsAxis": "GoogleServicesMember"},
                       "ignore": [], "sign": 1, "instant": False}, "balance": False}


def owner_spec() -> dict:
    """The V1 owner spec line the owner built for the old series (business_kpi_specs.sources): its Phase 2 fingerprint is
    what the registry's owner mapping keeps."""
    return {"version": 1, "lines": {f"{GROUP}.{OLD}": OLD_LINE}, "groups": {GROUP: {"fy_rows": True}}}


def _owner_observation(src: Sources, key: str, kpi: str, member: str, year: int, definition: str, mapping_ref: str | None):
    raw, registration = src.raw(key), src.registration(key)
    fact = _fact(raw, member, year)
    locator = fact.locator()
    evidence = owner_evidence(locator, document=registration.payload(), printed_text=fact.printed_text,
                              reader_version="registry_v2@1", config={"reader": "owner xbrl", "located_by": "context and concept"},
                              reopened_text=reopen_xbrl(locator, raw), mapping_ref=mapping_ref)
    value = int(fact.printed_text.replace(",", "")) * 10 ** 6
    row = {**TEMPLATE, "kpi_key": kpi, "kpi_label": LABELS[kpi], "fiscal_year": str(year), "fiscal_period": "FY",
           "period_end": f"{year}-12-31", "value": value, "validation_status": "verified"}
    return Observation.from_row(row, company_id=COMPANY, definition_ref=definition, basis_ref=BASIS, evidence=(evidence,)), registration


def manual_onboarding(src: Sources) -> dict:
    """The owner's manual historical onboarding, as a proposal for registry_v2.py (it adds actor and operation)."""
    quotes = [
        _quote(src, "R23", "rename", "relationship", "(1) Formerly “Google other.”"),
        _quote(src, "D22", "def_old", "old_definition", "Google other revenues consist of revenues from:"),
        _quote(src, "D22", "def_old_terms", "definition", "•Google Play, which includes sales of apps and in-app purchases; "
               "•hardware, which includes sales of Fitbit wearable devices, Google Nest home products, and Pixel devices; "
               "•YouTube non-advertising, which includes subscription revenues from services such as YouTube Premium and "
               "YouTube TV; and •other products and services.", after="Google other revenues consist of revenues from:"),
        _quote(src, "D23", "def_new", "new_definition",
               "Google subscriptions, platforms, and devices revenues consist of revenues from:"),
        _quote(src, "D23", "def_new_terms", "definition", "•consumer subscriptions, which primarily include revenues from "
               "YouTube services, such YouTube TV, YouTube Music and Premium, and NFL Sunday Ticket, as well as Google One; "
               "•platforms, which primarily include revenues from Google Play from the sales of apps and in-app purchases; "
               "•devices, which primarily include sales of the Pixel family of devices; and •other products and services.",
               after="Google subscriptions, platforms, and devices revenues consist of revenues from:"),
        _quote(src, "D23", "basis", "basis", "The following table presents revenues disaggregated by type (in millions):"),
    ]
    old_ref = owner_mapping_ref(OWNER_SPEC_VERSION, f"{GROUP}.{OLD}", OLD_LINE)
    request = PublicationRequest(run_id=RUN_ID, job="scenario-e:manual", filing="history")
    for key, kpi, member, year, definition, ref in (
            ("D22", OLD, OLD_MEMBER, 2020, DEF_OLD, old_ref), ("D22", OLD, OLD_MEMBER, 2021, DEF_OLD, old_ref),
            ("D22", OLD, OLD_MEMBER, 2022, DEF_OLD, old_ref), ("D23", NEW, NEW_MEMBER, 2023, DEF_NEW, None)):
        observation, registration = _owner_observation(src, key, kpi, member, year, definition, ref)
        request.register(registration.payload())
        request.publish(request.observe(observation))
    built = request.build()
    documents = {d["document_ref"]: d for d in built.get("source_documents", [])}
    documents.update({src.registration(k).document_ref: src.registration(k).payload() for k in ("D22", "R23", "D23")})
    old_mapping, skipped = from_owner_line(COMPANY, f"{GROUP}.{OLD}", LineMapping.model_validate(OLD_LINE), metric_key=METRIC,
                                           definition_ref=DEF_OLD, basis_ref=BASIS, spec_version=OWNER_SPEC_VERSION,
                                           stored_line=OLD_LINE, currency="USD",
                                           prefixes={"RevenueFromContractWithCustomerExcludingAssessedTax": "us-gaap"},
                                           period_semantics="year", effective_to=P(2023, "Q3"), evidence_ids=("&def_old",))
    assert not skipped and len(old_mapping) == 1
    link = lambda kpi, definition, **window: {  # noqa: E731
        "link_id": stable_uuid(COMPANY, "scenario-e", "link", kpi), "company_id": COMPANY, "group_key": GROUP, "kpi_key": kpi,
        "metric_key": METRIC, "definition_ref": definition, "basis_ref": BASIS, "status": "established",
        "decided_by": OWNER, "evidence_ids": ["&rename", "&def_old", "&def_new"], **window}
    return {
        "description": "Scenario E manual historical onboarding (owner): Alphabet's Google other -> Google subscriptions, "
                       "platforms, and devices, from SEC filings D22, R23 and D23 (tests/scenario_e/generate.py)",
        "company_id": COMPANY, "owner_spec": {"version": OWNER_SPEC_VERSION, "symbol": "SCNE", "sources": owner_spec()},
        "source_documents": list(documents.values()),
        "decision_evidence": quotes,
        "entities": [{"company_id": COMPANY, "entity_key": ENTITY, "kind": "product", "evidence_ids": ["&def_new", "&def_old"],
                      "description": "Google Services' non-advertising revenue: subscriptions, platforms and devices"}],
        "metrics": [{"company_id": COMPANY, "metric_key": METRIC, "entity_key": ENTITY, "measure": "revenue",
                     "measure_type": "amount", "evidence_ids": ["&def_new", "&basis"]}],
        "names": [{"name_id": stable_uuid(COMPANY, "scenario-e", "name", "old"), "company_id": COMPANY, "subject_kind": "entity",
                   "entity_key": ENTITY, "name": "Google other", "effective_to": P(2023, "Q3"), "evidence_ids": ["&def_old"]},
                  {"name_id": stable_uuid(COMPANY, "scenario-e", "name", "new"), "company_id": COMPANY, "subject_kind": "entity",
                   "entity_key": ENTITY, "name": "Google subscriptions, platforms, and devices", "effective_from": P(2023, "Q4"),
                   "evidence_ids": ["&rename"]}],
        "bases": [{"basis_ref": BASIS, "company_id": COMPANY, "group_key": GROUP, "label": "Revenues disaggregated by type",
                   "terms": {"revenue_scope": "external", "structure": "original", "unit": "USD", "scale": "millions"},
                   "evidence_ids": ["&basis"]}],
        "definitions": [
            {"definition_ref": DEF_OLD, "company_id": COMPANY, "group_key": GROUP, "kpi_key": OLD, "version": 1,
             "metric_key": METRIC, "description": "Google other revenues (the label before Q4 2023)",
             "terms": {"includes": ["Google Play (net)", "hardware: Fitbit, Google Nest, Pixel", "YouTube non-advertising subscriptions",
                                    "other products and services"], "measurement": "revenue, external"},
             "effective_to": P(2023, "Q3"), "evidence_ids": ["&def_old", "&def_old_terms"]},
            {"definition_ref": DEF_NEW, "company_id": COMPANY, "group_key": GROUP, "kpi_key": NEW, "version": 1,
             "metric_key": METRIC, "description": "Google subscriptions, platforms, and devices revenues",
             "terms": {"includes": ["consumer subscriptions: YouTube services, Google One", "platforms: Google Play (net)",
                                    "devices: Pixel family", "other products and services"], "measurement": "revenue, external"},
             "evidence_ids": ["&def_new", "&def_new_terms"]}],
        "series_links": [link(OLD, DEF_OLD, effective_to=P(2023, "Q3")), link(NEW, DEF_NEW)],
        "relationships": [{"relationship_id": stable_uuid(COMPANY, "scenario-e", "renamed"), "type": "RENAMED",
                           "company_id": COMPANY, "from_series": [{"group_key": GROUP, "kpi_key": OLD}],
                           "to_series": [{"group_key": GROUP, "kpi_key": NEW}], "effective_from": P(2023, "Q4"),
                           "decided_by": OWNER, "evidence_ids": ["&rename", "&def_old", "&def_new"],
                           "decision": {"method": "issuer_statement", "rationale": "The Q4 2023 release footnotes the new "
                                        "label as formerly Google other; both annual reports define the same revenue streams."}}],
        # One public key: the old series' key follows its renamed successor through the RENAMED decision (S-2).
        "public_keys": [{"company_id": COMPANY, "group_key": GROUP, "kpi_key": OLD, "public_group": GROUP, "public_line": OLD},
                        {"company_id": COMPANY, "group_key": GROUP, "kpi_key": NEW, "public_group": GROUP, "public_line": OLD,
                         "relationship_id": stable_uuid(COMPANY, "scenario-e", "renamed")}],
        "source_mappings": [old_mapping[0].section()],
        "mapping_states": [{"mapping": 0, "state": "active", "reason": "the owner's V1 spec line (owner Allow)"}],
        "observations": built["observations"], "events": built["events"],
        "expected": {"old_mapping_id": old_mapping[0].mapping_id, "old_owner_mapping_ref": old_ref},
    }


def _verified_fy2023(src: Sources) -> VerifiedReading:
    raw = src.raw("D23")
    facts = facts_from_xbrl(list(facts_in(raw)))
    row = {**TEMPLATE, "kpi_key": NEW, "kpi_label": LABELS[NEW], "fiscal_year": "2023", "fiscal_period": "FY",
           "period_end": "2023-12-31", "value": 34688 * 10 ** 6}
    return VerifiedReading(row, DOCS["D23"][1], "10-K", "report", facts=facts)


def candidate(src: Sources, onboarding: dict) -> tuple[MappingRecord, dict]:
    result = generate(_verified_fy2023(src), company_id=COMPANY, metric_key=METRIC, definition_ref=DEF_NEW, basis_ref=BASIS,
                      evidence_ids=("&row",))
    assert result.record is not None, result.reason
    quote = _table_quote(src, "D23", "row", "scope", LABELS[NEW], "disaggregated by type")
    request = {"contract_version": 2, "operation_id": f"scenario-e:candidate:{result.record.mapping_id}",
               "actor": {"kind": "extractor", "ref": "scenario-e"},
               "source_documents": [src.registration("D23").payload()], "decision_evidence": [quote],
               "source_mappings": [result.record.section()]}
    return result.record, {"mapping_id": result.record.mapping_id, "context": result.record.context, "request": request}


def expectations() -> list[Expectation]:
    return [Expectation(**item) for item in json.loads((HERE / "expectations.json").read_text())["expectations"]]


def replayed(src: Sources, record: MappingRecord, onboarding: dict) -> tuple[dict, dict]:
    state = PriorState(CUTOFF, tuple(src.filing(k) for k in ("D22", "R23", "D23", "H24")),
                       frozenset({("2023", "FY")}))
    cases = [ReplayCase(src.filing("H24"), "2024", "FY", date(2024, 12, 31)),
             ReplayCase(src.filing("H24"), "2023", "FY", date(2023, 12, 31))]
    opener = lambda filing: (facts_from_xbrl(list(facts_in(src.raw("H24")))), None)  # noqa: E731
    result = replay(record, cases, opener, state, derived_from=(src.filing("D23"),), expectations=expectations)
    validated = authority.replay_validated(record, result, strict=False)
    old = MappingRecord(**{**{k: v for k, v in onboarding["source_mappings"][0].items() if k != "evidence_ids"},
                           "filing_types": tuple(onboarding["source_mappings"][0]["filing_types"])})
    old_over_h24 = replay(old, cases[:1], opener, state, derived_from=(src.filing("D22"),), expectations=expectations)
    request = {"contract_version": 2, "operation_id": f"scenario-e:replay:{record.mapping_id}",
               "actor": {"kind": "extractor", "ref": "scenario-e"}, "mapping_states": [validated]}
    report = {"cases": [{"target": c.case.target.accession, "period": [c.case.fiscal_year, c.case.fiscal_period],
                         "read": c.read, "passed": c.passed, "new_period": c.new_period, "problems": c.problems}
                        for c in result.cases], "summary": result.summary}
    held = {"old_owner_mapping_over_h24": {"passed": old_over_h24.passed, "failures": old_over_h24.summary["failures"]}}
    return {"report": report, "request": request}, held


def test_active(record: MappingRecord) -> dict:
    state = authority.test_active(record, env={"QUOTIVA_LOCAL_TEST": "on"}, strict=False)
    return {"request": {"contract_version": 2, "operation_id": f"scenario-e:test-active:{record.mapping_id}",
                        "actor": {"kind": "extractor", "ref": "scenario-e"}, "mapping_states": [state]},
            "note": authority.NOT_PROMOTION}


def view_at_cutoff(record: MappingRecord, onboarding: dict, definitions: list[dict] = ()) -> RegistryView:
    """The registry as `l5_registry` lists it after test activation (the backend test checks the real one equals this)."""
    met = "met_scenario_e"
    old = onboarding["source_mappings"][0]
    old_item = {**MappingRecord(**{**{k: v for k, v in old.items() if k != "evidence_ids"},
                                   "filing_types": tuple(old["filing_types"])}).view_item(), "metric_id": met, "state": "active"}
    links = [{"group_key": GROUP, "kpi_key": l["kpi_key"], "metric_id": met, "definition_ref": l["definition_ref"],
              "basis_ref": l["basis_ref"], "status": "established", "effective_from": l.get("effective_from"),
              "effective_to": l.get("effective_to")} for l in onboarding["series_links"]]
    defs = [{"definition_ref": d["definition_ref"], "metric_id": met, "effective_from": d.get("effective_from"),
             "effective_to": d.get("effective_to")} for d in onboarding["definitions"]] + list(definitions)
    return RegistryView(COMPANY, links=links, definitions=defs,
                        mappings=[old_item, {**record.with_state("test_active").view_item(), "metric_id": met}])


def _slots(onboarding: dict) -> dict:
    """`l5_slots` after the owner's onboarding (what the planner may know): the series' latest period and its XBRL identity."""
    newest = next(o for o in onboarding["observations"] if o["kpi_key"] == NEW)
    xbrl = newest["evidence"][0]["locator"]
    return {"company_id": COMPANY, "companies": [{"company_id": COMPANY, "cik": CIK}], "basis_defaults": [], "owner_mappings": [],
            "slots": [{**{k: newest[k] for k in ("company_id", "group_key", "kpi_key", "fiscal_year", "fiscal_period",
                                                   "basis_ref", "unit", "currency", "definition_ref", "value")},
                       "head_event_id": "owner-event", "head_type": "PUBLISH", "observation_id": "owner-observation",
                       "role": None, "mapping_refs": [],
                       "xbrl_identity": {"concept": xbrl["concept"], "dimensions": xbrl["dimensions"], "period": xbrl["period"]}}]}


class _Control:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def call(self, operation, **payload):
        self.calls.append(operation)
        if operation in ("ai", "ocr"):
            raise AssertionError("no model is ever called on this path")
        if operation == "l5_slots":
            return self.answer
        return {"result": {"outcome": "committed", "observations": {}, "events": []}}


def automated(src: Sources, record: MappingRecord, onboarding: dict) -> dict:
    view = view_at_cutoff(record, onboarding)
    raw, registration = src.raw("L25"), src.registration("L25")
    mapping = next(m for m in view.mappings if m["mapping_id"] == record.mapping_id)
    got = read_later(view, mapping, {**TEMPLATE, "kpi_key": NEW, "kpi_label": LABELS[NEW], "metric_key": METRIC},
                     fiscal_year="2025", fiscal_period="FY", period_end=date(2025, 12, 31), accession=DOCS["L25"][1],
                     facts=facts_from_xbrl(list(facts_in(raw))), registration=registration, raw=raw)
    assert got.status == "read", got.reason
    control = _Control(_slots(onboarding))
    reading = step.EvidencedReading(got.row, got.evidence, documents=got.documents, path="registry_mapping")
    outcomes = step.publish_readings(control, [reading], run_id=RUN_ID, job="scenario-e:automated", actor_ref="scenario-e",
                                     env={"L5_PUBLISH_ENABLED": "true"}, log=lambda *_: None, company_id=COMPANY)
    decisions = [o["decision"] for o in step.outcomes_of(outcomes)]
    assert decisions == ["published"], step.outcomes_of(outcomes)
    request = next(o["request"] for o in outcomes if o.get("request"))
    return {"mapping_id": record.mapping_id, "model_calls": got.model_calls,
            "control_calls": control.calls, "view_mapping": mapping, "request": request}


def held(src: Sources, record: MappingRecord, onboarding: dict, replay_held: dict) -> dict:
    raw = src.raw("L25")
    facts = facts_from_xbrl(list(facts_in(raw)))
    template = {**TEMPLATE, "kpi_key": NEW, "kpi_label": LABELS[NEW], "metric_key": METRIC}
    view = view_at_cutoff(record, onboarding)
    mapping = next(m for m in view.mappings if m["mapping_id"] == record.mapping_id)
    old = next(m for m in view.mappings if m["mapping_id"] != record.mapping_id)
    out = dict(replay_held)
    # The old owner mapping (old member, window to Q3 2023) is never read for FY2025: outside its window, member gone.
    out["old_owner_mapping_fy2025"] = read_later(view, old, {**template, "kpi_key": OLD}, fiscal_year="2025",
                                                 fiscal_period="FY", period_end=date(2025, 12, 31), accession=DOCS["L25"][1],
                                                 facts=facts).reason
    # A deliberately incompatible measure: the same member restated in shares instead of dollars (synthetic edit of L25).
    shares = [replace(f, unit="shares") if f.concept == CONCEPT.split(":")[1] and ("ProductOrServiceAxis", NEW_MEMBER.split(":")[1]) in f.dims
              else f for f in facts]
    out["unit_changed_fy2025"] = read_later(view, mapping, template, fiscal_year="2025", fiscal_period="FY",
                                            period_end=date(2025, 12, 31), accession=DOCS["L25"][1], facts=shares).reason
    # A deliberately changed definition (synthetic owner decision, as the backend test records it): FY2026 on is held.
    redefined = [{"definition_ref": f"def:{COMPANY}:{GROUP}:{NEW}:2", "metric_id": "met_scenario_e",
                  "effective_from": P(2026, "Q1"), "effective_to": None}]
    out["definition_changed_fy2026"] = read_later(view_at_cutoff(record, onboarding, redefined), mapping, template,
                                                  fiscal_year="2026", fiscal_period="FY", period_end=date(2026, 12, 31),
                                                  accession="synthetic", facts=facts).reason
    return out


PINNED_COMMIT = "00000000e2e5"   # a fixed code version, so the fixtures do not change per commit


def build(root: Path) -> dict[str, dict]:
    """Every fixture, each step seeing only what was available at it (a later document refuses to open earlier)."""
    import os
    from kpi_extractor.sources.documents import reader_version
    before = os.environ.get("GITHUB_SHA")
    os.environ["GITHUB_SHA"] = PINNED_COMMIT
    reader_version.cache_clear()
    try:
        return _build(root)
    finally:
        if before is None:
            os.environ.pop("GITHUB_SHA", None)
        else:
            os.environ["GITHUB_SHA"] = before
        reader_version.cache_clear()


def _build(root: Path) -> dict[str, dict]:
    manual = Sources(root, {"D22", "R23", "D23"})
    onboarding = manual_onboarding(manual)
    record, cand = candidate(manual, onboarding)
    replay_src = Sources(root, {"D22", "R23", "D23", "H24"})
    replay_out, replay_held = replayed(replay_src, record, onboarding)
    later = Sources(root, set(DOCS))
    return {"manual_onboarding": onboarding, "candidate": cand, "replay": replay_out, "test_active": test_active(record),
            "automated_fy2025": automated(later, record, onboarding),
            "held": held(later, record, onboarding, replay_held)}


def write(fixtures: dict[str, dict], out: Path = OUT) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for name, body in fixtures.items():
        (out / f"{name}.json").write_text(json.dumps(body, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
