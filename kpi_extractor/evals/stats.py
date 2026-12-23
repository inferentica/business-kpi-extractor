"""Exact binomial and issuer-cluster-aware statistical reporting (pure Python stdlib, zero scipy).

Implements the statistical procedures required by:
- `quotiva-v2-phase4-acceptance-matrix.md` §2.3 & §2.5 (exact two-sided Clopper-Pearson 95% CIs,
  one-sided 95% upper confidence bounds, issuer-level error counts & UCBs, explicit non-cluster-adjusted labeling).
- `quotiva-v2-fdt-consumer-audit-and-implementation-plan.md` §5.2 (deterministic seeded issuer-cluster
  bootstrap 95% CIs with both equal-issuer and capped-metric weighting, paired sign-flip randomization p-values).
"""
from __future__ import annotations

import math
import random
from collections import defaultdict
from typing import Iterable, Mapping, Sequence

UNADJUSTED_SUBJECT_LEVEL = "unadjusted_subject_level"
ISSUER_CLUSTER_LEVEL = "issuer_cluster_level"


def _log_binom_pmf(i: int, n: int, p: float) -> float:
    if p <= 0.0:
        return 0.0 if i == 0 else -math.inf
    if p >= 1.0:
        return 0.0 if i == n else -math.inf
    log_comb = math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1)
    return log_comb + i * math.log(p) + (n - i) * math.log1p(-p)


def _binom_cdf(k: int, n: int, p: float) -> float:
    """Exact binomial CDF P(X <= k | n, p) computed in log-space to avoid overflow/underflow."""
    if k < 0:
        return 0.0
    if k >= n:
        return 1.0
    if p <= 0.0:
        return 1.0
    if p >= 1.0:
        return 0.0
    log_terms = [_log_binom_pmf(i, n, p) for i in range(k + 1)]
    max_log = max(log_terms)
    if max_log == -math.inf:
        return 0.0
    total = math.exp(max_log) * sum(math.exp(t - max_log) for t in log_terms)
    return min(max(total, 0.0), 1.0)


def _bisect_decreasing(fn, target: float, lo: float = 0.0, hi: float = 1.0, iterations: int = 72) -> float:
    """Invert a monotonically decreasing function fn(p) == target on [lo, hi] via bisection."""
    for _ in range(iterations):
        mid = 0.5 * (lo + hi)
        if mid == lo or mid == hi:
            break
        if fn(mid) > target:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def clopper_pearson_ci(
    k: int,
    n: int,
    confidence: float = 0.95,
    *,
    cluster_level: str = UNADJUSTED_SUBJECT_LEVEL,
) -> dict:
    """Exact Clopper-Pearson two-sided CI and one-sided upper confidence bound (UCB).

    Uses the exact binomial CDF / beta quantile relation (no normal approximation, no scipy):
    - Two-sided lower: 0 if k == 0 else root of P(X >= k | n, p) = alpha / 2 (i.e. CDF(k-1) = 1 - alpha/2).
    - Two-sided upper: 1 if k == n else root of P(X <= k | n, p) = alpha / 2.
    - One-sided UCB:   1 if k == n else root of P(X <= k | n, p) = alpha.

    Always sets `cluster_adjusted=False` because ordinary binomial intervals assume independent trials;
    `cluster_level` explicitly records whether trials are unadjusted subjects or collapsed issuer clusters.
    """
    if not (0.0 < confidence < 1.0):
        raise ValueError(f"confidence must be in (0, 1), got {confidence!r}")
    if isinstance(k, bool) or isinstance(n, bool) or not isinstance(k, int) or not isinstance(n, int):
        raise ValueError("k and n must be integers")
    if n < 0 or k < 0 or k > n:
        raise ValueError(f"expected 0 <= k <= n, got k={k}, n={n}")
    if n == 0:
        return {
            "numerator": 0,
            "denominator": 0,
            "rate": None,
            "confidence": confidence,
            "lower": None,
            "upper": None,
            "ucb_one_sided": None,
            "cluster_adjusted": False,
            "cluster_level": cluster_level,
        }

    alpha = 1.0 - confidence
    if k == 0:
        lower = 0.0
    elif k == n:
        lower = (alpha / 2.0) ** (1.0 / n)
    else:
        lower = _bisect_decreasing(lambda p: _binom_cdf(k - 1, n, p), 1.0 - alpha / 2.0)

    if k == n:
        upper = 1.0
        ucb_one_sided = 1.0
    elif k == 0:
        upper = 1.0 - (alpha / 2.0) ** (1.0 / n)
        ucb_one_sided = 1.0 - alpha ** (1.0 / n)
    else:
        upper = _bisect_decreasing(lambda p: _binom_cdf(k, n, p), alpha / 2.0)
        ucb_one_sided = _bisect_decreasing(lambda p: _binom_cdf(k, n, p), alpha)

    return {
        "numerator": k,
        "denominator": n,
        "rate": k / n,
        "confidence": confidence,
        "lower": lower,
        "upper": upper,
        "ucb_one_sided": ucb_one_sided,
        "cluster_adjusted": False,
        "cluster_level": cluster_level,
    }


