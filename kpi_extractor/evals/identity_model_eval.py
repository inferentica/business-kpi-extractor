"""Isolated live-model evaluation of identity resolution (Phase 3 finalization §13): deterministic-first, then a model's
structured proposal, then the common validator, on a benchmark's exported inputs. Nothing here publishes, reads a
database or touches production; the only network call is the model endpoint in `--live` mode with an explicit key.

    python -m kpi_extractor.evals.identity_model_eval --inputs inputs.json --mode B --dry-run --out dry.json
    QUOTIVA_EVAL_DEEPSEEK_KEY=... python -m kpi_extractor.evals.identity_model_eval --inputs inputs.json --mode B --live \
        --max-calls 150 --max-cny 10 --log calls.jsonl --out run.json          # or --key-file <path>

Modes: A deterministic only; B deterministic first, model where unresolved; C model only. Credentials come only from
`QUOTIVA_EVAL_DEEPSEEK_KEY` or `--key-file` (never logged/printed). Budget reserves worst-case peak CNY before every
attempt (retries included), settles on reported usage (charging reservation on failure/missing usage), and logs every
attempt to JSONL."""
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
from ..identity.assist import scoped_question
from ..identity.proposals import ProposalError, parse_proposal, proposal_context, validate
from ..identity.resolver import DECIDED, ESTABLISHED, Question, Resolution, resolve
from .anonymize import DocumentAnonymizer, assert_no_filename_leaks
from .identity_resolve import holdout_inputs, load_sources, question_of
from .identity_verifier import (VERIFIER_SYSTEM, Ledger, ModelVerifier, apply_validator, finish, replay,  # noqa: F401
                                summarize, verifier_prompt)
from .local_paths import sources_dir

MODES = ("A", "B", "C")
DEFAULT_MODEL = "deepseek-flash"          # DeepSeek V4.1 Flash, the production extractor's model (reference only)
DEFAULT_EFFORT = "high"                   # DeepSeek's reasoning_effort: low, high or max
DEFAULT_ENDPOINT = "https://api.deepseek.com/chat/completions"
PROMPT_VERSION = "identity-proposal-v3"


@dataclasses.dataclass(frozen=True)
class Pricing:
    """CNY per million tokens at the provider's peak list (owner-confirmed 2026-12-05; off-peak is half and never used)."""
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
    max_output_tokens: int = 16000    # the output limit, reasoning and answer together (the provider's max_tokens)
    max_prompt_tokens: int = 6000     # the input limit: a prompt over it is not sent (the case keeps its deterministic result)
    max_consecutive_failures: int = 3  # transport failures in a row stop the run
    verifier_output_tokens: int = 4000  # the verifier's output limit (its own, smaller reservation)
    estimate_margin: float = 1.3       # a prompt is sent only if its estimate times this fits the input limit


class BudgetExceeded(RuntimeError):
    """A limit would be crossed by the next call: the run stops calling (stop condition)."""


class StopRun(BudgetExceeded):
    """Another stop condition: repeated transport failures, or a refused request (bad key, bad request)."""


