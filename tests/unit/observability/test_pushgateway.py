"""Unit tests for TemporalCoreCollector and PushGatewayClient."""

from __future__ import annotations

import asyncio
import threading
import warnings
from unittest.mock import MagicMock, patch
from urllib.error import URLError

import httpx
import pytest

from application_sdk.observability.pushgateway import (
    PushGatewayClient,
    TemporalCoreCollector,
)
from tests.unit.private_stdlib import private_stdlib

_PUSH_TARGET = "application_sdk.observability.pushgateway.push_to_gateway"
_DELETE_TARGET = "application_sdk.observability.pushgateway.delete_from_gateway"
_RUN_IN_THREAD_TARGET = "application_sdk.observability.pushgateway.run_in_thread"

_PROMETHEUS_TEXT = (
    "# HELP test_counter A test counter\n"
    "# TYPE test_counter counter\n"
    "test_counter 1.0\n"
)


@pytest.fixture
def mock_run_in_thread():
    async def inline(func, *args, **kwargs):
        return func(*args, **kwargs)

    with patch(_RUN_IN_THREAD_TARGET, side_effect=inline):
        yield


@pytest.fixture
def client():
    return PushGatewayClient(
        url="http://localhost:9091",
        job="test-job",
    )


class TestTemporalCoreCollector:
    def _make_collector(self, max_bytes: int | None = None):
        return TemporalCoreCollector(
            url="http://127.0.0.1:9464/metrics", max_bytes=max_bytes
        )

    @staticmethod
    def _transport(handler):
        """Route the collector's ``httpx.Client`` through a MockTransport."""
        real_client = httpx.Client
        transport = httpx.MockTransport(handler)

        def _client(*args: object, **kwargs: object) -> httpx.Client:
            return real_client(*args, transport=transport, **kwargs)  # type: ignore[arg-type]

        return patch(
            "application_sdk.observability.pushgateway.httpx.Client",
            side_effect=_client,
        )

    def test_collect_yields_metrics_on_200(self):
        collector = self._make_collector()
        body = _PROMETHEUS_TEXT.encode()
        with self._transport(lambda _r: httpx.Response(200, content=body)):
            result = list(collector.collect())
        assert len(result) > 0

    def test_collect_returns_empty_on_non_200(self):
        collector = self._make_collector()
        with self._transport(lambda _r: httpx.Response(503)):
            result = list(collector.collect())
        assert result == []

    def test_collect_returns_empty_on_connect_error(self):
        collector = self._make_collector()

        def _refuse(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        with self._transport(_refuse):
            result = list(collector.collect())
        assert result == []

    def test_collect_swallows_any_exception(self):
        collector = self._make_collector()

        def _boom(_request: httpx.Request) -> httpx.Response:
            raise RuntimeError("unexpected")

        with self._transport(_boom):
            result = list(collector.collect())
        assert result == []

    def test_collect_skips_oversize_body_without_draining_it(self):
        """A high-cardinality core exporter must not be read whole every push."""
        cap = 1024
        pulled = 0

        class _Chunks(httpx.SyncByteStream):
            def __iter__(self):
                nonlocal pulled
                while pulled < cap * 100:
                    pulled += 64
                    yield b"#" * 64

        collector = self._make_collector(max_bytes=cap)
        with self._transport(lambda _r: httpx.Response(200, stream=_Chunks())):
            result = list(collector.collect())
        assert result == []
        assert pulled < cap * 3

    def test_default_cap_is_the_shared_constant(self):
        from application_sdk.constants import TEMPORAL_CORE_METRICS_MAX_BYTES

        assert self._make_collector()._max_bytes == TEMPORAL_CORE_METRICS_MAX_BYTES


class TestPushGatewayClientInit:
    def test_empty_url_raises(self):
        from application_sdk.observability.pushgateway_errors import (
            PushGatewayUrlRequiredError,
        )

        with pytest.raises(PushGatewayUrlRequiredError) as exc_info:
            PushGatewayClient(url="", job="job")
        assert exc_info.value.code == "INVALID_INPUT_PUSHGATEWAY_URL"

    def test_empty_job_raises(self):
        from application_sdk.observability.pushgateway_errors import (
            PushGatewayJobRequiredError,
        )

        with pytest.raises(PushGatewayJobRequiredError) as exc_info:
            PushGatewayClient(url="http://localhost:9091", job="")
        assert exc_info.value.code == "INVALID_INPUT_PUSHGATEWAY_JOB"

    def test_default_grouping_key_excludes_task_queue_to_avoid_label_conflict(self):
        # task_queue is intentionally absent from the default grouping key:
        # Temporal metrics already carry task_queue as a metric label, and
        # the Pushgateway rejects pushes where a label appears in both the
        # metric body and the grouping-key URL path (400 Bad Request).
        c = PushGatewayClient(url="http://localhost:9091", job="j")
        assert "task_queue" not in c._grouping_key
        assert "instance" in c._grouping_key
        assert c._grouping_key["instance"]  # non-empty hostname

    def test_task_queue_is_deprecated_and_ignored(self):
        with pytest.warns(DeprecationWarning, match=r"task_queue") as record:
            c = PushGatewayClient(
                url="http://localhost:9091", job="j", task_queue="my-q"
            )
        assert "task_queue" not in c._grouping_key
        # stacklevel points at the code constructing the client.
        assert record[0].filename == __file__

    def test_explicit_empty_task_queue_warns_too(self):
        with pytest.warns(DeprecationWarning, match=r"task_queue"):
            PushGatewayClient(url="http://localhost:9091", job="j", task_queue="")

    def test_omitting_task_queue_does_not_warn(self):
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            PushGatewayClient(url="http://localhost:9091", job="j")

    def test_custom_grouping_key_overrides_default(self):
        custom = {"region": "us-east-1"}
        c = PushGatewayClient(url="http://localhost:9091", job="j", grouping_key=custom)
        assert c._grouping_key is custom


class TestPushGatewayClientPushNow:
    async def test_push_now_calls_push_to_gateway(self, client, mock_run_in_thread):
        with patch(_PUSH_TARGET) as mock_push:
            await client.push_now()
        mock_push.assert_called_once()

    async def test_push_now_passes_correct_url_and_job(
        self, client, mock_run_in_thread
    ):
        with patch(_PUSH_TARGET) as mock_push:
            await client.push_now()
        _, kwargs = mock_push.call_args
        assert (
            kwargs.get("job") == "test-job" or mock_push.call_args[0][1] == "test-job"
        )
        # push_to_gateway(url, job=..., registry=..., grouping_key=...)
        args, kwargs = mock_push.call_args
        url_arg = args[0] if args else kwargs.get("gateway")
        assert "localhost:9091" in str(url_arg)

    async def test_push_now_propagates_push_exception(self, client, mock_run_in_thread):
        with patch(_PUSH_TARGET, side_effect=ConnectionError("refused")):
            with pytest.raises(ConnectionError):
                await client.push_now()

    async def test_push_passes_http_timeout(self, mock_run_in_thread):
        """The configured http_timeout_s must reach push_to_gateway so a hung
        gateway can't tie up the worker thread for the prometheus_client
        default of 30s."""
        c = PushGatewayClient(
            url="http://localhost:9091",
            job="j",
            http_timeout_s=7.5,
        )
        with patch(_PUSH_TARGET) as mock_push:
            await c.push_now()
        assert mock_push.call_args.kwargs.get("timeout") == 7.5

    async def test_delete_on_shutdown_passes_http_timeout(self, mock_run_in_thread):
        """Same timeout knob must apply to DELETE_ON_SHUTDOWN; otherwise a
        down gateway at shutdown burns the prometheus_client default 30s
        and pushes us past terminationGracePeriodSeconds."""
        c = PushGatewayClient(
            url="http://localhost:9091",
            job="j",
            delete_on_shutdown=True,
            http_timeout_s=7.5,
            shutdown_delete_delay_s=0,
        )
        with patch(_PUSH_TARGET), patch(_DELETE_TARGET) as mock_delete:
            await c.stop()
        assert mock_delete.call_args.kwargs.get("timeout") == 7.5


class TestPushGatewayClientStop:
    async def test_stop_makes_final_push(self, client, mock_run_in_thread):
        with patch(_PUSH_TARGET) as mock_push:
            await client.stop()
        mock_push.assert_called_once()

    async def test_stop_calls_push_before_delete_when_flag_set(
        self, mock_run_in_thread
    ):
        c = PushGatewayClient(
            url="http://localhost:9091",
            job="j",
            delete_on_shutdown=True,
            shutdown_delete_delay_s=0,
        )
        call_order: list[str] = []
        with (
            patch(_PUSH_TARGET, side_effect=lambda *a, **kw: call_order.append("push")),
            patch(
                _DELETE_TARGET, side_effect=lambda *a, **kw: call_order.append("delete")
            ),
        ):
            await c.stop()
        assert call_order == ["push", "delete"]

    async def test_stop_calls_delete_when_delete_on_shutdown_true(
        self, mock_run_in_thread
    ):
        c = PushGatewayClient(
            url="http://localhost:9091",
            job="my-job",
            delete_on_shutdown=True,
            shutdown_delete_delay_s=0,
        )
        with patch(_PUSH_TARGET), patch(_DELETE_TARGET) as mock_delete:
            await c.stop()
        mock_delete.assert_called_once()
        args, kwargs = mock_delete.call_args
        url_arg = args[0] if args else kwargs.get("gateway")
        assert "localhost:9091" in str(url_arg)

    async def test_stop_sleeps_before_delete_to_allow_prometheus_scrape(
        self, mock_run_in_thread
    ):
        """Default behavior: between final push and DELETE, sleep for the
        shutdown_delete_delay_s window so Prometheus has at least one scrape
        opportunity to read the just-pushed final batch before it's wiped."""
        c = PushGatewayClient(
            url="http://localhost:9091",
            job="j",
            delete_on_shutdown=True,
            shutdown_delete_delay_s=15.0,
        )
        events: list[str] = []

        async def fake_sleep(seconds):
            events.append(("sleep", seconds))

        with (
            patch(_PUSH_TARGET, side_effect=lambda *a, **kw: events.append(("push",))),
            patch(
                _DELETE_TARGET, side_effect=lambda *a, **kw: events.append(("delete",))
            ),
            private_stdlib(
                "application_sdk.observability.pushgateway", "asyncio"
            ) as local_asyncio,
            patch.object(
                local_asyncio,
                "sleep",
                side_effect=fake_sleep,
            ),
        ):
            await c.stop()
        # push → sleep → delete, in that order
        assert events == [("push",), ("sleep", 15.0), ("delete",)]

    async def test_stop_skips_sleep_when_delay_is_zero(self, mock_run_in_thread):
        """shutdown_delete_delay_s=0 disables the wait — useful for tests and for
        apps that want the legacy fast-shutdown behavior."""
        c = PushGatewayClient(
            url="http://localhost:9091",
            job="j",
            delete_on_shutdown=True,
            shutdown_delete_delay_s=0,
        )
        sleep_calls: list[float] = []

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        with (
            patch(_PUSH_TARGET),
            patch(_DELETE_TARGET),
            private_stdlib(
                "application_sdk.observability.pushgateway", "asyncio"
            ) as local_asyncio,
            patch.object(
                local_asyncio,
                "sleep",
                side_effect=fake_sleep,
            ),
        ):
            await c.stop()
        # No sleep call when delay is 0
        assert sleep_calls == []

    async def test_stop_does_not_call_delete_when_flag_false(
        self, client, mock_run_in_thread
    ):
        with patch(_PUSH_TARGET), patch(_DELETE_TARGET) as mock_delete:
            await client.stop()
        mock_delete.assert_not_called()

    async def test_stop_swallows_push_failure(self, client, mock_run_in_thread):
        with (
            patch(_PUSH_TARGET, side_effect=ConnectionError("gateway down")) as push,
            patch("application_sdk.observability.pushgateway.logger") as logger,
        ):
            await client.stop()  # must not raise

        push.assert_called_once()
        logger.warning.assert_called_once_with(
            "Final Pushgateway push failed", exc_info=True
        )


class TestPushGatewayClientLifecycle:
    async def test_start_creates_background_task(self, client, mock_run_in_thread):
        with patch(_PUSH_TARGET):
            await client.start()
            assert client._task is not None
            await client.stop()

    async def test_start_is_idempotent(self, client, mock_run_in_thread):
        with patch(_PUSH_TARGET):
            await client.start()
            first_task = client._task
            await client.start()
            assert client._task is first_task
            await client.stop()


class TestPushGatewayClientSweep:
    """Startup-sweep behavior: reap stale ``{job=mine, instance=other}`` groups
    that previous OOM/eviction-killed pods couldn't DELETE themselves."""

    @staticmethod
    def _gateway_text(*entries: tuple[str, str, float]) -> str:
        """Build a fake Pushgateway /metrics response with the given
        ``(job, instance, push_time)`` tuples."""
        lines = [
            "# HELP push_time_seconds Last accept time.",
            "# TYPE push_time_seconds gauge",
        ]
        for job, instance, ts in entries:
            lines.append(f'push_time_seconds{{instance="{instance}",job="{job}"}} {ts}')
        return "\n".join(lines) + "\n"

    @staticmethod
    def _mock_httpx(text: str, status_code: int = 200):
        resp = MagicMock(status_code=status_code, text=text)
        # Match real httpx.Response.raise_for_status semantics: no-op on 2xx,
        # raises HTTPStatusError on 4xx/5xx. Without this, MagicMock's
        # auto-mocked raise_for_status would silently return a Mock for any
        # status, masking the failure path.
        if status_code >= 400:
            resp.raise_for_status.side_effect = httpx.HTTPStatusError(
                f"HTTP {status_code}", request=MagicMock(), response=resp
            )
        else:
            resp.raise_for_status.return_value = None
        client = MagicMock()
        client.__enter__ = MagicMock(return_value=client)
        client.__exit__ = MagicMock(return_value=False)
        client.get.return_value = resp
        return client

    @staticmethod
    def _make_client(
        *, job: str = "my-app-worker", my_instance: str = "me", staleness: float = 300.0
    ) -> PushGatewayClient:
        return PushGatewayClient(
            url="http://pg:9091",
            job=job,
            grouping_key={"instance": my_instance},
            sweep_stale_on_start=True,
            sweep_staleness_seconds=staleness,
        )

    def test_deletes_only_stale_predecessors_in_own_job(self):
        c = self._make_client()
        text = self._gateway_text(
            ("my-app-worker", "live-sibling", 9_999_999_700),  # 300s old (boundary)
            ("my-app-worker", "live-sibling-recent", 9_999_999_950),  # 50s old
            ("my-app-worker", "dead-pred", 1.0),  # ancient → must be reaped
            ("automation-engine-worker", "other-app", 1.0),  # other job → never touched
        )
        with (
            patch(
                "application_sdk.observability.pushgateway.httpx.Client",
                return_value=self._mock_httpx(text),
            ),
            patch(_DELETE_TARGET) as mock_del,
            private_stdlib(
                "application_sdk.observability.pushgateway", "time"
            ) as local_time,
            patch.object(local_time, "time", return_value=10_000_000_000),
        ):
            c._sweep_stale_predecessors_blocking()
        # Exactly one DELETE — the dead-pred only.
        assert mock_del.call_count == 1
        kwargs = mock_del.call_args.kwargs
        assert kwargs["job"] == "my-app-worker"
        assert kwargs["grouping_key"] == {"instance": "dead-pred"}

    def test_never_deletes_other_apps_jobs(self):
        c = self._make_client()
        text = self._gateway_text(
            ("automation-engine-worker", "ancient-other", 1.0),
            ("argo-worker", "ancient-argo", 1.0),
        )
        with (
            patch(
                "application_sdk.observability.pushgateway.httpx.Client",
                return_value=self._mock_httpx(text),
            ),
            patch(_DELETE_TARGET) as mock_del,
            private_stdlib(
                "application_sdk.observability.pushgateway", "time"
            ) as local_time,
            patch.object(local_time, "time", return_value=10_000_000_000),
        ):
            c._sweep_stale_predecessors_blocking()
        mock_del.assert_not_called()

    def test_never_deletes_own_instance(self):
        c = self._make_client(my_instance="me")
        text = self._gateway_text(("my-app-worker", "me", 1.0))  # ancient self
        with (
            patch(
                "application_sdk.observability.pushgateway.httpx.Client",
                return_value=self._mock_httpx(text),
            ),
            patch(_DELETE_TARGET) as mock_del,
            private_stdlib(
                "application_sdk.observability.pushgateway", "time"
            ) as local_time,
            patch.object(local_time, "time", return_value=10_000_000_000),
        ):
            c._sweep_stale_predecessors_blocking()
        mock_del.assert_not_called()

    def test_respects_staleness_threshold(self):
        c = self._make_client(staleness=300.0)
        # 250s old — under threshold, must be left alone.
        text = self._gateway_text(("my-app-worker", "recent", 9_999_999_750))
        with (
            patch(
                "application_sdk.observability.pushgateway.httpx.Client",
                return_value=self._mock_httpx(text),
            ),
            patch(_DELETE_TARGET) as mock_del,
            private_stdlib(
                "application_sdk.observability.pushgateway", "time"
            ) as local_time,
            patch.object(local_time, "time", return_value=10_000_000_000),
        ):
            c._sweep_stale_predecessors_blocking()
        mock_del.assert_not_called()

    def test_skips_when_get_fails(self):
        c = self._make_client()
        client_mock = MagicMock()
        client_mock.__enter__ = MagicMock(return_value=client_mock)
        client_mock.__exit__ = MagicMock(return_value=False)
        client_mock.get.side_effect = httpx.ConnectError("boom")
        with (
            patch(
                "application_sdk.observability.pushgateway.httpx.Client",
                return_value=client_mock,
            ),
            patch(_DELETE_TARGET) as mock_del,
        ):
            c._sweep_stale_predecessors_blocking()
        mock_del.assert_not_called()

    def test_skips_when_get_returns_5xx(self):
        c = self._make_client()
        with (
            patch(
                "application_sdk.observability.pushgateway.httpx.Client",
                return_value=self._mock_httpx("", status_code=503),
            ),
            patch(_DELETE_TARGET) as mock_del,
        ):
            c._sweep_stale_predecessors_blocking()
        mock_del.assert_not_called()

    def test_one_delete_failure_does_not_abort_rest(self):
        c = self._make_client()
        text = self._gateway_text(
            ("my-app-worker", "fails", 1.0),
            ("my-app-worker", "succeeds", 1.0),
        )
        delete_calls = []

        def fake_delete(*_a, **kwargs):
            instance = kwargs["grouping_key"]["instance"]
            delete_calls.append(instance)
            if instance == "fails":
                raise ConnectionError("transient")

        with (
            patch(
                "application_sdk.observability.pushgateway.httpx.Client",
                return_value=self._mock_httpx(text),
            ),
            patch(_DELETE_TARGET, side_effect=fake_delete),
            private_stdlib(
                "application_sdk.observability.pushgateway", "time"
            ) as local_time,
            patch.object(local_time, "time", return_value=10_000_000_000),
        ):
            c._sweep_stale_predecessors_blocking()
        # Both attempts made; one failure didn't stop the next.
        assert sorted(delete_calls) == ["fails", "succeeds"]

    def test_sweep_passes_http_timeout_to_get_and_per_group_delete(self):
        """The configured http_timeout_s must reach both the GET that
        discovers stale groups and every per-group DELETE. Without the
        DELETE timeout, a hung gateway during sweep could tie up startup
        for prometheus_client's default 30s × N stale groups."""
        c = PushGatewayClient(
            url="http://pg:9091",
            job="my-app-worker",
            grouping_key={"instance": "me"},
            sweep_stale_on_start=True,
            sweep_staleness_seconds=300.0,
            http_timeout_s=7.5,
        )
        text = self._gateway_text(("my-app-worker", "dead-pred", 1.0))
        with (
            patch(
                "application_sdk.observability.pushgateway.httpx.Client",
                return_value=self._mock_httpx(text),
            ) as mock_httpx,
            patch(_DELETE_TARGET) as mock_del,
            private_stdlib(
                "application_sdk.observability.pushgateway", "time"
            ) as local_time,
            patch.object(local_time, "time", return_value=10_000_000_000),
        ):
            c._sweep_stale_predecessors_blocking()
        # GET timeout
        assert mock_httpx.call_args.kwargs.get("timeout") == 7.5
        # Per-group DELETE timeout
        assert mock_del.call_args.kwargs.get("timeout") == 7.5

    def test_sweep_disabled_when_flag_false(self):
        c = PushGatewayClient(
            url="http://pg:9091",
            job="my-app-worker",
            sweep_stale_on_start=False,
        )
        # Even with stale data sitting in the gateway, sweep is skipped.
        text = self._gateway_text(("my-app-worker", "ancient", 1.0))
        with (
            patch(
                "application_sdk.observability.pushgateway.httpx.Client",
                return_value=self._mock_httpx(text),
            ) as mock_httpx,
            patch(_DELETE_TARGET) as mock_del,
        ):
            # Calling start would normally trigger sweep; since flag=False
            # the sweep method shouldn't be called at all.
            import asyncio

            async def _drive():
                with patch(_PUSH_TARGET):
                    await c.start()
                    await c.stop()

            asyncio.run(_drive())
        mock_httpx.assert_not_called()
        mock_del.assert_not_called()


class TestPushGatewayClientSweepDoesNotBlockStart:
    """The sweep makes one DELETE per stale group, each bounded only by the
    HTTP timeout. ``start()`` must not wait for it, or a degraded gateway
    holds the worker's first poll for N x timeout."""

    _STALE_GROUPS = 25
    _START_BOUND_S = 0.5

    @classmethod
    def _gateway_text(cls) -> str:
        lines = ["# TYPE push_time_seconds gauge"]
        lines += [
            f'push_time_seconds{{instance="dead-{i}",job="my-app-worker"}} 1.0'
            for i in range(cls._STALE_GROUPS)
        ]
        return "\n".join(lines) + "\n"

    @classmethod
    def _client_mock(cls) -> MagicMock:
        resp = MagicMock(status_code=200, text=cls._gateway_text())
        resp.raise_for_status.return_value = None
        client = MagicMock()
        client.__enter__ = MagicMock(return_value=client)
        client.__exit__ = MagicMock(return_value=False)
        client.get.return_value = resp
        return client

    @staticmethod
    def _make_client() -> PushGatewayClient:
        return PushGatewayClient(
            url="http://pg:9091",
            job="my-app-worker",
            grouping_key={"instance": "me"},
            sweep_stale_on_start=True,
            http_timeout_s=0.2,
        )

    async def test_start_returns_within_bound_while_every_delete_blocks(self):
        """Real thread offload: each DELETE blocks until released, so an
        awaited sweep would never return. start() must return at once."""
        release = threading.Event()
        delete_calls: list[str] = []

        def blocking_delete(*_a: object, **kwargs: object) -> None:
            delete_calls.append(kwargs["grouping_key"]["instance"])  # type: ignore[index]
            release.wait(timeout=10)

        c = self._make_client()
        with (
            patch(
                "application_sdk.observability.pushgateway.httpx.Client",
                return_value=self._client_mock(),
            ),
            patch(_DELETE_TARGET, side_effect=blocking_delete),
            patch(_PUSH_TARGET),
        ):
            try:
                # wait_for turns an awaited sweep into a fast failure instead
                # of a hang: it raises TimeoutError past the bound.
                await asyncio.wait_for(c.start(), timeout=self._START_BOUND_S)
                assert c._task is not None
                assert c._sweep_task is not None
                # The sweep is running, parked in its first DELETE.
                for _ in range(200):
                    if delete_calls:
                        break
                    await asyncio.sleep(0.01)
                assert delete_calls
            finally:
                await c.stop()
                release.set()
        assert c._sweep_task is None
        # stop() told the sweep thread to quit: no DELETE after the first.
        await asyncio.sleep(0.05)
        assert len(delete_calls) == 1

    async def test_restart_does_not_revive_a_stopped_sweep(self):
        """stop() during a blocked DELETE, then start() again: the old sweep
        thread must stay aborted when its DELETE returns, not resume from its
        pre-stop snapshot beside the new sweep."""
        release = threading.Event()
        delete_calls: list[str] = []
        lock = threading.Lock()

        def first_call_blocks(*_a: object, **kwargs: object) -> None:
            with lock:
                delete_calls.append(kwargs["grouping_key"]["instance"])  # type: ignore[index]
                first = len(delete_calls) == 1
            if first:
                release.wait(timeout=10)

        c = self._make_client()
        with (
            patch(
                "application_sdk.observability.pushgateway.httpx.Client",
                return_value=self._client_mock(),
            ),
            patch(_DELETE_TARGET, side_effect=first_call_blocks),
            patch(_PUSH_TARGET),
        ):
            try:
                await c.start()
                for _ in range(200):
                    if delete_calls:
                        break
                    await asyncio.sleep(0.01)
                assert delete_calls == ["dead-0"]
                await c.stop()
                # Restart while the first sweep's thread is still blocked.
                await c.start()
                assert c._sweep_task is not None
                await asyncio.wait_for(asyncio.shield(c._sweep_task), timeout=5)
                assert len(delete_calls) == 1 + self._STALE_GROUPS
            finally:
                release.set()
                # Let the first sweep's thread return from its DELETE.
                await asyncio.sleep(0.2)
                await c.stop()
        # The first sweep stopped after its blocked DELETE: no second pass.
        assert len(delete_calls) == 1 + self._STALE_GROUPS

    @pytest.mark.parametrize(
        "timeout_error",
        [TimeoutError("timed out"), URLError(TimeoutError("timed out"))],
        ids=["read-timeout", "connect-timeout"],
    )
    def test_sweep_stops_on_first_delete_timeout(self, timeout_error: BaseException):
        delete_calls: list[str] = []

        def timing_out_delete(*_a: object, **kwargs: object) -> None:
            delete_calls.append(kwargs["grouping_key"]["instance"])  # type: ignore[index]
            raise timeout_error

        c = self._make_client()
        with (
            patch(
                "application_sdk.observability.pushgateway.httpx.Client",
                return_value=self._client_mock(),
            ),
            patch(_DELETE_TARGET, side_effect=timing_out_delete),
        ):
            c._sweep_stale_predecessors_blocking()
        assert delete_calls == ["dead-0"]

    def test_sweep_continues_past_a_refused_delete(self):
        """A non-timeout failure (4xx/5xx, reset) is per-group: keep going."""
        delete_calls: list[str] = []

        def refusing_delete(*_a: object, **kwargs: object) -> None:
            delete_calls.append(kwargs["grouping_key"]["instance"])  # type: ignore[index]
            raise URLError(ConnectionResetError("reset"))

        c = self._make_client()
        with (
            patch(
                "application_sdk.observability.pushgateway.httpx.Client",
                return_value=self._client_mock(),
            ),
            patch(_DELETE_TARGET, side_effect=refusing_delete),
        ):
            c._sweep_stale_predecessors_blocking()
        assert len(delete_calls) == self._STALE_GROUPS

    async def test_sweep_failure_is_logged_not_raised(self, mock_run_in_thread):
        c = self._make_client()
        with (
            patch.object(
                c,
                "_sweep_stale_predecessors_blocking",
                side_effect=RuntimeError("boom"),
            ),
            patch(_PUSH_TARGET),
        ):
            await c.start()
            assert c._sweep_task is not None
            await asyncio.wait_for(asyncio.shield(c._sweep_task), timeout=1)
            await c.stop()
