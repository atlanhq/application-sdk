"""Worker drain, shutdown and runtime-health diagnostics.

The shutdown drain delay, the ``on_drained`` hook, the exception-chain and
fatal-error diagnostics, and the in-process core poller-count read.
"""

from __future__ import annotations

import asyncio
from unittest import mock

import pytest

from application_sdk.app.base import App
from application_sdk.constants import SHUTDOWN_DRAIN_DELAY_SECONDS
from application_sdk.execution._temporal.worker import (
    _MAX_FATAL_CHAIN_DEPTH,
    AppWorker,
    _log_worker_fatal_error,
    create_worker,
    describe_exception_chain,
    read_core_poller_counts,
)
from tests.unit.execution._worker_support import (
    _make_mock_client,
    _WorkerInput,
    _WorkerOutput,
)

_MINIMAL_START_PARAMS = {
    "task_queue": "test-queue",
    "app_name": "test-app",
    "workflow_count": 0,
    "activity_count": 0,
    "max_concurrent_activities": 1,
}


class TestShutdownDrainDelay:
    """Tests for the drain delay that prevents SIGTERM from preempting
    in-flight activity completion RPCs.

    Reproduces the real-world deadlock observed on 2026-03-27: a
    save_workflow_run_state activity failed (Atlas 100K char limit),
    SIGTERM arrived 3 seconds later, and the shutdown task preempted
    the SDK's _run_activity coroutine before it could call
    complete_activity_task(). The worker then held a phantom "in-use"
    task slot for the entire 12-hour graceful_shutdown_timeout.

    The drain delay (asyncio.sleep before worker.__aexit__) yields the
    event loop so the pending complete_activity_task() can flush.
    """

    @staticmethod
    def _make_app_worker(inner: mock.AsyncMock, *, drain_delay: float) -> AppWorker:
        """Build the wrapper with the delay under test.

        Set through the constructor rather than by patching
        ``SHUTDOWN_DRAIN_DELAY_SECONDS``: the delay is a parameter
        ``AppWorker`` binds at construction (FND-962), so a patch of the module
        constant would leave every one of these tests running on the production
        five-second default.
        """
        return AppWorker(
            inner,
            start_event_params=_MINIMAL_START_PARAMS,
            shutdown_drain_delay_seconds=drain_delay,
        )

    async def test_without_drain_delay_activity_completion_preempted(self) -> None:
        """WITHOUT the drain delay, shutdown preempts the activity completion
        — reproducing the production deadlock.

        drain_delay=0 means asyncio.sleep(0) yields only once; the in-flight
        activity task gets one event-loop turn to start its own sleep(0) but
        does not complete before __aexit__ calls the inner worker shutdown.
        """
        inner = mock.AsyncMock()
        inner.__aexit__ = mock.AsyncMock(return_value=None)
        app_worker = self._make_app_worker(inner, drain_delay=0)

        activity_completed = False

        async def inflight_activity() -> None:
            nonlocal activity_completed
            await asyncio.sleep(0)
            activity_completed = True

        activity = asyncio.create_task(inflight_activity())

        await app_worker.__aexit__(None, None, None)

        # PROVES THE BUG: activity completion never ran before shutdown
        assert activity_completed is False
        inner.__aexit__.assert_called_once()
        await activity

    async def test_with_drain_delay_activity_completes_before_shutdown(self) -> None:
        """WITH the drain delay, the activity completion runs before
        shutdown — the fix works.

        Any drain_delay > 0 yields the event loop long enough for the
        pending activity completion task to execute before the inner
        worker's __aexit__ is called.
        """
        inner = mock.AsyncMock()
        inner.__aexit__ = mock.AsyncMock(return_value=None)
        app_worker = self._make_app_worker(inner, drain_delay=0.01)

        activity_completed = False

        async def inflight_activity() -> None:
            nonlocal activity_completed
            await asyncio.sleep(0)
            activity_completed = True

        activity = asyncio.create_task(inflight_activity())

        await app_worker.__aexit__(None, None, None)

        # PROVES THE FIX: activity completion ran before shutdown
        assert activity_completed is True
        assert activity.done()
        inner.__aexit__.assert_called_once()

    async def test_drain_delay_flushes_multiple_pending_completions(self) -> None:
        """The drain delay flushes multiple pending activity completions,
        not just one."""
        inner = mock.AsyncMock()
        inner.__aexit__ = mock.AsyncMock(return_value=None)
        app_worker = self._make_app_worker(inner, drain_delay=0.01)

        completions: list[str] = []

        async def inflight_activity(activity_id: str) -> None:
            await asyncio.sleep(0)
            completions.append(activity_id)

        activities = [
            asyncio.create_task(inflight_activity(f"activity_{i}")) for i in (1, 2, 3)
        ]

        await app_worker.__aexit__(None, None, None)

        assert set(completions) == {"activity_1", "activity_2", "activity_3"}
        assert all(activity.done() for activity in activities)

    async def test_aexit_completes_even_with_zero_delay(self) -> None:
        """Shutdown doesn't hang even when drain delay is 0 and there are
        no pending completions."""
        inner = mock.AsyncMock()
        inner.__aexit__ = mock.AsyncMock(return_value=None)
        app_worker = self._make_app_worker(inner, drain_delay=0)

        await app_worker.__aexit__(None, None, None)

        inner.__aexit__.assert_called_once()

    def test_the_default_delay_is_the_configured_one(self) -> None:
        """Every test above sets the delay, so nothing else pins what a worker
        built by ``create_worker`` actually waits. Without this, dropping the
        default to zero would be invisible — and the deadlock this whole class
        documents would be back with a green suite.
        """
        app_worker = AppWorker(
            mock.AsyncMock(), start_event_params=_MINIMAL_START_PARAMS
        )
        assert app_worker._shutdown_drain_delay_seconds == SHUTDOWN_DRAIN_DELAY_SECONDS
        assert SHUTDOWN_DRAIN_DELAY_SECONDS > 0


