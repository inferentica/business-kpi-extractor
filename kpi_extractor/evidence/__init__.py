"""Typed evidence (contract version 2): one envelope plus one locator type per kind.

The backend (quotiva-co/quotiva, docs/architecture/quotiva-v2-evidence.md) owns the contract and enforces it; this package
builds compatible records and checks them with the same rules, tested on the shared fixtures
(tests/fixtures/evidence_v2/). Readers construct locators; nothing here reads documents, stores or publishes.
"""
from .envelope import CONTRACT_VERSION, Evidence, ModelRef, Verification
from .fingerprint import config_fingerprint, sha256_hex
from .locators import (DerivationInput, DerivationLocator, LegacyLocator, PageLocator, PageReader, TableLocator,
                       TextLocator, XbrlLocator)
from .problems import evidence_problem

__all__ = ["CONTRACT_VERSION", "Evidence", "ModelRef", "Verification", "config_fingerprint", "sha256_hex",
           "XbrlLocator", "TableLocator", "TextLocator", "PageLocator", "PageReader", "DerivationLocator",
           "DerivationInput", "LegacyLocator", "evidence_problem"]
