# Metric identity transitions

This development regression set preserves the 43 original IDs and the recorded
5% baseline from the December 2, 2026 Quotiva investigation. The archived
threshold calculation carried per-case summaries, but no manifest of the
original comparison cells. The recovered roster spans 17 tickers. The original
narrative said 16.

`historical` preserves the claimed overlap count, maximum absolute relative
delta, rounding flag, and binary reference label as recorded. The replay
applies the archived inclusive `<= 5%` comparator to those recorded deltas. Its
`decision` and `error` describe the benchmark rule, not the production series'
actual mapping. On that roster the rule recorded 14 correct continuations, 14
correct separations, 11 false merges and 4 false splits. This reproduces the
earlier chart arithmetic. It does not validate the original labels or establish
production error rates.

`evidence` holds independently reopened EDGAR evidence where available. It
contains before/after definitions and reporting bases, the typed reference
relationship and rationale, and printed values with a period, unit, scale, and
document/table/row/column locators. Values are strings to preserve the displayed
precision. `sources` maps source IDs to accession, form, exhibit and URL.
`evidence: null` indicates pending source validation and excludes a case from
scoring. An evidence packet may cover fewer periods than the archival summary,
or a different set of periods. Its maximum delta and the old summary are shown
separately. For example, the Meta Other revenue packet includes FY2020 Q4
(885 → 168), whose delta is larger than the archived summary.

Use the evidence-backed cases for development regressions. Do not treat the
historical binary labels as typed relationship labels, particularly where the
historical description includes changes to cost allocation or regulatory
basis. Cases are enriched for reorganizations and known errors. Establish a
separately sourced, independently labeled holdout before using results as an
activation gate.

## Replay and scoring

Run from the extractor repository root with Python 3.12 or later. No credentials,
network, model calls, or database are needed for replay or scoring.

```bash
python -m kpi_extractor.evals.identity_transitions
python -m kpi_extractor.evals.identity_transitions --inputs > /tmp/identity-inputs.json
python -m kpi_extractor.evals.identity_transitions --predictions /tmp/identity-predictions.json
```

Use `--inputs` to give any resolver the candidate IDs, printed observations
and source documents without the reference labels, rationale, or recorded
baseline. The evaluator accepts a JSON object with `dataset_version` and a
`predictions` object mapping every exported ID to a Quotiva V2 relationship
label. Use `UNCERTAIN` to abstain. Missing/extra IDs and version mismatches fail.
Exact relationship matches, false merges, false splits and abstentions are
reported separately so abstaining does not look like accurate resolution.

When adding evidence, match fiscal periods by the date and duration in both
documents, record original values before normalization, and verify the issuer
language governing the scope, measure, and reporting basis. Preserve historical
fields for replay. Document corrections in the evidence layer and increment the
dataset version so results can be compared against the right inputs.
