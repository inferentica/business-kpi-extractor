"""Registry-bound source mappings and deterministic reuse (Quotiva V2 Phase 3, Workstream G).

- record.py       `MappingRecord`: an owner source (owner/sources.py: XbrlSource, TableSource, TextSource) bound to
                  registry identity, with its fingerprint (`mapping_id`, the backend's registry.mapping_id_of) and the
                  Phase 2 owner fingerprint kept (`owner_mapping_ref`). No second mapping format.
- candidates.py   candidate mappings from verified readings, by the owner derivation and readers (no model, no code).
- replay.py       the held-out replay of automation_handoff.md §3: genuine cutoff, independent expectations.
- authority.py    the states the extractor may send; `test_active` only under the isolated local test authority.
- reuse.py        a later filing read through an applicable mapping, with no model call.
- owner_path.py   the owner refresh resolved through the registry: a separately gated local development path.

None of this is reached by production code: the owner refresh calls owner_path only when given a registry resolution and
QUOTIVA_REGISTRY_DEV_PATH=1, and nothing else imports this package outside tests and local tools. Promotion, demotion,
monitoring and production fallback are Phase 4."""
