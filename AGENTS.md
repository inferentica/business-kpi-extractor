# Business KPI extractor: agent instructions

How to change this repository, for people and coding agents. What the extractor does is in `README.md`.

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
