"""Reproducible replay manifests with canonical SHA-256 pinning and secret redaction (P4-11).

Guarantees byte-identical canonical JSON and identical `manifest_sha256` across repeated calls with identical inputs.
Refuses any secret/token/password/api_key/private-D2 payload fields so credentials or private snapshots can never be
written into manifests.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterable

from ..steps.feature_gates import (
    AUTO_PROMOTE_MAPPINGS_FLAG,
    DETERMINISTIC_IDENTITY_PUBLISH_FLAG,
    IDENTITY_ASSIST_FLAG,
    L5_PUBLISH_FLAG,
    MAPPING_LIFECYCLE_PERSIST_FLAG,
    OWNER_REGISTRY_REFRESH_FLAG,
    REGISTRY_DEV_FLAG,
    CoreFeatureGates,
    read_feature_gates,
)

MANIFEST_VERSION = "1.0"
DEFAULT_REPLAY_AUTHORITY_MODE = "tiered_v2"

REQUIRED_MANIFEST_FIELDS: tuple[str, ...] = (
    "manifest_version",
    "semantic_contract_version",
    "semantic_contract_sha256",
    "taxonomy_version",
    "taxonomy_manifest_sha256",
    "taxonomy_activation_feed_seq",
    "classification_query_mode",
    "classification_system_prefix_feed_seq",
    "max_classified_at",
    "financial_period_model_version",
    "calendar_regime_snapshot_sha256",
    "unit_registry_version",
    "unit_registry_sha256",
    "measurement_and_aggregation_policy_version",
    "measurement_and_aggregation_policy_sha256",
    "market_cutoff",
    "market_cutoff_precision",
    "market_cutoff_zone",
    "system_as_of_feed_seq",
    "evidence_eligibility_policy",
    "feature_gates",
    "replay_authority_mode",
    "db_template_sha256",
    "migration_ledger_sha256",
    "mappings_pinned",
    "mappings_sha256",
    "git_sha",
    "prompt_sha256",
    "scorer_sha256",
    "source_archive_sha256",
    "exact",
    "capabilities_satisfied",
    "missing_components",
    "limitations",
)

_FORBIDDEN_KEY_TOKENS = (
    "secret",
    "password",
    "passwd",
    "api_key",
    "apikey",
    "access_key",
    "private_key",
    "service_role",
    "authorization",
    "credential",
    "cookie",
    "database_url",
    "pg_uri",
    "dsn",
    "connection_string",
    "d2_payload",
    "private_d2",
    "private_snapshot",
    "raw_payload",
    "bearer_token",
    "auth_token",
    "session_token",
)

_FORBIDDEN_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{16,}"),
    re.compile(r"gh[spou]_[A-Za-z0-9]{16,}"),
    re.compile(r"sbp_[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\."),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"postgres(?:ql)?://[^/\s]+:[^@\s]+@"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{16,}"),
)


class ManifestSecretError(ValueError):
    """Raised when a manifest input contains credential-like keys or secret/private payload values."""


def _is_forbidden_key(key: str) -> bool:
    lowered = key.lower()
    if lowered == "token" or lowered.endswith("_token") or lowered.startswith("token_"):
        return True
    return any(tok in lowered for tok in _FORBIDDEN_KEY_TOKENS)


def assert_no_secrets(obj: Any, path: str = "$") -> None:
    """Recursively reject credential keys, secret-shaped strings, and private D-2 payloads."""
    if isinstance(obj, Mapping):
        for key, value in obj.items():
            key_str = str(key)
            if _is_forbidden_key(key_str):
                raise ManifestSecretError(f"forbidden credential/private-payload field '{key_str}' at {path}.{key_str}")
            assert_no_secrets(value, f"{path}.{key_str}")
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            assert_no_secrets(item, f"{path}[{idx}]")
    elif isinstance(obj, str):
        for pattern in _FORBIDDEN_VALUE_PATTERNS:
            if pattern.search(obj):
                raise ManifestSecretError(f"forbidden secret-shaped value detected at {path}")


_GATE_ENV_MAP: tuple[tuple[str, str], ...] = (
    ("l5_publish", L5_PUBLISH_FLAG),
    ("registry_dev", REGISTRY_DEV_FLAG),
    ("deterministic_identity_publish", DETERMINISTIC_IDENTITY_PUBLISH_FLAG),
    ("identity_assist", IDENTITY_ASSIST_FLAG),
    ("owner_registry_refresh", OWNER_REGISTRY_REFRESH_FLAG),
    ("mapping_lifecycle_persist", MAPPING_LIFECYCLE_PERSIST_FLAG),
    ("auto_promote_mappings", AUTO_PROMOTE_MAPPINGS_FLAG),
)
_EXPECTED_GATE_KEYS: frozenset[str] = frozenset({k for k, _ in _GATE_ENV_MAP} | {"no_ai", "mode"})


def feature_gates_vector(gates: CoreFeatureGates | Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Serialize and validate the full Phase 4 feature-gate vector deterministically."""
    if gates is None:
        gates = read_feature_gates()
    if isinstance(gates, CoreFeatureGates):
        return {
            "auto_promote_mappings": gates.auto_promote_mappings,
            "deterministic_identity_publish": gates.deterministic_identity_publish,
            "identity_assist": gates.identity_assist,
            "l5_publish": gates.l5_publish,
            "mapping_lifecycle_persist": gates.mapping_lifecycle_persist,
            "mode": gates.mode,
            "no_ai": gates.no_ai,
            "owner_registry_refresh": gates.owner_registry_refresh,
            "registry_dev": gates.registry_dev,
        }
    raw = dict(gates)
    assert_no_secrets(raw, "$.feature_gates")
    missing = _EXPECTED_GATE_KEYS - set(raw.keys())
    extra = set(raw.keys()) - _EXPECTED_GATE_KEYS
    if missing or extra:
        raise ValueError(f"invalid feature_gates keys (missing={sorted(missing)}, extra={sorted(extra)})")
    for field_name, _ in _GATE_ENV_MAP:
        if not isinstance(raw[field_name], bool):
            raise ValueError(f"feature_gates.{field_name} must be bool")
    if not isinstance(raw["no_ai"], bool):
        raise ValueError("feature_gates.no_ai must be bool")
    if not isinstance(raw["mode"], str):
        raise ValueError("feature_gates.mode must be str")
    synth_env = {env_name: ("1" if raw[field_name] else "0") for field_name, env_name in _GATE_ENV_MAP}
    validated = read_feature_gates(env=synth_env, no_ai=raw["no_ai"])
    if raw["mode"] != validated.mode:
        raise ValueError(f"feature_gates.mode {raw['mode']!r} does not match validated mode {validated.mode!r}")
    return {k: raw[k] for k in sorted(raw)}


