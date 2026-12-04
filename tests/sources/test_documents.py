"""Source-document registration: the document reference, the exact-bytes hash, capture rules and the envelope fields."""
import hashlib
import json
from pathlib import Path

import pytest

from kpi_extractor.evidence import evidence_problem
from kpi_extractor.sources.documents import SourceDocument, assemble_evidence, reader_version

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "evidence_v2"
RAW = b"<html>exact bytes</html>"


def make(**kw) -> SourceDocument:
    args = dict(company_id="co_fixture", cik="320193", document="fix-ex99.htm", document_type="EX-99.1", url="https://x.test/a",
                capture="download", accession="0000000000-26-000002", form="8-K")
    return SourceDocument.from_bytes(RAW, **{**args, **kw})


def test_the_reference_is_the_shared_fixtures_formula_over_the_exact_bytes():
    fixture = json.loads((FIXTURES / "valid_table.json").read_text())["evidence"]
    document = SourceDocument(company_id="co_fixture", cik="1", accession=fixture["accession"], document=fixture["document"],
                              document_type="EX-99.1", form="8-K", url="u", content_sha256=fixture["document_sha256"], byte_length=1,
                              capture="fixture")
    assert document.document_ref == fixture["document_ref"]
    same = make()
    assert same.content_sha256 == hashlib.sha256(RAW).hexdigest() and same.byte_length == len(RAW)
    assert make().document_ref == same.document_ref
    assert SourceDocument.from_bytes(RAW + b" ", company_id="co_fixture", cik="1", document="fix-ex99.htm", document_type="EX-99.1",
                                     url="u", capture="download", accession="0000000000-26-000002").document_ref != same.document_ref
    assert make(accession=None).document_ref != same.document_ref


def test_a_download_is_never_the_archived_original():
    with pytest.raises(ValueError):
        make(capture="download", archive_key="r2/key")
    with pytest.raises(ValueError):
        make(capture="archive")
    assert make(capture="archive", archive_key="filings/320193/a.htm").payload()["archive_key"] == "filings/320193/a.htm"
    assert "archive_key" not in make().payload()
    with pytest.raises(ValueError):
        make(capture="copy")


def test_a_disclosure_has_a_time_and_a_precision_and_the_envelope_never_takes_the_ingestion_time():
    with pytest.raises(ValueError):
        make(disclosed_at="2026-07-30", disclosed_precision="unknown")
    with pytest.raises(ValueError):
        make(disclosed_precision="date")
    document = make(disclosed_at="2026-07-30T21:05:00Z", disclosed_precision="second", disclosed_basis="edgar_acceptance",
                    ingested_at="2026-12-04T09:00:00Z", ingested_precision="second")
    fields = document.envelope_fields()
    assert (fields["source_published_at"], fields["source_published_precision"], fields["source_published_confidence"]) == \
        ("2026-07-30T21:05:00Z", "second", "source")
    assert "ingested_at" not in fields and fields["document_sha256"] == document.content_sha256
    unknown = make().envelope_fields()
    assert (unknown["source_published_at"], unknown["source_published_precision"], unknown["source_published_confidence"]) == (None, "unknown", "unknown")
    assert document.payload()["ingested_at"] == "2026-12-04T09:00:00Z"


def test_matches_only_the_registered_bytes():
    document = make()
    assert document.matches(RAW) and not document.matches(RAW + b"x") and not document.matches(None)
    assert not document.matches(RAW.replace(b"exact", b"EXACT"))


def test_a_record_is_reproducible_only_with_a_reopened_text_that_equals_the_printed_text():
    from kpi_extractor.evidence import TextLocator
    quote = "Loans were 1.65% of total."
    locator = TextLocator("B1", 0, "a" * 64, quote, "1.65%", quote.index("1.65%"), ("%",))
    kwargs = dict(locator=locator, printed_text="1.65%", reader="text-anchor", reader_config="sha256:" + "b" * 64)
    proven = assemble_evidence(source=make(), reopened_text="1.65%", **kwargs)
    assert proven.completeness == "reproducible" and evidence_problem(proven.payload()) is None
    assert assemble_evidence(source=make(), reopened_text="1.56%", **kwargs).completeness == "partial"
    assert assemble_evidence(source=make(), reopened_text=None, **kwargs).completeness == "partial"
    assert assemble_evidence(source=None, reopened_text="1.65%", **kwargs).completeness == "partial"


def test_the_reader_version_is_the_package_version_with_the_commit_when_known():
    assert reader_version().startswith("1.0.0")


def test_registration_payload_passes_the_request_builders_check():
    """One definition of a registered document: what sources/documents.py registers is what ops/publication.py accepts."""
    from kpi_extractor.domain.registered_documents import document_ref_of, registration_problem
    from kpi_extractor.sources.documents import SourceDocument
    doc = SourceDocument.from_bytes(b"<html>fixture</html>", company_id="co_fixture", cik="1", document="ex99.htm",
                                    document_type="EX-99.1", url="https://example.invalid/ex99.htm", capture="fixture",
                                    accession="0000000000-26-000001", form="8-K", disclosed_at="2026-07-30T21:05:00Z",
                                    disclosed_precision="second", disclosed_basis="edgar_acceptance")
    assert registration_problem(doc.payload()) is None
    assert doc.document_ref == document_ref_of("co_fixture", "0000000000-26-000001", "ex99.htm", doc.content_sha256)
