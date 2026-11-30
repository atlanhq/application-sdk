"""Handler service: the Temporal client is built lazily, on the first workflow route.

An own-image handler (``create_app_handler_service``) must boot, run its
lifespan and serve every non-workflow route with Temporal unreachable. Apps
that never start a workflow (an API-only or MCP-serving app) rely on this, so
the SDK pins it here rather than each app patching SDK internals to check it.

The patch sits on temporalio's public ``Client.connect``, the third-party
boundary every SDK connect path goes through, so an SDK refactor of its own
wiring cannot silently turn the guard into a no-op. The positive control proves
the patch is live: a workflow route does reach it.
"""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from temporalio.client import Client

from application_sdk.app.base import App
from application_sdk.app.entrypoint import entrypoint
from application_sdk.handler import service as svc_module
from application_sdk.handler.service import create_app_handler_service
from tests.unit.handler._service_support import (
    _RoutingInput,
    _RoutingOutput,
    _TestHandler,
)


@pytest.fixture
def connect() -> Iterator[AsyncMock]:
    """Patch temporalio's ``Client.connect`` and reset the cached client.

    The connect succeeds with a client whose ``start_workflow`` fails, so the
    positive control fails fast instead of waiting out the connect retries.
    """
    svc_module._temporal_client = None
    svc_module._handler_auth_manager = None
    client = MagicMock(spec=Client)
    client.start_workflow = AsyncMock(side_effect=RuntimeError("no Temporal here"))
    mock = AsyncMock(return_value=client)
    with patch.object(Client, "connect", new=mock):
        yield mock
    svc_module._temporal_client = None
    svc_module._handler_auth_manager = None


def _service():
    # Defined per call: the unit suite resets the app registry between tests.
    class _LazyTemporalApp(App):
        @entrypoint
        async def run(self, input: _RoutingInput) -> _RoutingOutput:
            return _RoutingOutput()

    return create_app_handler_service(
        _TestHandler(),
        app_name="lazy-temporal",
        app_class=_LazyTemporalApp,
        temporal_host="127.0.0.1:1",
    )


class TestLazyTemporalClient:
    def test_boot_lifespan_and_non_workflow_routes_never_connect(
        self, connect: AsyncMock
    ) -> None:
        app = _service()
        with TestClient(app) as client:
            assert client.get("/health").status_code == 200
            auth = client.post("/workflows/v1/auth", json={"credentials": []})
            assert auth.status_code == 200, auth.text
        connect.assert_not_called()

    def test_a_workflow_route_does_connect(self, connect: AsyncMock) -> None:
        """Positive control: without it, a dead patch would pass the test above."""
        app = _service()
        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.post("/workflows/v1/start", json={})
        assert response.status_code >= 500, response.text
        connect.assert_awaited_once()
