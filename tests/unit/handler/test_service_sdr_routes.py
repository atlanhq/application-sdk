"""A Self-Deployed Runtime worker serves no unauthenticated handler route.

Every SDR container runs in combined mode, and none of the handler routes has
auth. Production reaches an SDR worker only through Temporal, so in SDR mode
(``ENABLE_ATLAN_UPLOAD``) the worker serves health, readiness and ``/metrics``,
and the Dapr callbacks answer only the embedded ``daprd`` over loopback. The
handler routes come back on ``ATLAN_ENABLE_SDR_HANDLER_ROUTES``, which the SDK's
SDR e2e stack sets.
"""

from __future__ import annotations

import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from application_sdk._env import SDR_HANDLER_ROUTES_ENV, sdr_handler_routes_enabled
from application_sdk.handler.contracts import EventTriggerConfig, SubscriptionConfig
from application_sdk.handler.event_routes import (
    EventRoutesSource,
    register_event_routes,
)
from application_sdk.handler.service import (
    WorkflowClientConfig,
    create_app_handler_service,
)
from tests.unit.handler._service_support import _TestHandler

#: Paths a worker serves with its handler routes off.
_RESTRICTED_PATHS = {
    "/health",
    "/server/health",
    "/ready",
    "/server/ready",
    "/metrics",
    "/dapr/subscribe",
    "/events/v1/event/{event_id}",
    "/events/v1/drop",
}

#: (method, path) of every handler route that must answer 404 when off.
_HANDLER_ROUTES = [
    ("POST", "/workflows/v1/auth"),
    ("POST", "/workflows/v1/check"),
    ("POST", "/workflows/v1/warmup"),
    ("POST", "/workflows/v1/metadata"),
    ("POST", "/workflows/v1/start"),
    ("POST", "/workflows/v1/stop/wf-1/run-1"),
    ("GET", "/workflows/v1/result/wf-1"),
    ("GET", "/workflows/v1/status/wf-1/run-1"),
    ("GET", "/workflows/v1/config/cfg-1"),
    ("POST", "/workflows/v1/config/cfg-1"),
    ("POST", "/workflows/v1/file"),
    ("GET", "/workflows/v1/configmap/cm-1"),
    ("GET", "/workflows/v1/configmaps"),
    ("GET", "/workflows/v1/manifest"),
    ("POST", "/workflows/v1/manifest"),
    ("GET", "/manifest"),
    ("GET", "/workflows/v1/input-contract"),
    ("POST", "/workflows/v1/validate"),
    ("POST", "/workflows/v1/dev/local-vault"),
    ("GET", "/"),
    ("GET", "/openapi.json"),
    ("GET", "/docs"),
]


def _service(*, serve_handler_routes: bool, **kwargs: object) -> FastAPI:
    return create_app_handler_service(
        _TestHandler(),
        app_name="sdr-routes-test",
        serve_workflow_start=True,
        serve_handler_routes=serve_handler_routes,
        enable_temporal_core_metrics=False,
        **kwargs,  # type: ignore[arg-type]
    )


def _paths(app: FastAPI) -> set[str]:
    return {path for route in app.routes if (path := getattr(route, "path", None))}


class TestSdrHandlerRoutesEnabled:
    @pytest.mark.parametrize(
        ("upload", "opt_in", "expected"),
        [
            (None, None, True),
            ("false", "false", True),
            ("true", None, False),
            ("true", "", False),
            ("true", "false", False),
            ("true", "true", True),
        ],
    )
    def test_off_only_in_sdr_mode_without_the_opt_in(
        self,
        monkeypatch: pytest.MonkeyPatch,
        upload: str | None,
        opt_in: str | None,
        expected: bool,
    ) -> None:
        for name, value in (
            ("ENABLE_ATLAN_UPLOAD", upload),
            (SDR_HANDLER_ROUTES_ENV, opt_in),
        ):
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)

        assert sdr_handler_routes_enabled() is expected


class TestRestrictedService:
    def test_registers_only_probes_metrics_and_dapr_callbacks(self) -> None:
        assert _paths(_service(serve_handler_routes=False)) == _RESTRICTED_PATHS

    @pytest.mark.parametrize(("method", "path"), _HANDLER_ROUTES)
    def test_handler_routes_answer_404(self, method: str, path: str) -> None:
        http = TestClient(
            _service(serve_handler_routes=False), raise_server_exceptions=False
        )

        assert http.request(method, path, json={}).status_code == 404

    @pytest.mark.parametrize(
        "path", ["/health", "/server/health", "/ready", "/server/ready", "/metrics"]
    )
    def test_probes_and_metrics_answer_any_peer(self, path: str) -> None:
        http = TestClient(
            _service(serve_handler_routes=False),
            raise_server_exceptions=False,
            client=("10.1.2.3", 40000),
        )

        assert http.get(path).status_code == 200

    @pytest.mark.parametrize("peer", ["10.1.2.3", "172.17.0.1", "testclient"])
    def test_dapr_callbacks_refuse_a_network_peer(self, peer: str) -> None:
        http = TestClient(
            _service(serve_handler_routes=False),
            raise_server_exceptions=False,
            client=(peer, 40000),
        )

        assert http.get("/dapr/subscribe").status_code == 404
        assert http.post("/events/v1/event/any", json={}).status_code == 404
        assert http.post("/events/v1/drop", json={}).status_code == 404

    @pytest.mark.parametrize("peer", ["127.0.0.1", "::1"])
    def test_dapr_callbacks_answer_loopback(self, peer: str) -> None:
        http = TestClient(
            _service(serve_handler_routes=False),
            raise_server_exceptions=False,
            client=(peer, 40000),
        )

        assert http.get("/dapr/subscribe").status_code == 200
        assert http.post("/events/v1/drop", json={}).status_code == 200

    def test_mcp_is_not_mounted(self) -> None:
        fake_mcp = MagicMock()
        with (
            patch("application_sdk.constants.ENABLE_MCP", True),
            patch.dict(sys.modules, {"application_sdk.server.mcp": fake_mcp}),
        ):
            _service(serve_handler_routes=False)
            _service(serve_handler_routes=True)

        # Built once: for the service with the handler routes on.
        fake_mcp.MCPServer.assert_called_once()


