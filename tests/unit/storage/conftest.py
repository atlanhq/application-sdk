"""Fixtures shared by the storage unit tests."""

from __future__ import annotations

import pytest
from obstore.store import MemoryStore

from application_sdk.storage.factory import create_memory_store


@pytest.fixture
def store() -> MemoryStore:
    """A fresh in-memory object store."""
    return create_memory_store()


@pytest.fixture(autouse=True)
def _fresh_plain_http_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give each test an empty once-per-binding plain-HTTP warning set.

    The set is process-global, so without this a warning one test triggers
    would be suppressed in a later test on the same xdist worker.
    """
    from application_sdk.storage import binding

    monkeypatch.setattr(binding, "_PLAIN_HTTP_WARNED", set())
