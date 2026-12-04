"""Identity resolution (Quotiva V2 Phase 3, Workstream D): whether a reading continues a series, and on what evidence.

- `passages`: a source document's text blocks and table rows as quotations cite them, and their reopening in the bytes.
- `statements`: the issuer's own sentences about a line (renamed, realigned, recast, basis, split, merged, begun, ended)
  and its definition sentences, found by code.
- `candidates`: the union of signals that propose a predecessor (labels, aliases, XBRL, hierarchy, entity, mappings,
  comparatives, issuer references, numbers). A candidate is never a decision.
- `resolver`: the deterministic decision from positive evidence only, with explicit inputs and outputs; anything else
  is UNCERTAIN.
- `proposals`: the provider-independent structured proposal of a model and its validator (offline; never a model call).
- `decisions`: an outcome as the registry sections of an L5 request (`registry.requests` builders).

Readers never assign identity; this package proposes and decides, the backend re-checks every record."""
