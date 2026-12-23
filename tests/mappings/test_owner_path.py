"""The owner refresh through the registry (mappings/owner_path.py), a separately gated local development path, on Dell's
public Q3 FY2027 release fixture: known owner mappings resolve, unsupported or ambiguous lines stay held, owner mappings
are never overwritten, model proposals meet the same boundary, discovery is independent, and the default path is the
production path, unchanged."""
import ast
import gzip
import json
from datetime import date
from pathlib import Path

import pytest

from kpi_extractor.documents.document import parse_document
from kpi_extractor.mappings.candidates import VerifiedReading
from kpi_extractor.mappings.owner_path import (ModelProposal, RegistryPathDisabled, RegistryResolution, independent_discovery,
                                               proposal_candidate)
from kpi_extractor.mappings.record import MappingRecord
from kpi_extractor.owner.guard import AiRefused, NoAi
from kpi_extractor.owner.refresh import OwnerRefresh
from kpi_extractor.owner.sources import OwnerSources
from kpi_extractor.sources.base import FilingRef
from tests.mappings.helpers import DELL, DELL_PERIOD, DELL_SPEC, basis, definition, fact, registry_of

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "owner" / "fixtures"
VALUES = json.loads((FIXTURES / "dell_values.json").read_text())
RELEASE = FilingRef("0001571996-26-000050", "8-K", date(2026, 11, 24), "earnings_release",
                    "https://www.sec.gov/Archives/edgar/data/1571996/000157199626000050/exhibit991earnings8kq3fy27.htm",
                    period_end=date(2026, 10, 29))
Q2 = FilingRef("0001571996-26-000046", "10-Q", date(2026, 9, 8), "periodic_report",
               "https://www.sec.gov/Archives/edgar/data/1571996/000157199626000046/dell-20260731.htm", period_end=date(2026, 7, 31))
DOCUMENT = parse_document(gzip.open(FIXTURES / "dell_q3fy27_8k_ex991.htm.gz", "rt").read(), RELEASE.source_url)
SPEC = {"model": "owner", "version": 2, "sources": DELL_SPEC}
ON = {"QUOTIVA_REGISTRY_DEV_PATH": "1"}


def plan(registry=None):
    filings = {Q2.accession: {"accession": Q2.accession, "status": "processed", "document_role": "periodic_report"}}
    refresh = OwnerRefresh("DELL", SPEC, VALUES["before"], filings, facts=lambda ref: None,
                           document=lambda ref: DOCUMENT if ref is RELEASE else None, registry=registry)
    return refresh, refresh.plan([Q2], [RELEASE])


def resolution(view, stored=None):
    return RegistryResolution(view, DELL_PERIOD, 2, stored or DELL_SPEC["lines"])


def rows_of(result):
    return {(r["group_key"], r["kpi_key"], r["fiscal_period"]): (r["value"], r["validation_status"]) for r in result.rows}


def hand_of(result):
    return {(h.group_key, h.kpi_key): h.reason for h in result.hands} if hasattr(result, "hands") else \
        {(h.group_key, h.kpi_key): h.reason for h in result.hand}


BASELINE = plan()[1]


def test_the_development_path_is_off_unless_switched_on(monkeypatch):
    monkeypatch.delenv("QUOTIVA_REGISTRY_DEV_PATH", raising=False)
    with pytest.raises(RegistryPathDisabled):
        plan(resolution(registry_of(DELL, DELL_SPEC)))


def test_known_owner_mappings_resolve_through_the_registry_to_the_same_plan(monkeypatch):
    monkeypatch.setenv("QUOTIVA_REGISTRY_DEV_PATH", "1")
    refresh, result = plan(resolution(registry_of(DELL, DELL_SPEC)))
    assert refresh.registry_held == {}
    assert rows_of(result) == rows_of(BASELINE) and len(rows_of(result)) == 12
    assert hand_of(result) == hand_of(BASELINE)       # the two CEO-comment lines, by hand as before


