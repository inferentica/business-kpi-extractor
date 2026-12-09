"""The one place this package reaches into the KPI extractor: EDGAR access and fiscal labels.

Those modules belong to the KPI extractor and move as it is restructured; when one moves, only these imports change
(its 2026-11-08 split moved fiscal to domain/ and sec to sources/).
Nothing here may import the KPI extractor's AI, readers or pipeline (tests/test_isolation.py enforces it).
"""
from __future__ import annotations


from kpi_extractor.domain.fiscal import FiscalCalendarError, fiscal_label, fiscal_year_end_for, learn_year_offset
from kpi_extractor.sources.sec import (
    PERIODIC_FORMS,
    CompanyProfile,
    FilingRef,
    company_from_shared_sec,
    company_profile,
    configure_identity,
    load_submission,
    period_of_report,
    periodic_reports,
    require_direct_sec_allowed,
)

__all__ = [
    "PERIODIC_FORMS", "CompanyProfile", "FilingRef", "FiscalCalendarError", "company_from_shared_sec", "company_profile", "configure_identity",
    "fiscal_label", "fiscal_year_end_for", "learn_year_offset", "load_submission", "period_of_report", "periodic_reports",
    "require_direct_sec_allowed",
]
