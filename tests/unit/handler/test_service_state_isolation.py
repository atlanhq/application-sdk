"""Handler service: each service built in one process keeps its own state.

``create_app_handler_service`` used to keep config, storage, the secret store
and the Temporal client in module globals, so building a second service
rewired the first: its config reads and uploads went to the second service's
store and Temporal namespace. These tests build two services side by side and
check that each one's routes read only its own.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import msgspec
import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from obstore.store import MemoryStore

from application_sdk.handler.service import (
    WorkflowClientConfig,
    _get_temporal_client,
    _HandlerServiceState,
    _service_lifespan,
    _service_state,
    create_app_handler_service,
)
from tests.unit.handler._service_support import _TestHandler

_CONFIG_PATH = "/workflows/v1/config/shared-id"


def _seeded_store(app_label: str) -> MemoryStore:
    """A memory store holding one workflow config that names *app_label*."""
    from application_sdk.handler.service import _config_objectstore_key

    store = MemoryStore()
    store.put(
        _config_objectstore_key("shared-id"),
        msgspec.json.encode({"owner": app_label}),
    )
    return store


class TestTwoServicesInOneProcess:
    def test_each_config_route_reads_its_own_store(self) -> None:
        app_a = create_app_handler_service(
            _TestHandler(), app_name="svc-a", storage=_seeded_store("a")
        )
        app_b = create_app_handler_service(
            _TestHandler(), app_name="svc-b", storage=_seeded_store("b")
        )

        a = TestClient(app_a).get(_CONFIG_PATH)
        b = TestClient(app_b).get(_CONFIG_PATH)

        assert a.status_code == 200, a.text
        assert b.status_code == 200, b.text
        assert a.json()["data"] == {"owner": "a"}
        assert b.json()["data"] == {"owner": "b"}

    def test_a_later_service_with_a_store_does_not_give_one_to_an_earlier_one(
        self,
    ) -> None:
        """A service built without storage keeps answering 503 after another
        service with a store is built: it must not start reading that store."""
        app_a = create_app_handler_service(_TestHandler(), app_name="svc-a")
        create_app_handler_service(
            _TestHandler(), app_name="svc-b", storage=_seeded_store("b")
        )

        response = TestClient(app_a).get(_CONFIG_PATH)

        assert response.status_code == 503, response.text

    def test_a_config_write_lands_only_in_its_own_store(self) -> None:
        store_a, store_b = MemoryStore(), MemoryStore()
        app_a = create_app_handler_service(
            _TestHandler(), app_name="svc-a", storage=store_a
        )
        create_app_handler_service(_TestHandler(), app_name="svc-b", storage=store_b)

        response = TestClient(app_a).post(
            _CONFIG_PATH, params={"type": "credentials"}, json={"k": "v"}
        )

        assert response.status_code == 200, response.text
        assert len(store_a.list().collect()) == 1
        assert store_b.list().collect() == []

    def test_an_upload_lands_only_in_its_own_store(self) -> None:
        store_a, store_b = MemoryStore(), MemoryStore()
        app_a = create_app_handler_service(
            _TestHandler(), app_name="svc-a", storage=store_a
        )
        create_app_handler_service(_TestHandler(), app_name="svc-b", storage=store_b)

        response = TestClient(app_a).post(
            "/workflows/v1/file", files={"file": ("a.csv", b"x,y\n")}
        )

        assert response.status_code == 200, response.text
        assert store_a.list().collect() != []
        assert store_b.list().collect() == []

    async def test_each_service_builds_its_own_temporal_client(self) -> None:
        app_a = create_app_handler_service(
            _TestHandler(),
            app_name="svc-a",
            temporal_host="temporal-a:7233",
            temporal_namespace="ns-a",
        )
        app_b = create_app_handler_service(
            _TestHandler(),
            app_name="svc-b",
            temporal_host="temporal-b:7233",
            temporal_namespace="ns-b",
        )
        client_a, client_b = object(), object()

        with patch(
            "application_sdk.execution._temporal.backend.create_temporal_client",
            new=AsyncMock(side_effect=[client_a, client_b]),
        ) as create:
            got_a = await _get_temporal_client(_service_state(app_a))
            got_b = await _get_temporal_client(_service_state(app_b))
            # Cached per service: a second call connects nothing new.
            assert await _get_temporal_client(_service_state(app_a)) is got_a

        assert got_a is client_a
        assert got_b is client_b
        assert [c.args[:2] for c in create.call_args_list] == [
            ("temporal-a:7233", "ns-a"),
            ("temporal-b:7233", "ns-b"),
        ]


class TestServiceShutdown:
    def test_shutdown_stops_the_token_refresher_and_drops_the_client(self) -> None:
        """A service that stops while the process runs on must not leave its
        Temporal auth refresher running: its lifespan shuts the manager down."""
        app = create_app_handler_service(
            _TestHandler(), app_name="svc", temporal_host="temporal:7233"
        )
        state = _service_state(app)
        auth_manager = MagicMock()
        auth_manager.shutdown = AsyncMock()
        connection = SimpleNamespace(client=object(), auth_manager=auth_manager)

        with (
            patch(
                "application_sdk.execution._temporal.auth.connect_temporal_with_auth",
                new=AsyncMock(return_value=connection),
            ),
            TestClient(app) as client,
        ):
            client.portal.call(_get_temporal_client, state)
            assert state.auth_manager is auth_manager
            auth_manager.shutdown.assert_not_awaited()

        auth_manager.shutdown.assert_awaited_once()
        assert state.temporal_client is None
        assert state.auth_manager is None

    def test_shutdown_without_a_client_is_a_no_op(self) -> None:
        app = create_app_handler_service(_TestHandler(), app_name="svc")

        with TestClient(app) as client:
            assert client.get("/health").status_code == 200

        assert _service_state(app).temporal_client is None


def _lifecycle_events(app: FastAPI, events: list[str]) -> tuple[list[str], list[str]]:
    """The events recorded by *app*'s startup, then by its whole lifespan."""
    with TestClient(app):
        started = list(events)
    return started, list(events)


