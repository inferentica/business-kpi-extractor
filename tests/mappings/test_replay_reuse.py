"""Held-out replay (mappings/replay.py), the state authority (authority.py) and deterministic reuse (reuse.py), on
SYNTHETIC facts (co_syn): a genuine prior-state cutoff, expectations kept from the planner, no pass on stored values alone,
test activation only under the isolated local test authority, and a later filing read with no model call."""
from datetime import date

import pytest

from kpi_extractor.mappings import authority
from kpi_extractor.mappings.candidates import VerifiedReading, generate
from kpi_extractor.mappings.replay import Expectation, Filing, PriorState, ReplayCase, ReplayRefused, plan_case, replay
from kpi_extractor.mappings.reuse import read_later
from kpi_extractor.registry.view import RegistryView
from tests.mappings.helpers import fact

D25 = Filing("0000000000-26-000001", "10-K", date(2026, 2, 5))     # the candidate's own filing (FY2025)
H26 = Filing("0000000000-27-000001", "10-K", date(2027, 2, 4))     # held out (FY2026)
L27 = Filing("0000000000-28-000001", "10-K", date(2028, 2, 3))     # the later filing (FY2027), after the cutoff
CUTOFF = date(2027, 12, 31)
MEMBER = [("ProductOrServiceAxis", "SubscriptionsMember")]
DEF, BASIS = "def:co_syn:revenue_by_type:subscriptions:1", "basis:co_syn:revenue_by_type:1"


def year(y, value, member=MEMBER, unit="iso4217:USD"):
    return fact("Revenues", value, date(y, 12, 31), date(y, 1, 1), dims=member, unit=unit)


FILINGS = {D25.accession: [year(2025, 500e6), year(2024, 400e6)],
           H26.accession: [year(2026, 610e6), year(2025, 500e6)],
           L27.accession: [year(2027, 720e6), year(2026, 610e6)]}


def opener(filing):
    return FILINGS[filing.accession], None


def candidate():
    row = {"group_key": "revenue_by_type", "kpi_key": "subscriptions", "kpi_label": "Subscriptions", "unit": "currency",
           "currency": "USD", "fiscal_year": "2025", "fiscal_period": "FY", "period_end": "2025-12-31", "value": 500e6}
    reading = VerifiedReading(row, D25.accession, "10-K", "report", facts=FILINGS[D25.accession])
    return generate(reading, company_id="co_syn", metric_key="subs:revenue", definition_ref=DEF, basis_ref=BASIS,
                    prefixes={"Revenues": "us-gaap"}).record


def expectation(target, y, value, **change):
    base = dict(target=target, metric_key="subs:revenue", group_key="revenue_by_type", kpi_key="subscriptions",
                definition_ref=DEF, basis_ref=BASIS, fiscal_year=str(y), fiscal_period="FY", period_end=f"{y}-12-31",
                unit="currency", currency="USD", value=value,
                location={"kind": "xbrl", "concept": "Revenues", "dimensions": {"ProductOrServiceAxis": "SubscriptionsMember"}})
    return Expectation(**{**base, **change})


STATE = PriorState(CUTOFF, (D25, H26), frozenset({("2024", "FY"), ("2025", "FY")}))
CASES = [ReplayCase(H26, "2026", "FY", date(2026, 12, 31)), ReplayCase(H26, "2025", "FY", date(2025, 12, 31))]


def test_a_held_out_replay_with_independent_expectations_passes_and_states_its_cutoff():
    seen = []
    def expectations():
        seen.append("asked")   # only once every case was read
        return [expectation(H26.accession, 2026, 610e6), expectation(H26.accession, 2025, 500e6)]
    result = replay(candidate(), CASES, opener, STATE, derived_from=(D25,), expectations=expectations)
    assert result.passed and seen == ["asked"]
    assert result.summary.items() >= {"heldout": True, "independent_expectations": True, "cases": 2, "passed": 2,
                                   "cutoff": "2027-12-31", "new_periods": 1, "targets": [H26.accession],
                                   "derived_from": [D25.accession]}.items()
    state = authority.replay_validated(candidate(), result, strict=False)
    assert state["state"] == "replay_validated" and state["replay"]["passed"] == state["replay"]["cases"] == 2


def test_the_planner_never_sees_expectations():
    import inspect
    assert list(inspect.signature(plan_case).parameters) == ["record", "case", "opener"]


