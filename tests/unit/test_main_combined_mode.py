"""Unit tests for ``run_combined_mode``: the worker and handler in one
process, including the Temporal auth path.
"""

from __future__ import annotations

import asyncio
import signal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from application_sdk._loop_stall_watchdog import LoopStallWatchdog
from application_sdk._shutdown_policy import _LoopStallBound
from application_sdk.main import (
    AppConfig,
    _log_exit_deadline_reached,
    run_combined_mode,
)
from tests.unit._main_support import (
    _ACQUIRED_TOKEN,
    _assert_client_built_from_non_default_config,
    _fake_app_class,
    _make_async_cm,
    _non_default_temporal_config,
    _shutdown_wait_returns_at_once,
)

# --------------------------------------------------------------------------- #
# run_combined_mode                                                           #
# --------------------------------------------------------------------------- #


class TestRunCombinedMode:
    """Behavioral tests for run_combined_mode()."""

    @pytest.fixture
    def combined_patches(self):
        infra = MagicMock()
        infra.secret_store = MagicMock()
        infra.storage = MagicMock()

        # uvicorn: serve() is awaitable and returns immediately
        uvicorn_server = MagicMock()
        uvicorn_server.serve = AsyncMock(return_value=None)

        with (
            patch(
                "application_sdk.main._create_infrastructure",
                new_callable=AsyncMock,
                return_value=infra,
            ),
            patch(
                "application_sdk.main.load_app_class",
                return_value=_fake_app_class(),
            ),
            patch("application_sdk.main.validate_app_class"),
            patch(
                "application_sdk.main.load_handler_class",
                return_value=None,
            ),
            patch(
                "application_sdk.execution._temporal.backend.create_temporal_client",
                new_callable=AsyncMock,
            ) as mock_create_client,
            patch(
                "application_sdk.execution._temporal.converter.create_data_converter_for_app"
            ) as mock_converter,
            patch(
                "application_sdk.execution._temporal.worker.create_worker",
                return_value=_make_async_cm(),
            ),
            patch("application_sdk.handler.DefaultHandler"),
            patch(
                "application_sdk.handler.create_app_handler_service"
            ) as mock_create_svc,
            patch("application_sdk.infrastructure.context.set_infrastructure"),
            patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=None,
            ),
            patch(
                "application_sdk.infrastructure.context.close_infrastructure",
                new_callable=AsyncMock,
            ) as mock_close_infra,
            patch(
                "application_sdk.server.health.WorkerHealthServer",
                return_value=_make_async_cm(),
            ) as mock_health,
            patch(
                "application_sdk.main._flush_observability",
                new_callable=AsyncMock,
            ),
            patch("application_sdk.main._install_graceful_signal_handlers"),
            patch("uvicorn.Server", return_value=uvicorn_server),
            patch("uvicorn.Config"),
            _shutdown_wait_returns_at_once(),
        ):
            yield {
                "infra": infra,
                "create_client": mock_create_client,
                "converter": mock_converter,
                "create_svc": mock_create_svc,
                "close_infra": mock_close_infra,
                "uvicorn_server": uvicorn_server,
                "health": mock_health,
            }

    @pytest.fixture
    def auth_manager(self):
        auth_mgr = MagicMock()
        auth_mgr.acquire_initial_token = AsyncMock(return_value=_ACQUIRED_TOKEN)
        auth_mgr.start_background_refresh = MagicMock()
        auth_mgr.shutdown = AsyncMock()
        return auth_mgr

    @pytest.mark.parametrize("auth_enabled", [False, True], ids=["no-auth", "auth"])
    async def test_client_built_from_config_and_token(
        self, combined_patches, auth_manager, auth_enabled: bool
    ) -> None:
        """Host, namespace, TLS, metrics, the app's converter and the acquired
        token all reach create_temporal_client."""
        cfg = _non_default_temporal_config("combined", auth_enabled=auth_enabled)
        with patch(
            "application_sdk.execution._temporal.auth.TemporalAuthManager",
            return_value=auth_manager,
        ):
            await run_combined_mode(cfg)

        _assert_client_built_from_non_default_config(
            combined_patches["create_client"],
            data_converter=combined_patches["converter"].return_value,
            api_key=_ACQUIRED_TOKEN if auth_enabled else None,
        )

    async def test_combined_runs_to_completion(self, combined_patches) -> None:
        """Combined mode creates client, FastAPI app, runs uvicorn, closes infra."""
        cfg = AppConfig(mode="combined", app_module="pkg:FakeApp")
        await run_combined_mode(cfg)
        combined_patches["create_client"].assert_awaited_once()
        combined_patches["create_svc"].assert_called_once()
        kwargs = combined_patches["create_svc"].call_args.kwargs
        assert kwargs["enable_temporal_core_metrics"] is True
        assert kwargs["prometheus_bind_address"] == "127.0.0.1:9464"
        # FND-4644: the handler port's /ready mirrors the co-hosted worker's
        # health server, so both ports give one answer about the pod.
        assert kwargs["worker_health"] is combined_patches["health"].return_value
        # FND-6203: combined mode (local dev, tests) keeps /workflows/v1/start.
        assert kwargs["serve_workflow_start"] is True
        combined_patches["uvicorn_server"].serve.assert_awaited()
        combined_patches["close_infra"].assert_awaited_once()

    @pytest.mark.parametrize(
        ("upload", "opt_in", "served"),
        [
            ("false", None, True),
            ("true", None, False),
            ("true", "true", True),
        ],
        ids=["non-sdr", "sdr", "sdr-opted-in"],
    )
    async def test_sdr_worker_serves_no_handler_route_unless_opted_in(
        self,
        combined_patches,
        monkeypatch: pytest.MonkeyPatch,
        upload: str,
        opt_in: str | None,
        served: bool,
    ) -> None:
        """An SDR worker serves health, readiness and loopback Dapr callbacks only.

        Its Uvicorn then reads the peer from the socket, never X-Forwarded-For,
        since the Dapr callbacks trust a loopback peer.
        """
        monkeypatch.setenv("ENABLE_ATLAN_UPLOAD", upload)
        if opt_in is None:
            monkeypatch.delenv("ATLAN_ENABLE_SDR_HANDLER_ROUTES", raising=False)
        else:
            monkeypatch.setenv("ATLAN_ENABLE_SDR_HANDLER_ROUTES", opt_in)

        with patch("uvicorn.Config") as uvicorn_config:
            await run_combined_mode(
                AppConfig(mode="combined", app_module="pkg:FakeApp")
            )

        kwargs = combined_patches["create_svc"].call_args.kwargs
        assert kwargs["serve_handler_routes"] is served
        assert uvicorn_config.call_args.kwargs["proxy_headers"] is served

    async def test_restarted_pod_holds_the_worker_and_clears_on_drain(
        self, combined_patches
    ) -> None:
        """FND-4097: combined mode takes the OOM-restart hold worker mode has.

        The hold runs before any worker is built, and a worker that drains on
        request removes the marker so the next start is not a restart.
        """
        order: list[str] = []
        with (
            patch(
                "application_sdk.main.restart_marker.wait_if_pod_restarted",
                new=AsyncMock(side_effect=lambda _ev: order.append("hold")),
            ) as hold,
            patch(
                "application_sdk.main.restart_marker.clear",
                side_effect=lambda: order.append("clear"),
            ),
            patch(
                "application_sdk.execution._temporal.worker.create_worker",
                side_effect=lambda *a, **k: (
                    order.append("build_worker") or _make_async_cm()
                ),
            ),
        ):
            await run_combined_mode(
                AppConfig(mode="combined", app_module="pkg:FakeApp")
            )

        hold.assert_awaited_once()
        assert order == ["hold", "build_worker", "clear"]

    async def test_hold_gates_only_the_worker_not_the_http_server(
        self, combined_patches
    ) -> None:
        """While the worker is held, the handler's HTTP server is already serving.

        The hold only returns once ``serve()`` has started, so a bootstrap that
        held before serving (or served only after the worker) never finishes.
        """
        served = asyncio.get_running_loop().create_future()
        combined_patches["uvicorn_server"].serve.side_effect = lambda: (
            served.done() or served.set_result(None)
        )

        async def _hold(_event: asyncio.Event) -> None:
            await served

        with (
            patch(
                "application_sdk.main.restart_marker.wait_if_pod_restarted",
                new=_hold,
            ),
            patch("application_sdk.main.restart_marker.clear") as clear,
        ):
            await asyncio.wait_for(
                run_combined_mode(AppConfig(mode="combined", app_module="pkg:FakeApp")),
                timeout=30,
            )

        clear.assert_called_once()

    async def test_marker_kept_when_the_worker_does_not_drain_cleanly(
        self, combined_patches
    ) -> None:
        """An escape from the supervisor leaves the marker, so the next start
        in this pod counts as a restart."""
        with (
            patch(
                "application_sdk.main.restart_marker.wait_if_pod_restarted",
                new=AsyncMock(),
            ),
            patch("application_sdk.main.restart_marker.clear") as clear,
            patch(
                "application_sdk.main._run_worker_with_restart",
                new=AsyncMock(side_effect=RuntimeError("worker crashed")),
            ),
            pytest.raises(RuntimeError, match="worker crashed"),
        ):
            await run_combined_mode(
                AppConfig(mode="combined", app_module="pkg:FakeApp")
            )

        clear.assert_not_called()

    async def test_exit_deadline_starts_after_drain_before_teardown(
        self, combined_patches
    ) -> None:
        order: list[str] = []
        health_cm = combined_patches["health"].return_value
        health_cm.__aexit__.side_effect = lambda *_: order.append("drained")
        combined_patches["close_infra"].side_effect = lambda: order.append("teardown")

        with patch(
            "application_sdk._shutdown_policy._start_post_drain_exit_deadline",
            side_effect=lambda: order.append("deadline"),
        ):
            await run_combined_mode(
                AppConfig(mode="combined", app_module="pkg:FakeApp"),
                bound_post_drain_exit=True,
            )

        assert order == ["drained", "deadline", "teardown"]

    async def test_exit_deadline_off_when_awaited_directly(
        self, combined_patches
    ) -> None:
        """A caller that awaits the mode and keeps the process gets no timer."""
        with patch(
            "application_sdk._shutdown_policy._start_post_drain_exit_deadline"
        ) as start:
            await run_combined_mode(
                AppConfig(mode="combined", app_module="pkg:FakeApp")
            )

        start.assert_not_called()

    async def test_stall_watchdog_is_set_for_shutdown_only(
        self, combined_patches
    ) -> None:
        """As in worker mode, and uvicorn's own exit handler arms it too: while
        serving, uvicorn replaces the process-level signal handlers."""
        order: list[str] = []
        watchdog = MagicMock(spec=LoopStallWatchdog)
        watchdog.timeout_seconds = 75
        watchdog.install.side_effect = lambda *_: order.append("set for shutdown")
        watchdog.stop.side_effect = lambda: order.append("watchdog off")
        health_cm = combined_patches["health"].return_value
        health_cm.__aexit__.side_effect = lambda *_: order.append("drained")
        uvicorn_server = combined_patches["uvicorn_server"]
        uvicorn_exit = uvicorn_server.handle_exit

        with (
            patch(
                "application_sdk.main.LoopStallWatchdog", return_value=watchdog
            ) as cls,
            patch(
                "application_sdk.main._loop_stall_bound",
                return_value=_LoopStallBound(
                    75, 60, None, overridden=False, exit_by_seconds=300
                ),
            ),
            patch(
                "application_sdk._shutdown_policy._start_post_drain_exit_deadline",
                side_effect=lambda: order.append("deadline"),
            ),
        ):
            await run_combined_mode(
                AppConfig(mode="combined", app_module="pkg:FakeApp"),
                bound_post_drain_exit=True,
            )

        cls.assert_called_once_with(
            75, 300, on_exit_deadline=_log_exit_deadline_reached
        )
        assert order == ["set for shutdown", "drained", "watchdog off", "deadline"]
        uvicorn_server.handle_exit(signal.SIGTERM, None)
        watchdog.on_shutdown_signal.assert_called_once_with()
        uvicorn_exit.assert_called_once_with(signal.SIGTERM, None)

    async def test_stall_watchdog_off_when_awaited_directly(
        self, combined_patches
    ) -> None:
        """It ends the process, so a caller that keeps the process gets none."""
        with patch("application_sdk.main.LoopStallWatchdog") as cls:
            await run_combined_mode(
                AppConfig(mode="combined", app_module="pkg:FakeApp")
            )

        cls.assert_not_called()

    async def test_reuses_existing_infrastructure(self, combined_patches) -> None:
        """If infra is already set, _create_infrastructure must NOT be called."""
        existing = MagicMock()
        existing.secret_store = MagicMock()
        existing.storage = MagicMock()
        cfg = AppConfig(mode="combined", app_module="pkg:FakeApp")
        with (
            patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=existing,
            ),
            patch(
                "application_sdk.main._create_infrastructure",
                new_callable=AsyncMock,
            ) as no_create,
        ):
            await run_combined_mode(cfg)
        no_create.assert_not_awaited()

    async def test_activity_recorder_wired_into_worker(self, combined_patches) -> None:
        """run_combined_mode wires the health server's record_activity into
        create_worker (via the _build_worker factory) so the /live liveness
        window reflects real worker progress in combined mode (BLDX-1552).

        Mirrors TestRunWorkerMode.test_activity_recorder_wired_into_worker so a
        dropped kwarg can't silently disable the liveness window in combined mode."""
        health_cm = _make_async_cm()
        combined_patches["health"].return_value = health_cm

        captured: dict = {}

        def _capture_create_worker(*args, **kwargs):
            captured["on_activity"] = kwargs.get("on_activity")
            return _make_async_cm()

        cfg = AppConfig(mode="combined", app_module="pkg:FakeApp")
        with patch(
            "application_sdk.execution._temporal.worker.create_worker",
            side_effect=_capture_create_worker,
        ):
            await run_combined_mode(cfg)

        from application_sdk.constants import WORKER_LIVENESS_MAX_IDLE_SECONDS

        # Identity check only — that the exact recorder is wired through; the
        # callback's runtime behavior is exercised by the interceptor tests.
        assert captured["on_activity"] is health_cm.record_activity
        # The liveness window must reach the constructor: a dropped kwarg would
        # silently never activate /live yet leave the on_activity wiring intact.
        assert (
            combined_patches["health"].call_args.kwargs["max_idle_seconds"]
            == WORKER_LIVENESS_MAX_IDLE_SECONDS
        )


