"""Shared fixtures and helpers for the agent credential tests.

Used by ``test_agent.py``, ``test_agent_store_access.py`` and
``test_agent_resolver.py``. Each imports ``_no_bundle_fetch_retry`` by name so
the autouse fixture applies to its tests.
"""

from __future__ import annotations

import msgspec
import pytest

from application_sdk.testing.mocks import MockSecretStore


@pytest.fixture(autouse=True)
def _no_bundle_fetch_retry(monkeypatch):
    """Disable the cold-sidecar retry window by default so store-failure
    tests fail fast. The dedicated retry tests re-enable it.

    The process-level cold-start gate itself (shared across every
    ``retry_past_dapr_cold_start`` caller, in ``infrastructure._dapr.http``)
    is reset by the session-wide ``tests/unit/conftest.py`` fixture, not
    here."""
    monkeypatch.setattr(
        "application_sdk.infrastructure._dapr.http.DAPR_COLD_START_MAX_WAIT_SECONDS",
        0.0,
    )


# ---------------------------------------------------------------------------
# Fixtures — based on the real cloudsql-postgres agent payload from dbbi-331
# ---------------------------------------------------------------------------

#: The literal agent_json string carried on the v3 workflow payload for
#: a cloudsql-postgres agent-extraction run. Mirrors the real shape
#: emitted by the Argo marketplace template as of dbbi-331.
CLOUDSQL_POSTGRES_AGENT_JSON = msgspec.json.encode(
    {
        "connectBy": "host",
        "agent-name": "cloudsql-postgres-agent",
        "secret-manager": "awssecretmanager",
        "secret-path": "atlan/dev/cloudsql",
        "aws-region": "ap-south-1",
        "aws-auth-method": "access-key",
        "azure-auth-method": "managed_identity",
        "extra.compiled_url": "postgresql+asyncpg://34.122.182.89:5432/database",
        "host": "34.122.182.89",
        "port": 5432,
        "auth-type": "basic",
        "basic.username": "username",
        "basic.password": "password",
        "extra.database": "database",
    }
).decode()


def _bundle(**values: str) -> str:
    """Helper: serialize a dict as the JSON string a SecretStore returns."""
    return msgspec.json.encode(values).decode()


def _store_with(**bundles: str) -> MockSecretStore:
    """Helper: build a MockSecretStore preloaded with ``{path: json}``."""
    store = MockSecretStore()
    for path, raw in bundles.items():
        store.set(path, raw)
    return store
