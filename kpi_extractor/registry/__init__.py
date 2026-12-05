"""The Metric Registry as the extractor sees it (Quotiva V2 Phase 3; backend design docs/architecture/quotiva-v2-phase3.md).

`view.RegistryView` reads the control plane's `l5_registry` answer (or a company view) and answers lookups; `requests`
builds the registry sections of an L5 publication request. The backend is the authority: it re-checks every record."""