def issuer_cluster_summary(
    items: Sequence[Mapping],
    *,
    error_key: str,
    issuer_key: str = "company_id",
    confidence: float = 0.95,
) -> dict:
    """Collapse item-level error flags to issuer clusters and report both issuer- and subject-level CIs."""
    by_issuer: dict[str, list[bool]] = defaultdict(list)
    for idx, item in enumerate(items):
        issuer = item.get(issuer_key)
        if not issuer or not str(issuer).strip():
            raise ValueError(f"item at index {idx} is missing required issuer key {issuer_key!r}")
        by_issuer[str(issuer)].append(bool(item.get(error_key)))

    sorted_issuers = sorted(by_issuer.keys())
    issuers_with_error_ids = [iss for iss in sorted_issuers if any(by_issuer[iss])]
    item_errors = sum(sum(by_issuer[iss]) for iss in sorted_issuers)
    total_items = sum(len(by_issuer[iss]) for iss in sorted_issuers)

    issuer_ci = clopper_pearson_ci(
        len(issuers_with_error_ids),
        len(sorted_issuers),
        confidence=confidence,
        cluster_level=ISSUER_CLUSTER_LEVEL,
    )
    subject_ci = clopper_pearson_ci(
        item_errors,
        total_items,
        confidence=confidence,
        cluster_level=UNADJUSTED_SUBJECT_LEVEL,
    )
    return {
        "error_key": error_key,
        "issuer_key": issuer_key,
        "n_issuers": len(sorted_issuers),
        "issuers_with_error": len(issuers_with_error_ids),
        "issuers_with_error_ids": issuers_with_error_ids,
        "total_items": total_items,
        "item_errors": item_errors,
        "issuer_level_ci": issuer_ci,
        "subject_level_ci": subject_ci,
    }


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    """Linear-interpolation quantile matching NumPy's default method for sorted non-empty input."""
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = q * (len(sorted_vals) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo]) * (1.0 - frac) + float(sorted_vals[hi]) * frac


