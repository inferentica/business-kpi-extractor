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

Version 0.2.0 contains 43 scorable cases and 71 source-backed pairs. Each
case has one or more verified overlapping disclosures. This coverage can
differ from the original observation list, including for cases that summarized
multiple years or accounting changes. The historical labels and outcomes are
unchanged. Examples of independently documented relationship differences:

- Alibaba combined Cloud Intelligence with T-Head. The paired Q1 values differ
  by only RMB 20 million and the issuer identifies a merger.
- American Tower explicitly expanded the U.S. and Asia segment geographies to
  add Canada and Australia. Historical amounts were carried forward unchanged.
- Bank of America's 11.0% and 11.6% are contemporaneous Basel 3 transition and
  fully phased-in ratios using different risk approaches.
- Intuit moved platform costs out of Consumer segment operating income. Its
  reconciliations explain the changes in the comparative years.

Goldman Sachs originally included the USD 305 billion NN Investment Partners
acquisition in Q2 2022 net inflows of USD 300 billion. The Q2 2023 exhibit
reports the acquisition separately and prints USD 5 billion of net outflows for
the same prior-year quarter. [Original Q2 2022 exhibit](https://www.sec.gov/Archives/edgar/data/886982/000119312522195706/d322190dex991.htm),
[Q2 2023 comparative](https://www.sec.gov/Archives/edgar/data/886982/000119312523189212/d523443dex991.htm).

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

## Appendix: resolver error analysis (Phase 3 finalization, 2026-12-05)

The 43 development cases and the first 31-case holdout (now a diagnostic set:
it was read for this analysis, so its later results are not an independent
assessment) were classified by the root cause of each abstention or wrong type
in the Phase 3 run. One primary cause per case; counts only, no issuer text.

| Primary cause | Dev | Diagnostic holdout | Fixed by generic rules |
|---|---|---|---|
| Missing source (document not cached) | 3 | 0 | 0 |
| Inadequate passage retrieval | 6 | 0 | 0 |
| Insufficient definition evidence | 5 | 1 | 0 |
| Ambiguous scope (breakdown-wide statement, line not named) | 5 | 4 | 0 |
| Multiple simultaneous reporting changes | 5 | 2 | 0 |
| Incorrect relationship precedence | 0 | 2 | 2 |
| Incorrect subject or measure association | 3 | 1 | 0 |
| Definition versus basis confusion | 0 | 1 | 0 |
| Reclassification versus redefinition | 0 | 3 | 0 |
| Rename accompanied by another change | 0 | 3 | 0 |
| Overly restrictive deterministic rules | 2 | 7 | 7 |
| Genuine unresolved issuer disclosure | 3 | 0 | 0 |
| Not an identity relationship (mapping or derivation case) | 0 | 4 | n/a |
| Total failures | 32 of 43 | 28 of 31 | 9 |

Restatement misreading is a secondary cause in four cases; model reasoning was
not assessed (no model was called). Of the 56 relationship failures, the
deciding evidence is missing from the case's documents in 4, carried only by
tables (row labels, structure, footnote markers) in 12, and present as text the
resolver did not recognise in 40.

Results (strict decisions; scoring as above, holdout by its frozen method):

| Set | Run | Decided | Exact | False merges | False splits | Abstained |
|---|---|---|---|---|---|---|
| Dev (43) | Phase 3 | 11 | 11 | 0 | 0 | 32 |
| Dev (43) | Finalization | 13 | 13 | 0 | 0 | 30 |
| Diagnostic holdout (31) | Phase 3 | 8 | 3 | 0 | 0 | 23 |
| Diagnostic holdout (31) | Finalization | 13 | 10 | 0 | 0 | 18 |

The three holdout decisions of the other type are one convention question: a
business moved between two sibling lines is labelled REDEFINED in the
development set and RECLASSIFIED in the holdout. The resolver keeps REDEFINED for
a line whose own scope changed and records the other stated reading as decision
context; the fresh holdout should state which convention its labels follow.
Zero observed false merges in these samples is necessary, not sufficient,
evidence of safety; coverage (13 of 43 and 13 of 31 decided) remains low.