class TestOnDrained:
    """``on_drained`` fires when the Temporal drain ends, before the wrapper's own
    cleanup, so the post-drain deadline armed from it covers the Pushgateway's
    final push, pre-DELETE hold and DELETE (FND-4645).
    """

    async def test_fires_after_drain_and_before_pushgateway_stop(self) -> None:
        order: list[str] = []
        inner = mock.AsyncMock()

        async def _drain(*_: object) -> None:
            order.append("drain")

        inner.__aexit__ = _drain
        app_worker = AppWorker(
            inner,
            start_event_params=_MINIMAL_START_PARAMS,
            shutdown_drain_delay_seconds=0,
            on_drained=lambda: order.append("drained"),
        )
        pusher = mock.MagicMock()

        async def _stop() -> None:
            order.append("pushgateway_stop")

        pusher.stop = _stop
        app_worker._pusher = pusher

        await app_worker.__aexit__(None, None, None)

        assert order == ["drain", "drained", "pushgateway_stop"]

    async def test_fires_when_drain_raises(self) -> None:
        inner = mock.AsyncMock()
        inner.__aexit__ = mock.AsyncMock(side_effect=RuntimeError("teardown"))
        drained = mock.MagicMock()
        app_worker = AppWorker(
            inner,
            start_event_params=_MINIMAL_START_PARAMS,
            shutdown_drain_delay_seconds=0,
            on_drained=drained,
        )

        with pytest.raises(RuntimeError):
            await app_worker.__aexit__(None, None, None)

        drained.assert_called_once_with()

    async def test_failing_callback_does_not_skip_cleanup(self) -> None:
        inner = mock.AsyncMock()
        inner.__aexit__ = mock.AsyncMock(return_value=None)
        app_worker = AppWorker(
            inner,
            start_event_params=_MINIMAL_START_PARAMS,
            shutdown_drain_delay_seconds=0,
            on_drained=mock.MagicMock(side_effect=RuntimeError("boom")),
        )
        pusher = mock.MagicMock()
        pusher.stop = mock.AsyncMock()
        app_worker._pusher = pusher

        await app_worker.__aexit__(None, None, None)

        pusher.stop.assert_awaited_once()

    def test_create_worker_forwards_on_drained(self) -> None:
        class _DrainApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        client = _make_mock_client()
        drained = mock.MagicMock()
        with mock.patch("application_sdk.execution._temporal.worker.Worker"):
            worker = create_worker(client, on_drained=drained)
        assert worker._on_drained is drained


