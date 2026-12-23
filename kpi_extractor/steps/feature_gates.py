"""Canonical Phase 4 feature gates and truth table (`quotiva-v2-phase4-system-design.md` §3.4 C1).

All Core V2 activation flags default to disabled in production. Invalid combinations are refused explicitly before
any registry write or model-assisted decision runs. This module imports only stdlib so production V1 runs never pull
in registry or mapping code.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

L5_PUBLISH_FLAG = "L5_PUBLISH_ENABLED"
REGISTRY_DEV_FLAG = "QUOTIVA_REGISTRY_DEV_PATH"
DETERMINISTIC_IDENTITY_PUBLISH_FLAG = "QUOTIVA_DETERMINISTIC_IDENTITY_PUBLISH"
IDENTITY_ASSIST_FLAG = "KPI_IDENTITY_ASSIST"
OWNER_REGISTRY_REFRESH_FLAG = "QUOTIVA_OWNER_REGISTRY_REFRESH"
MAPPING_LIFECYCLE_PERSIST_FLAG = "QUOTIVA_MAPPING_LIFECYCLE_PERSIST"
AUTO_PROMOTE_MAPPINGS_FLAG = "QUOTIVA_AUTO_PROMOTE_MAPPINGS"

ALL_FLAGS = (
    L5_PUBLISH_FLAG,
    REGISTRY_DEV_FLAG,
    DETERMINISTIC_IDENTITY_PUBLISH_FLAG,
    IDENTITY_ASSIST_FLAG,
    OWNER_REGISTRY_REFRESH_FLAG,
    MAPPING_LIFECYCLE_PERSIST_FLAG,
    AUTO_PROMOTE_MAPPINGS_FLAG,
)


class FeatureGateError(ValueError):
    """Raised when an invalid or unauthorized feature-gate combination is configured."""


@dataclass(frozen=True)
class CoreFeatureGates:
    l5_publish: bool = False
    registry_dev: bool = False
    deterministic_identity_publish: bool = False
    identity_assist: bool = False
    owner_registry_refresh: bool = False
    mapping_lifecycle_persist: bool = False
    auto_promote_mappings: bool = False
    no_ai: bool = False

    @property
    def registry_flow_enabled(self) -> bool:
        return self.l5_publish and self.registry_dev

    @property
    def mode(self) -> str:
        if not self.l5_publish and not self.registry_dev:
            return "production_v1"
        if self.owner_registry_refresh:
            return "owner_registry_shadow"
        if self.deterministic_identity_publish and self.identity_assist:
            return "deterministic_and_ai_local_eval"
        if self.deterministic_identity_publish:
            return "deterministic_local_eval"
        if self.registry_flow_enabled:
            return "phase4_dev_shadow"
        return "l5_only"


def _flag_on(environment: dict, name: str, *, allow_true: bool = False) -> bool:
    raw = str(environment.get(name, "") or "").strip()
    if allow_true:
        return raw in ("1", "true")
    return raw == "1"


def read_feature_gates(env=None, *, no_ai: bool = False) -> CoreFeatureGates:
    """Parse and validate the canonical Phase 4 feature-gate truth table."""
    environment = os.environ if env is None else env
    gates = CoreFeatureGates(
        l5_publish=_flag_on(environment, L5_PUBLISH_FLAG, allow_true=True),
        registry_dev=_flag_on(environment, REGISTRY_DEV_FLAG),
        deterministic_identity_publish=_flag_on(environment, DETERMINISTIC_IDENTITY_PUBLISH_FLAG),
        identity_assist=_flag_on(environment, IDENTITY_ASSIST_FLAG),
        owner_registry_refresh=_flag_on(environment, OWNER_REGISTRY_REFRESH_FLAG),
        mapping_lifecycle_persist=_flag_on(environment, MAPPING_LIFECYCLE_PERSIST_FLAG),
        auto_promote_mappings=_flag_on(environment, AUTO_PROMOTE_MAPPINGS_FLAG),
        no_ai=no_ai,
    )
    problems: list[str] = []
    if gates.auto_promote_mappings:
        problems.append(
            f"{AUTO_PROMOTE_MAPPINGS_FLAG}=1 is disabled in Phase 4 (OD-2: active mappings remain owner-only)"
        )
    if gates.deterministic_identity_publish and not (gates.l5_publish and gates.registry_dev):
        problems.append(
            f"{DETERMINISTIC_IDENTITY_PUBLISH_FLAG}=1 requires both {L5_PUBLISH_FLAG} and {REGISTRY_DEV_FLAG}=1"
        )
    if gates.identity_assist and not gates.deterministic_identity_publish:
        problems.append(
            f"{IDENTITY_ASSIST_FLAG}=1 requires {DETERMINISTIC_IDENTITY_PUBLISH_FLAG}=1 (AI never bypasses deterministic prerequisites)"
        )
    if gates.owner_registry_refresh and not (gates.l5_publish and gates.registry_dev):
        problems.append(
            f"{OWNER_REGISTRY_REFRESH_FLAG}=1 requires both {L5_PUBLISH_FLAG} and {REGISTRY_DEV_FLAG}=1"
        )
    if gates.mapping_lifecycle_persist and not (gates.l5_publish and gates.registry_dev):
        problems.append(
            f"{MAPPING_LIFECYCLE_PERSIST_FLAG}=1 requires both {L5_PUBLISH_FLAG} and {REGISTRY_DEV_FLAG}=1"
        )
    if gates.identity_assist and gates.owner_registry_refresh:
        problems.append(
            f"{IDENTITY_ASSIST_FLAG}=1 is incompatible with {OWNER_REGISTRY_REFRESH_FLAG}=1 (owner refresh enforces NoAi)"
        )
    if gates.identity_assist and no_ai:
        problems.append(f"{IDENTITY_ASSIST_FLAG}=1 is refused under NoAi")
    if problems:
        raise FeatureGateError("; ".join(problems))
    return gates