def cluster_bootstrap_ci(
    issuer_values: Mapping[str, Sequence[float]],
    *,
    n_resamples: int = 10_000,
    confidence: float = 0.95,
    seed: int = 42,
    cap_per_issuer: int | None = None,
) -> dict:
    """Deterministic seeded issuer-cluster bootstrap CIs with equal-issuer and capped-metric weighting.

    Resamples independent issuers with replacement (preserving within-issuer correlation structure):
    - `equal_issuer_weighted`: every sampled issuer contributes weight 1 with its within-issuer mean.
    - `capped_metric_weighted`: every sampled issuer contributes weight `min(len(values), cap_per_issuer)`
      (or `len(values)` if `cap_per_issuer is None`) with its within-issuer mean.
    """
    if not (0.0 < confidence < 1.0):
        raise ValueError(f"confidence must be in (0, 1), got {confidence!r}")
    if n_resamples < 1:
        raise ValueError(f"n_resamples must be >= 1, got {n_resamples!r}")
    if cap_per_issuer is not None and cap_per_issuer < 1:
        raise ValueError(f"cap_per_issuer must be >= 1 when specified, got {cap_per_issuer!r}")

    issuers = sorted(iss for iss, vals in issuer_values.items() if vals)
    n_issuers = len(issuers)
    if n_issuers == 0:
        empty = {"point": None, "lower": None, "upper": None}
        return {
            "n_issuers": 0,
            "n_items": 0,
            "n_resamples": n_resamples,
            "confidence": confidence,
            "seed": seed,
            "cap_per_issuer": cap_per_issuer,
            "cluster_adjusted": True,
            "cluster_level": ISSUER_CLUSTER_LEVEL,
            "equal_issuer_weighted": dict(empty),
            "capped_metric_weighted": dict(empty),
        }

    means: list[float] = []
    weights: list[int] = []
    n_items = 0
    for iss in issuers:
        vals = [float(v) for v in issuer_values[iss]]
        n_items += len(vals)
        means.append(sum(vals) / len(vals))
        weights.append(min(len(vals), cap_per_issuer) if cap_per_issuer is not None else len(vals))

    point_equal = sum(means) / n_issuers
    total_weight = sum(weights)
    point_weighted = sum(m * w for m, w in zip(means, weights)) / total_weight

    rng = random.Random(seed)
    eq_samples: list[float] = []
    wt_samples: list[float] = []
    for _ in range(n_resamples):
        idxs = rng.choices(range(n_issuers), k=n_issuers)
        eq_sum = 0.0
        wt_num = 0.0
        wt_den = 0
        for i in idxs:
            m = means[i]
            w = weights[i]
            eq_sum += m
            wt_num += m * w
            wt_den += w
        eq_samples.append(eq_sum / n_issuers)
        wt_samples.append(wt_num / wt_den)

    eq_samples.sort()
    wt_samples.sort()
    alpha = 1.0 - confidence
    lo_q, hi_q = alpha / 2.0, 1.0 - alpha / 2.0

    return {
        "n_issuers": n_issuers,
        "n_items": n_items,
        "n_resamples": n_resamples,
        "confidence": confidence,
        "seed": seed,
        "cap_per_issuer": cap_per_issuer,
        "cluster_adjusted": True,
        "cluster_level": ISSUER_CLUSTER_LEVEL,
        "equal_issuer_weighted": {
            "point": point_equal,
            "lower": _percentile(eq_samples, lo_q),
            "upper": _percentile(eq_samples, hi_q),
        },
        "capped_metric_weighted": {
            "point": point_weighted,
            "lower": _percentile(wt_samples, lo_q),
            "upper": _percentile(wt_samples, hi_q),
        },
    }


def paired_sign_flip_pvalue(
    deltas: Iterable[float],
    *,
    n_permutations: int = 10_000,
    seed: int = 42,
) -> float:
    """Two-sided paired sign-flip randomization p-value over issuer-level deltas.

    Uses exact enumeration over all 2^n sign vectors when n <= 14, and a deterministic seeded
    Monte Carlo sign-flip test with Phipson-Smyth `(exceed + 1) / (n_permutations + 1)` when n > 14.
    """
    vals = [float(d) for d in deltas]
    n = len(vals)
    if n == 0:
        return 1.0
    if n_permutations < 1:
        raise ValueError(f"n_permutations must be >= 1, got {n_permutations!r}")

    obs_abs = abs(sum(vals))
    if obs_abs == 0.0:
        return 1.0
    tol = 1e-12 * max(1.0, sum(abs(v) for v in vals))

    if n <= 14:
        total = 1 << n
        exceed = 0
        # Symmetry: flipping all signs negates the sum, preserving |sum|. Half enumeration is exact.
        half = total >> 1
        for mask in range(half):
            s = 0.0
            for i in range(n):
                s += -vals[i] if (mask & (1 << i)) else vals[i]
            if abs(s) >= obs_abs - tol:
                exceed += 2
        return min(exceed / total, 1.0)

    rng = random.Random(seed)
    exceed = 0
    for _ in range(n_permutations):
        s = sum(v if rng.getrandbits(1) else -v for v in vals)
        if abs(s) >= obs_abs - tol:
            exceed += 1
    return (exceed + 1) / (n_permutations + 1)
