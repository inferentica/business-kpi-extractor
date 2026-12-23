from types import MappingProxyType

import pytest

from kpi_extractor.pipeline import SymbolPipeline


def _set_values(self, rows):
    self.store._values.clear()
    self.store._values.update({key: MappingProxyType(dict(row)) for key, row in rows.items()})


def _set_filings(self, rows):
    self.store._filings.clear()
    self.store._filings.update(rows)


# Tests set up a company's stored rows directly; a run only loads them from the control plane.
SymbolPipeline.values = property(lambda self: self.store.values, _set_values)
SymbolPipeline.filings = property(lambda self: self.store.filings, _set_filings)


# The Extract workflow runs these tests with its own SEC routing in the environment (shared acquisition service,
# direct SEC disabled). Tests describe the code, not the runner: each starts with SEC routing unset, and a test that
# needs it sets it itself.
SEC_ROUTING_ENV = (
    "QUOTIVA_SHARED_SEC_URL", "QUOTIVA_SHARED_SEC_GRANT_ID", "QUOTIVA_SHARED_SEC_CALLER", "QUOTIVA_SHARED_SEC_PURPOSE",
    "QUOTIVA_SEC_MODE", "QUOTIVA_DISABLE_DIRECT_SEC", "SEC_HISTORICAL_SECRET", "CF_ACCESS_CLIENT_ID",
    "CF_ACCESS_CLIENT_SECRET",
)


@pytest.fixture(autouse=True)
def _no_runner_sec_routing(monkeypatch):
    for name in SEC_ROUTING_ENV:
        monkeypatch.delenv(name, raising=False)
