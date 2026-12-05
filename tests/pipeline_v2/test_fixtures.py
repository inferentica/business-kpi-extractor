"""The MTCH predecessor-only state is built from public bytes only, and holds nothing of the successor."""
import json
import os

import pytest

from kpi_extractor.sources.filing_bytes import cache_root

from .generate import OUT, mtch_predecessor, write

pytestmark = pytest.mark.skipif(not (cache_root() / "discovery" / "891103").exists(), reason="no source cache")


def test_the_predecessor_state_is_reproducible_and_holds_no_successor():
    built = mtch_predecessor()
    if os.environ.get("UPDATE_PIPELINE_V2") == "1":
        write("mtch_predecessor", built)
    stored = json.loads((OUT / "mtch_predecessor.json").read_text())
    assert _stable(json.loads(json.dumps(built, default=str))) == _stable(stored)
    text = json.dumps(stored).lower()
    assert "everyone" not in text and "2026-06-30" not in text and "2026-09-30" not in text
    assert {o["fiscal_period"] for o in stored["observations"]} == {"Q1"}
    assert all(s["state"] == "active" for s in stored["mapping_states"])


def _stable(value):
    """The fixture without its ingestion times and code version (when and by which build the bytes were read, not what they say)."""
    if isinstance(value, dict):
        return {k: _stable(v) for k, v in value.items() if not k.startswith("ingested") and k != "reader_version"}
    if isinstance(value, list):
        return [_stable(v) for v in value]
    return value
