"""Autonomous metric discovery and historical backfill (Phase 3, Workstreams E and F).

Discovery runs beside the refresh of known lines, never after its failure: for each disclosure the refresh reads what is
known and discovery reads what is not (`run.process_filing`). Discovery proposes; it never decides identity or writes a
figure. Its outputs are content-addressed candidates (`model.Discovery`, one per company, kind and signature, as the
backend's registry.candidates), each with its evidence, which `establish.Establisher` turns into an L5 request with the
registry sections, or holds with a reason.

- `xbrl`: new members of known breakdowns, new breakdown groups and reporting changes, by structural rules;
- `tables`: new rows of known tables and new breakdown or operating-statistics tables, with reopenable cell evidence;
- `sentences`: operating metrics printed in supported sentence patterns, and the issuer's reorganization statements;
- `history`: the periods a table or a slide grid prints (comparatives, recasts, supplements), deduplicated across
  disclosures with the earliest disclosure kept;
- `establish`: candidate establishment, duplicate prevention and bounded re-evaluation.
"""