class TestDefaultService:
    """Outside SDR, or with the opt-in, the service is unchanged."""

    def test_serves_every_handler_route(self) -> None:
        paths = _paths(_service(serve_handler_routes=True))

        assert _RESTRICTED_PATHS <= paths
        assert {
            "/workflows/v1/auth",
            "/workflows/v1/check",
            "/workflows/v1/warmup",
            "/workflows/v1/metadata",
            "/workflows/v1/start",
            "/workflows/v1/stop/{workflow_id}/{run_id:path}",
            "/workflows/v1/result/{workflow_id}",
            "/workflows/v1/status/{workflow_id}/{run_id:path}",
            "/workflows/v1/config/{config_id}",
            "/workflows/v1/file",
            "/workflows/v1/configmap/{config_map_id}",
            "/workflows/v1/configmaps",
            "/workflows/v1/manifest",
            "/manifest",
            "/workflows/v1/input-contract",
            "/workflows/v1/validate",
            "/",
            "/openapi.json",
        } <= paths

    def test_dapr_callbacks_answer_any_peer(self) -> None:
        http = TestClient(
            _service(serve_handler_routes=True),
            raise_server_exceptions=False,
            client=("10.1.2.3", 40000),
        )

        assert http.get("/dapr/subscribe").status_code == 200
        assert http.post("/events/v1/drop", json={}).status_code == 200

    def test_is_the_default(self) -> None:
        app = create_app_handler_service(
            _TestHandler(),
            app_name="sdr-routes-test",
            enable_temporal_core_metrics=False,
        )

        assert "/workflows/v1/auth" in _paths(app)


class _App:
    _app_name = "sdr-events-test"


async def _on_message(payload: dict[str, object]) -> dict[str, str]:
    return {"status": "SUCCESS"}


def _event_app(*, loopback_only: bool) -> tuple[FastAPI, MagicMock]:
    client = MagicMock()
    client.start_workflow = AsyncMock(
        return_value=MagicMock(id="wf-1", result_run_id="run-1")
    )
    config = WorkflowClientConfig(
        host="localhost:7233",
        task_queue="sdr-events-queue",
        app_name="sdr-events-test",
        app_class=_App,
    )
    app = FastAPI()
    register_event_routes(
        app,
        EventRoutesSource(
            app_name="sdr-events-test",
            workflow_config=lambda: config,
            temporal_client=AsyncMock(return_value=client),
            event_triggers=[
                EventTriggerConfig(
                    event_id="extract",
                    event_type="metadata_extraction",
                    event_name="extraction_requested",
                )
            ],
            subscriptions=[
                SubscriptionConfig(
                    component_name="pubsub",
                    topic="assets",
                    route="assets",
                    handler=_on_message,
                )
            ],
        ),
        loopback_only=loopback_only,
    )
    return app, client


class TestLoopbackOnlyEventRoutes:
    def test_network_peer_cannot_start_an_event_run(self) -> None:
        app, client = _event_app(loopback_only=True)
        http = TestClient(app, raise_server_exceptions=False, client=("10.1.2.3", 1))

        assert http.post("/events/v1/event/extract", json={}).status_code == 404
        assert http.post("/subscriptions/v1/assets", json={}).status_code == 404
        client.start_workflow.assert_not_called()

    def test_loopback_peer_reaches_the_subscription_handler(self) -> None:
        app, _ = _event_app(loopback_only=True)
        http = TestClient(app, raise_server_exceptions=False, client=("127.0.0.1", 1))

        response = http.post("/subscriptions/v1/assets", json={"id": 1})

        assert response.status_code == 200
        assert response.json() == {"status": "SUCCESS"}

    def test_unguarded_by_default(self) -> None:
        app, _ = _event_app(loopback_only=False)
        http = TestClient(app, raise_server_exceptions=False, client=("10.1.2.3", 1))

        assert http.post("/subscriptions/v1/assets", json={"id": 1}).status_code == 200


class TestCombinedModeUvicorn:
    @pytest.mark.parametrize("proxy_headers", [True, False])
    def test_passes_proxy_headers(self, proxy_headers: bool) -> None:
        from application_sdk.main import AppConfig, _build_uvicorn_server

        config = AppConfig(mode="combined", app_module="app.main:App")
        server = _build_uvicorn_server(config, FastAPI(), proxy_headers=proxy_headers)

        assert server.config.proxy_headers is proxy_headers
