"""The typed envelope and locators build exactly the shared fixtures' valid records (no field lost or renamed)."""
import json
from pathlib import Path

from kpi_extractor.evidence import (DerivationInput, DerivationLocator, Evidence, ModelRef, PageLocator, PageReader,
                                    TableLocator, TextLocator, Verification, XbrlLocator, evidence_problem)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "evidence_v2"


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())["evidence"]


def _envelope(e: dict, locator) -> Evidence:
    v = e.get("verification")
    return Evidence(
        locator=locator, printed_text=e.get("printed_text"), reader=e["reader"], reader_version=e["reader_version"],
        reader_config=e["reader_config"], source_published_at=e["source_published_at"],
        source_published_precision=e["source_published_precision"],
        source_published_confidence=e["source_published_confidence"], completeness=e["completeness"],
        disclosure_role=e["disclosure_role"], document_ref=e.get("document_ref"), accession=e.get("accession"),
        document=e.get("document"), document_sha256=e.get("document_sha256"), unit_text=e.get("unit_text"),
        scale_text=e.get("scale_text"), models=tuple(ModelRef(**m) for m in e.get("models", [])),
        verification=Verification(reopened_text=v["reopened_text"], reader_version=v["reader_version"]) if v else None)


def _page(loc: dict) -> PageLocator:
    return PageLocator(space=loc["space"], page_size=loc["page_size"], origin=loc["origin"], bbox=tuple(loc["bbox"]),
                       label=loc["label"], value_source=loc["value_source"],
                       readers=tuple(PageReader(**r) for r in loc["readers"]), page=loc.get("page"),
                       image=loc.get("image"), rotation=loc["rotation"], crop=loc["crop"],
                       column_header=tuple(loc["column_header"]), agreement=loc.get("agreement"))


def test_each_kind_round_trips():
    builders = {
        "valid_xbrl": lambda loc: XbrlLocator(**loc),
        "valid_table": lambda loc: TableLocator(**{**loc, "section": tuple(loc["section"]), "column_header": tuple(loc["column_header"])}),
        "valid_text": lambda loc: TextLocator(**{**loc, "unit_words": tuple(loc["unit_words"])}),
        "valid_page_pdf": _page, "valid_page_ocr": _page, "valid_page_chart": _page,
        "valid_derivation": lambda loc: DerivationLocator(**{**loc, "inputs": tuple(DerivationInput(**i) for i in loc["inputs"])}),
    }
    for name, build in builders.items():
        expected = _fixture(name)
        built = _envelope(expected, build(expected["locator"])).payload()
        assert built == expected, name
        assert evidence_problem(built) is None, name
