"""Shared contracts, start params and client doubles for the worker tests.

Used by ``test_worker.py`` and its sibling ``test_worker_*.py`` modules.
"""

from __future__ import annotations

from unittest import mock

from application_sdk.contracts.base import Input, Output


# Module-level types so get_type_hints can resolve them
class _WorkerInput(Input, allow_unbounded_fields=True):
    name: str = "test"


class _WorkerOutput(Output, allow_unbounded_fields=True):
    result: str = ""


def _make_mock_client() -> mock.MagicMock:
    """Create a mock Temporal client."""
    client = mock.MagicMock()
    client.namespace = "default"
    # Mock service_client.config.target_host
    client.service_client = mock.MagicMock()
    client.service_client.config = mock.MagicMock()
    client.service_client.config.target_host = "localhost:7233"
    return client
