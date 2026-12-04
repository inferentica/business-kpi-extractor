"""Docling as an optional, bounded, advisory reader of difficult tables (PDFs and image-only exhibit pages).

A Docling cell is a candidate with a location, never a published number: this package returns partial `page` evidence
(contract version 2) with the cell's raw printed text, its labels and its place in the original page, and leaves
every financial check (value, sign, unit, currency, scale, period, basis) to the existing readers and rules. Docling
itself is imported only inside the worker process one call starts; importing this package never loads it.

    from kpi_extractor.readers.docling import DoclingAdapter, DoclingRequest, default_config
"""
from .adapter import DoclingAdapter
from .config import DoclingConfig, DoclingLimits, default_config
from .evidence import cell_evidence
from .types import CandidateCell, DoclingFailure, DoclingPage, DoclingRequest, ExecutionInfo, page_from_dict

__all__ = ["DoclingAdapter", "DoclingConfig", "DoclingLimits", "default_config", "cell_evidence", "CandidateCell",
           "DoclingFailure", "DoclingPage", "DoclingRequest", "ExecutionInfo", "page_from_dict"]
