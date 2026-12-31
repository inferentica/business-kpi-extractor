# Business KPI extractor: agent instructions

How to change this repository, for people and coding agents. What the extractor does is in `README.md`.

Permanent Quotiva Engineering & Product Design Principles (binding, 2026-12-09 — **read during Context Bootstrap before
designing or implementing**): `docs/architecture/quotiva-engineering-and-product-design-principles.md` in the backend
repository (`quotiva-co/quotiva`) — *Simple to use. Financially rigorous. Built on industry standards.* (Standards
First, Minimal Sufficient Architecture, Uniform Customer Access, Progressive Disclosure, Stable Public Contract,
Financial Truth First, and the 8-question review checklist).

## Rules that never bend

- **AI never supplies numbers.** A model may classify a document, propose a metric or point to a cell or sentence;
  code reads the printed value and checks it. No number typed by a model is ever stored.
- **Evidence with every figure.** Every value sent to storage carries where it was read (an XBRL fact with its
  members, a table cell, a quoted sentence, a printed chart label, or a derivation naming its inputs). Never invent a
  location, a date or an input.
- **Fidelity, not plausibility.** Check a figure only against its filing. Never hold or change a figure because
  growth looks large or a value looks unusual.
- **Identity by evidence.** Equal values, similar labels or a reused XBRL member can suggest that two lines are the
  same metric; on their own they never re-key, merge or retire a line. Continue a metric only on evidence that its
  scope, definition and reporting basis did not change.
- **Owner-built companies.** Specs with `model = 'owner'` take the owner path (`kpi_extractor/owner/`) with no AI
  (`owner/guard.py`). Do not weaken that guard or write over periods the owner decided.
- **Generic fixes only.** Fix a reading problem for every company that shares it; never add a rule for one ticker.
- **No secrets.** The runner holds none: it signs in with GitHub OIDC. Never add credentials, private URLs or
  production data to this public repository.

## Code organization

- One package per role, as today: `sources/` (fetching), `documents/` (turning filings into tables and text),
  `xbrl/`, `readers/` (code that reads values), `ai/` (model calls and their schemas), `rules/` (shared rules such as
  numbers and periods), `quality/` (checks), `steps/` (pipeline stages), `owner/` (the owner path), `ops/` (control
  plane, CLI, operations), `evals/` (offline evaluation), `domain/` (shared types).
- Each module has one primary responsibility. Do not mix fetching, reading, checking, model calls and storage in one
  module; stages orchestrate, they do not reimplement readers or checks.
- One home per rule: a period rule, a number rule or a check lives in one place (`rules/`, `quality/`). Reuse it;
  never copy it.
- Dependencies point one way: `steps/` and `owner/` use `readers/`, `quality/`, `rules/`, `documents/`; readers never
  import steps; only the CLI (`ops/cli.py`) and `evals/` import `pipeline.py`. No circular imports.
- Models and readers stay replaceable: downstream code depends on the evidence a reader returns, not on which model
  or reader produced it.
- No catch-all `utils` or `helpers` modules. Descriptive names.
- `tests/test_module_sizes.py` caps every module at 600 lines. Treat 400 lines as the point to check for a second
  responsibility, and split by responsibility, not by line count.
- New code goes where its role is; existing modules move only when a change substantially touches them.

## Readers, evidence and derivation

- **One reader per format**: XBRL and Inline XBRL, HTML tables, sentences, native PDF and positioned layout, image-only
  pages (OCR), printed chart labels, and optional readers such as Docling. Each has explicit inputs and outputs and its
  own tests, returns candidates with evidence, never stores or publishes anything, and never imports another reader.
  A change to one reader must not need a change to another.
- **Reuse before writing.** Use the parsing already in `documents/`, `readers/`, `xbrl/` and the statements package's
  readers through a deliberate interface. Parsing both packages need moves down into this package's lower modules;
  the statements package keeps importing this package only through `statement_extractor/sources/edgar.py`
  (`statements/tests/test_isolation.py`), and this package never imports the statements package.
