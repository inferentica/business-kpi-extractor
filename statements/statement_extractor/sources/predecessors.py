"""Registrants a company's reporting passed from: their filings are the company's own up to its own first filing.

Embraer S.A. (CIK 1355444) became the group's registrant in its 2006 restructuring; until then Embraer - Empresa
Brasileira de Aeronáutica (CIK 1117603, "EMBRAER BRAZILIAN AVIATION CO" on EDGAR) filed its 20-Fs from FY2001 and its
6-Ks from February 2002. Each CIK here was checked against EDGAR's company listing by hand."""
from __future__ import annotations

PREDECESSORS: dict[str, tuple[int, ...]] = {"EMBJ": (1117603,)}


def predecessor_companies(symbol: str) -> list:
    """The company's predecessors on EDGAR, newest first (shared SEC when configured, fail-closed direct SEC)."""
    from edgar import Company
    from statement_extractor.sources.edgar import company_from_shared_sec, require_direct_sec_allowed

    companies = []
    for cik in PREDECESSORS.get(symbol.upper(), ()):
        entity = company_from_shared_sec(cik)
        if entity is not None:
            companies.append(entity)
        else:
            require_direct_sec_allowed(f"predecessor_companies({symbol}, cik={cik})")
            companies.append(Company(cik))
    return companies
