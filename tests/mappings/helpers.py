"""Shared builders for the mapping tests. Synthetic companies (co_syn) are made up; Dell's spec and release are the
public fixtures the owner refresh tests already use (owner_sources/DELL.json, tests/owner/fixtures)."""
import json
from datetime import date
from pathlib import Path

from kpi_extractor.mappings.record import from_owner_line
from kpi_extractor.owner.resolve import Fact
from kpi_extractor.owner.sources import OwnerSources
from kpi_extractor.registry.requests import stable_uuid
from kpi_extractor.registry.view import RegistryView

ROOT = Path(__file__).resolve().parents[2]
DELL_SPEC = json.loads((ROOT / "owner_sources" / "DELL.json").read_text())
DELL = "co_fixture"
PREFIXES = {"Revenues": "us-gaap", "OperatingIncomeLoss": "us-gaap"}


def fact(concept, value, end, start=None, dims=(), unit="iso4217:USD", precision=1e6):
    return Fact(concept, start, end, frozenset(dims), float(value), precision, unit, None)


def definition(company, group, kpi):
    return f"def:{company}:{group}:{kpi}:1"


def basis(company, group):
    return f"basis:{company}:{group}:1"


def metric_id(company, key):
    return "met_" + stable_uuid(company, key).replace("-", "")


def registry_of(company: str, spec_sources: dict, *, version: int = 2, state: str = "active",
                skip: set[str] = frozenset(), extra: list[dict] = (), definitions: list[dict] = ()) -> RegistryView:
    """The registry the gated owner path would read: every spec line linked to its own metric and mapped by its owner
    sources (origin owner_spec, the Phase 2 fingerprint kept), except `skip`; `extra` mapping items are added as is."""
    sources = OwnerSources.model_validate(spec_sources)
    metrics, links, mappings = [], [], []
    for key, line in sources.lines.items():
        group, kpi = key.split(".")
        met = metric_id(company, key)
        metrics.append({"metric_id": met, "metric_key": key, "entity_id": None, "measure": "revenue", "measure_type": "amount"})
        links.append({"link_id": stable_uuid(company, key), "group_key": group, "kpi_key": kpi, "metric_id": met,
                      "definition_ref": definition(company, group, kpi), "basis_ref": basis(company, group),
                      "status": "established", "effective_from": None, "effective_to": None})
        if key in skip:
            continue
        records, _ = from_owner_line(company, key, line, metric_key=key, definition_ref=definition(company, group, kpi),
                                     basis_ref=basis(company, group), spec_version=version,
                                     stored_line=spec_sources["lines"][key], currency="USD", prefixes=PREFIXES)
        for record in records:
            mappings.append({**record.view_item(), "metric_id": met, "state": state})
    return RegistryView(company, metrics=metrics, links=links, mappings=mappings + list(extra),
                        definitions=list(definitions))


DELL_PERIOD = {"fiscal_year": "2027", "fiscal_period": "Q3"}
Q3_END = date(2026, 10, 30)