- **Typed evidence.** Evidence is a common envelope (document, archive key, content hash, disclosure time and precision,
  printed text, reader and configuration provenance, completeness) plus one typed locator per kind: `xbrl`, `table`,
  `text`, `page`, `derivation`, `legacy`. A file format or a parsing library is not an evidence kind: PDF, image and
  chart readers all produce `page` evidence. No catch-all evidence class. The backend's validator is the authority
  for required fields; build against the shared fixtures in `tests/fixtures/evidence_v2/` and `tests/fixtures/evidence_v2_printed/`
  (copies of the backend's; `kpi_extractor/evidence/`, `ops/publication.py`). A record is `reproducible` only when its reader
  reopened it in the registered document's original bytes.
- **Shared rules have one home**: numbers, sign, currency, units and scale in `rules/`, fiscal periods in
  `domain/fiscal.py`. Readers keep only format-specific interpretation.
- **Derivation is not a reader.** Worked-out figures (Q4, H2, years from quarters, shares of a printed total) use one
  calculation home that every path calls, and their evidence names the exact inputs. No general calculation engine.

## Compute and resources

- Readers run unchanged on a laptop, GitHub Actions and other compute providers: keep provider setup (a small
  `compute/` module if one is ever needed) apart from parsing, validation and storage.
- Import large optional dependencies (Docling, OCR models) only in the code path that needs them, with pinned versions
  and bounded pages, time and concurrency. The base install and the default `pytest` run must work without them.
- Remote jobs get public documents, page crops, non-sensitive fixtures and reader configuration only, and return
  candidates and run metadata. Never send credentials or private data to remote compute.
- Keep test runs light: the default suite stays fast and offline; heavy evaluations run on demand.

## Interfaces with the backend

The extractor talks to the backend only through the control plane (`ops/control.py`: claim, renew, store, AI, OCR,
archive). The backend owns every schema and decides what is stored and served. When a payload changes, the backend
accepts the new shape first while still accepting the old one; then this repository sends it; then the old shape is
dropped. Keep payload changes additive and tested in `tests/`.

## Tests and pull requests

- Run `pytest` before proposing a change; add a test with every fix, from a real filing where possible.
- Do not run the production workflows (`extract.yml`, live evaluations) to test a change; use the offline tests and
  `evals/`.
- One responsibility per pull request. Commit subjects start with `Fix:`, `Feat:`, `Ops:` or `Statements:` (as the
  history does) and a sentence beginning with a capital that says what changed.
- When delegating work to another agent, name the modules it owns, what is out of scope, the rules it must reuse and
  the tests it must pass. Two agents never edit the same files.

## Naming and vocabulary

The backend (`quotiva-co/quotiva`) owns the full naming conventions and domain glossary; this is the public subset.

- **Names say responsibility.** Python: `snake_case` files, functions and variables, `PascalCase` types,
  `UPPER_SNAKE_CASE` constants. No `utils`/`helpers`/`common`/`misc`/`process` modules; a short name is fine when the
  package names the domain (`evidence/problems.py`). New and substantially changed code follows this; do not rename
  existing code for style.
- **Verbs mean one thing.** `fetch` (external system), `load` (stored record or config), `parse` (source to structure),
  `locate` (a place in a source), `read` (a printed value), `normalize`, `extract` (observations or candidates from a
  source), `discover` (unknown candidates), `identify` (what an item represents), `resolve` (identity or a relationship,
  from evidence), `build`, `derive` (calculate from inputs), `verify` (against the source), `validate` (a contract or
  invariant), `decide`, `record` (persist), `publish` (the formal publication boundary), `promote`/`demote`.
- **No hidden side effects.** A `read`/`get`/`load`/`validate`/`inspect` function never stores, publishes, assigns a
  public key, changes identity or promotes a mapping. `*_problem` returns a problem text or None; `is_`/`has_`/`can_`
  return booleans.
- **Wire names never change silently**: payload fields (`observation_id`, `document_ref`, `definition_ref`, `basis_ref`),
  evidence kinds, control-plane operation names, public keys. Code and tables keep `kpi`; user text says "metric".
- **Terms kept apart**: a *reading* (a value a reader obtained) is not an *observation* (a recorded, validated value); a
  *candidate* is not publishable; *evidence* supports a claim (it is not a URL); a *source mapping* proves continuity only
  within its scope; *series identity* is not its label, XBRL member or public key; *reporting basis* (`basis_ref`, the
  structure an issuer printed under) is not a definition; *validity* (fidelity to the source) is not publication status; a
  *supporting observation* is a calculation input, never customer-visible; a *restatement* (issuer revision) is not a
  *correction* (Quotiva's error) nor a *recast* (a basis change); an *owner-built* company describes its origin, not a
  permanent refresh policy.

## Workflows, merges and environments

- **Workflow categories.** A: offline CI (synthetic or public fixtures, no production credentials, no paid AI, no
  production state) — may run on pushes and pull requests (`test.yml`). B: isolated evaluation (own credentials and
  logs, nothing in production) — needs task authorization and a budget; no isolated AI route exists yet. C:
  production-connected evaluation (anything through the control plane: `evaluate.yml`, `verify --remote`) — writes
  production run and AI usage records even without storing figures; needs explicit authorization or its established
  schedule. D: production operations (`extract.yml`, statements `store`, archive backfill) — existing operational
  authority only. A C or D workflow never starts from `push` or `pull_request`; `tests/test_workflow_safety.py` checks it.
- **A merge authorizes the merge only** — not a deployment, a live evaluation, a backfill, paid compute or a production
  change. Before merging: the exact reviewed head, changed files, final CI, every workflow the merge's push can start
  (with branch and path filters) and its side effects, and the separate authorizations needed. After merging: confirm
  the commit on `main`, inspect the runs it started, report any deviation. An unauthorized production-connected run is
  cancelled where practical (`gh run cancel <id>`) and reported, never left running for its signal.
- **Experiments** name provider, environment, workload, maximum calls or resources, budget, time and retry limits, and
  report actual usage and verified cost (estimates labelled). Available credits are not an authorization. No personal
  workspace identifiers or private configuration in this repository.

## Knowledge

A reading problem, failed assumption or new rule becomes durable knowledge, not chat history: a regression test from the
real filing (here), and the lesson in the backend's manual-stock skill with its evidence state (source-verified,
replay-validated, hypothesis, known failure, superseded, unresolved). Fixes are generic; an issuer-specific source
mapping is legitimate only for that issuer's actual source structure; equal numbers, reused XBRL members or similar
labels are never identity evidence.
