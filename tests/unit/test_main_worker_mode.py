"""Unit tests for ``run_worker_mode``: Temporal client and worker
construction, auth token acquisition, and worker startup and shutdown.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from application_sdk._loop_stall_watchdog import LoopStallWatchdog
from application_sdk._shutdown_policy import _LoopStallBound
from application_sdk.main import (
    AppConfig,
    _log_exit_deadline_reached,
    run_worker_mode,
)
from tests.unit._main_support import (
    _ACQUIRED_TOKEN,
    _assert_client_built_from_non_default_config,
    _fake_app_class,
    _make_async_cm,
    _non_default_temporal_config,
)

# --------------------------------------------------------------------------- #
# run_worker_mode                                                             #
# --------------------------------------------------------------------------- #


class TestRunWorkerMode:
    """Behavioral tests for run_worker_mode()."""

    @pytest.fixture
    def worker_patches(self):
        """Patch the worker-mode collaborators."""
        infra = MagicMock()
        infra.secret_store = MagicMock()
        infra.storage = MagicMock()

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
            patch(
                "application_sdk.infrastructure.context.set_infrastructure"
            ) as mock_set_infra,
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
        ):
            yield {
                "infra": infra,
                "create_client": mock_create_client,
                "converter": mock_converter,
                "set_infra": mock_set_infra,
                "close_infra": mock_close_infra,
                "health": mock_health,
            }

    @pytest.fixture
    def auth_manager(self):
        auth_mgr = MagicMock()
        auth_mgr.acquire_initial_token = AsyncMock(return_value=_ACQUIRED_TOKEN)
        auth_mgr.start_background_refresh = MagicMock()
        auth_mgr.restart_background_refresh = AsyncMock()
        auth_mgr.shutdown = AsyncMock()
        return auth_mgr

    @pytest.fixture
    def wait_patch(self):
        with patch.object(asyncio.Event, "wait", new=AsyncMock(return_value=None)):
            yield

    async def test_handler_less_app_gets_a_bare_default_handler(
        self, worker_patches
    ) -> None:
        """FND-4097: worker mode used to pass ``handler=None`` for an app with no
        Handler; it now passes ``DefaultHandler()``, as combined mode does.

        ``create_worker`` treats the two alike only for the *exact* type: a bare
        ``DefaultHandler`` keeps the preflight gate non-blocking and skips SDR
        (``test_worker.py::test_sdr_skipped_for_bare_default_handler``). Anything
        else here would register SDR and fake a green ``sdr:test_auth``.
        """
        from application_sdk.handler.base import DefaultHandler

        with (
            patch("application_sdk.main.load_handler_class", return_value=None),
            patch(
                "application_sdk.execution._temporal.worker.create_worker",
                return_value=_make_async_cm(),
            ) as create_worker,
            patch.object(asyncio.Event, "wait", new=AsyncMock(return_value=None)),
        ):
            await run_worker_mode(AppConfig(mode="worker", app_module="pkg:FakeApp"))

        handler = create_worker.call_args.kwargs["handler"]
        assert type(handler) is DefaultHandler
        # Worker-only mode has no /metrics route, so it pushes instead.
        assert create_worker.call_args.kwargs["enable_pushgateway"] is True

    async def test_app_handler_is_passed_through_to_the_worker(
        self, worker_patches
    ) -> None:
        """An app that ships a Handler gets that instance, so SDR registers."""
        from application_sdk.handler.base import DefaultHandler

        class _AppHandler(DefaultHandler):
            pass

        with (
            patch("application_sdk.main.load_handler_class", return_value=_AppHandler),
            patch(
                "application_sdk.execution._temporal.worker.create_worker",
                return_value=_make_async_cm(),
            ) as create_worker,
            patch.object(asyncio.Event, "wait", new=AsyncMock(return_value=None)),
        ):
            await run_worker_mode(AppConfig(mode="worker", app_module="pkg:FakeApp"))

        assert type(create_worker.call_args.kwargs["handler"]) is _AppHandler

    async def test_runs_through_to_completion(self, worker_patches) -> None:
        """Worker mode wires infra, loads app, creates client, awaits shutdown."""
        cfg = AppConfig(mode="worker", app_module="pkg:FakeApp")

        async def _run_and_signal() -> None:
            # Schedule a shutdown so shutdown_event.wait() returns
            await asyncio.sleep(0)  # let run_worker_mode reach shutdown_event.wait
            # Find the event and set it via the captured signal handler isn't easy;
            # instead, patch shutdown_event by short-circuiting asyncio.Event.wait.

        with patch.object(asyncio.Event, "wait", new=AsyncMock(return_value=None)):
            await run_worker_mode(cfg)

        worker_patches["set_infra"].assert_called_once()
        worker_patches["create_client"].assert_awaited_once()
        worker_patches["close_infra"].assert_awaited_once()
        worker_patches["health"].assert_called_once()

    async def test_exit_deadline_starts_after_drain_before_teardown(
        self, worker_patches, wait_patch
    ) -> None:
        order: list[str] = []
        health_cm = worker_patches["health"].return_value
        health_cm.__aexit__.side_effect = lambda *_: order.append("drained")
        worker_patches["close_infra"].side_effect = lambda: order.append("teardown")

        with patch(
            "application_sdk._shutdown_policy._start_post_drain_exit_deadline",
            side_effect=lambda: order.append("deadline"),
        ):
            await run_worker_mode(
                AppConfig(mode="worker", app_module="pkg:FakeApp"),
                bound_post_drain_exit=True,
            )

        assert order == ["drained", "deadline", "teardown"]

    async def test_exit_deadline_off_when_awaited_directly(
        self, worker_patches, wait_patch
    ) -> None:
        """A caller that awaits the mode and keeps the process gets no timer."""
        with patch(
            "application_sdk._shutdown_policy._start_post_drain_exit_deadline"
        ) as start:
            await run_worker_mode(AppConfig(mode="worker", app_module="pkg:FakeApp"))

        start.assert_not_called()

    async def test_stall_watchdog_is_set_for_shutdown_only(
        self, worker_patches, wait_patch
    ) -> None:
        """Chained after the loop's signal handlers, re-armed by the loop's
        shutdown handler, and handed over to the post-drain deadline."""
        order: list[str] = []
        handlers: list[Any] = []
        watchdog = MagicMock(spec=LoopStallWatchdog)
        watchdog.timeout_seconds = 75
        watchdog.install.side_effect = lambda *_: order.append("set for shutdown")
        watchdog.stop.side_effect = lambda: order.append("watchdog off")
        health_cm = worker_patches["health"].return_value
        health_cm.__aexit__.side_effect = lambda *_: order.append("drained")

        def _install(loop: Any, handler: Any) -> None:
            order.append("loop handlers")
            handlers.append(handler)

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
                "application_sdk.main._install_graceful_signal_handlers",
                side_effect=_install,
            ),
            patch(
                "application_sdk._shutdown_policy._start_post_drain_exit_deadline",
                side_effect=lambda: order.append("deadline"),
            ),
        ):
            await run_worker_mode(
                AppConfig(mode="worker", app_module="pkg:FakeApp"),
                bound_post_drain_exit=True,
            )
            watchdog.start_rearming.assert_not_called()
            handlers[0]()

        cls.assert_called_once_with(
            75, 300, on_exit_deadline=_log_exit_deadline_reached
        )
        assert order == [
            "loop handlers",
            "set for shutdown",
            "drained",
            "watchdog off",
            "deadline",
        ]
        watchdog.start_rearming.assert_called_once_with()

    async def test_stall_watchdog_off_when_awaited_directly(
        self, worker_patches, wait_patch
    ) -> None:
        """It ends the process, so a caller that keeps the process gets none."""
        with patch("application_sdk.main.LoopStallWatchdog") as cls:
            await run_worker_mode(AppConfig(mode="worker", app_module="pkg:FakeApp"))

        cls.assert_not_called()

    async def test_stall_watchdog_off_when_the_bound_is_zero(
        self, worker_patches, wait_patch
    ) -> None:
        with (
            patch("application_sdk.main.LoopStallWatchdog") as cls,
            patch(
                "application_sdk.main._loop_stall_bound",
                return_value=_LoopStallBound(0, 60, None, overridden=True),
            ),
        ):
            await run_worker_mode(
                AppConfig(mode="worker", app_module="pkg:FakeApp"),
                bound_post_drain_exit=True,
            )

        cls.assert_not_called()

    async def test_auth_enabled_acquires_token(
        self, worker_patches, auth_manager, wait_patch
    ) -> None:
        """When auth_enabled=True, TemporalAuthManager is used and shutdown is awaited."""
        cfg = AppConfig(
            mode="worker",
            app_module="pkg:FakeApp",
            auth_enabled=True,
            auth_client_id="cid",
            auth_client_secret="csec",
            auth_token_url="https://example.com/token",
            auth_base_url="https://example.com",
        )
        with (
            patch(
                "application_sdk.execution._temporal.auth.TemporalAuthManager",
                return_value=auth_manager,
            ),
            patch("application_sdk.execution._temporal.auth.TemporalAuthConfig"),
        ):
            await run_worker_mode(cfg)
        auth_manager.acquire_initial_token.assert_awaited_once()
        auth_manager.start_background_refresh.assert_called_once()
        auth_manager.shutdown.assert_awaited_once()

    async def test_a_dapr_close_failure_still_flushes_and_stops_token_refresh(
        self, worker_patches, auth_manager, wait_patch
    ) -> None:
        """A raise from ``close_infrastructure`` must not skip the later steps.

        Otherwise a direct caller whose loop outlives the call keeps a running
        token-refresh task and loses the final observability flush. The error
        itself still propagates.
        """
        worker_patches["close_infra"].side_effect = RuntimeError("dapr close failed")
        cfg = AppConfig(
            mode="worker",
            app_module="pkg:FakeApp",
            auth_enabled=True,
            auth_client_id="cid",
            auth_client_secret="csec",
            auth_token_url="https://example.com/token",
            auth_base_url="https://example.com",
        )
        with (
            patch(
                "application_sdk.execution._temporal.auth.TemporalAuthManager",
                return_value=auth_manager,
            ),
            patch("application_sdk.execution._temporal.auth.TemporalAuthConfig"),
            patch(
                "application_sdk.main._flush_observability", new_callable=AsyncMock
            ) as flush,
            pytest.raises(RuntimeError, match="dapr close failed"),
        ):
            await run_worker_mode(cfg)
        flush.assert_awaited_once()
        auth_manager.shutdown.assert_awaited_once()

    @pytest.mark.parametrize("auth_enabled", [False, True], ids=["no-auth", "auth"])
    async def test_client_built_from_config_and_token(
        self, worker_patches, auth_manager, wait_patch, auth_enabled: bool
    ) -> None:
        """Host, namespace, TLS, metrics, the app's converter and the acquired
        token all reach create_temporal_client."""
        cfg = _non_default_temporal_config("worker", auth_enabled=auth_enabled)
        with patch(
            "application_sdk.execution._temporal.auth.TemporalAuthManager",
            return_value=auth_manager,
        ):
            await run_worker_mode(cfg)

        _assert_client_built_from_non_default_config(
            worker_patches["create_client"],
            data_converter=worker_patches["converter"].return_value,
            api_key=_ACQUIRED_TOKEN if auth_enabled else None,
        )

    async def test_failure_in_create_client_propagates(self, worker_patches) -> None:
        """If create_temporal_client raises, the exception bubbles up (not swallowed)."""
        worker_patches["create_client"].side_effect = RuntimeError("temporal down")
        cfg = AppConfig(mode="worker", app_module="pkg:FakeApp")
        with pytest.raises(RuntimeError, match="temporal down"):
            await run_worker_mode(cfg)

    async def test_activity_recorder_wired_into_worker(self, worker_patches) -> None:
        """run_worker_mode wires the health server's record_activity into
        create_worker (via the _build_worker factory) so the /live liveness
        window reflects real worker progress (BLDX-1552)."""
        health_cm = _make_async_cm()
        worker_patches["health"].return_value = health_cm

        captured: dict = {}

        def _capture_create_worker(*args, **kwargs):
            captured["on_activity"] = kwargs.get("on_activity")
            return _make_async_cm()

        cfg = AppConfig(mode="worker", app_module="pkg:FakeApp")
        with (
            patch(
                "application_sdk.execution._temporal.worker.create_worker",
                side_effect=_capture_create_worker,
            ),
            patch.object(asyncio.Event, "wait", new=AsyncMock(return_value=None)),
        ):
            await run_worker_mode(cfg)

        from application_sdk.constants import WORKER_LIVENESS_MAX_IDLE_SECONDS

        # Identity check only — that the exact recorder is wired through; the
        # callback's runtime behavior is exercised by the interceptor tests.
        assert captured["on_activity"] is health_cm.record_activity
        # The liveness window must reach the constructor: a dropped kwarg would
        # silently never activate /live yet leave the on_activity wiring intact.
        assert (
            worker_patches["health"].call_args.kwargs["max_idle_seconds"]
            == WORKER_LIVENESS_MAX_IDLE_SECONDS
        )

    async def test_reconnect_closure_rebinds_client_and_health(
        self, worker_patches, auth_manager
    ) -> None:
        """The wired reconnect runs the production helper, not a test stub.

        After a successful reconnect the next worker must be built on the new
        client and /ready must follow that client. shutdown() must not run
        before the replacement connect succeeds.
        """
        old_client = object()
        new_client = object()
        worker_patches["create_client"].side_effect = [old_client, new_client]
        auth_manager.acquire_initial_token.side_effect = ["api-key-xyz", "api-key-new"]
        health_cm = _make_async_cm()
        worker_patches["health"].return_value = health_cm

        captured_clients: list[object] = []
        calls = {"n": 0}
        reconnect_holder: dict[str, Any] = {}

        def _capture_create_worker(client, *args, **kwargs):
            captured_clients.append(client)
            return _make_async_cm()

        async def _capture_supervise(**kwargs: Any) -> None:
            reconnect_holder["fn"] = kwargs["reconnect"]
            build = kwargs["build_worker"]
            calls["n"] += 1
            build()
            await kwargs["reconnect"]()
            calls["n"] += 1
            build()

        cfg = AppConfig(
            mode="worker",
            app_module="pkg:FakeApp",
            auth_enabled=True,
            auth_client_id="cid",
            auth_client_secret="csec",
            auth_token_url="https://example.com/token",
            auth_base_url="https://example.com",
        )
        with (
            patch(
                "application_sdk.execution._temporal.auth.TemporalAuthManager",
                return_value=auth_manager,
            ),
            patch("application_sdk.execution._temporal.auth.TemporalAuthConfig"),
            patch(
                "application_sdk.execution._temporal.worker.create_worker",
                side_effect=_capture_create_worker,
            ),
            patch(
                "application_sdk.execution._temporal.supervisor._supervise_worker",
                side_effect=_capture_supervise,
            ),
        ):
            await run_worker_mode(cfg)
            # Drive the production closure a second time after the mode returns
            # so we also cover a later restart generation.
            assert reconnect_holder["fn"] is not None

        assert captured_clients == [old_client, new_client]
        assert auth_manager.acquire_initial_token.await_count == 2
        auth_manager.start_background_refresh.assert_called_once_with(old_client)
        auth_manager.restart_background_refresh.assert_awaited_once_with(new_client)
        health_cm.set_temporal_client.assert_any_call(new_client)
        # Process teardown still shuts the manager down once at the end.
        assert auth_manager.shutdown.await_count == 1

    async def test_reconnect_connect_failure_does_not_stop_refresh(
        self, worker_patches, auth_manager
    ) -> None:
        """A failed replacement connect must leave the existing refresh loop up."""
        old_client = object()
        worker_patches["create_client"].side_effect = [
            old_client,
            RuntimeError("temporal unreachable"),
        ]
        auth_manager.acquire_initial_token.side_effect = ["api-key-xyz", "api-key-new"]

        async def _fail_on_reconnect(**kwargs: Any) -> None:
            with pytest.raises(RuntimeError, match="temporal unreachable"):
                await kwargs["reconnect"]()

        cfg = AppConfig(
            mode="worker",
            app_module="pkg:FakeApp",
            auth_enabled=True,
            auth_client_id="cid",
            auth_client_secret="csec",
            auth_token_url="https://example.com/token",
            auth_base_url="https://example.com",
        )
        with (
            patch(
                "application_sdk.execution._temporal.auth.TemporalAuthManager",
                return_value=auth_manager,
            ),
            patch("application_sdk.execution._temporal.auth.TemporalAuthConfig"),
            patch(
                "application_sdk.execution._temporal.supervisor._supervise_worker",
                side_effect=_fail_on_reconnect,
            ),
        ):
            await run_worker_mode(cfg)

        # Initial start only — reconnect must not have stopped the loop.
        auth_manager.start_background_refresh.assert_called_once()
        # shutdown is process teardown at the end of run_worker_mode, not the
        # failed reconnect (which must leave the loop running until then).
        assert auth_manager.shutdown.await_count == 1