def canonical_json(payload: dict[str, Any]) -> str:
    """Deterministic compact JSON representation forbidding NaN/Infinity."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def compute_manifest_sha256(manifest: dict[str, Any]) -> str:
    """SHA-256 hex digest over canonical JSON excluding `manifest_sha256` itself."""
    body = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
    assert_no_secrets(body)
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ReplayManifest:
    """Immutable, content-addressed replay manifest (P4-11)."""

    manifest_version: str = MANIFEST_VERSION
    semantic_contract_version: str | None = None
    semantic_contract_sha256: str | None = None
    taxonomy_version: str | None = None
    taxonomy_manifest_sha256: str | None = None
    taxonomy_activation_feed_seq: int | None = None
    classification_query_mode: str = "as_of_strict"
    classification_system_prefix_feed_seq: int | None = None
    max_classified_at: str | None = None
    financial_period_model_version: str | None = None
    calendar_regime_snapshot_sha256: str | None = None
    unit_registry_version: str | None = None
    unit_registry_sha256: str | None = None
    measurement_and_aggregation_policy_version: str | None = None
    measurement_and_aggregation_policy_sha256: str | None = None
    market_cutoff: str | None = None
    market_cutoff_precision: str | None = None
    market_cutoff_zone: str | None = "UTC"
    system_as_of_feed_seq: int | None = None
    evidence_eligibility_policy: str = "v2_strict"
    feature_gates: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType(feature_gates_vector()))
    replay_authority_mode: str = DEFAULT_REPLAY_AUTHORITY_MODE
    db_template_sha256: str | None = None
    migration_ledger_sha256: str | None = None
    mappings_pinned: bool = False
    mappings_sha256: str | None = None
    git_sha: str | None = None
    prompt_sha256: str | None = None
    scorer_sha256: str | None = None
    source_archive_sha256: str | None = None
    exact: bool = False
    capabilities_satisfied: tuple[str, ...] = ()
    missing_components: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    manifest_sha256: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "feature_gates", MappingProxyType(feature_gates_vector(self.feature_gates)))

    def body_dict(self) -> dict[str, Any]:
        payload = {
            "manifest_version": self.manifest_version,
            "semantic_contract_version": self.semantic_contract_version,
            "semantic_contract_sha256": self.semantic_contract_sha256,
            "taxonomy_version": self.taxonomy_version,
            "taxonomy_manifest_sha256": self.taxonomy_manifest_sha256,
            "taxonomy_activation_feed_seq": self.taxonomy_activation_feed_seq,
            "classification_query_mode": self.classification_query_mode,
            "classification_system_prefix_feed_seq": self.classification_system_prefix_feed_seq,
            "max_classified_at": self.max_classified_at,
            "financial_period_model_version": self.financial_period_model_version,
            "calendar_regime_snapshot_sha256": self.calendar_regime_snapshot_sha256,
            "unit_registry_version": self.unit_registry_version,
            "unit_registry_sha256": self.unit_registry_sha256,
            "measurement_and_aggregation_policy_version": self.measurement_and_aggregation_policy_version,
            "measurement_and_aggregation_policy_sha256": self.measurement_and_aggregation_policy_sha256,
            "market_cutoff": self.market_cutoff,
            "market_cutoff_precision": self.market_cutoff_precision,
            "market_cutoff_zone": self.market_cutoff_zone,
            "system_as_of_feed_seq": self.system_as_of_feed_seq,
            "evidence_eligibility_policy": self.evidence_eligibility_policy,
            "feature_gates": feature_gates_vector(self.feature_gates),
            "replay_authority_mode": self.replay_authority_mode,
            "db_template_sha256": self.db_template_sha256,
            "migration_ledger_sha256": self.migration_ledger_sha256,
            "mappings_pinned": bool(self.mappings_pinned),
            "mappings_sha256": self.mappings_sha256,
            "git_sha": self.git_sha,
            "prompt_sha256": self.prompt_sha256,
            "scorer_sha256": self.scorer_sha256,
            "source_archive_sha256": self.source_archive_sha256,
            "exact": bool(self.exact),
            "capabilities_satisfied": sorted(set(self.capabilities_satisfied)),
            "missing_components": sorted(set(self.missing_components)),
            "limitations": sorted(set(self.limitations)),
        }
        assert_no_secrets(payload)
        return payload

    def to_dict(self) -> dict[str, Any]:
        body = self.body_dict()
        digest = compute_manifest_sha256(body)
        return {**body, "manifest_sha256": digest}

    def to_canonical_json(self) -> str:
        return canonical_json(self.to_dict())


def build_replay_manifest(
    *,
    feature_gates: CoreFeatureGates | dict[str, Any] | None = None,
    capabilities_satisfied: Iterable[str] = (),
    missing_components: Iterable[str] = (),
    limitations: Iterable[str] = (),
    extra: dict[str, Any] | None = None,
    **fields: Any,
) -> ReplayManifest:
    """Build and SHA-256-pin a `ReplayManifest`, rejecting any secret or private-payload fields."""
    if extra:
        assert_no_secrets(extra, "$.extra")
        raise ValueError(f"unexpected unpinned manifest fields: {', '.join(sorted(extra))}")
    gates = feature_gates_vector(feature_gates)
    assert_no_secrets(fields)
    draft = ReplayManifest(
        feature_gates=gates,
        capabilities_satisfied=tuple(sorted(set(capabilities_satisfied))),
        missing_components=tuple(sorted(set(missing_components))),
        limitations=tuple(sorted(set(limitations))),
        **fields,
    )
    digest = compute_manifest_sha256(draft.body_dict())
    return ReplayManifest(
        **{**draft.body_dict(), "capabilities_satisfied": draft.capabilities_satisfied,
           "missing_components": draft.missing_components, "limitations": draft.limitations,
           "manifest_sha256": digest},
    )


def verify_manifest_determinism(first: ReplayManifest | dict[str, Any], second: ReplayManifest | dict[str, Any]) -> bool:
    """Verify two manifests produce byte-identical canonical JSON and identical SHA-256 digests."""
    d1 = first.to_dict() if isinstance(first, ReplayManifest) else dict(first)
    d2 = second.to_dict() if isinstance(second, ReplayManifest) else dict(second)
    assert_no_secrets(d1)
    assert_no_secrets(d2)
    s1 = canonical_json(d1)
    s2 = canonical_json(d2)
    h1 = compute_manifest_sha256(d1)
    h2 = compute_manifest_sha256(d2)
    return s1 == s2 and h1 == h2 and d1.get("manifest_sha256") == h1 and d2.get("manifest_sha256") == h2


def write_replay_manifest(manifest: ReplayManifest | dict[str, Any], path: Path | str) -> str:
    """Atomically write a secret-checked canonical JSON manifest to disk and return its SHA-256 digest."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = manifest.to_dict() if isinstance(manifest, ReplayManifest) else dict(manifest)
    digest = compute_manifest_sha256(data)
    data = {**data, "manifest_sha256": digest}
    content = canonical_json(data) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return digest