class TestDescribeExceptionChain:
    """Tests for ``describe_exception_chain`` (ARUN-1127 instrumentation)."""

    def test_renders_the_real_shape_of_a_temporal_poll_fatal(self) -> None:
        """The gRPC status only exists below the wrapper, so the chain must be walked.

        This is the exact shape temporalio produces: the Rust bridge raises
        ``RuntimeError("Poll failure: ... Status { code: PermissionDenied ... }")``
        and ``temporalio.worker`` re-wraps it as ``RuntimeError("Activity worker
        failed") from err``. ``str(exc)`` alone therefore carries no diagnosis at
        all — which is why classifying on it cannot work.
        """
        bridge_error = RuntimeError(
            "Poll failure: Unhandled grpc error when polling: "
            'Status { code: PermissionDenied, message: "Request unauthorized." }'
        )
        try:
            try:
                raise bridge_error
            except RuntimeError as err:
                raise RuntimeError("Activity worker failed") from err
        except RuntimeError as top:
            chain = describe_exception_chain(top)

        assert chain[0] == "RuntimeError: Activity worker failed"
        assert "PermissionDenied" in chain[1]
        assert "PermissionDenied" not in chain[0]

    def test_follows_context_when_there_is_no_explicit_cause(self) -> None:
        try:
            try:
                raise ValueError("inner")
            except ValueError:
                raise RuntimeError("outer")  # noqa: B904 — the test needs __context__ with no __cause__
        except RuntimeError as top:
            chain = describe_exception_chain(top)

        assert chain == ["RuntimeError: outer", "ValueError: inner"]

    def test_cycle_does_not_hang(self) -> None:
        first = RuntimeError("first")
        second = RuntimeError("second")
        first.__cause__ = second
        second.__cause__ = first

        chain = describe_exception_chain(first)

        assert chain == ["RuntimeError: first", "RuntimeError: second"]

    def test_depth_is_capped(self) -> None:
        head = RuntimeError("link-0")
        current = head
        for index in range(1, 30):
            nxt = RuntimeError(f"link-{index}")
            current.__cause__ = nxt
            current = nxt

        chain = describe_exception_chain(head)

        assert len(chain) == _MAX_FATAL_CHAIN_DEPTH + 1
        assert chain[-1] == "... chain truncated"


class TestLogWorkerFatalError:
    """Tests for the ``on_fatal_error`` diagnostic log."""

    async def test_passes_the_exception_object_as_exc_info(self) -> None:
        """``exc_info=True`` renders "NoneType: None" on this path.

        ``Worker.run`` retrieves the fatal with ``task.exception()`` and invokes
        the hook outside any ``except`` block, so ``sys.exc_info()`` is empty and
        only passing the object itself yields a traceback. Pinning the value
        keeps a future edit from quietly reverting to ``True`` and dropping the
        traceback this log exists to capture.
        """
        exc = RuntimeError("Activity worker failed")

        with mock.patch(
            "application_sdk.execution._temporal.worker.logger"
        ) as mock_logger:
            await _log_worker_fatal_error(exc)

        assert mock_logger.error.call_args.kwargs["exc_info"] is exc


