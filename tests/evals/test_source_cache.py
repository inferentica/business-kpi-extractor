"""The public-source cache: fetched once, paced, verified by SHA-256, a wrong download refused (evals/source_cache.py)."""
import hashlib
import json

import pytest

from kpi_extractor.evals.source_cache import Source, SourceCache, load_sources

DATA = b"<html>printed 1,574</html>"
SHA = hashlib.sha256(DATA).hexdigest()


def cache(tmp_path, calls, data=DATA, sleeps=None):
    def fetcher(url, agent):
        calls.append((url, agent))
        return data
    clock = iter(range(0, 1000)).__next__
    return SourceCache(tmp_path, "test-agent contact@example.test", pause=0.6, fetcher=fetcher, sleep=(sleeps if sleeps is not None else []).append, clock=lambda: float(clock()) * 0.1)


def test_a_source_is_fetched_once_and_recorded(tmp_path):
    calls = []
    c = cache(tmp_path, calls)
    s = Source("https://example.test/a.htm", "1/0001/a.htm", SHA, len(DATA))
    assert c.fetch(s).read_bytes() == DATA and c.fetch(s).exists()
    assert len(calls) == 1 and calls[0][1] == "test-agent contact@example.test"
    record = json.loads((tmp_path / "MANIFEST.jsonl").read_text())
    assert record["sha256"] == SHA and record["relpath"] == "1/0001/a.htm" and record["bytes"] == len(DATA)
    assert c.verify([s]) == [] and c.check_manifest() == []


def test_fetches_are_paced(tmp_path):
    sleeps = []
    c = cache(tmp_path, [], sleeps=sleeps)
    c.fetch(Source("https://example.test/a", "1/1/a", None, None))
    c.fetch(Source("https://example.test/b", "1/1/b", None, None))
    assert sleeps and all(0 < s <= 0.6 for s in sleeps)


def test_a_download_with_the_wrong_hash_is_not_stored(tmp_path):
    c = cache(tmp_path, [], data=b"other")
    with pytest.raises(ValueError, match="not stored"):
        c.fetch(Source("https://example.test/a", "1/1/a", SHA, None))
    assert not (tmp_path / "1/1/a").exists()


def test_verify_finds_missing_changed_and_manifest_mismatches(tmp_path):
    c = cache(tmp_path, [])
    s = Source("https://example.test/a", "1/1/a", SHA, len(DATA))
    c.fetch(s)
    (tmp_path / "1/1/a").write_bytes(b"changed")
    assert any("sha256" in p for p in c.verify([s])) and any("differs from the manifest" in p for p in c.check_manifest())
    assert c.verify([Source("https://example.test/b", "1/1/b")]) == ["1/1/b: missing"]


def test_paths_stay_inside_the_cache_and_a_fetch_needs_a_named_caller(tmp_path):
    with pytest.raises(ValueError):
        Source.from_dict({"url": "https://example.test/a", "path": "../outside"})
    with pytest.raises(ValueError):
        Source.from_dict({"url": "https://example.test/a", "path": "/abs/path"})
    anonymous = SourceCache(tmp_path, None, fetcher=lambda u, a: DATA)
    with pytest.raises(SystemExit):
        anonymous.fetch(Source("https://example.test/a", "1/1/a"))
    (tmp_path / "l.json").write_text(json.dumps([{"url": "https://example.test/a", "path": "1/1/a", "sha256": SHA}]))
    assert load_sources(tmp_path / "l.json")[0].sha256 == SHA
