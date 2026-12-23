"""Tests for P4-11 reproducible replay manifests, determinism, change sensitivity, and secret rejection."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from kpi_extractor.evals.replay_manifest import (
    REQUIRED_MANIFEST_FIELDS,
    ManifestSecretError,
    assert_no_secrets,
    build_replay_manifest,
    canonical_json,
    compute_manifest_sha256,
    verify_manifest_determinism,
    write_replay_manifest,
)
from kpi_extractor.steps.feature_gates import read_feature_gates


def _sample_kwargs(**overrides):
    base = {
        "semantic_contract_version": "fdt.semantic.v1",
        "semantic_contract_sha256": "a" * 64,
        "taxonomy_version": "fdt.v1.0.0",
        "taxonomy_manifest_sha256": "b" * 64,
        "taxonomy_activation_feed_seq": 12,
        "classification_query_mode": "as_of_strict",
        "classification_system_prefix_feed_seq": 15,
        "max_classified_at": "2025-06-30T12:00:00Z",
        "financial_period_model_version": "periods.v1",
        "calendar_regime_snapshot_sha256": "c" * 64,
        "unit_registry_version": "units.v1",
        "unit_registry_sha256": "d" * 64,
        "measurement_and_aggregation_policy_version": "agg.v1",
        "measurement_and_aggregation_policy_sha256": "e" * 64,
        "market_cutoff": "2025-06-30",
        "market_cutoff_precision": "date",
        "market_cutoff_zone": "UTC",
        "system_as_of_feed_seq": 15,
        "evidence_eligibility_policy": "v2_strict",
        "feature_gates": read_feature_gates(env={}),
        "db_template_sha256": "1" * 64,
        "migration_ledger_sha256": "2" * 64,
        "mappings_pinned": True,
        "mappings_sha256": "3" * 64,
        "git_sha": "deadbeef" * 5,
        "prompt_sha256": "4" * 64,
        "scorer_sha256": "5" * 64,
        "source_archive_sha256": "6" * 64,
        "exact": False,
        "capabilities_satisfied": ("registry_entities_metrics", "published_observations"),
        "missing_components": ("curations_rejections", "v1_specifications"),
        "limitations": ("v1_specifications: not exact",),
    }
    base.update(overrides)
    return base


def test_manifest_contains_all_required_p4_11_fields():
    manifest = build_replay_manifest(**_sample_kwargs())
    data = manifest.to_dict()
    assert manifest.replay_authority_mode == "tiered_v2"
    for field in REQUIRED_MANIFEST_FIELDS:
        assert field in data, f"missing required field: {field}"
    assert "manifest_sha256" in data and len(data["manifest_sha256"]) == 64
    assert data["manifest_sha256"] == compute_manifest_sha256(data)
    assert data["feature_gates"]["l5_publish"] is False
    assert data["feature_gates"]["auto_promote_mappings"] is False


def test_identical_inputs_yield_byte_identical_json_and_sha256():
    m1 = build_replay_manifest(**_sample_kwargs())
    m2 = build_replay_manifest(**_sample_kwargs(
        capabilities_satisfied=("published_observations", "registry_entities_metrics"),
        missing_components=("v1_specifications", "curations_rejections"),
    ))
    assert m1.manifest_sha256 == m2.manifest_sha256
    assert m1.to_canonical_json() == m2.to_canonical_json()
    assert verify_manifest_determinism(m1, m2) is True


@pytest.mark.parametrize(
    "field, new_value",
    [
        ("taxonomy_version", "fdt.v1.0.1"),
        ("taxonomy_manifest_sha256", "f" * 64),
        ("taxonomy_activation_feed_seq", 99),
        ("classification_query_mode", "latest"),
        ("classification_system_prefix_feed_seq", 16),
        ("max_classified_at", "2025-07-01T00:00:00Z"),
        ("financial_period_model_version", "periods.v2"),
        ("calendar_regime_snapshot_sha256", "0" * 64),
        ("unit_registry_version", "units.v2"),
        ("unit_registry_sha256", "9" * 64),
        ("measurement_and_aggregation_policy_version", "agg.v2"),
        ("measurement_and_aggregation_policy_sha256", "8" * 64),
        ("market_cutoff", "2025-07-01"),
        ("market_cutoff_precision", "timestamp"),
        ("market_cutoff_zone", "America/New_York"),
        ("system_as_of_feed_seq", 16),
        ("evidence_eligibility_policy", "v2_permissive"),
        ("replay_authority_mode", "legacy_v1"),
        ("db_template_sha256", "7" * 64),
        ("migration_ledger_sha256", "a" * 64),
        ("mappings_pinned", False),
        ("mappings_sha256", "b" * 64),
        ("git_sha", "cafebabe" * 5),
        ("prompt_sha256", "c" * 64),
        ("scorer_sha256", "d" * 64),
        ("source_archive_sha256", "e" * 64),
        ("exact", True),
    ],
)
def test_changing_any_pinned_field_changes_manifest_sha256(field: str, new_value):
    m1 = build_replay_manifest(**_sample_kwargs())
    m2 = build_replay_manifest(**_sample_kwargs(**{field: new_value}))
    assert m1.manifest_sha256 != m2.manifest_sha256
    assert verify_manifest_determinism(m1, m2) is False


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"api_key": "abc"},
        {"nested": {"db_password": "pw"}},
        {"service_role_token": "tok"},
        {"d2_payload": {"rows": [1, 2]}},
        {"private_snapshot": "raw"},
        {"authorization": "Bearer xyz"},
        {"note": "sk-1234567890abcdefghijklmnop"},
        {"note": "sk-proj-1234567890abcdef_xyz"},
        {"note": "postgres://user:secret@127.0.0.1:54329/db"},
        {"note": "-----BEGIN RSA PRIVATE KEY-----"},
        {"note": "ghp_12345678901234567890123456"},
        {"note": "ghs_12345678901234567890"},
        {"note": "gho_12345678901234567890"},
        {"note": "ghu_12345678901234567890"},
        {"note": "github_pat_1234567890_abcdef"},
        {"database_url": "postgresql://localhost/db"},
        {"pg_uri": "postgresql://localhost/db"},
        {"dsn": "host=localhost dbname=test"},
    ],
)
def test_secret_and_private_payload_guard_rejects_leaks(bad_payload: dict):
    with pytest.raises(ManifestSecretError):
        assert_no_secrets(bad_payload)
    with pytest.raises(ManifestSecretError):
        build_replay_manifest(**_sample_kwargs(extra=bad_payload))


def test_canonical_json_rejects_nan_and_feature_gates_are_immutable_and_validated():
    with pytest.raises(ValueError):
        canonical_json({"bad": float("nan")})
    with pytest.raises(ValueError):
        canonical_json({"bad": float("inf")})

    m = build_replay_manifest(**_sample_kwargs())
    with pytest.raises(TypeError):
        m.feature_gates["l5_publish"] = True  # type: ignore[index]

    from kpi_extractor.evals.replay_manifest import feature_gates_vector

    with pytest.raises(ValueError, match="keys"):
        feature_gates_vector({"l5_publish": False})
    bad_mode = {**m.to_dict()["feature_gates"], "mode": "phase4_dev_shadow"}
    with pytest.raises(ValueError, match="mode"):
        feature_gates_vector(bad_mode)


def test_write_replay_manifest_persists_canonical_json(tmp_path: Path):
    m = build_replay_manifest(**_sample_kwargs())
    out = tmp_path / "nested" / "manifest.json"
    digest = write_replay_manifest(m, out)
    assert digest == m.manifest_sha256
    loaded = json.loads(out.read_text(encoding="utf-8"))
    assert loaded["manifest_sha256"] == digest
    assert canonical_json(loaded) + "\n" == out.read_text(encoding="utf-8")
    assert not list(out.parent.glob("*.tmp"))
