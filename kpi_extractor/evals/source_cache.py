"""A cache of public source documents: fetch each one once, record it in a manifest, verify it by SHA-256.

    python -m kpi_extractor.evals.source_cache fetch  --root <cache> --list sources.json --user-agent "<name> <contact>"
    python -m kpi_extractor.evals.source_cache verify --root <cache> --list sources.json
    python -m kpi_extractor.evals.source_cache check  --root <cache>

`sources.json` is a list of `{"url", "path", "sha256", "bytes"}` (`path` is relative to the cache root, `sha256` and `bytes` are
optional but recommended). The cache holds `<path>` files and one `MANIFEST.jsonl` line per fetched file:
`{url, path (absolute, as the older manifests wrote it), relpath, sha256, bytes, fetched_at}`. Fetching is sequential and
paced (default 0.6 s between requests, under 2 a second); a file already in the cache whose bytes match is never fetched
again; a fetched file whose hash differs from the expected one is not kept. The caller names itself: SEC and other hosts
want a contact in the User-Agent, so there is no default (`--user-agent` or the `SOURCE_USER_AGENT` variable).

Public documents only. The cache lives outside the repository; nothing here knows where."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import ssl
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

MANIFEST = "MANIFEST.jsonl"
MAX_BYTES = 200 * 1024 * 1024
Fetcher = Callable[[str, str], bytes]


@dataclass(frozen=True)
class Source:
    url: str
    path: str                      # relative to the cache root
    sha256: str | None = None
    bytes: int | None = None

    @staticmethod
    def from_dict(row: dict) -> "Source":
        path = row["path"]
        if os.path.isabs(path) or ".." in Path(path).parts:
            raise ValueError(f"a source path is relative to the cache root, never absolute or upward: {path}")
        return Source(row["url"], path, row.get("sha256"), row.get("bytes"))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def http_fetch(url: str, user_agent: str) -> bytes:
    if not url.startswith("https://"):
        raise ValueError(f"only https sources are fetched: {url}")
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(request, timeout=90, context=ssl.create_default_context()) as response:
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(f"{url} is larger than {MAX_BYTES} bytes")
    return data


class SourceCache:
    def __init__(self, root: str | Path, user_agent: str | None = None, pause: float = 0.6, fetcher: Fetcher = http_fetch,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic):
        self.root = Path(root).expanduser().resolve()
        self.user_agent, self.pause, self.fetcher, self._sleep, self._clock = user_agent, pause, fetcher, sleep, clock
        self._last = float("-inf")
        self.fetched = 0

    def manifest(self) -> list[dict]:
        path = self.root / MANIFEST
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]

    def _record_for(self, source: Source) -> dict | None:
        for record in reversed(self.manifest()):
            if record.get("relpath") == source.path or (record["url"] == source.url and Path(record["path"]).name == Path(source.path).name):
                return record
        return None

    def have(self, source: Source) -> bool:
        """The file is in the cache with the expected bytes (hash and length when the source states them)."""
        target = self.root / source.path
        if not target.is_file():
            return False
        if source.bytes is not None and target.stat().st_size != source.bytes:
            return False
        return source.sha256 is None or sha256_file(target) == source.sha256

    def fetch(self, source: Source) -> Path:
        """The file's path, fetching it only when the cache lacks it. A fetched file with the wrong hash or length is refused."""
        target = self.root / source.path
        if self.have(source):
            return target
        if not self.user_agent:
            raise SystemExit("a fetch needs a User-Agent that names the caller and a contact (--user-agent or SOURCE_USER_AGENT)")
        wait = self.pause - (self._clock() - self._last)
        if wait > 0:
            self._sleep(wait)
        data = self.fetcher(source.url, self.user_agent)
        self._last = self._clock()
        digest = hashlib.sha256(data).hexdigest()
        if source.sha256 and digest != source.sha256:
            raise ValueError(f"{source.url}: sha256 {digest} is not the expected {source.sha256}; not stored")
        if source.bytes is not None and len(data) != source.bytes:
            raise ValueError(f"{source.url}: {len(data)} bytes, expected {source.bytes}; not stored")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        record = {"url": source.url, "path": str(target), "relpath": source.path, "sha256": digest, "bytes": len(data),
                  "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        with (self.root / MANIFEST).open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            handle.write(json.dumps(record) + "\n")
            fcntl.flock(handle, fcntl.LOCK_UN)
        self.fetched += 1
        return target

    def verify(self, sources: list[Source]) -> list[str]:
        """The problems found, empty when every file is present with the expected hash and length."""
        problems = []
        for source in sources:
            target = self.root / source.path
            if not target.is_file():
                problems.append(f"{source.path}: missing")
                continue
            if source.bytes is not None and target.stat().st_size != source.bytes:
                problems.append(f"{source.path}: {target.stat().st_size} bytes, expected {source.bytes}")
            digest = sha256_file(target)
            if source.sha256 and digest != source.sha256:
                problems.append(f"{source.path}: sha256 {digest}, expected {source.sha256}")
            record = self._record_for(source)
            if record and record["sha256"] != digest:
                problems.append(f"{source.path}: the manifest records sha256 {record['sha256']}, the file has {digest}")
        return problems

    def check_manifest(self) -> list[str]:
        """Every manifest line against the file it names (the last line per file wins)."""
        problems, latest = [], {}
        for record in self.manifest():
            relpath = record.get("relpath") or "/".join(Path(record["path"]).parts[-3:])
            latest[relpath] = record
        for relpath, record in sorted(latest.items()):
            target = self.root / relpath
            if not target.is_file():
                problems.append(f"{relpath}: in the manifest, not on disk")
            elif sha256_file(target) != record["sha256"]:
                problems.append(f"{relpath}: the file's sha256 differs from the manifest's")
        return problems


def load_sources(path: str | Path) -> list[Source]:
    return [Source.from_dict(row) for row in json.loads(Path(path).read_text())]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("fetch", "verify", "check"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--root", required=True, help="the cache folder (outside any repository)")
        if name != "check":
            cmd.add_argument("--list", required=True, help="JSON list of {url, path, sha256, bytes}")
        if name == "fetch":
            cmd.add_argument("--user-agent", default=os.environ.get("SOURCE_USER_AGENT"))
            cmd.add_argument("--pause", type=float, default=0.6)
    args = parser.parse_args(argv)
    if args.command == "check":
        problems = SourceCache(args.root).check_manifest()
    else:
        sources = load_sources(args.list)
        cache = SourceCache(args.root, getattr(args, "user_agent", None), getattr(args, "pause", 0.6))
        if args.command == "fetch":
            for source in sources:
                cache.fetch(source)
            print(f"{len(sources)} sources, {cache.fetched} fetched")
        problems = cache.verify(sources)
    for problem in problems:
        print("PROBLEM", problem)
    print("ok" if not problems else f"{len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