def test_unsupported_ambiguous_stale_or_redefined_lines_stay_held(monkeypatch):
    monkeypatch.setenv("QUOTIVA_REGISTRY_DEV_PATH", "1")
    base = registry_of(DELL, DELL_SPEC)
    commercial = next(m for m in base.mappings if m["kpi_key"] == "csg_commercial" and m["locator"]["side"] == "release")
    other_row = {**commercial, "mapping_id": "map_" + "e" * 32, "locator": {**commercial["locator"], "row": "Consumer", "row_label": "Consumer"}}
    redefined = [{"definition_ref": definition(DELL, "csg_lines", "csg_consumer").replace(":1", ":2"), "metric_id":
                  next(l["metric_id"] for l in base.links if l["kpi_key"] == "csg_consumer"),
                  "effective_from": {"fiscal_year": "2027", "fiscal_period": "Q3"}}]
    stale = {**DELL_SPEC["lines"], "isg_lines.isg_storage": {**DELL_SPEC["lines"]["isg_lines.isg_storage"], "named": "changed"}}
    cases = {
        ("segments", "corporate_other"): (registry_of(DELL, DELL_SPEC, skip={"segments.corporate_other"}), None, "no registry mapping"),
        ("csg_lines", "csg_commercial"): (registry_of(DELL, DELL_SPEC, extra=[other_row]), None, "ambiguous"),
        ("csg_lines", "csg_consumer"): (registry_of(DELL, DELL_SPEC, definitions=redefined), None, "another definition version"),
        ("isg_lines", "isg_storage"): (base, stale, "another spec revision"),
    }
    for (group, kpi), (view, stored, why) in cases.items():
        refresh, result = plan(resolution(view, stored))
        assert why in refresh.registry_held[f"{group}.{kpi}"], (kpi, refresh.registry_held)
        assert (group, kpi, "Q3") not in rows_of(result) or rows_of(result)[(group, kpi, "Q3")][1] != "verified"
        # Nothing new or different is ever written: every row is the production path's own.
        for key, (value, _status) in rows_of(result).items():
            assert BASELINE and rows_of(BASELINE)[key][0] == value


def test_a_candidate_never_overwrites_an_owner_mapping(monkeypatch):
    monkeypatch.setenv("QUOTIVA_REGISTRY_DEV_PATH", "1")
    base = registry_of(DELL, DELL_SPEC)
    commercial = next(m for m in base.mappings if m["kpi_key"] == "csg_commercial" and m["locator"]["side"] == "release")
    rival = {**commercial, "mapping_id": "map_" + "c" * 32, "origin": "candidate", "owner_mapping_ref": None, "state": "test_active",
             "locator": {**commercial["locator"], "row": "Consumer", "row_label": "Consumer"}}
    from kpi_extractor.mappings.owner_path import resolve_owner_sources
    view = registry_of(DELL, DELL_SPEC, extra=[rival])
    resolved = resolve_owner_sources(OwnerSources.model_validate(DELL_SPEC), resolution(view), env=ON)
    assert "never overwritten" in resolved.conflicts["csg_lines.csg_commercial"]
    assert resolved.sources.lines["csg_lines.csg_commercial"].release.row == "Commercial"
    refresh, result = plan(resolution(view))
    assert rows_of(result) == rows_of(BASELINE)