def test_a_replay_that_is_not_held_out_or_sees_later_information_is_refused():
    record = candidate()
    for cases, why in (([ReplayCase(D25, "2025", "FY", date(2025, 12, 31))], "made from"),
                       ([ReplayCase(L27, "2027", "FY", date(2027, 12, 31))], "after the cutoff")):
        with pytest.raises(ReplayRefused, match=why):
            replay(record, cases, opener, PriorState(CUTOFF, (D25, H26, L27), frozenset()), derived_from=(D25,), expectations=list)
    early = Filing("0000000000-25-000001", "10-K", date(2025, 2, 5))
    with pytest.raises(ReplayRefused, match="before the candidate"):
        replay(record, [ReplayCase(early, "2024", "FY", date(2024, 12, 31))], opener,
               PriorState(CUTOFF, (early, D25), frozenset()), derived_from=(D25,), expectations=list)


def test_stored_values_alone_or_a_wrong_expectation_fail_the_replay():
    record = candidate()
    only_stored = replay(record, CASES[1:], opener, STATE, derived_from=(D25,),
                         expectations=lambda: [expectation(H26.accession, 2025, 500e6)])
    assert not only_stored.passed and only_stored.new_periods == 0
    with pytest.raises(authority.AuthorityRefused):
        authority.replay_validated(record, only_stored, strict=False)
    for change in ({"value": 611e6}, {"definition_ref": "def:other:1"}, {"basis_ref": "basis:other"}, {"currency": "EUR"},
                   {"location": {"kind": "xbrl", "concept": "Revenues", "dimensions": {"ProductOrServiceAxis": "Other"}}}):
        result = replay(record, CASES[:1], opener, STATE, derived_from=(D25,),
                        expectations=lambda change=change: [expectation(H26.accession, 2026, change.get("value", 610e6),
                                                                         **{k: v for k, v in change.items() if k != "value"})])
        assert not result.passed, change
    missing = replay(record, CASES[:1], opener, STATE, derived_from=(D25,), expectations=list)
    assert not missing.passed and "no independent expectation" in missing.summary["failures"][0]


def test_test_activation_is_the_isolated_local_authority_only_and_activation_is_the_owners():
    record = candidate()
    with pytest.raises(authority.AuthorityRefused, match="not production promotion"):
        authority.test_active(record, env={}, strict=False)
    assert authority.test_active(record, env={"QUOTIVA_LOCAL_TEST": "on"}, strict=False)["state"] == "test_active"
    with pytest.raises(authority.AuthorityRefused, match="owner"):
        authority.active(record)
    with pytest.raises(authority.AuthorityRefused):
        authority.incompatible(record, "")


def view_of(record, state="test_active", definitions=()):
    item = {**record.with_state(state).view_item(), "metric_id": "met_s"}
    return RegistryView("co_syn", links=[{"group_key": "revenue_by_type", "kpi_key": "subscriptions", "metric_id": "met_s",
                                          "definition_ref": DEF, "basis_ref": BASIS, "status": "established"}],
                        mappings=[item], definitions=list(definitions)), item


TEMPLATE = {"group_key": "revenue_by_type", "kpi_key": "subscriptions", "kpi_label": "Subscriptions", "unit": "currency",
            "currency": "USD", "metric_key": "subs:revenue"}


def later(view, item, facts=None, y="2027"):
    return read_later(view, item, TEMPLATE, fiscal_year=y, fiscal_period="FY", period_end=date(int(y), 12, 31),
                      accession=L27.accession, facts=FILINGS[L27.accession] if facts is None else facts)


def test_a_test_active_mapping_reads_the_later_filing_with_no_model_call():
    got = later(*view_of(candidate()))
    assert (got.status, got.value, got.model_calls) == ("read", 720e6, 0)
    assert got.row["value"] == 720000000 and got.row["fiscal_year"] == "2027" and got.row["validation_status"] == "verified"


def test_reuse_holds_what_the_mapping_cannot_read_safely():
    record = candidate()
    assert "not active" in later(*view_of(record, state="replay_validated")).reason
    redefined = [{"definition_ref": "def:co_syn:revenue_by_type:subscriptions:2", "metric_id": "met_s",
                  "effective_from": {"fiscal_year": "2027", "fiscal_period": "FY"}}]
    assert "another definition version" in later(*view_of(record, definitions=redefined)).reason
    # The measure changed: the member is now tagged in shares, or no longer there.
    assert later(*view_of(record), facts=[year(2027, 720e6, unit="shares")]).status == "held"
    assert later(*view_of(record), facts=[year(2027, 720e6, member=[("ProductOrServiceAxis", "OtherMember")])]).status == "held"
    assert "zero" in later(*view_of(record), facts=[year(2027, 0)]).reason
