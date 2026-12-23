"""Mapping state decisions the extractor may send (registry `mapping_states`), and the isolated test authority.

- `replay_validated`: requires a passing `TieredReplayVerdict` (B3-C4 unified lifecycle path; legacy `ReplayResult`
  only when `strict=False` for pre-existing Phase 3 diagnostic fixtures, never granting native promotion authority).
- `test_active`: ONLY in an isolated local test database (`QUOTIVA_LOCAL_TEST=on` and `quotiva.local_test = on`);
  enforces `TieredReplayVerdict` binding when supplied or when `strict=True`.
- `quarantine` / `incompatible` / `retired`: canonical non-active transitions preserving prior L5 observations.
- `active` is never the extractor's (`OD-2`): only the owner activates a mapping (`owner_active`).
"""
from __future__ import annotations

import os

from .record import MappingRecord
from .replay import ReplayResult

TEST_FLAG = "QUOTIVA_LOCAL_TEST"
NOT_PROMOTION = ("isolated local test authority: test_active exists only in a local test database "
                 "(quotiva.local_test = on); it is not production promotion")


class AuthorityRefused(PermissionError):
    pass


def replay_validated(record: MappingRecord, result, *, strict: bool = True) -> dict:
    from .lifecycle import TieredReplayVerdict, locator_fingerprint

    if isinstance(result, TieredReplayVerdict):
        if result.mapping_id != record.mapping_id:
            raise AuthorityRefused("the tiered replay verdict is of another mapping")
        if result.mapping_version != record.version:
            raise AuthorityRefused(
                f"the tiered replay verdict is for v{result.mapping_version}, not record v{record.version}"
            )
        if result.locator_fingerprint != locator_fingerprint(record):
            raise AuthorityRefused("the tiered replay verdict locator_fingerprint does not match record")
        if not result.passed:
            raise AuthorityRefused(f"the tiered replay did not pass: {'; '.join(result.problems)}")
        return {
            "mapping_id": record.mapping_id,
            "mapping_version": record.version,
            "state": "replay_validated",
            "replay": result.summary,
            "authority_mode": "tiered_v2",
        }
    if strict:
        raise AuthorityRefused("strict replay_validated requires a verified TieredReplayVerdict")
    if not isinstance(result, ReplayResult):
        raise AuthorityRefused("replay_validated requires TieredReplayVerdict or ReplayResult")
    if result.record.mapping_id != record.mapping_id:
        raise AuthorityRefused("the replay is of another mapping")
    if result.record.version != record.version or locator_fingerprint(result.record) != locator_fingerprint(record):
        raise AuthorityRefused("the replay version or locator does not match record")
    if not result.passed:
        raise AuthorityRefused(f"the held-out replay did not pass: {result.summary['failures'] or 'no new period read'}")
    return {
        "mapping_id": record.mapping_id,
        "state": "replay_validated",
        "replay": {**result.summary, "authority_mode": "legacy_diagnostic_only"},
        "authority_mode": "legacy_diagnostic_only",
    }


def test_active(record: MappingRecord, env=None, *, verdict=None, strict: bool = True) -> dict:
    from .lifecycle import RISK_TIERS, TieredReplayVerdict, locator_fingerprint

    if (os.environ if env is None else env).get(TEST_FLAG) != "on":
        raise AuthorityRefused(f"test activation needs {TEST_FLAG}=on: {NOT_PROMOTION}")
    if strict and not isinstance(verdict, TieredReplayVerdict):
        raise AuthorityRefused("strict test_active requires a passing TieredReplayVerdict")
    if verdict is not None:
        if not isinstance(verdict, TieredReplayVerdict) or not verdict.passed:
            raise AuthorityRefused("test_active refused: TieredReplayVerdict did not pass")
        if verdict.mapping_id != record.mapping_id or verdict.mapping_version != record.version:
            raise AuthorityRefused("test_active refused: verdict mapping_id or version mismatch")
        if verdict.locator_fingerprint != locator_fingerprint(record):
            raise AuthorityRefused("test_active refused: verdict locator_fingerprint mismatch")
        if RISK_TIERS.get(verdict.required_tier, {}).get("owner_only_test_active"):
            raise AuthorityRefused(f"test_active refused: {verdict.required_tier} requires owner authorization")
    out = {"mapping_id": record.mapping_id, "state": "test_active", "reason": NOT_PROMOTION}
    if verdict is not None:
        out["replay"] = verdict.summary
    return out


def quarantine(record: MappingRecord, reason: str, *, evidence_ids: tuple[str, ...] = ()) -> dict:
    if not reason:
        raise AuthorityRefused("a quarantined mapping states why")
    out = {"mapping_id": record.mapping_id, "state": "quarantine", "reason": reason}
    if evidence_ids:
        out["evidence_ids"] = list(evidence_ids)
    return out


def incompatible(record: MappingRecord, reason: str) -> dict:
    if not reason:
        raise AuthorityRefused("an incompatible mapping states why")
    return {"mapping_id": record.mapping_id, "state": "incompatible", "reason": reason}


def retired(record: MappingRecord, reason: str) -> dict:
    if not reason:
        raise AuthorityRefused("a retired mapping states why")
    return {"mapping_id": record.mapping_id, "state": "retired", "reason": reason}


def active(_record: MappingRecord) -> dict:
    raise AuthorityRefused("a mapping becomes active only by the owner's authorization until the Phase 4 promotion policy "
                           "is approved")


def owner_active(record: MappingRecord, *, owner_decision_id: str) -> dict:
    """Explicit owner-only production activation contract (backend still enforces trusted actor authority)."""
    if not owner_decision_id or not owner_decision_id.strip():
        raise AuthorityRefused("owner activation requires an explicit owner_decision_id")
    return {
        "mapping_id": record.mapping_id,
        "state": "active",
        "authorized_by": "owner",
        "owner_decision_id": owner_decision_id,
    }