def test_the_default_path_is_production_and_noai_is_unchanged():
    # No registry: the plan is the one the owner refresh tests pin (tests/owner/test_owner_refresh.py).
    assert len(rows_of(BASELINE)) == 12 and {k[2] for k in rows_of(BASELINE)} == {"Q3"}
    # Only owner/refresh.py reaches this package, and only inside the gated branch (a function-level import) — besides the
    # gated V2 registry flow's own modules (Phase 3 finalization §7), which no production module imports at all: the
    # pipeline's step (steps/registry_stage.py) loads the flow inside its gate only (tests/pipeline_v2/test_gating.py).
    gated = {"kpi_extractor/steps/registry_flow.py", "kpi_extractor/steps/registry_eligibility.py",
             "kpi_extractor/steps/registry_transitions.py"}
    reach, flow_importers = [], []
    for path in (ROOT / "kpi_extractor").rglob("*.py"):
        if "mappings" in path.parts:
            continue
        name = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and "mappings" in (node.module or "").split(".") and name not in gated:
                reach.append((name, node in tree.body))
            if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[-1] in ("registry_flow", "registry_eligibility") \
                    and name not in gated:
                flow_importers.append((name, node in tree.body))
    assert sorted(set(reach)) == [("kpi_extractor/owner/refresh.py", False), ("kpi_extractor/sources/filing_bytes.py", False)]
    assert flow_importers == [("kpi_extractor/steps/registry_stage.py", False)]
    guard = NoAi(control=type("C", (), {"call": lambda self, op, **kw: "ok"})())
    with pytest.raises(AiRefused):
        guard.call("ai", prompt="x")
    with pytest.raises(AiRefused):
        guard.ocr()
    assert guard.call("l5_slots") == "ok" and guard.refused == 2


def _commercial_reading():
    row = next(r for r in VALUES["q3_by_hand"] if r["kpi_key"] == "csg_commercial")
    return VerifiedReading(row, RELEASE.accession, "8-K", "release", document=DOCUMENT)


def test_a_model_proposal_enters_the_same_validation_boundary():
    good = ModelProposal("model:p-1", "csg_lines.csg_commercial", DELL_SPEC["lines"]["csg_lines.csg_commercial"]["release"])
    kwargs = dict(company_id=DELL, metric_key="csg_lines.csg_commercial", definition_ref=definition(DELL, "csg_lines", "csg_commercial"),
                  basis_ref=basis(DELL, "csg_lines"))
    result = proposal_candidate(good, _commercial_reading(), **kwargs)
    assert isinstance(result.record, MappingRecord) and result.record.state == "candidate"
    assert result.record.context == {"proposal": "model:p-1"}
    # Code, another line's row, or a place that reads another figure: refused before anything applies.
    assert proposal_candidate(ModelProposal("m", "csg_lines.csg_commercial", {"kind": "python", "code": "x"}),
                              _commercial_reading(), **kwargs).record is None
    consumer = {**good.locator, "row": "Consumer"}
    assert proposal_candidate(ModelProposal("m", "csg_lines.csg_commercial", consumer), _commercial_reading(), **kwargs).record is None
    assert proposal_candidate(ModelProposal("m", "csg_lines.csg_consumer", good.locator), _commercial_reading(), **kwargs).record is None


def test_discovery_reads_the_filing_whatever_the_owner_mappings_outcome():
    spec = {"lines": {"segments.alpha": {"report": {"kind": "xbrl", "concepts": ["Revenues"], "members": {"StatementBusinessSegmentsAxis": "AlphaMember"}}},
                      "segments.beta": {"report": {"kind": "xbrl", "concepts": ["Revenues"], "members": {"StatementBusinessSegmentsAxis": "BetaMember"}}}}}
    end, start = date(2026, 9, 30), date(2026, 7, 1)
    facts = [fact("Revenues", v, end, start, dims=[("StatementBusinessSegmentsAxis", m)]) for m, v in
             (("AlphaMember", 10), ("BetaMember", 20), ("GammaMember", 5))]
    from kpi_extractor.mappings.owner_path import resolve_owner_sources
    view = registry_of("co_syn", spec, skip={"segments.alpha"}, version=1)
    resolved = resolve_owner_sources(OwnerSources.model_validate(spec), RegistryResolution(view, {"fiscal_year": "2026", "fiscal_period": "Q3"}), env=ON)
    assert "segments.alpha" in resolved.held                      # the owner line fails through the registry
    found = independent_discovery(OwnerSources.model_validate(spec), facts, end, "quarter")
    assert found == [{"kind": "new_member", "signature": {"group_key": "segments", "member": "GammaMember"}}]
