"""Isolated live-model evaluation of identity resolution (Phase 3 finalization §13): deterministic-first, then a model's
structured proposal, then the common validator, on a benchmark's exported inputs. Nothing here publishes, reads a
database or touches the production control plane; the only network call is the model provider's endpoint, made only in
`--live` mode with a credential the caller names.

    python -m kpi_extractor.evals.identity_model_eval --inputs inputs.json --mode B --dry-run --out dry.json
    python -m kpi_extractor.evals.identity_model_eval --inputs inputs.json --mode B --live \
        --key-env QUOTIVA_EVAL_DEEPSEEK_KEY --max-calls 150 --max-cny 10 --log calls.jsonl --out run.json

Modes: A deterministic only; B deterministic first, the model only where it did not decide; C model only (a small
control). A model's answer is a proposal (`identity.proposals`): parsed, then validated against the question's own
documents; it decides nothing the validator does not accept. Model proposal, validator acceptance and final decision are
reported apart.

Credentials: only the file (`--key-file`) or environment variable (`--key-env`) the caller names is read; nothing is
searched for and the key is never written anywhere. Limits (calls, yuan, retries) are checked before every call against
the call's worst-case cost (its prompt at the cache-miss price plus its full output allowance); every attempt, retry and
refusal is a line of the local JSONL log. A dry run builds and counts every prompt and estimates the cost, with no
transport at all. Prices are the configured list (CNY per million tokens) and must be confirmed against the provider's
current list before a live run."""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Callable, Protocol

from ..ai.calls import _strip_fences
from ..identity.proposals import ProposalError, parse_proposal, proposal_context, validate
from ..identity.resolver import DECIDED, ESTABLISHED, Question, Resolution, resolve
from .identity_resolve import holdout_inputs, load_sources, question_of
from .local_paths import sources_dir

MODES = ("A", "B", "C")
DEFAULT_MODEL = "deepseek-flash"          # DeepSeek V4.1 Flash, the production extractor's model (reference only)
DEFAULT_EFFORT = "high"                   # DeepSeek's reasoning_effort: low, high or max
DEFAULT_ENDPOINT = "https://api.deepseek.com/chat/completions"
PROMPT_VERSION = "identity-proposal-v1"


@dataclasses.dataclass(frozen=True)
class Pricing:
    """CNY per million tokens at the provider's peak list (the worst case; off-peak is cheaper)."""
    input_miss: float = 2.0
    input_hit: float = 0.04
    output: float = 8.0

    def cost(self, prompt_tokens: int, completion_tokens: int, cache_hit: int = 0) -> float:
        miss = max(prompt_tokens - cache_hit, 0)
        return (miss * self.input_miss + cache_hit * self.input_hit + completion_tokens * self.output) / 1_000_000


@dataclasses.dataclass(frozen=True)
class Limits:
    max_calls: int = 150              # every attempt counts, retries included
    max_cny: float = 10.0
    max_retries: int = 1              # transport failures only; a malformed answer is a refused proposal, not retried
    max_output_tokens: int = 4000     # reasoning and answer together (the provider's max_tokens)
    max_prompt_tokens: int = 6000     # a prompt over this is not sent (the case stays with its deterministic result)
    max_consecutive_failures: int = 3  # transport failures in a row stop the run


class BudgetExceeded(RuntimeError):
    """A limit would be crossed by the next call: the run stops calling (stop condition)."""


class StopRun(BudgetExceeded):
    """Another stop condition: repeated transport failures, or a refused request (bad key, bad request)."""