def estimate_tokens(text: str) -> int:
    """A conservative token estimate for English filing text (about 3.5 characters a token; rounded up)."""
    return -(-len(text) * 2 // 7)


# ----------------------------------------------------------------------------------------------------------------------
# The prompt: the proposal contract, the question's labels and the bounded context. Never a reference label or a figure.

SYSTEM = """You help decide whether a company's reported line continues an earlier line. Read only the passages given.
Answer with one valid RFC-8259 JSON object (escape any internal double quotes as \\") and nothing else:
{"type": one of SAME, RENAMED, BASIS_CHANGE, REDEFINED, SPLIT, MERGED, RECLASSIFIED, NEW, DISCONTINUED, UNCERTAIN,
 "old_definition": "...", "new_definition": "...", "scope_change": "...", "measurement_change": "...", "basis_change": "...",
 "quotations": [{"document": "<document key>", "locator": {<copied passage locator>}, "text": "<exact verbatim words from one passage>",
   "purpose": one of relationship, continuity, old_definition, new_definition, scope, basis, entity, conflict}],
 "explanation": "...", "conflicting_evidence": ["..."], "missing_evidence": ["..."], "open_questions": ["..."]}
Meanings:
- SAME: scope, definition, and reporting/measurement basis explicitly unchanged.
- RENAMED: only the label changed with explicit unchanged scope/composition/results.
- BASIS_CHANGE: accounting, reporting, measurement, or cost-allocation basis changed (e.g., CODM segment profit measure changed such as Operating Income <-> Adjusted EBITDA <-> Net Income, overhead/SBC/expense allocation methodology changed, gross/net or intersegment presentation changed, or accounting standard adoption changed the reported metric).
- REDEFINED: the economic scope or constituent businesses/products included in the segment/line changed (when Subject kind is metric, a segment gaining or losing a business is REDEFINED, NOT RECLASSIFIED).
- RECLASSIFIED: a single entity/business/line moved between reporting groups or presentation hierarchy (e.g., from Segment A to Segment B, or into All Other; typical when Subject kind is entity; NEVER use RECLASSIFIED when Old line lists 2+ lines combined into 1 New line — that is MERGED).
- SPLIT: one predecessor line divided into 2+ distinct successor lines. MERGED: 2+ predecessor lines combined into one successor line (even when the successor keeps one predecessor's name).
- NEW: documented start of a new line (no predecessor). DISCONTINUED: documented end/divestiture/elimination (no successor).
- UNCERTAIN: passages do not establish the relationship for the target Period.
Rules: copy exact verbatim text from a single prose passage (never quote row_label items as definitions) with its document and locator; escape every internal " as \"; prefer the complete dated sentence stating the change for purpose "relationship"; for change types (BASIS_CHANGE, REDEFINED, RECLASSIFIED, SPLIT, MERGED) quote BOTH old_definition (from an old document, naming each constituent predecessor) and new_definition (from a new document, naming each constituent successor); for NEW quote new_definition; for DISCONTINUED quote old_definition; for SAME/RENAMED quote positive continuity; never supply numeric figure keys; matching numbers/labels/tags are no evidence."""


def user_prompt(question: Question, context: list[dict]) -> str:
    period = question.period or {}
    lines = [f"Old line: {' / '.join(question.old.names) or '(none)'}",
             f"New line: {' / '.join(question.new.names) or '(none)'}"]
    if period:
        lines.append(f"Period: {period.get('fiscal_year', '')} {period.get('fiscal_period', '')}".rstrip())
    if question.subject_kind:
        lines.append(f"Subject kind: {question.subject_kind}")
    if question.measure:
        lines.append(f"Measure: {question.measure}")
    lines.append("Passages:")
    for index, item in enumerate(context, start=1):
        row = {"n": index, "document": item["document"], "role": item["role"],
               "locator": item["locator"], "text": item["text"]}
        for k in ("source_role", "reporting_period", "disclosed_at"):
            if item.get(k):
                row[k] = item[k]
        lines.append(json.dumps(row, ensure_ascii=False))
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

KEY_ENV = "QUOTIVA_EVAL_DEEPSEEK_KEY"


def load_key(key_file: Path | None = None) -> str:
    """The API key from the explicit `--key-file`, else from `QUOTIVA_EVAL_DEEPSEEK_KEY`; nothing else is consulted, and
    the key is never printed or written anywhere."""
    if key_file is not None:
        key = Path(key_file).expanduser().read_text(encoding="utf-8").strip()
        source = "the key file"
    else:
        key = os.environ.get(KEY_ENV, "").strip()
        source = KEY_ENV
    if not key:
        raise ValueError(f"no credential: {source} is empty or unset (live runs need {KEY_ENV} or --key-file)")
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
    """Every request: the input limit checked, its maximum cost reserved against the remaining budget, then settled."""

    def __init__(self, transport: Transport | None, limits: Limits, pricing: Pricing, log: Path | None, model: str,
                 effort: str | None, dry_run: bool, ledger: "Ledger | None" = None):
        self.transport, self.limits, self.pricing, self.log_path, self.ledger = transport, limits, pricing, log, ledger
        self.model, self.effort, self.dry_run = model, effort, dry_run
        self.calls, self.retries, self.spent, self.refused_budget, self.failures_in_a_row = 0, 0, 0.0, 0, 0
        self.charged_failures, self.run_id = 0, "run"
        self.tokens = Counter()

    def _log(self, entry: dict) -> None:
        """One line per attempt: request id, tokens, cost and status (never the key, the prompt or the answer)."""
        if self.log_path is not None:
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **entry}) + "\n")

    @property
    def reservation(self) -> float:
        """A request's maximum possible cost: the input limit at the cache-miss price plus the output limit (reasoning
        included) at the output price."""
        return self.pricing.cost(self.limits.max_prompt_tokens, self.limits.max_output_tokens)

    def worst_case(self, prompt_tokens: int) -> float:     # kept for estimates: the reservation bounds every request
        return self.reservation

    def check(self, prompt_tokens: int = 0) -> None:
        """Raises BudgetExceeded when the next request could cross a limit (before the request, never after)."""
        # With a ledger the limits are the experiment's, across every invocation (earlier runs' settled calls and CNY).
        calls, spent = (self.ledger.calls, self.ledger.spent) if self.ledger else (0, 0.0)
        if calls + self.calls + 1 > self.limits.max_calls:
            raise BudgetExceeded(f"max_calls {self.limits.max_calls} reached (retries included, all runs)")
        if spent + self.spent + self.reservation > self.limits.max_cny + 1e-12:
            raise BudgetExceeded(f"max_cny {self.limits.max_cny}: spent {spent + self.spent:.4f}, the next request reserves "
                                 f"{self.reservation:.4f}")

    def settle(self) -> None:
        if self.ledger is not None:
            self.ledger.settle(self.run_id, self.calls, self.spent, self.tokens)

    def _charge_failure(self, entry: dict) -> dict:
        """A request with no reported usage is charged its full reservation."""
        self.spent += self.reservation
        self.charged_failures += 1
        self.settle()
        return {**entry, "cost_cny": round(self.reservation, 6), "charged": "reservation"}

    def ask(self, case_id: str, system: str, user: str, output_limit: int | None = None) -> tuple[str | None, dict]:
        """The model's answer text (None in a dry run, a refusal or after failures) and the call's record; `output_limit`
        gives one call its own output limit and reservation (shared budget)."""
        if output_limit is not None and output_limit != (kept := self.limits).max_output_tokens:
            self.limits = dataclasses.replace(kept, max_output_tokens=output_limit)
            try:
                return self.ask(case_id, system, user)
            finally:
                self.limits = kept
        prompt_tokens = estimate_tokens(system) + estimate_tokens(user)
        record = {"case": case_id, "model": self.model, "effort": self.effort, "prompt_version": PROMPT_VERSION,
                  "estimated_prompt_tokens": prompt_tokens, "reserved_cny": round(self.reservation, 6),
                  "prompt_sha256": hashlib.sha256((system + "\n" + user).encode()).hexdigest()}
        brief = {"case": case_id, "estimated_prompt_tokens": prompt_tokens}
        # The estimate may be low: only a prompt whose estimate, with the margin, fits the input limit is sent, so the
        # reservation (at the input limit) covers it; the actual count is logged beside the estimate.
        if prompt_tokens * self.limits.estimate_margin > self.limits.max_prompt_tokens:
            self._log({**brief, "status": "not_sent_prompt_too_large"})
            return None, {**record, "status": "not_sent_prompt_too_large"}
        if self.dry_run:
            self._log({**brief, "status": "dry_run"})
            return None, {**record, "status": "dry_run"}
        body = request_body(self.model, self.effort, system, user, self.limits)
        for attempt in range(self.limits.max_retries + 1):
            try:
                self.check(prompt_tokens)
            except BudgetExceeded as error:
                self.refused_budget += 1
                self._log({**brief, "attempt": attempt, "status": "budget_stop", "reason": str(error)})
                raise
            self.calls += 1                     # every attempt is a call, retries included
            self.retries += attempt > 0
            began = time.perf_counter()
            try:
                reply = self.transport(body)
            except TransportError as error:
                self.failures_in_a_row += 1
                self._log(self._charge_failure({**brief, "attempt": attempt, "status": "transport_error",
                                                "error": str(error), "seconds": round(time.perf_counter() - began, 2)}))
                if self.failures_in_a_row >= self.limits.max_consecutive_failures:
                    raise StopRun(f"{self.failures_in_a_row} transport failures in a row") from None
                continue
            except RuntimeError as error:      # refused by the provider (4xx): never retried
                self._log(self._charge_failure({**brief, "attempt": attempt, "status": "refused", "error": str(error)}))
                raise StopRun(f"request refused: {error}") from None
            self.failures_in_a_row = 0
            usage = reply.get("usage") or {}
            if not usage:                       # an answer without reported usage is charged as reserved
                entry = self._charge_failure({**brief, "attempt": attempt, "status": "ok_no_usage",
                                              "request_id": reply.get("id")})
                self._log(entry)
                content = ((reply.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                return content, {**record, **entry}
            prompt, completion = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
            hit = int(usage.get("prompt_cache_hit_tokens") or 0)
            reasoning = int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
            cost = self.pricing.cost(prompt, completion, hit)
            self.spent += cost
            self.tokens.update(prompt=prompt, completion=completion, cache_hit=hit, reasoning=reasoning)
            self.settle()
            entry = {**brief, "attempt": attempt, "status": "ok", "request_id": reply.get("id"), "prompt_tokens": prompt,
                     "completion_tokens": completion, "reasoning_tokens": reasoning, "cache_hit_tokens": hit,
                     "cost_cny": round(cost, 6), "seconds": round(time.perf_counter() - began, 2)}
            self._log(entry)
            content = ((reply.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            return content, {**record, **entry}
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
    validator: str = "v1"
    proposal: dict | None = None          # the parsed proposal as recorded (for offline re-validation; never the key)
    report: dict | None = None            # validation v2: what each layer found
    verifier_calls: list = dataclasses.field(default_factory=list)
    registry_request: dict | None = None  # the publication request of a model-accepted decision (identity_boundary)


def strict(resolution: Resolution) -> str:
    return resolution.type if resolution.outcome in (DECIDED, ESTABLISHED) else "UNCERTAIN"


def run_case(case_id: str, question: Question, mode: str, client: Client | None, run_id: str,
             context_limit: int = 7500, validator: str = "v1", verify: bool = False, strict_context: bool = True,
             anonymize: bool = True) -> CaseResult:
    # Runtime/eval parity: scope to cutoff-eligible sources and match strict resolve() when cutoff+period are present.
    use_strict = strict_context and bool(question.cutoff) and bool(question.period or question.temporal or question.effective_period)
    active_q = scoped_question(question, strict=use_strict) if question.cutoff else question
    resolution = resolve(active_q, strict=use_strict)
    result = CaseResult(case_id, strict(resolution), resolution.outcome, final=strict(resolution))
    if mode == "A" or (mode == "B" and result.deterministic != "UNCERTAIN") or client is None:
        return result
    context = proposal_context(active_q, limit=context_limit)
    anon = DocumentAnonymizer(active_q.sources.keys()) if anonymize else None
    max_est = int(client.limits.max_prompt_tokens / client.limits.estimate_margin)
    while len(context) > 1:
        user = user_prompt(active_q, anon.anonymize_context(context) if anon is not None else context)
        if estimate_tokens(SYSTEM) + estimate_tokens(user) <= max_est:
            break
        context = context[:-1]
    else:
        user = user_prompt(active_q, anon.anonymize_context(context) if anon is not None else context)
    if anon is not None:
        assert_no_filename_leaks(user, anon.real_documents)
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
        if anon is not None:
            data = anon.restore_proposal(data)
        data.update({"proposal_id": f"{run_id}:{case_id}", "provenance": "recorded"})
        proposal = parse_proposal(data)
    except (ValueError, TypeError, ProposalError) as error:
        result.parse_error = str(error)[:300]
        return result
    result.proposed, result.proposal = proposal.type, dataclasses.asdict(proposal)
    verifier = ModelVerifier(client, case_id, anonymizer=anon) if verify and client else None
    apply_validator(result, proposal, active_q, validator, verifier, strict_context)
    return finish(result, mode)


def run(inputs: dict, sources: dict, mode: str, client: Client | None, run_id: str, limit=None, validator="v1", verify=False,
        strict_context=True) -> dict:
    results, stopped = [], None
    started = time.perf_counter()
    for case in inputs["cases"][:limit]:
        question = question_of(case, sources)
        if stopped is not None:          # after a budget stop every remaining case keeps its deterministic result
            result = run_case(case["id"], question, "A", None, run_id)
            result.call = {"status": "not_sent_budget_stopped"}
        else:
            try:
                result = run_case(case["id"], question, mode, client, run_id, validator=validator, verify=verify, strict_context=strict_context)
            except BudgetExceeded as error:
                stopped = str(error)
                result = run_case(case["id"], question, "A", None, run_id)
                result.call = {"status": "budget_stop", "reason": stopped}
        results.append(result)
    from .identity_boundary import reconcile_company_entity_kinds
    reconcile_company_entity_kinds(results, inputs)
    summary = summarize(results, mode, client, stopped, time.perf_counter() - started)
    return {"run_id": run_id, "dataset_version": inputs.get("dataset_version"), "summary": summary,
            "predictions": {r.id: r.final for r in results}, "cases": [dataclasses.asdict(r) for r in results]}


def dry_run_estimate(result: dict, pricing: Pricing, limits: Limits, output_tokens: int) -> dict:
    """What a live run of the same cases would cost: every built prompt at the cache-miss price, `output_tokens` per call
    expected (reasoning and answer), and the worst case at the full output allowance with every retry used."""
    prompts = [c["prompt_tokens"] for c in result["cases"] if c["call"].get("status") == "dry_run"]
    calls = len(prompts)
    expected = sum(pricing.cost(p, output_tokens) for p in prompts)
    # The reservation of every request at its limits, every retry used (what the budget check holds back).
    worst = pricing.cost(limits.max_prompt_tokens, limits.max_output_tokens) * calls * (limits.max_retries + 1)
    return {"calls": calls, "prompt_tokens_total": sum(prompts),
            "prompt_tokens_mean": round(sum(prompts) / calls) if calls else 0, "prompt_tokens_max": max(prompts, default=0),
            "expected_output_tokens_per_call": output_tokens, "expected_cny": round(expected, 4),
            "worst_case_cny_all_retries": round(worst, 4), "worst_case_calls": calls * (limits.max_retries + 1)}


def metrics(result: dict, references: dict[str, str], continuous=("SAME", "RENAMED")) -> dict:
    """The owner's measures against independent references (`references`: question id -> type; a subject-aware set is
    keyed `<case id>#<n>`; a non-relationship reference is scored as must-not-continue). Model proposal, validator
    acceptance and the final decision are kept apart; a decision on an UNCERTAIN reference is unsupported (never counted
    as a merge or a split)."""
    out = Counter()
    for case in result["cases"]:
        reference = references.get(case["id"])
        if reference is None:
            continue
        final, proposed = case["final"], case["proposed"]
        out["cases"] += 1
        deterministic = case["deterministic"]
        out["deterministic_decisions"] += deterministic != "UNCERTAIN"
        out["deterministic_exact"] += deterministic != "UNCERTAIN" and deterministic == reference
        if final == "UNCERTAIN":
            out["unresolved"] += 1
        elif reference == "UNCERTAIN":
            out["decided"] += 1
            out["unsupported_accepted"] += 1
        else:
            out["decided"] += 1
            out["exact"] += final == reference
            out["continuity_correct"] += (final in continuous) == (reference in continuous)
            out["false_merges"] += final in continuous and reference not in continuous
            out["false_splits"] += final not in continuous and reference in continuous
        if case["called"]:
            out["model_calls"] += 1
            out["proposals"] += proposed is not None
            out["proposal_exact"] += proposed == reference
            out["proposal_abstained"] += proposed in (None, "UNCERTAIN")
            out["unsupported_proposals"] += reference == "UNCERTAIN" and proposed not in (None, "UNCERTAIN")
            accepted = case["validator_outcome"] == DECIDED
            out["validator_accepted"] += accepted
            out["validator_accepted_correct"] += accepted and case["validator_type"] == reference
            out["validator_rejections"] += (not accepted) and proposed not in (None, "UNCERTAIN")
            out["validator_rejected_wrong_proposal"] += (not accepted) and proposed not in (None, "UNCERTAIN", reference)
            out["validator_rejected_correct_proposal"] += (not accepted) and proposed == reference
            out["additional_correct_by_model"] += case["final_by"] == "model_assisted" and final == reference \
                and deterministic == "UNCERTAIN"
            out["model_false_merges"] += case["final_by"] == "model_assisted" and final in continuous \
                and reference not in continuous and reference != "UNCERTAIN"
    decided = out["decided"]
    out_dict = dict(out)
    rate = lambda a, b: round(a / b, 4) if b else None  # noqa: E731
    out_dict["exact_rate_of_decided"] = rate(out["exact"], decided)
    out_dict["meets_90_percent_exact"] = bool(decided) and out["exact"] / decided >= 0.9
    out_dict["proposal_correctness"] = rate(out["proposal_exact"], out["proposals"])
    out_dict["validator_acceptance_correctness"] = rate(out["validator_accepted_correct"], out["validator_accepted"])
    out_dict["final_decision_correctness"] = out_dict["exact_rate_of_decided"]
    return out_dict


def report(result: dict, references: dict[str, str]) -> dict:
    """The categories exactly as the owner asked, for one run: calls, tokens, cost, additional correctly resolved (B
    over A), exact-type accuracy, unsupported proposals, validator rejections, false merges, false splits, unresolved;
    and model proposal vs validator acceptance vs final decision correctness."""
    m, summary = metrics(result, references), result["summary"]
    return {"calls": summary["model_calls"], "retries": summary["retries"], "tokens": summary["tokens"],
            "cost_cny": summary["spent_cny"],
            "failed_requests_charged_at_reservation": summary.get("failed_requests_charged_at_reservation", 0),
            "additional_correct_b_over_a": m.get("additional_correct_by_model", 0),
            "exact_type_accuracy": {"exact": m.get("exact", 0), "decided": m.get("decided", 0),
                                    "rate": m["exact_rate_of_decided"]},
            "unsupported_proposals": m.get("unsupported_proposals", 0),
            "unsupported_accepted": m.get("unsupported_accepted", 0),
            "validator_rejections": m.get("validator_rejections", 0),
            "false_merges": m.get("false_merges", 0), "false_splits": m.get("false_splits", 0),
            "unresolved": m.get("unresolved", 0), "scored": m.get("cases", 0),
            "model_proposal_correctness": m["proposal_correctness"],
            "validator_acceptance_correctness": m["validator_acceptance_correctness"],
            "final_decision_correctness": m["final_decision_correctness"]}


# ----------------------------------------------------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--inputs", type=Path, required=True, help="exported inputs (no reference labels)")
    parser.add_argument("--sources", type=Path, default=None)
    parser.add_argument("--mode", choices=MODES, default="B")
    run_kind = parser.add_mutually_exclusive_group(required=True)
    run_kind.add_argument("--dry-run", action="store_true", help="build and count prompts; no transport, no key")
    run_kind.add_argument("--live", action="store_true", help=f"call the model (needs {KEY_ENV} or --key-file)")
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--effort", default=DEFAULT_EFFORT, help="reasoning effort (low/high/max) or 'none'")
    parser.add_argument("--max-calls", type=int, default=Limits.max_calls)
    parser.add_argument("--max-cny", type=float, default=Limits.max_cny)
    parser.add_argument("--max-retries", type=int, default=Limits.max_retries)
    parser.add_argument("--max-output-tokens", type=int, default=Limits.max_output_tokens)
    parser.add_argument("--max-prompt-tokens", type=int, default=Limits.max_prompt_tokens)
    parser.add_argument("--expected-output-tokens", type=int, default=2500, help="dry-run estimate per call")
    parser.add_argument("--price", nargs=3, type=float, metavar=("INPUT_MISS", "INPUT_HIT", "OUTPUT"),
                        help="CNY per million tokens (confirm against the provider's current list)")
    parser.add_argument("--limit", type=int, help="first N cases only")
    parser.add_argument("--run-id", default=time.strftime("idm-%Y%m%dT%H%M%S", time.gmtime()))
    parser.add_argument("--log", type=Path, help="JSONL call log (local)")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--references", type=Path, help="question id -> reference type (JSON), to print the report")
    parser.add_argument("--validator", choices=("v1", "v2"), default="v1", help="v2: authenticity, sufficiency, consistency")
    parser.add_argument("--verify", action="store_true", help="v2: the independent verifier (same adapter and budget)")
    parser.add_argument("--verifier-output-tokens", type=int, default=Limits.verifier_output_tokens)
    parser.add_argument("--ledger", type=Path, help="the experiment's cumulative budget file (required with --live)")
    parser.add_argument("--lenient-context", action="store_true", help="diagnostic sets only: unknown context is reported "
                        "but does not block a model decision")
    parser.add_argument("--replay", type=Path, help="re-validate this recorded run's proposals offline (no calls)")
    args = parser.parse_args()

    limits = Limits(args.max_calls, args.max_cny, args.max_retries, args.max_output_tokens, args.max_prompt_tokens,
                    verifier_output_tokens=args.verifier_output_tokens)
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
        try:
            transport = HttpTransport(load_key(args.key_file), args.endpoint)
        except (ValueError, OSError) as error:
            parser.error(str(error))
    elif args.key_file:
        parser.error("a dry run reads no credential")
    if args.verify and args.validator != "v2":
        parser.error("--verify needs --validator v2")
    if args.replay:      # offline: the recorded run's proposals, re-validated (no call)
        result = replay(json.loads(args.replay.read_text(encoding="utf-8")), inputs, sources, args.validator,
                        strict=not args.lenient_context)
        result["report"] = report(result, json.loads(args.references.read_text(encoding="utf-8"))) if args.references else None
        return args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False))
    if args.live and not args.ledger:
        parser.error("a live run needs --ledger: the experiment's ceilings are cumulative across runs")
    client = Client(transport, limits, pricing, args.log, args.model, effort, dry_run=args.dry_run,
                    ledger=Ledger(args.ledger) if args.ledger else None)
    client.run_id = args.run_id
    result = run(inputs, sources, args.mode, client, args.run_id, args.limit, args.validator, args.verify,
                 not args.lenient_context)
    result["frozen"] = {"inputs_sha256": hashlib.sha256(args.inputs.read_bytes()).hexdigest(),
                        "sources_sha256": {k: v.sha256 for k, v in sorted(sources.items())},
                        "ledger_after": {"calls": client.ledger.calls, "spent_cny": round(client.ledger.spent, 6)} if client.ledger else None}
    result["config"] = {"model": args.model, "effort": effort, "endpoint": args.endpoint, "limits": dataclasses.asdict(limits),
                        "pricing_cny_per_million": dataclasses.asdict(pricing), "prompt_version": PROMPT_VERSION,
                        "system_sha256": hashlib.sha256(SYSTEM.encode()).hexdigest(), "validator": args.validator,
                        "verify": args.verify, "strict_context": not args.lenient_context, "verifier_sha256": hashlib.sha256(VERIFIER_SYSTEM.encode()).hexdigest()}
    if args.dry_run:
        result["estimate"] = dry_run_estimate(result, pricing, limits, args.expected_output_tokens)
    if args.references:
        result["report"] = report(result, json.loads(args.references.read_text(encoding="utf-8")))
    args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False))
    print(json.dumps({**result["summary"], **({"estimate": result["estimate"]} if args.dry_run else {})}, indent=2))


if __name__ == "__main__":
    main()