class TestReadCorePollerCounts:
    """Tests for ``read_core_poller_counts`` (the in-process poll-liveness read)."""

    _EXPOSITION = (
        "# HELP temporal_num_pollers Current number of pollers\n"
        "# TYPE temporal_num_pollers gauge\n"
        'temporal_num_pollers{poller_type="workflow_task",task_queue="q"} 2.0\n'
        'temporal_num_pollers{poller_type="activity_task",task_queue="q"} 3.0\n'
        "# HELP temporal_request_total Requests\n"
        "# TYPE temporal_request_total counter\n"
        'temporal_request_total{operation="PollActivityTaskQueue"} 41.0\n'
    )

    def _response(
        self,
        status_code: int = 200,
        text: str | None = None,
        content_length: str | None = None,
        force_chunk_size: int | None = None,
    ) -> mock.Mock:
        body = (self._EXPOSITION if text is None else text).encode()
        response = mock.Mock()
        response.status_code = status_code
        headers = {}
        if content_length is not None:
            headers["content-length"] = content_length
        response.headers = headers

        # ``aiter_bytes`` yields the body in chunks so the incremental,
        # byte-capped accumulation path is exercised (not a single bulk read).
        # The implementation passes ``chunk_size=cap``; ``force_chunk_size``
        # overrides it so a test can force many small chunks regardless.
        async def _aiter(chunk_size: int | None = None):
            step = force_chunk_size or chunk_size or len(body) or 1
            for offset in range(0, len(body), step):
                yield body[offset : offset + step]

        response.aiter_bytes = _aiter
        # ``client.stream`` returns an async context manager yielding the response.
        stream_ctx = mock.AsyncMock()
        stream_ctx.__aenter__ = mock.AsyncMock(return_value=response)
        stream_ctx.__aexit__ = mock.AsyncMock(return_value=False)
        response._stream_ctx = stream_ctx
        return response

    def _patch_client(self, response: mock.Mock) -> mock.patch:
        client = mock.AsyncMock()
        client.stream = mock.Mock(return_value=response._stream_ctx)
        client.__aenter__ = mock.AsyncMock(return_value=client)
        client.__aexit__ = mock.AsyncMock(return_value=False)
        return mock.patch("httpx.AsyncClient", return_value=client)

    async def test_sums_the_gauge_by_poller_type(self) -> None:
        with self._patch_client(self._response()):
            counts = await read_core_poller_counts()

        assert counts == {"workflow_task": 2.0, "activity_task": 3.0}

    async def test_zero_pollers_reads_as_zero_not_unknown(self) -> None:
        """A dead poll loop must be distinguishable from an unreadable endpoint."""
        exposition = (
            "# TYPE temporal_num_pollers gauge\n"
            'temporal_num_pollers{poller_type="workflow_task"} 0.0\n'
        )
        with self._patch_client(self._response(text=exposition)):
            counts = await read_core_poller_counts()

        assert counts == {"workflow_task": 0.0}

    async def test_oversize_content_length_is_unknown_not_zero(self) -> None:
        """A declared-oversize exposition is unknown, never a zero count."""
        with self._patch_client(self._response(content_length=str(100 * 1024 * 1024))):
            assert await read_core_poller_counts() is None

    async def test_oversize_body_is_unknown_not_zero(self) -> None:
        """An actually-oversize body (no/!accurate Content-Length) is unknown."""
        body = "x" * (1024 * 1024 + 1)
        with self._patch_client(self._response(text=body)):
            assert await read_core_poller_counts() is None

    async def test_oversize_chunked_stream_is_bounded(self) -> None:
        """A chunked response with no Content-Length must bail on the running
        byte total, not after an unbounded bulk read of the full body."""
        # 1 MiB + 1 byte, delivered as many small chunks: the cap must trip on
        # the accumulated total, proving the read is genuinely bounded.
        body = "x" * (1024 * 1024 + 1)
        with self._patch_client(self._response(text=body, force_chunk_size=4096)):
            assert await read_core_poller_counts() is None

    async def test_unreachable_endpoint_is_unknown_not_zero(self) -> None:
        client = mock.AsyncMock()
        client.stream = mock.Mock(side_effect=OSError("connection refused"))
        client.__aenter__ = mock.AsyncMock(return_value=client)
        client.__aexit__ = mock.AsyncMock(return_value=False)

        with mock.patch("httpx.AsyncClient", return_value=client):
            assert await read_core_poller_counts() is None

    async def test_non_200_is_unknown(self) -> None:
        with self._patch_client(self._response(status_code=503)):
            assert await read_core_poller_counts() is None

    async def test_absent_gauge_family_is_unknown(self) -> None:
        """Core registers the gauge only once polling starts; absent != zero."""
        exposition = (
            "# TYPE temporal_request_total counter\ntemporal_request_total 1.0\n"
        )
        with self._patch_client(self._response(text=exposition)):
            assert await read_core_poller_counts() is None