def estimate_tokens(text: str) -> int:
    """A conservative token estimate for English filing text (about 3.5 characters a token; rounded up)."""
    return -(-len(text) * 2 // 7)


# ----------------------------------------------------------------------------------------------------------------------
# The prompt: the proposal contract, the question's labels and the bounded context. Never a reference label or a figure.

SYSTEM = """You help decide whether a company's reported line continues an earlier line. You read only the passages given.
Answer with one JSON object and nothing else:
{"type": one of SAME, RENAMED, BASIS_CHANGE, REDEFINED, SPLIT, MERGED, RECLASSIFIED, NEW, DISCONTINUED, UNCERTAIN,
 "old_definition": "...", "new_definition": "...", "scope_change": "...", "measurement_change": "...", "basis_change": "...",
 "quotations": [{"document": "<document key>", "locator": {<the passage's locator, copied>}, "text": "<exact words copied
   from one passage>", "purpose": one of relationship, continuity, old_definition, new_definition, scope, basis, entity,
   conflict}],
 "explanation": "...", "conflicting_evidence": ["..."], "missing_evidence": ["..."], "open_questions": ["..."]}
Meanings: SAME scope, definition and basis unchanged; RENAMED only the label changed; BASIS_CHANGE the reporting or
accounting basis changed; REDEFINED the measured definition or economic scope changed; SPLIT one line became several;
MERGED several became one; RECLASSIFIED reporting membership or presentation hierarchy changed; NEW a documented start;
DISCONTINUED a documented end; UNCERTAIN the passages do not establish it.
Rules: quote text exactly as it appears in a passage (a whole sentence or a contiguous part), with its document and
locator; a relationship quotation must itself state the relationship for these lines; list every passage that points
the other way under conflicting_evidence; never give amounts, values or figures; matching numbers, labels or tags are no
evidence; answer UNCERTAIN when the passages do not say what changed."""


def user_prompt(question: Question, context: list[dict]) -> str:
    period = question.period or {}
    lines = [f"Old line: {' / '.join(question.old.names) or '(none)'}",
             f"New line: {' / '.join(question.new.names) or '(none)'}"]
    if period:
        lines.append(f"Period: {period.get('fiscal_year', '')} {period.get('fiscal_period', '')}".rstrip())
    if question.measure:
        lines.append(f"Measure: {question.measure}")
    lines.append("Passages:")
    for index, item in enumerate(context, start=1):
        lines.append(json.dumps({"n": index, "document": item["document"], "role": item["role"],
                                 "locator": item["locator"], "text": item["text"]}, ensure_ascii=False))
    return "\n".join(lines)


def request_body(model: str, effort: str | None, system: str, user: str, limits: Limits) -> dict:
    body = {"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "max_tokens": limits.max_output_tokens, "response_format": {"type": "json_object"}, "stream": False,
            "thinking": {"type": "enabled"} if effort else {"type": "disabled"}}
    if effort:
        body["reasoning_effort"] = effort
    else:
        body["temperature"] = 0
    return body


# ----------------------------------------------------------------------------------------------------------------------
# Credentials and transport.

def load_key(key_file: Path | None = None, key_env: str | None = None) -> str:
    """The API key from exactly the file or environment variable the caller named; nothing else is consulted."""
    if bool(key_file) == bool(key_env):
        raise ValueError("name exactly one credential source: --key-file or --key-env")
    if key_file is not None:
        key = Path(key_file).expanduser().read_text(encoding="utf-8").strip()
    else:
        key = os.environ.get(key_env or "", "").strip()
    if not key:
        raise ValueError("the named credential source is empty")
    return key


class Transport(Protocol):
    def __call__(self, body: dict) -> dict: ...


class TransportError(RuntimeError):
    """A failed call that may be retried (timeout, connection, 429, 5xx)."""


class HttpTransport:
    """POSTs an OpenAI-compatible chat request to the provider's endpoint; the key stays in this object only."""

    def __init__(self, key: str, endpoint: str = DEFAULT_ENDPOINT, timeout: float = 300):
        self._key, self.endpoint, self.timeout = key, endpoint, timeout

    def __repr__(self) -> str:
        return f"HttpTransport(endpoint={self.endpoint!r}, key=<hidden>)"

    def __call__(self, body: dict) -> dict:
        request = urllib.request.Request(self.endpoint, data=json.dumps(body).encode(), method="POST",
                                         headers={"Content-Type": "application/json",
                                                  "Authorization": f"Bearer {self._key}"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            if error.code == 429 or error.code >= 500:
                raise TransportError(f"HTTP {error.code}") from None
            raise RuntimeError(f"HTTP {error.code}") from None   # 4xx (bad key, bad request): stop, never retried
        except (urllib.error.URLError, TimeoutError) as error:
            raise TransportError(type(error).__name__) from None


class FakeTransport:
    """SYNTHETIC responses for tests: a function of the request body, or a queue of bodies/exceptions."""

    def __init__(self, answer: Callable[[dict], dict | Exception] | list):
        self.answer, self.requests = answer, []

    def __call__(self, body: dict) -> dict:
        self.requests.append(body)
        reply = self.answer(body) if callable(self.answer) else self.answer.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def fake_reply(content: str, prompt_tokens: int = 1000, completion_tokens: int = 500, cache_hit: int = 0) -> dict:
    """A provider-shaped SYNTHETIC reply."""
    return {"choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                      "prompt_cache_hit_tokens": cache_hit, "prompt_cache_miss_tokens": prompt_tokens - cache_hit}}


# ----------------------------------------------------------------------------------------------------------------------
# The budgeted client: limits before every call, a log line for every attempt.

class Client:
    def __init__(self, transport: Transport | None, limits: Limits, pricing: Pricing, log: Path | None, model: str,
                 effort: str | None, dry_run: bool):
        self.transport, self.limits, self.pricing, self.log_path = transport, limits, pricing, log
        self.model, self.effort, self.dry_run = model, effort, dry_run
        self.calls, self.retries, self.spent, self.refused_budget, self.failures_in_a_row = 0, 0, 0.0, 0, 0
        self.tokens = Counter()

    def _log(self, entry: dict) -> None:
        if self.log_path is not None:
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **entry}) + "\n")

    def worst_case(self, prompt_tokens: int) -> float:
        return self.pricing.cost(prompt_tokens, self.limits.max_output_tokens)

    def check(self, prompt_tokens: int) -> None:
        """Raises BudgetExceeded when the next call could cross a limit (checked before the call, never after)."""
        if self.calls + 1 > self.limits.max_calls:
            raise BudgetExceeded(f"max_calls {self.limits.max_calls} reached")
        if self.spent + self.worst_case(prompt_tokens) > self.limits.max_cny:
            raise BudgetExceeded(f"max_cny {self.limits.max_cny}: spent {self.spent:.4f}, next call up to "
                                 f"{self.worst_case(prompt_tokens):.4f}")

    def ask(self, case_id: str, system: str, user: str) -> tuple[str | None, dict]:
        """The model's answer text (None in a dry run or after failures) and the call's record."""
        prompt_tokens = estimate_tokens(system) + estimate_tokens(user)
        record = {"case": case_id, "model": self.model, "effort": self.effort, "prompt_version": PROMPT_VERSION,
                  "estimated_prompt_tokens": prompt_tokens, "worst_case_cny": round(self.worst_case(prompt_tokens), 6),
                  "prompt_sha256": hashlib.sha256((system + "\n" + user).encode()).hexdigest()}
        if prompt_tokens > self.limits.max_prompt_tokens:
            self._log({**record, "status": "not_sent_prompt_too_large"})
            return None, {**record, "status": "not_sent_prompt_too_large"}
        if self.dry_run:
            self._log({**record, "status": "dry_run"})
            return None, {**record, "status": "dry_run"}
        body = request_body(self.model, self.effort, system, user, self.limits)
        for attempt in range(self.limits.max_retries + 1):
            try:
                self.check(prompt_tokens)
            except BudgetExceeded as error:
                self.refused_budget += 1
                self._log({**record, "attempt": attempt, "status": "budget_stop", "reason": str(error)})
                raise
            self.calls += 1
            self.retries += attempt > 0
            began = time.perf_counter()
            try:
                reply = self.transport(body)
            except TransportError as error:
                self.failures_in_a_row += 1
                self._log({**record, "attempt": attempt, "status": "transport_error", "error": str(error),
                           "seconds": round(time.perf_counter() - began, 2)})
                if self.failures_in_a_row >= self.limits.max_consecutive_failures:
                    raise StopRun(f"{self.failures_in_a_row} transport failures in a row") from None
                continue                 # a failed call is billed nothing; it still counts as a call
            except RuntimeError as error:  # refused by the provider (4xx): never retried
                self._log({**record, "attempt": attempt, "status": "refused", "error": str(error)})
                raise StopRun(f"request refused: {error}") from None
            self.failures_in_a_row = 0
            usage = reply.get("usage") or {}
            prompt, completion = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
            hit = int(usage.get("prompt_cache_hit_tokens") or 0)
            reasoning = int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
            cost = self.pricing.cost(prompt, completion, hit)
            self.spent += cost
            self.tokens.update(prompt=prompt, completion=completion, cache_hit=hit, reasoning=reasoning)
            entry = {**record, "attempt": attempt, "status": "ok", "prompt_tokens": prompt, "completion_tokens": completion,
                     "reasoning_tokens": reasoning, "cache_hit_tokens": hit, "cost_cny": round(cost, 6),
                     "seconds": round(time.perf_counter() - began, 2)}
            self._log(entry)
            content = ((reply.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            return content, entry
        return None, {**record, "status": "failed_after_retries"}


# ----------------------------------------------------------------------------------------------------------------------
# One case: deterministic first, then (mode B/C) the model's proposal and the validator.

@dataclasses.dataclass
class CaseResult:
    id: str
    deterministic: str            # the resolver's strict type (UNCERTAIN unless decided/established)
    deterministic_outcome: str
    called: bool = False
    call: dict = dataclasses.field(default_factory=dict)
    proposed: str | None = None   # the model's proposed type (parsed), or None
    parse_error: str | None = None
    validator_outcome: str | None = None
    validator_type: str | None = None
    refused: list[str] = dataclasses.field(default_factory=list)
    final: str = "UNCERTAIN"
    final_by: str = "deterministic"
    context_items: int = 0
    prompt_tokens: int = 0


def strict(resolution: Resolution) -> str:
    return resolution.type if resolution.outcome in (DECIDED, ESTABLISHED) else "UNCERTAIN"


def run_case(case_id: str, question: Question, mode: str, client: Client | None, run_id: str,
             context_limit: int = 6000) -> CaseResult:
    resolution = resolve(question)
    result = CaseResult(case_id, strict(resolution), resolution.outcome, final=strict(resolution))
    if mode == "A" or (mode == "B" and result.deterministic != "UNCERTAIN") or client is None:
        return result
    context = proposal_context(question, limit=context_limit)
    user = user_prompt(question, context)
    result.context_items, result.prompt_tokens = len(context), estimate_tokens(SYSTEM) + estimate_tokens(user)
    if not context:                 # nothing names either line: a model has nothing to read (no call)
        result.call = {"status": "not_sent_no_context"}
        return result
    content, result.call = client.ask(case_id, SYSTEM, user)
    result.called = result.call.get("status") == "ok"
    if content is None:
        return result
    try:
        data = json.loads(_strip_fences(content))
        if not isinstance(data, dict):
            raise ProposalError("a proposal is a JSON object")
        # Identity and provenance are ours, never the model's: a live answer is recorded under this run's id.
        data.update({"proposal_id": f"{run_id}:{case_id}", "provenance": "recorded"})
        proposal = parse_proposal(data)
    except (ValueError, ProposalError) as error:
        result.parse_error = str(error)[:300]
        return result
    result.proposed = proposal.type
    validated, refused = validate(proposal, question)
    result.validator_outcome, result.validator_type, result.refused = validated.outcome, validated.type, refused
    if validated.outcome == DECIDED:
        result.final, result.final_by = validated.type, "model_assisted"
    elif mode == "C":
        result.final, result.final_by = "UNCERTAIN", "model_assisted"
    return result


def run(inputs: dict, sources: dict, mode: str, client: Client | None, run_id: str, limit: int | None = None) -> dict:
    results, stopped = [], None
    started = time.perf_counter()
    for case in inputs["cases"][:limit]:
        question = question_of(case, sources)
        if stopped is not None:          # after a budget stop every remaining case keeps its deterministic result
            result = run_case(case["id"], question, "A", None, run_id)
            result.call = {"status": "not_sent_budget_stopped"}
        else:
            try:
                result = run_case(case["id"], question, mode, client, run_id)
            except BudgetExceeded as error:
                stopped = str(error)
                result = run_case(case["id"], question, "A", None, run_id)
                result.call = {"status": "budget_stop", "reason": stopped}
        results.append(result)
    summary = {"mode": mode, "cases": len(results), "deterministic_decisions": sum(r.deterministic != "UNCERTAIN" for r in results),
               "model_calls": client.calls if client else 0, "retries": client.retries if client else 0,
               "prompts_built": sum(bool(r.prompt_tokens) for r in results),
               "estimated_prompt_tokens": sum(r.prompt_tokens for r in results),
               "proposals_parsed": sum(r.proposed is not None for r in results),
               "validator_accepted": sum(r.validator_outcome == DECIDED for r in results),
               "model_decisions": sum(r.final_by == "model_assisted" and r.final != "UNCERTAIN" for r in results),
               "final_decisions": sum(r.final != "UNCERTAIN" for r in results),
               "spent_cny": round(client.spent, 6) if client else 0.0, "tokens": dict(client.tokens) if client else {},
               "budget_stop": stopped, "runtime_seconds": round(time.perf_counter() - started, 2)}
    return {"run_id": run_id, "dataset_version": inputs.get("dataset_version"), "summary": summary,
            "predictions": {r.id: r.final for r in results}, "cases": [dataclasses.asdict(r) for r in results]}


def dry_run_estimate(result: dict, pricing: Pricing, limits: Limits, output_tokens: int) -> dict:
    """What a live run of the same cases would cost: every built prompt at the cache-miss price, `output_tokens` per call
    expected (reasoning and answer), and the worst case at the full output allowance with every retry used."""
    prompts = [c["prompt_tokens"] for c in result["cases"] if c["call"].get("status") == "dry_run"]
    calls = len(prompts)
    expected = sum(pricing.cost(p, output_tokens) for p in prompts)
    worst = sum(pricing.cost(p, limits.max_output_tokens) for p in prompts) * (limits.max_retries + 1)
    return {"calls": calls, "prompt_tokens_total": sum(prompts),
            "prompt_tokens_mean": round(sum(prompts) / calls) if calls else 0, "prompt_tokens_max": max(prompts, default=0),
            "expected_output_tokens_per_call": output_tokens, "expected_cny": round(expected, 4),
            "worst_case_cny_all_retries": round(worst, 4), "worst_case_calls": calls * (limits.max_retries + 1)}


def metrics(result: dict, references: dict[str, str], continuous=("SAME", "RENAMED")) -> dict:
    """§13.4 metrics against independent reference types (`references`: case id -> type; a non-relationship reference
    is scored as must-not-continue). Model proposal, validator acceptance and the final decision are kept apart."""
    out = Counter()
    for case in result["cases"]:
        reference = references.get(case["id"])
        if reference is None:
            continue
        final, proposed = case["final"], case["proposed"]
        out["cases"] += 1
        out["deterministic_decisions"] += case["deterministic"] != "UNCERTAIN"
        if final == "UNCERTAIN":
            out["unresolved"] += 1
        else:
            out["decided"] += 1
            out["exact"] += final == reference
            same_side = (final in continuous) == (reference in continuous)
            out["continuity_correct"] += same_side
            out["false_merges"] += final in continuous and reference not in continuous
            out["false_splits"] += final not in continuous and reference in continuous
        if case["called"]:
            out["model_calls"] += 1
            out["proposal_exact"] += proposed == reference
            out["proposal_abstained"] += proposed in (None, "UNCERTAIN")
            accepted = case["validator_outcome"] == DECIDED
            out["validator_accepted"] += accepted
            out["validator_accepted_correct"] += accepted and case["validator_type"] == reference
            out["validator_rejected_wrong_proposal"] += (not accepted) and proposed not in (None, "UNCERTAIN", reference)
            out["validator_rejected_correct_proposal"] += (not accepted) and proposed == reference
            out["additional_correct_by_model"] += case["final_by"] == "model_assisted" and final == reference \
                and case["deterministic"] == "UNCERTAIN"
    decided = out["decided"]
    out_dict = dict(out)
    out_dict["exact_rate_of_decided"] = round(out["exact"] / decided, 4) if decided else None
    out_dict["meets_90_percent_exact"] = bool(decided) and out["exact"] / decided >= 0.9
    return out_dict


# ----------------------------------------------------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--inputs", type=Path, required=True, help="exported inputs (no reference labels)")
    parser.add_argument("--sources", type=Path, default=None)
    parser.add_argument("--mode", choices=MODES, default="B")
    run_kind = parser.add_mutually_exclusive_group(required=True)
    run_kind.add_argument("--dry-run", action="store_true", help="build and count prompts; no transport, no key")
    run_kind.add_argument("--live", action="store_true", help="call the model (needs --key-file or --key-env)")
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--key-env", help="the name of the environment variable holding the key")
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--effort", default=DEFAULT_EFFORT, help="reasoning effort (low/high/max) or 'none'")
    parser.add_argument("--max-calls", type=int, default=Limits.max_calls)
    parser.add_argument("--max-cny", type=float, default=Limits.max_cny)
    parser.add_argument("--max-retries", type=int, default=Limits.max_retries)
    parser.add_argument("--max-output-tokens", type=int, default=Limits.max_output_tokens)
    parser.add_argument("--expected-output-tokens", type=int, default=2500, help="dry-run estimate per call")
    parser.add_argument("--price", nargs=3, type=float, metavar=("INPUT_MISS", "INPUT_HIT", "OUTPUT"),
                        help="CNY per million tokens (confirm against the provider's current list)")
    parser.add_argument("--limit", type=int, help="first N cases only")
    parser.add_argument("--run-id", default=time.strftime("idm-%Y%m%dT%H%M%S", time.gmtime()))
    parser.add_argument("--log", type=Path, help="JSONL call log (local)")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    limits = Limits(args.max_calls, args.max_cny, args.max_retries, args.max_output_tokens)
    pricing = Pricing(*args.price) if args.price else Pricing()
    effort = None if args.effort == "none" else args.effort
    inputs = json.loads(args.inputs.read_text(encoding="utf-8"))
    root = args.sources or sources_dir()
    if "sources" not in inputs:
        inputs, sources, _ = holdout_inputs(inputs["cases"], root)
    else:
        sources, _, _ = load_sources(inputs, root)
    transport = None
    if args.live:
        transport = HttpTransport(load_key(args.key_file, args.key_env), args.endpoint)
    elif args.key_file or args.key_env:
        parser.error("a dry run reads no credential")
    client = Client(transport, limits, pricing, args.log, args.model, effort, dry_run=args.dry_run)
    result = run(inputs, sources, args.mode, client, args.run_id, args.limit)
    result["config"] = {"model": args.model, "effort": effort, "endpoint": args.endpoint, "limits": dataclasses.asdict(limits),
                        "pricing_cny_per_million": dataclasses.asdict(pricing), "prompt_version": PROMPT_VERSION,
                        "system_sha256": hashlib.sha256(SYSTEM.encode()).hexdigest()}
    if args.dry_run:
        result["estimate"] = dry_run_estimate(result, pricing, limits, args.expected_output_tokens)
    args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False))
    print(json.dumps({**result["summary"], **({"estimate": result["estimate"]} if args.dry_run else {})}, indent=2))


if __name__ == "__main__":
    main()
