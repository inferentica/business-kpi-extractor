"""Scenario E, Phase 3 portion (tests/scenario_e/generate.py): the committed fixtures are exactly what the extractor's code
builds from the real filings, each step having seen only what was available to it; the backend replays them on a real
database (quotiva-co/quotiva supabase/tests/database/l5/scenario_e_test.ts, fixtures copied to contracts/scenario-e/).
Without the cached filings ($QUOTIVA_SOURCES) the build is skipped and the committed fixtures are still checked."""
import json
import os

import pytest

from kpi_extractor.evals.local_paths import sources_dir
from kpi_extractor.mappings.fingerprint import mapping_id_of, owner_mapping_ref
from tests.scenario_e import generate as g

NAMES = ("manual_onboarding", "candidate", "replay", "test_active", "automated_fy2025", "held")


def committed():
    return {name: json.loads((g.OUT / f"{name}.json").read_text()) for name in NAMES}


def _available():
    root = sources_dir()
    return root is not None and all((root / path).exists() for path, *_ in g.DOCS.values())


@pytest.mark.skipif(not _available(), reason="the Scenario E filings are not cached ($QUOTIVA_SOURCES)")
def test_the_fixtures_are_what_the_extractor_builds_from_the_filings():
    built = g.build(sources_dir())
    if os.environ.get("UPDATE_SCENARIO_E"):
        g.write(built)
    for name in NAMES:
        assert json.loads(json.dumps(built[name], sort_keys=True, ensure_ascii=False)) == committed()[name], name


def test_each_step_sees_only_what_was_available_then():
    manual = g.Sources(g.Path("/nonexistent"), {"D22", "R23", "D23"})
    for later in ("H24", "L25"):
        with pytest.raises(PermissionError, match="genuine cutoff"):
            manual.raw(later)


def test_the_committed_scenario_holds_together():
    fx = committed()
    onboarding, candidate = fx["manual_onboarding"], fx["candidate"]
    # One metric, one entity; both series link to it; the rename is the owner's with the issuer's footnote quoted.
    assert [m["metric_key"] for m in onboarding["metrics"]] == [g.METRIC]
    assert {l["kpi_key"] for l in onboarding["series_links"]} == {g.OLD, g.NEW}
    assert {l["metric_key"] for l in onboarding["series_links"]} == {g.METRIC}
    (renamed,) = onboarding["relationships"]
    assert renamed["type"] == "RENAMED" and renamed["decided_by"].startswith("owner")
    assert any(q["quote"] == "(1) Formerly “Google other.”" and q["completeness"] == "reproducible" for q in onboarding["decision_evidence"])
    # The V1 owner line's Phase 2 fingerprint is kept on its registry mapping.
    (old,) = onboarding["source_mappings"]
    assert old["owner_mapping_ref"] == owner_mapping_ref(1, f"{g.GROUP}.{g.OLD}", g.OLD_LINE)
    assert mapping_id_of(old) == onboarding["expected"]["old_mapping_id"]
    # The candidate is the successor series' own, generated from the verified FY2023 reading, never from H24 or L25.
    section = candidate["request"]["source_mappings"][0]
    assert (section["kpi_key"], section["metric_key"], section["definition_ref"]) == (g.NEW, g.METRIC, g.DEF_NEW)
    assert candidate["context"]["from"]["accession"] == g.DOCS["D23"][1]
    assert mapping_id_of(section) == candidate["mapping_id"]
    # Held-out replay: H24 only, two cases, one a new period, all passed, cutoff before L25.
    summary = fx["replay"]["request"]["mapping_states"][0]["replay"]
    assert (summary["cases"], summary["passed"], summary["new_periods"], summary["cutoff"]) == (2, 2, 1, "2025-12-31")
    assert summary["targets"] == [g.DOCS["H24"][1]] and summary["derived_from"] == [g.DOCS["D23"][1]]
    assert fx["test_active"]["request"]["mapping_states"][0]["state"] == "test_active"
    assert "not production promotion" in fx["test_active"]["note"]
    # The later filing: read through the test-active mapping with no model call; one observation, the same series.
    automated = fx["automated_fy2025"]
    assert automated["model_calls"] == 0 and "ai" not in automated["control_calls"]
    (observation,) = automated["request"]["observations"]
    assert (observation["kpi_key"], observation["fiscal_year"], observation["value"]) == (g.NEW, "2025", "48030000000")
    assert automated["request"]["actor"]["kind"] == "extractor"
    # Held: the old member mapping, a changed unit, a changed definition.
    held = fx["held"]
    assert "outside the mapping's effective periods" in held["old_owner_mapping_fy2025"]
    assert not held["old_owner_mapping_over_h24"]["passed"]
    assert "no currency" in held["unit_changed_fy2025"]
    assert "another definition version" in held["definition_changed_fy2026"]
