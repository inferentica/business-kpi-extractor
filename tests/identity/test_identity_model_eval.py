"""The isolated identity model-evaluation adapter, with a fake transport: every reply is SYNTHETIC (no model is called)
and every document is SYNTHETIC. Limits are checked before each call, every attempt is logged, credentials come only
from the named source, a dry run has no transport, and the validator stays the only way a proposal decides."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from kpi_extractor.evals import identity_model_eval as ime
from kpi_extractor.evals.identity_resolve import frozen_reference, score_frozen
from kpi_extractor.identity.resolver import Question
from kpi_extractor.identity.statements import Line
from tests.identity.conftest import synthetic

RENAME = "The Company renamed the segment formerly known as Widgets to Devices."
DEFINITION = "The Widgets segment includes our widget hardware and repair services."
OLD = synthetic("old", DEFINITION)
DECIDES = Question("co_fixture", Line.of("Widgets"), Line.of("Devices"), [],
                   {"old": OLD, "new": synthetic("new", RENAME,
                                                 "The Devices segment includes our widget hardware and repair services.")},
                   ("new",), ("old",))


def same_question() -> Question:
    """The resolver abstains (no issuer statement), while the issuer printed the line's definition word for word in both
    periods: evidence a model can cite and the validator can check."""
    new = synthetic("new", DEFINITION, "Widgets revenue grew.", rows=(("Widgets", "12"),))
    return Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {"old": OLD, "new": new}, ("new",), ("old",))


def answer(type_="SAME", quotations=None, **extra) -> str:
    quotations = quotations if quotations is not None else [
        {"document": "old", "text": DEFINITION, "purpose": "old_definition"},
        {"document": "new", "text": DEFINITION, "purpose": "continuity"}]
    return json.dumps({"type": type_, "quotations": quotations, "explanation": "synthetic", **extra})


def client(transport, tmp_path: Path | None = None, dry_run=False, **limits) -> ime.Client:
    return ime.Client(transport, ime.Limits(**limits), ime.Pricing(), tmp_path / "calls.jsonl" if tmp_path else None,
                      "model-x", "high", dry_run)


def test_mode_a_never_calls_and_mode_b_calls_only_where_the_resolver_did_not_decide(tmp_path):
    transport = ime.FakeTransport(lambda body: ime.fake_reply(answer()))
    decided = ime.run_case("c1", DECIDES, "B", client(transport, tmp_path), "run1")
    assert (decided.deterministic, decided.final, decided.called) == ("RENAMED", "RENAMED", False)
    assert ime.run_case("c2", same_question(), "A", client(transport, tmp_path), "run1").called is False
    assert transport.requests == []


def test_a_validated_model_proposal_decides_and_its_identity_is_the_runs(tmp_path):
    transport = ime.FakeTransport(lambda body: ime.fake_reply(answer(proposal_id="mine", provenance="synthetic")))
    result = ime.run_case("c1", same_question(), "B", client(transport, tmp_path), "run1")
    assert result.deterministic == "UNCERTAIN" and result.called
    assert (result.proposed, result.validator_outcome, result.final, result.final_by) == (
        "SAME", "decided", "SAME", "model_assisted")
    body = transport.requests[0]
    assert body["model"] == "model-x" and body["reasoning_effort"] == "high" and body["thinking"] == {"type": "enabled"}
    user = body["messages"][1]["content"]
    assert "Widgets" in user and '"12"' not in user and " 12" not in user   # the line's name, never its figures (nor any reference)


def test_a_wrong_proposal_is_rejected_by_the_validator_and_reported_apart(tmp_path):
    question = same_question()
    transport = ime.FakeTransport(lambda body: ime.fake_reply(answer("RENAMED", [
        {"document": "new", "text": "Widgets revenue grew.", "purpose": "relationship"}])))
    result = ime.run_case("c1", question, "B", client(transport, tmp_path), "run1")
    assert result.proposed == "RENAMED" and result.validator_outcome == "unresolved" and result.final == "UNCERTAIN"
    references = {"c1": "SAME"}
    scored = ime.metrics({"cases": [vars(result)]}, references)
    assert scored["model_calls"] == 1 and scored["validator_rejected_wrong_proposal"] == 1 and scored["unresolved"] == 1


def test_a_malformed_answer_is_a_refused_proposal_not_a_retry(tmp_path):
    transport = ime.FakeTransport([ime.fake_reply("not json at all")])
    result = ime.run_case("c1", same_question(), "B", client(transport, tmp_path), "run1")
    assert result.parse_error and result.final == "UNCERTAIN" and len(transport.requests) == 1
    transport = ime.FakeTransport([ime.fake_reply(json.dumps({"type": "RENAMED", "values": {"2025": 10}}))])
    result = ime.run_case("c1", same_question(), "B", client(transport, tmp_path), "run1")
    assert "never supplies financial figures" in result.parse_error


def test_transport_failures_retry_within_the_limit_and_every_attempt_is_logged(tmp_path):
    transport = ime.FakeTransport([ime.TransportError("HTTP 503"), ime.fake_reply(answer())])
    c = client(transport, tmp_path, max_retries=1)
    result = ime.run_case("c1", same_question(), "B", c, "run1")
    assert result.final == "SAME" and c.calls == 2 and c.retries == 1
    lines = [json.loads(line) for line in (tmp_path / "calls.jsonl").read_text().splitlines()]
    assert [line["status"] for line in lines] == ["transport_error", "ok"]
    assert lines[1]["prompt_tokens"] == 1000 and lines[1]["cost_cny"] == pytest.approx(ime.Pricing().cost(1000, 500))
    # the failed attempt reported no usage: it is charged its full reservation, the answered one its reported usage
    assert lines[0]["cost_cny"] == pytest.approx(c.reservation) and lines[0]["charged"] == "reservation"
    assert c.spent == pytest.approx(c.reservation + ime.Pricing().cost(1000, 500))
    transport = ime.FakeTransport([ime.TransportError("timeout")] * 2)
    c = client(transport, tmp_path, max_retries=1)
    result = ime.run_case("c2", same_question(), "B", c, "run1")
    assert result.call["status"] == "failed_after_retries" and c.calls == 2 and result.final == "UNCERTAIN"


def test_limits_are_checked_before_each_call_and_stop_the_run(tmp_path):
    transport = ime.FakeTransport(lambda body: ime.fake_reply(answer()))
    c = client(transport, tmp_path, max_calls=1)
    inputs = {"cases": [{"id": "a"}, {"id": "b"}, {"id": "c"}]}
    question = same_question()
    ime_question_of = ime.question_of
    try:
        ime.question_of = lambda case, sources: question
        result = ime.run(inputs, {}, "B", c, "run1")
    finally:
        ime.question_of = ime_question_of
    assert len(transport.requests) == 1 and c.calls == 1
    assert result["summary"]["budget_stop"].startswith("max_calls 1")
    assert [case["call"]["status"] for case in result["cases"]] == ["ok", "budget_stop", "not_sent_budget_stopped"]
    cheap = client(ime.FakeTransport(lambda body: ime.fake_reply(answer())), tmp_path, max_cny=0.01)
    with pytest.raises(ime.BudgetExceeded, match="max_cny"):
        cheap.ask("x", ime.SYSTEM, "short prompt")            # the reservation (input + output limits) exceeds 0.01 yuan
    assert cheap.calls == 0 and cheap.transport.requests == []


def test_the_reservation_is_both_limits_at_peak_prices_and_refuses_at_the_budget_edge(tmp_path):
    limits = dict(max_prompt_tokens=6000, max_output_tokens=6000)
    reservation = (6000 * 2 + 6000 * 8) / 1_000_000          # CNY 2 cache-miss input, CNY 8 output per million
    assert ime.Pricing() == ime.Pricing(2.0, 0.04, 8.0)
    exact = client(ime.FakeTransport([ime.TransportError("timeout")] * 2), tmp_path, max_cny=2 * reservation,
                   max_retries=1, max_consecutive_failures=9, **limits)
    assert exact.reservation == pytest.approx(reservation)
    text, record = exact.ask("x", ime.SYSTEM, "short prompt")  # two failures, each charged its reservation: budget used up
    assert text is None and exact.calls == 2 and exact.spent == pytest.approx(2 * reservation)
    with pytest.raises(ime.BudgetExceeded, match="max_cny"):
        exact.ask("y", ime.SYSTEM, "short prompt")             # nothing left to reserve: refused before sending
    assert exact.calls == 2 and len(exact.transport.requests) == 2
    short = client(ime.FakeTransport([]), tmp_path, max_cny=reservation * 0.999, **limits)
    with pytest.raises(ime.BudgetExceeded):
        short.ask("z", ime.SYSTEM, "short prompt")             # a cent short of one reservation: no request at all
    assert short.transport.requests == []


def test_a_failed_or_refused_request_is_a_call_charged_at_its_full_reservation(tmp_path):
    c = client(ime.FakeTransport([RuntimeError("HTTP 400")]), tmp_path)
    with pytest.raises(ime.StopRun):
        c.ask("x", ime.SYSTEM, "short prompt")
    assert c.calls == 1 and c.spent == pytest.approx(c.reservation) and c.charged_failures == 1
    no_usage = client(ime.FakeTransport([{"id": "r1", "choices": [{"message": {"content": "{}"}}]}]), tmp_path)
    no_usage.ask("y", ime.SYSTEM, "short prompt")
    assert no_usage.spent == pytest.approx(no_usage.reservation)


def test_retries_are_calls_against_the_call_limit(tmp_path):
    c = client(ime.FakeTransport([ime.TransportError("HTTP 503"), ime.TransportError("HTTP 503")]), tmp_path,
               max_calls=2, max_retries=5, max_consecutive_failures=9)
    with pytest.raises(ime.BudgetExceeded, match="max_calls 2"):
        c.ask("x", ime.SYSTEM, "short prompt")                 # two attempts used the limit; the third is refused
    assert c.calls == 2 and c.retries == 1 and len(c.transport.requests) == 2


def test_every_request_carries_its_output_limit(tmp_path):
    transport = ime.FakeTransport(lambda body: ime.fake_reply(answer()))
    c = client(transport, tmp_path, max_output_tokens=1234)
    c.ask("x", ime.SYSTEM, "short prompt")
    assert transport.requests[0]["max_tokens"] == 1234


def test_a_prompt_over_its_limit_is_not_sent(tmp_path):
    transport = ime.FakeTransport(lambda body: ime.fake_reply(answer()))
    c = client(transport, tmp_path, max_prompt_tokens=10)
    text, record = c.ask("x", ime.SYSTEM, "a long prompt " * 50)
    assert text is None and record["status"] == "not_sent_prompt_too_large" and transport.requests == []
    assert c.calls == 0 and c.spent == 0


def test_a_dry_run_builds_and_counts_prompts_with_no_transport(tmp_path):
    c = client(None, tmp_path, dry_run=True)
    result = ime.run_case("c1", same_question(), "B", c, "run1")
    assert result.call["status"] == "dry_run" and result.prompt_tokens > 0 and c.calls == 0
    estimate = ime.dry_run_estimate({"cases": [vars(result)]}, ime.Pricing(), ime.Limits(), 2500)
    assert estimate["calls"] == 1 and estimate["expected_cny"] == pytest.approx(
        ime.Pricing().cost(result.prompt_tokens, 2500), abs=1e-4)
    assert estimate["worst_case_cny_all_retries"] > estimate["expected_cny"]


def test_credentials_come_only_from_the_named_file_or_variable(tmp_path, monkeypatch):
    key = tmp_path / "key.txt"
    key.write_text("sk-synthetic\n")
    monkeypatch.setenv("SOME_OTHER_KEY", "sk-other")
    monkeypatch.delenv("QUOTIVA_EVAL_DEEPSEEK_KEY", raising=False)
    assert ime.load_key(key_file=key) == "sk-synthetic"
    with pytest.raises(ValueError, match="QUOTIVA_EVAL_DEEPSEEK_KEY"):
        ime.load_key()                                         # unset: refused, and no other variable is consulted
    monkeypatch.setenv("QUOTIVA_EVAL_DEEPSEEK_KEY", "sk-env")
    assert ime.load_key() == "sk-env"
    transport = ime.HttpTransport("sk-secret")
    assert "sk-secret" not in repr(transport)
    # the key never reaches the log or the run's output
    c = client(ime.FakeTransport(lambda body: ime.fake_reply(answer())), tmp_path)
    c.ask("x", ime.SYSTEM, "short prompt")
    assert "sk-" not in (tmp_path / "calls.jsonl").read_text()


def test_a_live_run_without_the_credential_is_refused_before_any_request(tmp_path, monkeypatch):
    import subprocess
    import sys
    monkeypatch.delenv("QUOTIVA_EVAL_DEEPSEEK_KEY", raising=False)
    inputs = tmp_path / "inputs.json"
    inputs.write_text(json.dumps({"cases": []}))
    env = {k: v for k, v in __import__("os").environ.items() if k != "QUOTIVA_EVAL_DEEPSEEK_KEY"}
    done = subprocess.run([sys.executable, "-m", "kpi_extractor.evals.identity_model_eval", "--inputs", str(inputs),
                           "--live", "--out", str(tmp_path / "out.json"), "--sources", str(tmp_path)],
                          capture_output=True, text=True, env=env, cwd=Path(ime.__file__).resolve().parents[2])
    assert done.returncode != 0 and "QUOTIVA_EVAL_DEEPSEEK_KEY" in done.stderr and not (tmp_path / "out.json").exists()


def test_the_adapter_has_no_database_control_plane_or_publication_path():
    source = Path(ime.__file__).read_text()
    for forbidden in ("ops.control", "ControlPlane", "supabase", "psycopg", "steps.publish", "registry.requests",
                      "os.environ[", "glob(", "expanduser().glob"):
        assert forbidden not in source


def test_model_only_control_mode_calls_even_where_the_resolver_decided(tmp_path):
    transport = ime.FakeTransport(lambda body: ime.fake_reply(answer("UNCERTAIN", [], open_questions=["?"])))
    result = ime.run_case("c1", DECIDES, "C", client(transport, tmp_path), "run1")
    assert result.called and result.deterministic == "RENAMED" and result.final == "UNCERTAIN"


def test_the_frozen_holdout_scoring_follows_its_method():
    assert frozen_reference("REDEFINED (plus RENAMED: X -> Y)") == "REDEFINED"
    assert frozen_reference("no relationship (two distinct metrics)") == "SEPARATE_NONREL"
    frozen = {"cases": [{"id": "a", "expected": "SAME"}, {"id": "b", "expected": "SPLIT"}, {"id": "c", "expected": "MERGED"},
                        {"id": "d", "expected": "no relationship"}, {"id": "e", "expected": "RENAMED"}]}
    scored = score_frozen(frozen, {"a": "SAME", "b": "REDEFINED", "c": "RENAMED", "d": "UNCERTAIN", "e": "SPLIT"})
    assert scored["outcomes"] == {"CORRECT_TYPE": 1, "CORRECT_CONTINUITY_OTHER_TYPE": 1, "FALSE_MERGE": 1, "ABSTAINED": 1,
                                  "FALSE_SPLIT": 1}


def test_repeated_transport_failures_and_a_refused_request_stop_the_run(tmp_path):
    c = client(ime.FakeTransport([ime.TransportError("timeout")] * 3), tmp_path, max_retries=1, max_consecutive_failures=3)
    ime.run_case("a", same_question(), "B", c, "run1")                 # two failures: the case gives up
    with pytest.raises(ime.StopRun, match="3 transport failures"):
        ime.run_case("b", same_question(), "B", c, "run1")
    c = client(ime.FakeTransport([RuntimeError("HTTP 401")]), tmp_path)
    with pytest.raises(ime.StopRun, match="refused"):
        ime.run_case("c", same_question(), "B", c, "run1")


def test_no_request_carries_the_case_id(tmp_path):
    """Case ids may carry answer words (a holdout builder's naming): they never reach a prompt or a request body."""
    transport = ime.FakeTransport(lambda body: ime.fake_reply(answer()))
    case_id = "H3-WIDGETS-renamed-SAME-answer"
    ime.run_case(case_id, same_question(), "C", client(transport, tmp_path), "run-x")
    sent = json.dumps(transport.requests)
    assert transport.requests and case_id not in sent and "renamed-SAME" not in sent


# Validation v2 in the harness (closure review 2026-12-05): the verifier through the same budget with its own smaller
# reservation, the parsed proposal stored for offline replay, and the replay itself (no call).
FOLDED = "Beginning this quarter, the Gadgets accessories business was folded into Widgets."
NEW_DEF = "The Widgets segment includes our widget hardware, repair services and Gadgets accessories."


def folded_question() -> Question:
    from kpi_extractor.identity.passages import SourceText
    new = synthetic("new", FOLDED, NEW_DEF)
    old = SourceText("old", OLD.raw, OLD.url, disclosed_at="2025-05-01", meta={"company_id": "co_fixture", "role": "old"},
                     reporting_period={"fiscal_year": "2025", "fiscal_period": "Q1"}, fiscal_year_end="1231")
    new = SourceText("new", new.raw, new.url, disclosed_at="2026-05-01", meta={"company_id": "co_fixture", "role": "new"},
                     reporting_period={"fiscal_year": "2026", "fiscal_period": "Q1"}, fiscal_year_end="1231")
    return Question("co_fixture", Line.of("Widgets"), Line.of("Widgets"), [], {"old": old, "new": new}, ("new",), ("old",),
                    measure="revenue", period={"fiscal_year": "2026", "fiscal_period": "Q1"}, subject_kind="metric",
                    cutoff="2026-06-30", fiscal_year_end="1231")


def test_v2_with_the_verifier_shares_the_budget_reserves_less_and_stores_the_proposal(tmp_path):
    proposal = answer("REDEFINED", [{"document": "new", "text": FOLDED, "purpose": "relationship"},
                                    {"document": "old", "text": DEFINITION, "purpose": "old_definition"},
                                    {"document": "new", "text": NEW_DEF, "purpose": "new_definition"}])
    verdict = json.dumps({"holds": "yes", "passage_id": "p0", "span": FOLDED})
    transport = ime.FakeTransport([ime.fake_reply(proposal), ime.fake_reply(verdict)])
    c = client(transport, tmp_path)
    result = ime.run_case("c1", folded_question(), "B", c, "run1", validator="v2", verify=True)
    assert (result.final, result.final_by, result.validator) == ("REDEFINED", "model_assisted", "v2")
    assert c.calls == 2 and len(result.verifier_calls) == 1
    assert [b["max_tokens"] for b in transport.requests] == [c.limits.max_output_tokens, c.limits.verifier_output_tokens]
    verifier_user = transport.requests[1]["messages"][1]["content"]
    assert "REDEFINED" not in verifier_user and "synthetic" not in verifier_user     # nothing of the proposer's answer
    assert result.report["requirements"]["scope_change"] == "verified" and result.proposal["type"] == "REDEFINED"
    # Offline replay of the stored proposal: v2 without a verifier cannot meet the unfamiliar wording; no call is made.
    inputs = {"cases": [{"id": "c1"}]}
    recorded = {"summary": {"mode": "B"}, "cases": [vars(result)]}
    import kpi_extractor.evals.identity_verifier as module
    module_question = module.question_of
    module.question_of = lambda case, sources: folded_question()
    try:
        replayed = ime.replay(recorded, inputs, {}, "v2")
    finally:
        module.question_of = module_question
    row = replayed["cases"][0]
    assert row["final"] == "UNCERTAIN" and row["report"]["requirements"]["scope_change"] == "missing"
    assert len(transport.requests) == 2


# Requirement D (owner 2026-12-06): cumulative ceilings, estimation margin, stored records, recomputed replay summaries.
def test_the_ledger_makes_the_ceilings_cumulative_across_invocations(tmp_path):
    ledger = tmp_path / "ledger.json"
    first = ime.Client(ime.FakeTransport(lambda body: ime.fake_reply(answer())), ime.Limits(max_calls=3), ime.Pricing(), None,
                       "m", "high", False, ledger=ime.Ledger(ledger))
    first.run_id = "r1"
    for i in range(2):
        first.ask(f"c{i}", "s", "u")
    assert json.loads(ledger.read_text())["runs"]["r1"]["calls"] == 2
    second = ime.Client(ime.FakeTransport(lambda body: ime.fake_reply(answer())), ime.Limits(max_calls=3), ime.Pricing(), None,
                        "m", "high", False, ledger=ime.Ledger(ledger))
    second.run_id = "r2"
    second.ask("c3", "s", "u")                     # the third call of the experiment
    with pytest.raises(ime.BudgetExceeded, match="all runs"):
        second.ask("c4", "s", "u")
    spent = ime.Ledger(ledger).spent
    tight = ime.Client(ime.FakeTransport(lambda body: ime.fake_reply(answer())), ime.Limits(max_cny=spent + 0.01), ime.Pricing(),
                       None, "m", "high", False, ledger=ime.Ledger(ledger))
    with pytest.raises(ime.BudgetExceeded, match="max_cny"):
        tight.ask("c5", "s", "u")                  # the earlier runs' CNY count against this one


def test_a_prompt_is_sent_only_with_room_for_estimation_error(tmp_path):
    transport = ime.FakeTransport(lambda body: ime.fake_reply(answer()))
    c = client(transport, tmp_path, max_prompt_tokens=1000)
    text, record = c.ask("c1", "s", "x" * 2800)    # about 800 tokens estimated: 800 * 1.3 > 1000
    assert text is None and record["status"] == "not_sent_prompt_too_large" and transport.requests == []


def test_replay_recomputes_its_summary_and_the_accepted_decision_carries_its_registry_request(tmp_path):
    proposal = answer("REDEFINED", [{"document": "new", "text": FOLDED, "purpose": "relationship"},
                                    {"document": "old", "text": DEFINITION, "purpose": "old_definition"},
                                    {"document": "new", "text": NEW_DEF, "purpose": "new_definition"}])
    transport = ime.FakeTransport([ime.fake_reply(proposal), ime.fake_reply(json.dumps({"holds": "yes", "passage_id": "p0", "span": FOLDED}))])
    result = ime.run_case("c1", folded_question(), "B", client(transport, tmp_path), "run1", validator="v2", verify=True)
    request = result.registry_request
    assert request["relationships"][0]["decided_by"] == "model:run1:c1" and request["source_documents"]
    assert result.report["verifier_answers"][0]["span"] == FOLDED and result.report["context"]["cutoff"] == "checked"
    recorded = {"summary": {"mode": "B", "validator_accepted": 1, "model_decisions": 1, "spent_cny": 9.9}, "cases": [vars(result)]}
    import kpi_extractor.evals.identity_verifier as module
    kept, module.question_of = module.question_of, lambda case, sources: folded_question()
    try:
        replayed = ime.replay(recorded, {"cases": [{"id": "c1"}]}, {}, "v2")
    finally:
        module.question_of = kept
    assert replayed["summary"]["model_decisions"] == 0 and replayed["summary"]["spent_cny"] == 0.0
    assert replayed["summary"]["replay"] is True and replayed["recorded_summary"]["model_decisions"] == 1
    assert replayed["cases"][0]["registry_request"] is None


def test_the_boundary_contract_fixture_is_current():
    from pathlib import Path

    from kpi_extractor.evals.identity_boundary import synthetic_cases
    committed = json.loads((Path(__file__).parents[1] / "fixtures" / "model_assisted" / "requests.json").read_text())
    cases = synthetic_cases()
    assert committed == json.loads(json.dumps({"cases": cases}))
    # Metric-level decision preserves measure, metric, definitions, bases and context; entity-level preserves entities.
    metric_req = cases[0]["request"]
    assert metric_req["metrics"][0]["measure"] == "revenue"
    assert len(metric_req["definitions"]) == 2 and len(metric_req["bases"]) == 2
    assert metric_req["relationships"][0]["context"]["from"]["definition_ref"]
    assert metric_req["relationships"][0]["context"]["to"]["definition_ref"]
    entity_req = cases[1]["request"]
    assert entity_req["relationships"][0]["decision"]["subject"]["kind"] == "entity"
    assert entity_req["relationships"][0]["from_entities"] and entity_req["relationships"][0]["to_entities"]
    assert entity_req["relationships"][0]["from_series"] == [] and entity_req["relationships"][0]["to_series"] == []
