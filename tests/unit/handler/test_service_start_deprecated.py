"""``POST /workflows/v1/start`` is deprecated for removal in v4.0.0 (FND-6204).

A call through the whole handler service warns, logs the notice naming the
app, and still dispatches the run. The route-level tests (OpenAPI flag, the
notice ahead of the 503 guard) are in ``test_workflow_routes.py``.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from application_sdk.app.base import App
from application_sdk.handler import workflow_routes
from application_sdk.handler.service import create_app_handler_service
from tests.unit.handler._service_support import (
    _RoutingInput,
    _RoutingOutput,
    _TestHandler,
)


class _Log:
    """Stands in for the module logger and keeps each formatted WARNING line."""

    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warning(self, msg: str, *args: object, **_: object) -> None:
        self.warnings.append(msg % args)

    def _ignore(self, *_: object, **__: object) -> None:
        return None

    debug = info = error = _ignore


@pytest.mark.usefixtures("clean_app_registry", "clean_task_registry")
def test_deprecated_start_still_starts_the_workflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = _Log()
    monkeypatch.setattr(workflow_routes, "logger", log)

    class _DeprecatedStartApp(App):
        async def run(self, input: _RoutingInput) -> _RoutingOutput:
            return _RoutingOutput()

    service = create_app_handler_service(
        _TestHandler(),
        serve_workflow_start=True,
        app_name="start-deprecated",
        app_class=_DeprecatedStartApp,
        temporal_host="temporal:7233",
    )
    temporal = MagicMock()
    temporal.start_workflow = AsyncMock(
        return_value=MagicMock(id="wf-1", result_run_id="run-1")
    )
    client = TestClient(service, raise_server_exceptions=False)

    with (
        patch(
            "application_sdk.handler.service._get_temporal_client",
            new=AsyncMock(return_value=temporal),
        ),
        pytest.warns(
            DeprecationWarning, match="POST /workflows/v1/start is deprecated"
        ),
    ):
        response = client.post("/workflows/v1/start", json={"name": "x"})

    assert response.status_code == 200
    assert temporal.start_workflow.await_count == 1
    notices = [line for line in log.warnings if "/workflows/v1/start" in line]
    assert len(notices) == 1
    assert notices[0].startswith("App start-deprecated: ")