def _event_router(events: list[str]) -> APIRouter:
    """An app router with one sync startup handler and one async shutdown handler."""
    router = APIRouter()
    router.add_event_handler("startup", lambda: events.append("router-startup"))

    async def on_shutdown() -> None:
        events.append("router-shutdown")

    router.add_event_handler("shutdown", on_shutdown)
    return router


class TestServiceLifespanKeepsEventHandlers:
    """The service's lifespan replaces FastAPI's default one, so it must run
    the startup / shutdown handlers that default one would have run."""

    def test_app_event_handlers_run(self) -> None:
        events: list[str] = []

        async def on_startup() -> None:
            events.append("app-startup")

        app = create_app_handler_service(_TestHandler(), app_name="svc")
        app.router.add_event_handler("startup", on_startup)
        app.router.add_event_handler("shutdown", lambda: events.append("app-shutdown"))

        started, finished = _lifecycle_events(app, events)

        assert started == ["app-startup"]
        assert finished == ["app-startup", "app-shutdown"]

    def test_app_router_event_handlers_run_as_under_the_default_lifespan(
        self,
    ) -> None:
        """An app router's handlers run exactly as a plain FastAPI app with
        the default lifespan runs them (which, through ``include_router``,
        is more than once: the service must not change that either way)."""
        expected: list[str] = []
        reference = FastAPI()
        reference.include_router(_event_router(expected))
        expected_started, expected_finished = _lifecycle_events(reference, expected)

        events: list[str] = []
        router = _event_router(events)

        class _RouterHandler(_TestHandler):
            def routers(self) -> Sequence[APIRouter]:
                return [router]

        app = create_app_handler_service(_RouterHandler(), app_name="svc")
        started, finished = _lifecycle_events(app, events)

        assert "router-startup" in expected_started
        assert started == expected_started
        assert finished == expected_finished


def _closable_state() -> tuple[_HandlerServiceState, AsyncMock]:
    """A service state holding a client and an auth manager whose
    ``shutdown`` is recorded."""
    auth_manager = MagicMock()
    auth_manager.shutdown = AsyncMock()
    state = _HandlerServiceState(
        workflow_config=WorkflowClientConfig(),
        temporal_client=MagicMock(),
        auth_manager=auth_manager,
    )
    return state, auth_manager.shutdown


class TestServiceLifespanTeardown:
    """Every teardown step runs, in reverse order, whichever one fails."""

    async def test_mcp_teardown_failure_still_runs_shutdown_hooks_and_closes(
        self,
    ) -> None:
        events: list[str] = []

        @asynccontextmanager
        async def failing_mcp(_: FastAPI) -> AsyncIterator[None]:
            events.append("mcp-up")
            yield
            events.append("mcp-down")
            raise RuntimeError("MCP teardown failed")

        app = FastAPI()
        app.router.add_event_handler("startup", lambda: events.append("startup"))
        app.router.add_event_handler("shutdown", lambda: events.append("shutdown"))
        state, shutdown = _closable_state()

        with pytest.raises(RuntimeError, match="MCP teardown failed"):
            async with _service_lifespan(state, failing_mcp)(app):
                events.append("serving")

        assert events == ["startup", "mcp-up", "serving", "mcp-down", "shutdown"]
        shutdown.assert_awaited_once()
        assert state.temporal_client is None

    async def test_failed_startup_skips_shutdown_hooks_but_closes_the_state(
        self,
    ) -> None:
        """As under FastAPI's default lifespan, shutdown hooks run only once
        startup has; the service's own client is released either way."""
        events: list[str] = []

        def failing_startup() -> None:
            raise RuntimeError("startup failed")

        app = FastAPI()
        app.router.add_event_handler("startup", failing_startup)
        app.router.add_event_handler("shutdown", lambda: events.append("shutdown"))
        state, shutdown = _closable_state()

        with pytest.raises(RuntimeError, match="startup failed"):
            async with _service_lifespan(state, None)(app):
                pass  # pragma: no cover - startup raises first

        assert events == []
        shutdown.assert_awaited_once()

    async def test_failed_shutdown_hook_still_closes_the_state(self) -> None:
        def failing_shutdown() -> None:
            raise RuntimeError("shutdown failed")

        app = FastAPI()
        app.router.add_event_handler("shutdown", failing_shutdown)
        state, shutdown = _closable_state()

        with pytest.raises(RuntimeError, match="shutdown failed"):
            async with _service_lifespan(state, None)(app):
                pass

        shutdown.assert_awaited_once()
