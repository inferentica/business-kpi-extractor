import pytest


@pytest.fixture(autouse=True)
def _fresh_reader_version():
    """`reader_version()` is cached per process; a value cached here must not leak into later golden-file tests that pin
    GITHUB_SHA (tests/owner/test_l5_e2e_request.py)."""
    from kpi_extractor.sources.documents import reader_version
    reader_version.cache_clear()
    yield
    reader_version.cache_clear()
