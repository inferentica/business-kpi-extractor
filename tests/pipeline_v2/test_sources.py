"""The narrow source view (sources/filing_bytes.py) over the local public-source cache: exact bytes, registration,
parsed document, XBRL facts, issuer labels and disclosure time. Skipped without the cache."""
import hashlib
from datetime import date

import pytest

from kpi_extractor.domain.fiscal import fiscal_label
from kpi_extractor.sources.filing_bytes import CachedSource, FilingDocument, cache_root

Q2 = ("0000891103-26-000130", "mtch-20260630.htm")
pytestmark = pytest.mark.skipif(not (cache_root() / "discovery" / "891103" / Q2[0]).exists(), reason="no source cache")


def document(accepted="2026-08-05T11:07:49Z"):
    return FilingDocument(CachedSource(), "co_mtch000001", "891103", *Q2, "10-Q", "10-Q", date(2026, 6, 30), accepted,
                          lambda end, months: fiscal_label(end, "1231", annual=months == 12))


def test_bytes_registration_and_time():
    doc = document()
    payload = doc.registration.payload()
    assert payload["content_sha256"] == hashlib.sha256(doc.raw).hexdigest()
    assert (payload["disclosed_at"], payload["disclosed_precision"]) == ("2026-08-05T11:07:49Z", "second")
    assert document("2026-08-05").registration.payload()["disclosed_precision"] == "date"


def test_facts_labels_and_parsed_document():
    doc = document()
    assert doc.facts and doc.inline_facts and doc.parsed.tables
    assert all(f.row.get("xbrl_fact") is not None for f in doc.inline_facts)
    assert doc.label("EverydayAndEverywhereSegmentMember") is None or isinstance(doc.label("EverydayAndEverywhereSegmentMember"), str)
    assert doc.fiscal(doc.period_end, 3) == ("2026", "Q2")


def test_no_evaluation_package_is_imported():
    import sys
    before = {m for m in sys.modules if m.startswith("kpi_extractor.evals")}
    document().facts
    assert {m for m in sys.modules if m.startswith("kpi_extractor.evals")} == before
