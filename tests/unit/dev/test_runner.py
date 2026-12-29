"""Unit tests for ``run_dev_combined`` (``application_sdk.dev._runner``).

Moved from ``tests/unit/test_main.py`` with the code (FND-4689). ``run_combined_mode``
is still patched on ``application_sdk.main``: the runner resolves it from there at
call time."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import warnings
import weakref
from unittest import mock
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from application_sdk import _env
from application_sdk.dev import _runner
from application_sdk.main import run_dev_combined
from tests.unit.private_stdlib import private_stdlib

_TIMEOUT = 5.0


def _fake_app_class() -> mock.MagicMock:
    """Build a fake App class with attributes the run modes read."""
    cls = mock.MagicMock()
    cls._app_name = "fake-app"
    cls._app_version = "1.0.0"
    cls.__name__ = "FakeApp"
    cls.__module__ = "fake_pkg.fake_app"
    return cls


# --------------------------------------------------------------------------- #
# run_dev_combined                                                            #
# --------------------------------------------------------------------------- #


@pytest.fixture
def _stub_embedded_daemons():
    """Replace the daprd + Temporal context managers with no-ops.

    ``run_dev_combined`` unconditionally wraps its body in ``embedded_dapr``
    and ``embedded_runtime``; without this stub each unit test would try to
    download daprd from the internet and spawn subprocesses. We swap in
    minimal async context managers that yield the dataclasses the body
    expects but do no actual work.
    """
    from contextlib import asynccontextmanager

    from application_sdk.dev._dapr import EmbeddedDapr
    from application_sdk.dev._embedded import EmbeddedRuntime

    captured_runtime_kwargs: list[dict[str, object]] = []

    @asynccontextmanager
    async def _fake_dapr(**_kwargs):
        yield EmbeddedDapr(
            http_port=3500, grpc_port=50001, components_dir="/tmp/fake-components"
        )

    @asynccontextmanager
    async def _fake_runtime(**_kwargs):
        captured_runtime_kwargs.append(_kwargs)
        temporal_ui = bool(_kwargs.get("temporal_ui", False))
        temporal_ui_port = _kwargs.get("temporal_ui_port")
        resolved_ui_port = temporal_ui_port if temporal_ui_port is not None else 8233
        ui_url = f"http://127.0.0.1:{resolved_ui_port}" if temporal_ui else None
        yield EmbeddedRuntime(host="127.0.0.1:7233", namespace="default", ui_url=ui_url)

    # ``run_dev_combined`` does ``from application_sdk.dev import embedded_dapr,
    # embedded_runtime`` lazily inside the function body, so patch them on the
    # source module — not on ``application_sdk.dev._runner``.
    with (
        patch("application_sdk.dev.embedded_dapr", _fake_dapr),
        patch("application_sdk.dev.embedded_runtime", _fake_runtime),
    ):
        yield captured_runtime_kwargs


class TestRunDevCombined:
    """Behavioral tests for run_dev_combined()."""

    @pytest.fixture(autouse=True)
    def _stub_daemons(self, _stub_embedded_daemons):
        """Stub the embedded daprd + Temporal context managers for every test in this class."""

    async def test_credentials_path_schedules_provision_task(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """When credentials are provided, a background provisioning task is scheduled."""
        monkeypatch.setenv("DAPR_HTTP_PORT", "3500")
        captured: list[object] = []

        def _capture_task(coro):
            captured.append(coro)
            # Close it so we don't get a "never awaited" warning
            coro.close()
            return MagicMock()

        with (
            patch(
                "application_sdk.dev._runner._create_infrastructure",
                new_callable=AsyncMock,
                return_value=MagicMock(),
            ),
            patch("application_sdk.infrastructure.context.set_infrastructure"),
            patch(
                "application_sdk.main.run_combined_mode",
                new_callable=AsyncMock,
            ),
            private_stdlib("application_sdk.dev._runner", "asyncio") as local_asyncio,
            patch.object(local_asyncio, "create_task", side_effect=_capture_task),
        ):
            await run_dev_combined(
                _fake_app_class(),
                credentials={"host": "h", "port": "5432"},
                example_input={"connection": {"connection_name": "c"}},
            )

        assert len(captured) == 1, "credentials path must schedule provisioning task"

    async def test_no_credentials_prints_dev_banner(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """When no credentials, a banner with usage hints is printed to stdout."""
        monkeypatch.setenv("DAPR_HTTP_PORT", "3500")
        with (
            patch(
                "application_sdk.dev._runner._create_infrastructure",
                new_callable=AsyncMock,
                return_value=MagicMock(),
            ),
            patch("application_sdk.infrastructure.context.set_infrastructure"),
            patch(
                "application_sdk.main.run_combined_mode",
                new_callable=AsyncMock,
            ),
        ):
            await run_dev_combined(_fake_app_class(), host="127.0.0.1", port=8000)
        out = capsys.readouterr().out
        assert "Dev server running" in out
        assert "/workflows/v1/start" in out

    @pytest.mark.parametrize(
        ("kwargs", "warns"),
        [
            ({"credential_stores": {"default": MagicMock()}}, True),
            ({"credential_stores": None}, True),
            ({}, False),
        ],
        ids=["passed", "passed-none", "omitted"],
    )
    async def test_credential_stores_warns_and_is_not_used(
        self,
        monkeypatch: pytest.MonkeyPatch,
        kwargs: dict[str, object],
        warns: bool,
    ) -> None:
        """``credential_stores`` is ignored: passing it warns, and infra never sees it."""
        monkeypatch.setenv("DAPR_HTTP_PORT", "3500")
        with (
            patch(
                "application_sdk.dev._runner._create_infrastructure",
                new_callable=AsyncMock,
                return_value=MagicMock(),
            ) as create_infra,
            patch("application_sdk.infrastructure.context.set_infrastructure"),
            patch(
                "application_sdk.main.run_combined_mode",
                new_callable=AsyncMock,
            ),
            warnings.catch_warnings(record=True) as caught,
        ):
            warnings.simplefilter("always")
            await run_dev_combined(_fake_app_class(), **kwargs)  # type: ignore[arg-type]

        deprecations = [
            w
            for w in caught
            if issubclass(w.category, DeprecationWarning)
            and "credential_stores" in str(w.message)
        ]
        assert len(deprecations) == (1 if warns else 0)
        create_infra.assert_awaited_once_with()

    async def test_example_input_is_rendered_in_banner(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """example_input shows up as JSON in the banner curl example."""
        monkeypatch.setenv("DAPR_HTTP_PORT", "3500")
        with (
            patch(
                "application_sdk.dev._runner._create_infrastructure",
                new_callable=AsyncMock,
                return_value=MagicMock(),
            ),
            patch("application_sdk.infrastructure.context.set_infrastructure"),
            patch(
                "application_sdk.main.run_combined_mode",
                new_callable=AsyncMock,
            ),
        ):
            await run_dev_combined(
                _fake_app_class(),
                example_input={"connection": {"connection_name": "abc"}},
            )
        out = capsys.readouterr().out
        assert "abc" in out

    async def test_temporal_ui_options_are_passed_to_embedded_runtime(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        _stub_embedded_daemons: list[dict[str, object]],
    ) -> None:
        """Temporal UI options are forwarded and the UI URL is printed."""
        monkeypatch.setenv("DAPR_HTTP_PORT", "3500")
        with (
            patch(
                "application_sdk.dev._runner._create_infrastructure",
                new_callable=AsyncMock,
                return_value=MagicMock(),
            ),
            patch("application_sdk.infrastructure.context.set_infrastructure"),
            patch(
                "application_sdk.main.run_combined_mode",
                new_callable=AsyncMock,
            ),
        ):
            await run_dev_combined(
                _fake_app_class(),
                temporal_ui=True,
                temporal_ui_port=8233,
            )

        assert _stub_embedded_daemons[-1]["temporal_ui"] is True
        assert _stub_embedded_daemons[-1]["temporal_ui_port"] == 8233
        assert "Temporal UI running at http://127.0.0.1:8233" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# run_dev_combined — _provision_and_start inner-function                      #
# --------------------------------------------------------------------------- #


class TestRunDevCombinedProvisioning:
    """Exercise the inner _provision_and_start coroutine in the credentials path."""

    @pytest.fixture(autouse=True)
    def _stub_daemons(self, _stub_embedded_daemons):
        """Stub the embedded daprd + Temporal context managers for every test in this class."""

    async def test_provision_and_start_posts_creds_and_workflow(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The captured provisioning coroutine POSTs to local-vault then /start."""
        monkeypatch.setenv("DAPR_HTTP_PORT", "3500")

        captured: list[object] = []

        def _capture_task(coro):
            captured.append(coro)
            return MagicMock()

        # Build a fake httpx.AsyncClient that records calls
        fake_client = AsyncMock()
        fake_client.__aenter__.return_value = fake_client
        fake_client.__aexit__.return_value = None

        # Health check returns 200 immediately
        health_resp = MagicMock(status_code=200)
        fake_client.get = AsyncMock(return_value=health_resp)

        # local-vault POST
        cred_resp = MagicMock()
        cred_resp.json = MagicMock(
            return_value={"data": {"credential_guid": "cred-123"}}
        )
        # workflow start POST
        wf_resp = MagicMock()
        wf_resp.json = MagicMock(
            return_value={"data": {"workflow_id": "wf-1", "run_id": "run-1"}}
        )
        fake_client.post = AsyncMock(side_effect=[cred_resp, wf_resp])

        with (
            patch(
                "application_sdk.dev._runner._create_infrastructure",
                new_callable=AsyncMock,
                return_value=MagicMock(),
            ),
            patch("application_sdk.infrastructure.context.set_infrastructure"),
            patch(
                "application_sdk.main.run_combined_mode",
                new_callable=AsyncMock,
            ),
            private_stdlib("application_sdk.dev._runner", "asyncio") as local_asyncio,
            patch.object(local_asyncio, "create_task", side_effect=_capture_task),
            patch("httpx.AsyncClient", return_value=fake_client),
            patch("application_sdk.dev._runner.logger"),
        ):
            await run_dev_combined(
                _fake_app_class(),
                credentials={"host": "h"},
                example_input={"connection": {"connection_name": "c"}},
                host="127.0.0.1",
                port=8765,
            )

            # The captured coroutine is _provision_and_start — drive it inside the patches
            assert len(captured) == 1
            await captured[0]

        # Cred POST and workflow POST must both have happened
        post_urls = [c.args[0] for c in fake_client.post.call_args_list if c.args]
        assert any("local-vault" in u for u in post_urls)
        assert any("/workflows/v1/start" in u for u in post_urls)

        # The credential_guid from /local-vault must be injected into the workflow body
        wf_body = fake_client.post.call_args_list[1].kwargs["json"]
        assert wf_body["credential_guid"] == "cred-123"
        assert wf_body["connection"]["connection_name"] == "c"

    async def test_provision_health_poll_swallowed_continues(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Health-check failures are swallowed so provisioning still proceeds."""
        monkeypatch.setenv("DAPR_HTTP_PORT", "3500")

        captured: list[object] = []

        def _capture_task(coro):
            captured.append(coro)
            return MagicMock()

        fake_client = AsyncMock()
        fake_client.__aenter__.return_value = fake_client
        fake_client.__aexit__.return_value = None
        # Health check raises every time — provisioning must still proceed
        # (after the loop exits) and POST creds + start workflow.
        fake_client.get = AsyncMock(side_effect=Exception("connection refused"))
        cred_resp = MagicMock()
        cred_resp.json = MagicMock(return_value={"credential_guid": "g1"})
        wf_resp = MagicMock()
        wf_resp.json = MagicMock(
            return_value={"data": {"workflow_id": "w", "run_id": "r"}}
        )
        fake_client.post = AsyncMock(side_effect=[cred_resp, wf_resp])

        with (
            patch(
                "application_sdk.dev._runner._create_infrastructure",
                new_callable=AsyncMock,
                return_value=MagicMock(),
            ),
            patch("application_sdk.infrastructure.context.set_infrastructure"),
            patch(
                "application_sdk.main.run_combined_mode",
                new_callable=AsyncMock,
            ),
            private_stdlib("application_sdk.dev._runner", "asyncio") as local_asyncio,
            patch.object(local_asyncio, "create_task", side_effect=_capture_task),
            patch("httpx.AsyncClient", return_value=fake_client),
            # Make asyncio.sleep instant
            patch.object(local_asyncio, "sleep", new_callable=AsyncMock),
            patch("application_sdk.dev._runner.logger"),
        ):
            await run_dev_combined(
                _fake_app_class(),
                credentials={"host": "h"},
            )
            assert len(captured) == 1
            await captured[0]

        assert fake_client.post.await_count == 2

    @staticmethod
    async def _drive_provisioning(
        monkeypatch: pytest.MonkeyPatch, post_responses: list[MagicMock]
    ) -> tuple[AsyncMock, MagicMock]:
        """Run ``_provision_and_start`` against canned POST responses."""
        monkeypatch.setenv("DAPR_HTTP_PORT", "3500")
        captured: list[object] = []

        def _capture_task(coro):
            captured.append(coro)
            return MagicMock()

        fake_client = AsyncMock()
        fake_client.__aenter__.return_value = fake_client
        fake_client.__aexit__.return_value = None
        fake_client.get = AsyncMock(return_value=MagicMock(status_code=200))
        fake_client.post = AsyncMock(side_effect=post_responses)

        with (
            patch(
                "application_sdk.dev._runner._create_infrastructure",
                new_callable=AsyncMock,
                return_value=MagicMock(),
            ),
            patch("application_sdk.infrastructure.context.set_infrastructure"),
            patch("application_sdk.main.run_combined_mode", new_callable=AsyncMock),
            private_stdlib("application_sdk.dev._runner", "asyncio") as local_asyncio,
            patch.object(local_asyncio, "create_task", side_effect=_capture_task),
            patch("httpx.AsyncClient", return_value=fake_client),
            patch("application_sdk.dev._runner.logger") as log,
        ):
            await run_dev_combined(_fake_app_class(), credentials={"host": "h"})
            assert len(captured) == 1
            await captured[0]
        return fake_client, log

    async def test_rejected_provisioning_does_not_start_the_workflow(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A 403 from local-vault (non-local deployment) stops before /start."""
        rejected = MagicMock(status_code=403, is_success=False)
        rejected.json = MagicMock(return_value={"detail": "forbidden"})

        client, log = await self._drive_provisioning(monkeypatch, [rejected])

        assert client.post.await_count == 1
        assert "HTTP %d" in log.error.call_args.args[0]
        assert 403 in log.error.call_args.args
        assert "Workflow started" not in capsys.readouterr().out

    async def test_provisioning_without_a_guid_does_not_start_the_workflow(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        empty = MagicMock(status_code=200, is_success=True)
        empty.json = MagicMock(return_value={"data": {}})

        client, log = await self._drive_provisioning(monkeypatch, [empty])

        assert client.post.await_count == 1
        assert "no credential_guid" in log.error.call_args.args[0]

    async def test_failed_start_is_not_reported_as_started(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        cred = MagicMock(status_code=200, is_success=True)
        cred.json = MagicMock(return_value={"credential_guid": "g1"})
        failed = MagicMock(status_code=500, is_success=False)

        client, log = await self._drive_provisioning(monkeypatch, [cred, failed])

        assert client.post.await_count == 2
        assert "Workflow start failed" in log.error.call_args.args[0]
        failed.json.assert_not_called()
        assert "Workflow started" not in capsys.readouterr().out


class TestRunDevCombinedProvisionTaskIsHeld:
    """The provisioning task is held strongly until done, and its failure is logged.

    The event loop references a task only weakly. A fire-and-forget task that
    awaits a future nothing else holds is a garbage cycle, and ``gc.collect()``
    destroys it mid-await: provisioning would silently never finish.
    """

    @pytest.fixture(autouse=True)
    def _stub_daemons(self, _stub_embedded_daemons):
        """Stub the embedded daprd + Temporal context managers for every test in this class."""

    @pytest.fixture(autouse=True)
    def _fresh_task_set(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Other tests stub ``create_task`` with mocks that never finish; start empty."""
        monkeypatch.setattr(_runner, "_PROVISION_TASKS", set())

    @staticmethod
    def _patches(fake_client: AsyncMock) -> contextlib.ExitStack:
        stack = contextlib.ExitStack()
        stack.enter_context(
            patch(
                "application_sdk.dev._runner._create_infrastructure",
                new_callable=AsyncMock,
                return_value=MagicMock(),
            )
        )
        stack.enter_context(
            patch("application_sdk.infrastructure.context.set_infrastructure")
        )
        stack.enter_context(
            patch("application_sdk.main.run_combined_mode", new_callable=AsyncMock)
        )
        stack.enter_context(patch("httpx.AsyncClient", return_value=fake_client))
        return stack

    @staticmethod
    def _fake_client() -> AsyncMock:
        fake_client = AsyncMock()
        fake_client.__aenter__.return_value = fake_client
        fake_client.__aexit__.return_value = None
        cred = MagicMock(status_code=200, is_success=True)
        cred.json = MagicMock(return_value={"credential_guid": "g1"})
        started = MagicMock(status_code=200, is_success=True)
        started.json = MagicMock(
            return_value={"data": {"workflow_id": "wf-1", "run_id": "run-1"}}
        )
        fake_client.post = AsyncMock(side_effect=[cred, started])
        return fake_client

    async def test_provisioning_survives_garbage_collection(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("DAPR_HTTP_PORT", "3500")
        fake_client = self._fake_client()
        # The /health poll awaits a future only the task itself references, so
        # the task is collectable unless something holds it.
        health_future: list[weakref.ref[asyncio.Future[MagicMock]]] = []

        async def _health(*_args: object, **_kwargs: object) -> MagicMock:
            future: asyncio.Future[MagicMock] = (
                asyncio.get_running_loop().create_future()
            )
            health_future.append(weakref.ref(future))
            return await future

        fake_client.get = _health

        with self._patches(fake_client), patch("application_sdk.dev._runner.logger"):
            await run_dev_combined(_fake_app_class(), credentials={"host": "h"})
            async with asyncio.timeout(_TIMEOUT):
                while not health_future:
                    await asyncio.sleep(0)

            gc.collect()

            future = health_future[0]()
            assert future is not None, (
                "the provisioning task was garbage-collected mid-await"
            )
            future.set_result(MagicMock(status_code=200))
            async with asyncio.timeout(_TIMEOUT):
                while fake_client.post.await_count < 2 or _runner._PROVISION_TASKS:
                    await asyncio.sleep(0)

        assert fake_client.post.call_args_list[1].kwargs["json"] == {
            "credential_guid": "g1"
        }

    async def test_a_provisioning_crash_is_logged(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("DAPR_HTTP_PORT", "3500")
        fake_client = self._fake_client()
        fake_client.get = AsyncMock(return_value=MagicMock(status_code=200))
        boom = RuntimeError("boom")
        fake_client.post = AsyncMock(side_effect=boom)

        with (
            self._patches(fake_client),
            patch("application_sdk.dev._runner.logger") as log,
        ):
            await run_dev_combined(_fake_app_class(), credentials={"host": "h"})
            async with asyncio.timeout(_TIMEOUT):
                while _runner._PROVISION_TASKS:
                    await asyncio.sleep(0)

        log.error.assert_called_once()
        assert log.error.call_args.kwargs["exc_info"] is boom


class TestRunDevCombinedNamespace:
    """The embedded runtime boots in the namespace AppConfig would resolve."""

    @pytest.mark.parametrize(
        ("env", "expected"),
        [
            ({"ATLAN_TEMPORAL_NAMESPACE": "ci"}, "ci"),
            ({"ATLAN_WORKFLOW_NAMESPACE": "legacy"}, "legacy"),
            (
                {
                    "ATLAN_TEMPORAL_NAMESPACE": "ci",
                    "ATLAN_WORKFLOW_NAMESPACE": "legacy",
                },
                "ci",
            ),
            ({}, "default"),
        ],
    )
    async def test_namespace_env_vars_reach_the_embedded_runtime(
        self,
        monkeypatch: pytest.MonkeyPatch,
        _stub_embedded_daemons: list[dict[str, object]],
        env: dict[str, str],
        expected: str,
    ) -> None:
        monkeypatch.setenv("DAPR_HTTP_PORT", "3500")
        monkeypatch.delenv("ATLAN_TEMPORAL_NAMESPACE", raising=False)
        monkeypatch.delenv("ATLAN_WORKFLOW_NAMESPACE", raising=False)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        with (
            patch(
                "application_sdk.dev._runner._create_infrastructure",
                new_callable=AsyncMock,
                return_value=MagicMock(),
            ),
            patch("application_sdk.infrastructure.context.set_infrastructure"),
            patch("application_sdk.main.run_combined_mode", new_callable=AsyncMock),
        ):
            await run_dev_combined(_fake_app_class())

        assert _stub_embedded_daemons[-1]["namespace"] == expected

    async def test_explicit_namespace_beats_the_env(
        self,
        monkeypatch: pytest.MonkeyPatch,
        _stub_embedded_daemons: list[dict[str, object]],
    ) -> None:
        monkeypatch.setenv("DAPR_HTTP_PORT", "3500")
        monkeypatch.setenv("ATLAN_TEMPORAL_NAMESPACE", "ci")
        with (
            patch(
                "application_sdk.dev._runner._create_infrastructure",
                new_callable=AsyncMock,
                return_value=MagicMock(),
            ),
            patch("application_sdk.infrastructure.context.set_infrastructure"),
            patch("application_sdk.main.run_combined_mode", new_callable=AsyncMock),
        ):
            await run_dev_combined(_fake_app_class(), temporal_namespace="kwarg")

        assert _stub_embedded_daemons[-1]["namespace"] == "kwarg"


class TestRunDevCombinedLocalVaultOptIn:
    """run_dev_combined opts the handler in to the dev-only local-vault route (FND-6129)."""

    @pytest.fixture(autouse=True)
    def _stub_daemons(self, _stub_embedded_daemons):
        """Stub the embedded daprd + Temporal context managers for every test in this class."""

    async def _run(self, monkeypatch: pytest.MonkeyPatch) -> str | None:
        """Run run_dev_combined; return the opt-in as run_combined_mode saw it."""
        import os

        monkeypatch.setenv("DAPR_HTTP_PORT", "3500")
        seen: list[str | None] = []

        async def _record(_config: object) -> None:
            seen.append(os.environ.get("ATLAN_ENABLE_DEV_LOCAL_VAULT"))

        with (
            patch(
                "application_sdk.dev._runner._create_infrastructure",
                new_callable=AsyncMock,
                return_value=MagicMock(),
            ),
            patch("application_sdk.infrastructure.context.set_infrastructure"),
            patch("application_sdk.main.run_combined_mode", side_effect=_record),
        ):
            await run_dev_combined(_fake_app_class(), host="127.0.0.1", port=8000)
        assert len(seen) == 1
        return seen[0]

    @pytest.mark.parametrize(
        "preset", [None, "", "  "], ids=["unset", "empty", "blank"]
    )
    async def test_sets_the_opt_in_before_the_service_starts(
        self, monkeypatch: pytest.MonkeyPatch, preset: str | None
    ) -> None:
        """An empty value is not an opt-out: the SDK reads it as unset."""
        if preset is None:
            monkeypatch.delenv("ATLAN_ENABLE_DEV_LOCAL_VAULT", raising=False)
        else:
            monkeypatch.setenv("ATLAN_ENABLE_DEV_LOCAL_VAULT", preset)
        assert await self._run(monkeypatch) == "true"

    async def test_keeps_an_explicit_opt_out(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ATLAN_ENABLE_DEV_LOCAL_VAULT", "false")
        assert await self._run(monkeypatch) == "false"


class TestRunDevCombinedSdrHandlerRoutes:
    """run_dev_combined keeps the handler routes on when the run sets ENABLE_ATLAN_UPLOAD."""

    @pytest.fixture(autouse=True)
    def _stub_daemons(self, _stub_embedded_daemons):
        """Stub the embedded daprd + Temporal context managers for every test in this class."""

    @pytest.mark.parametrize("error", [None, RuntimeError("boom")], ids=["ok", "fails"])
    async def test_routes_are_on_only_for_the_dev_run(
        self, monkeypatch: pytest.MonkeyPatch, error: Exception | None
    ) -> None:
        monkeypatch.setenv("DAPR_HTTP_PORT", "3500")
        monkeypatch.setenv("ENABLE_ATLAN_UPLOAD", "true")
        seen: list[bool] = []

        async def _record(_config: object) -> None:
            seen.append(_env.sdr_handler_routes_enabled())
            if error is not None:
                raise error

        with (
            patch(
                "application_sdk.dev._runner._create_infrastructure",
                new_callable=AsyncMock,
                return_value=MagicMock(),
            ),
            patch("application_sdk.infrastructure.context.set_infrastructure"),
            patch(
                "application_sdk.storage.preflight.verify_object_store_access",
                new_callable=AsyncMock,
            ),
            patch("application_sdk.main.run_combined_mode", side_effect=_record),
            pytest.raises(RuntimeError)
            if error is not None
            else contextlib.nullcontext(),
        ):
            await run_dev_combined(_fake_app_class(), host="127.0.0.1", port=8000)

        assert seen == [True]
        assert _env.sdr_handler_routes_enabled() is False
