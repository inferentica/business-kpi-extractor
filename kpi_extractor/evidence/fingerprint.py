"""Content hashes and configuration fingerprints, computed one way everywhere."""
from __future__ import annotations

import hashlib
import json


def sha256_hex(data: bytes | str) -> str:
    return hashlib.sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest()


def config_fingerprint(config: dict) -> str:
    """`sha256:<hex>` of a reader's configuration, keys sorted, so equal settings always give the same fingerprint."""
    return "sha256:" + sha256_hex(json.dumps(config, sort_keys=True, separators=(",", ":"), default=str))
