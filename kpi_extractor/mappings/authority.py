"""Mapping state decisions the extractor may send (registry `mapping_states`), and the isolated test authority.

- `replay_validated`: a passing held-out replay (replay.py), its summary recorded with it.
- `test_active`: ONLY in an isolated local test database. Here it needs QUOTIVA_LOCAL_TEST=on in the environment; the
  backend refuses it unless the database sets `quotiva.local_test = on` (no deployed database does). It lets a test read a
  later filing through the mapping; it is NOT production promotion and nothing in production reads it.
- `quarantine`: unconfirmed economic mismatch or ambiguous conflict; requires bound recovery evidence before exit.
- `incompatible`: the mapping no longer fits (a changed definition, basis, unit or layout), with its reason.
- `retired`: discontinued or superseded mapping (preserves all prior observations).
- `active` is never the extractor's: until the Phase 4 promotion policy is approved, only the owner activates a mapping
  (V1 owner Allow / `owner_active`).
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


def replay_validated(record: MappingRecord, result: ReplayResult) -> dict:
    if result.record.mapping_id != record.mapping_id:
        raise AuthorityRefused("the replay is of another mapping")
    if not result.passed:
        raise AuthorityRefused(f"the held-out replay did not pass: {result.summary['failures'] or 'no new period read'}")
    return {"mapping_id": record.mapping_id, "state": "replay_validated", "replay": result.summary}


def test_active(record: MappingRecord, env=None) -> dict:
    if (os.environ if env is None else env).get(TEST_FLAG) != "on":
        raise AuthorityRefused(f"test activation needs {TEST_FLAG}=on: {NOT_PROMOTION}")
    return {"mapping_id": record.mapping_id, "state": "test_active", "reason": NOT_PROMOTION}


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
    """Explicit owner-only production activation contract (never callable by automated extractor actors)."""
    if not owner_decision_id or not owner_decision_id.strip():
        raise AuthorityRefused("owner activation requires an explicit owner_decision_id")
    return {
        "mapping_id": record.mapping_id,
        "state": "active",
        "authorized_by": "owner",
        "owner_decision_id": owner_decision_id,
    }