# --------------------------------------------------------------------------- #
# run_combined_mode — auth path                                               #
# --------------------------------------------------------------------------- #


class TestRunCombinedAuth:
    """Combined mode auth-enabled path."""

    async def test_auth_enabled_acquires_token_and_shuts_down(self) -> None:
        """When auth_enabled, TemporalAuthManager is acquired + shutdown."""
        infra = MagicMock()
        infra.secret_store = MagicMock()
        infra.storage = MagicMock()

        uvicorn_server = MagicMock()
        uvicorn_server.serve = AsyncMock(return_value=None)

        auth_mgr = MagicMock()
        auth_mgr.acquire_initial_token = AsyncMock(return_value="api-key")
        auth_mgr.start_background_refresh = MagicMock()
        auth_mgr.shutdown = AsyncMock()

        cfg = AppConfig(
            mode="combined",
            app_module="pkg:FakeApp",
            auth_enabled=True,
            auth_client_id="cid",
            auth_client_secret="csec",
            auth_token_url="https://x/token",
            auth_base_url="https://x",
        )

        with (
            patch(
                "application_sdk.main._create_infrastructure",
                new_callable=AsyncMock,
                return_value=infra,
            ),
            patch(
                "application_sdk.main.load_app_class",
                return_value=_fake_app_class(),
            ),
            patch("application_sdk.main.validate_app_class"),
            patch("application_sdk.main.load_handler_class", return_value=None),
            patch(
                "application_sdk.execution._temporal.backend.create_temporal_client",
                new_callable=AsyncMock,
            ),
            patch(
                "application_sdk.execution._temporal.converter.create_data_converter_for_app"
            ),
            patch(
                "application_sdk.execution._temporal.worker.create_worker",
                return_value=_make_async_cm(),
            ),
            patch(
                "application_sdk.execution._temporal.auth.TemporalAuthManager",
                return_value=auth_mgr,
            ),
            patch("application_sdk.execution._temporal.auth.TemporalAuthConfig"),
            patch("application_sdk.handler.DefaultHandler"),
            patch("application_sdk.handler.create_app_handler_service"),
            patch("application_sdk.infrastructure.context.set_infrastructure"),
            patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=None,
            ),
            patch(
                "application_sdk.infrastructure.context.close_infrastructure",
                new_callable=AsyncMock,
            ),
            patch(
                "application_sdk.server.health.WorkerHealthServer",
                return_value=_make_async_cm(),
            ),
            patch(
                "application_sdk.main._flush_observability",
                new_callable=AsyncMock,
            ),
            patch("application_sdk.main._install_graceful_signal_handlers"),
            patch("uvicorn.Server", return_value=uvicorn_server),
            patch("uvicorn.Config"),
            _shutdown_wait_returns_at_once(),
        ):
            await run_combined_mode(cfg)

        auth_mgr.acquire_initial_token.assert_awaited_once()
        auth_mgr.start_background_refresh.assert_called_once()
        auth_mgr.shutdown.assert_awaited_once()

    async def test_reconnect_closure_rebinds_client_and_health(self) -> None:
        """Combined-mode reconnect uses the same production helper as worker mode."""
        infra = MagicMock()
        infra.secret_store = MagicMock()
        infra.storage = MagicMock()

        uvicorn_server = MagicMock()
        uvicorn_server.serve = AsyncMock(return_value=None)

        auth_mgr = MagicMock()
        auth_mgr.acquire_initial_token = AsyncMock(
            side_effect=["api-key", "api-key-new"]
        )
        auth_mgr.start_background_refresh = MagicMock()
        auth_mgr.restart_background_refresh = AsyncMock()
        auth_mgr.shutdown = AsyncMock()

        old_client = object()
        new_client = object()
        health_cm = _make_async_cm()
        captured_clients: list[object] = []

        def _capture_create_worker(client, *args, **kwargs):
            captured_clients.append(client)
            return _make_async_cm()

        async def _capture_supervise(**kwargs: Any) -> None:
            build = kwargs["build_worker"]
            build()
            await kwargs["reconnect"]()
            build()

        cfg = AppConfig(
            mode="combined",
            app_module="pkg:FakeApp",
            auth_enabled=True,
            auth_client_id="cid",
            auth_client_secret="csec",
            auth_token_url="https://x/token",
            auth_base_url="https://x",
        )

        with (
            patch(
                "application_sdk.main._create_infrastructure",
                new_callable=AsyncMock,
                return_value=infra,
            ),
            patch(
                "application_sdk.main.load_app_class",
                return_value=_fake_app_class(),
            ),
            patch("application_sdk.main.validate_app_class"),
            patch("application_sdk.main.load_handler_class", return_value=None),
            patch(
                "application_sdk.execution._temporal.backend.create_temporal_client",
                new_callable=AsyncMock,
                side_effect=[old_client, new_client],
            ),
            patch(
                "application_sdk.execution._temporal.converter.create_data_converter_for_app"
            ),
            patch(
                "application_sdk.execution._temporal.worker.create_worker",
                side_effect=_capture_create_worker,
            ),
            patch(
                "application_sdk.execution._temporal.auth.TemporalAuthManager",
                return_value=auth_mgr,
            ),
            patch("application_sdk.execution._temporal.auth.TemporalAuthConfig"),
            patch("application_sdk.handler.DefaultHandler"),
            patch("application_sdk.handler.create_app_handler_service"),
            patch("application_sdk.infrastructure.context.set_infrastructure"),
            patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=None,
            ),
            patch(
                "application_sdk.infrastructure.context.close_infrastructure",
                new_callable=AsyncMock,
            ),
            patch(
                "application_sdk.server.health.WorkerHealthServer",
                return_value=health_cm,
            ),
            patch(
                "application_sdk.main._flush_observability",
                new_callable=AsyncMock,
            ),
            patch("application_sdk.main._install_graceful_signal_handlers"),
            patch("uvicorn.Server", return_value=uvicorn_server),
            patch("uvicorn.Config"),
            patch(
                "application_sdk.execution._temporal.supervisor._supervise_worker",
                side_effect=_capture_supervise,
            ),
        ):
            await run_combined_mode(cfg)

        assert captured_clients == [old_client, new_client]
        auth_mgr.restart_background_refresh.assert_awaited_once_with(new_client)
        health_cm.set_temporal_client.assert_any_call(new_client)
        assert auth_mgr.shutdown.await_count == 1
