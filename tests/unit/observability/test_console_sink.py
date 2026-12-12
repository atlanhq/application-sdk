"""Tests for the background-thread console sink (FND-4075)."""

import asyncio
import os
import sys
import threading
import warnings
from collections import deque
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import TextIO
from unittest import mock

import pytest
from loguru import logger

from application_sdk.observability.console_sink import ConsoleWriter, flush_console_logs
from application_sdk.observability.logger_adaptor import AtlanLoggerAdapter

#: How long the loop gets to log past a stalled pipe. A healthy run takes well
#: under a second; this only decides how long a regression takes to fail.
_STALL_SECONDS = 30.0


class _GatedStream:
    """A stream whose ``write`` blocks until ``release`` is set, like a full pipe."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.entered = threading.Event()
        self.lines: list[str] = []

    def write(self, text: str) -> int:
        self.entered.set()
        self.release.wait()
        self.lines.append(text)
        return len(text)

    def flush(self) -> None:
        pass


@contextmanager
def _unread_pipe() -> Generator[tuple[Callable[[], None], TextIO], None, None]:
    """Yield ``(start_draining, stream)`` for a pipe nobody reads.

    ``start_draining`` starts reading the pipe so a writer blocked on it is
    released. It also runs on exit, before both ends are closed.
    """
    read_fd, write_fd = os.pipe()
    stream = os.fdopen(write_fd, "w")
    started = threading.Event()

    def _drain() -> None:
        try:
            while os.read(read_fd, 65536):
                pass
        except OSError:
            pass
        finally:
            os.close(read_fd)

    def start_draining() -> None:
        if not started.is_set():
            started.set()
            threading.Thread(target=_drain, daemon=True).start()

    try:
        yield start_draining, stream
    finally:
        start_draining()
        flush_console_logs(timeout_seconds=5.0)
        stream.close()


def test_stalled_stdout_does_not_block_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Logging from the loop to a pipe nobody reads must not stall the loop.

    About 600 KB is far past a kernel pipe buffer (64 KB on Linux and macOS).
    With a loguru stream sink, the first write past the buffer blocks the
    loop's thread, so ``logged`` never gets set and the heartbeat stops.

    Nothing drains the pipe until the wait below gives up, so a blocked write
    can never finish inside it: the bound only decides how long a regression
    takes to fail. An earlier version also bounded the gap between heartbeat
    ticks, which measured GIL contention with the writer thread on the runner
    (about 2s on a loaded macOS runner) and failed at random (FND-4233).
    """
    logged = threading.Event()

    async def main(adapter: AtlanLoggerAdapter) -> None:
        payload = "x" * 200
        for i in range(3000):
            adapter.info("%s %d", payload, i)
            if i % 100 == 0:
                await asyncio.sleep(0)
        logged.set()

    with _unread_pipe() as (start_draining, stream):
        monkeypatch.setattr(sys, "stdout", stream)
        AtlanLoggerAdapter._reset_for_testing()
        with mock.patch.dict(
            "os.environ", {"LOG_LEVEL": "INFO", "ENABLE_OTLP_LOGS": "false"}
        ):
            adapter = AtlanLoggerAdapter("console_stall_probe")
        loop_thread = threading.Thread(
            target=lambda: asyncio.run(main(adapter)), daemon=True
        )
        loop_thread.start()
        finished = logged.wait(timeout=_STALL_SECONDS)
        # Release a blocked writer before touching loguru. Without the fix,
        # the loop thread holds the stdout handler's lock inside write(), and
        # logger.remove() would wait on that lock indefinitely.
        start_draining()
        loop_thread.join(timeout=5.0)
        # Restore console sinks on the real stdout before the pipe closes,
        # so later records don't go to a dead stream.
        monkeypatch.undo()
        AtlanLoggerAdapter._reset_for_testing()
        AtlanLoggerAdapter("test_logger")
        assert finished, "event loop blocked writing to a stalled stdout"


def test_full_queue_drops_oldest_and_counts() -> None:
    writer = ConsoleWriter(max_records=3, drop_warning_interval=0.0)
    stream = _GatedStream()

    writer.put(stream, "first\n")
    # The writer thread now holds "first" and is blocked in write().
    assert stream.entered.wait(timeout=5.0)
    for i in range(5):
        writer.put(stream, f"queued-{i}\n")

    assert writer.dropped == 2
    stream.release.set()
    assert writer.flush(timeout=5.0)

    written = "".join(stream.lines)
    assert "queued-0" not in written
    assert "queued-1" not in written
    for i in (2, 3, 4):
        assert f"queued-{i}" in written
    assert "dropped 2 records (total 2)" in written


def test_drop_warning_is_rate_limited() -> None:
    writer = ConsoleWriter(max_records=1, drop_warning_interval=3600.0)
    stream = _GatedStream()
    writer.put(stream, "first\n")
    assert stream.entered.wait(timeout=5.0)
    for i in range(4):
        writer.put(stream, f"queued-{i}\n")
    stream.release.set()
    assert writer.flush(timeout=5.0)

    writer.put(stream, "second-burst-a\n")
    writer.put(stream, "second-burst-b\n")
    assert writer.flush(timeout=5.0)

    warnings = [line for line in stream.lines if "console log queue full" in line]
    assert len(warnings) == 1


def test_flush_times_out_while_stream_is_stalled() -> None:
    writer = ConsoleWriter()
    stream = _GatedStream()
    writer.put(stream, "stuck\n")
    assert stream.entered.wait(timeout=5.0)

    assert writer.flush(timeout=0.05) is False

    stream.release.set()
    assert writer.flush(timeout=5.0) is True
    assert stream.lines == ["stuck\n"]


def test_stop_drains_the_queue_and_ends_the_thread() -> None:
    writer = ConsoleWriter()
    stream = _GatedStream()
    writer.put(stream, "first\n")
    assert stream.entered.wait(timeout=5.0)
    writer.put(stream, "second\n")
    thread = writer._thread
    assert thread is not None

    stream.release.set()
    assert writer.stop(timeout_seconds=5.0) is True

    assert not thread.is_alive()
    assert stream.lines == ["first\n", "second\n"]


def test_put_after_stop_writes_on_the_calling_thread() -> None:
    """A record logged after stop() must not wait on a thread that exit can freeze."""
    writer = ConsoleWriter()
    stream = _GatedStream()
    stream.release.set()
    writer.put(stream, "queued\n")
    assert writer.stop(timeout_seconds=5.0)
    writer_thread = writer._thread
    write_threads: list[threading.Thread] = []
    original = stream.write

    def recording_write(text: str) -> int:
        write_threads.append(threading.current_thread())
        return original(text)

    stream.write = recording_write  # type: ignore[method-assign]
    writer.put(stream, "late\n")

    assert stream.lines == ["queued\n", "late\n"]
    assert write_threads == [threading.current_thread()]
    assert writer._thread is writer_thread  # no new writer thread started


def test_stop_without_a_writer_thread_returns_at_once() -> None:
    writer = ConsoleWriter()
    assert writer.stop(timeout_seconds=0.0) is True
    stream = _GatedStream()
    stream.release.set()
    writer.put(stream, "direct\n")
    assert writer._thread is None
    assert stream.lines == ["direct\n"]


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
def test_stop_in_a_forked_child_stops_the_childs_writer() -> None:
    """A forked child inherits the exit handler. Its stop() must leave later
    records on the logging thread, not start a writer thread at exit."""
    writer = ConsoleWriter()
    stream = _GatedStream()
    stream.release.set()
    writer.put(stream, "parent\n")
    assert writer.flush(timeout=5.0)
    read_fd, write_fd = os.pipe()
    pid = os.fork()
    if pid == 0:  # pragma: no cover - runs in the child
        os.close(read_fd)
        ok = writer.stop(timeout_seconds=1.0)
        child_stream = _GatedStream()
        child_stream.release.set()
        writer.put(child_stream, "late\n")
        result = ok and writer._thread is None and child_stream.lines == ["late\n"]
        os.write(write_fd, b"1" if result else b"0")
        os._exit(0)
    os.close(write_fd)
    try:
        assert os.read(read_fd, 1) == b"1"
    finally:
        os.close(read_fd)
        os.waitpid(pid, 0)
    writer.stop(timeout_seconds=5.0)


def test_stop_times_out_while_stream_is_stalled() -> None:
    writer = ConsoleWriter()
    stream = _GatedStream()
    writer.put(stream, "stuck\n")
    assert stream.entered.wait(timeout=5.0)

    assert writer.stop(timeout_seconds=0.05) is False

    stream.release.set()
    assert writer._thread is not None
    writer._thread.join(timeout=5.0)
    assert not writer._thread.is_alive()
    assert stream.lines == ["stuck\n"]


def test_formatting_runs_on_the_logging_thread() -> None:
    """The format callable must run where contextvars are set, not on the writer thread."""
    writer = ConsoleWriter()
    stream = _GatedStream()
    stream.release.set()
    format_threads: list[str] = []

    def fmt(record: dict) -> str:
        format_threads.append(threading.current_thread().name)
        return "{message}\n"

    sink_id = logger.add(writer.sink(stream), format=fmt)
    try:
        logger.info("rendered-here")
    finally:
        logger.remove(sink_id)
    assert writer.flush(timeout=5.0)

    assert format_threads == [threading.current_thread().name]
    assert stream.lines == ["rendered-here\n"]


@pytest.mark.parametrize("max_records", [0, -1])
def test_non_positive_capacity_is_rejected(max_records: int) -> None:
    with pytest.raises(ValueError, match="max_records"):
        ConsoleWriter(max_records=max_records)


class _FailOnceStream(_GatedStream):
    """A gated stream that rejects the first drop warning written to it."""

    def __init__(self) -> None:
        super().__init__()
        self.failed = False

    def write(self, text: str) -> int:
        if "console log queue full" in text and not self.failed:
            self.failed = True
            raise OSError("broken pipe")
        return super().write(text)


def test_failed_drop_warning_is_retried() -> None:
    writer = ConsoleWriter(max_records=1, drop_warning_interval=0.0)
    stream = _FailOnceStream()
    writer.put(stream, "first\n")
    assert stream.entered.wait(timeout=5.0)
    writer.put(stream, "queued-0\n")
    writer.put(stream, "queued-1\n")
    stream.release.set()
    assert writer.flush(timeout=5.0)
    assert stream.failed
    assert not any("console log queue full" in line for line in stream.lines)

    # The next written record carries the warning that failed before.
    writer.put(stream, "after\n")
    assert writer.flush(timeout=5.0)
    assert any("dropped 1 records" in line for line in stream.lines)


class _ReenteringQueue(deque):
    """A queue whose first ``append`` logs again, as a garbage-collector finalizer can.

    Python can run a finalizer on any allocation, including one inside
    ``put``'s critical section. asyncio reports a destroyed pending task
    through ``logging``, which routes back into this same sink on the same
    thread while ``put`` still holds the writer's lock.
    """

    def __init__(self, writer: ConsoleWriter, stream: TextIO) -> None:
        super().__init__()
        self._writer = writer
        self._stream = stream
        self._reentered = False

    def append(self, item) -> None:  # type: ignore[override]
        if not self._reentered:
            self._reentered = True
            self._writer.put(self._stream, "logged from a finalizer\n")
        super().append(item)


def test_a_put_reentered_on_the_same_thread_does_not_deadlock() -> None:
    writer = ConsoleWriter()
    stream = _GatedStream()
    stream.release.set()
    writer._queue = _ReenteringQueue(writer, stream)

    done = threading.Event()

    def log_once() -> None:
        writer.put(stream, "first line\n")
        done.set()

    thread = threading.Thread(target=log_once, daemon=True)
    thread.start()
    assert done.wait(5.0), "a re-entrant put deadlocked on the writer's lock"
    assert writer.flush(5.0)
    assert sorted(stream.lines) == ["first line\n", "logged from a finalizer\n"]


def test_a_put_reentered_while_the_writer_thread_is_built_starts_one_thread() -> None:
    """A finalizer that logs during ``threading.Thread(...)`` must not start a second writer."""
    writer = ConsoleWriter()
    stream = _GatedStream()
    stream.release.set()
    started: list[threading.Thread] = []
    real_thread = threading.Thread

    class _ReenteringThread(real_thread):
        def __init__(self, *args, **kwargs) -> None:
            if not started and writer._thread is None and not reentered.is_set():
                reentered.set()
                writer.put(stream, "logged from a finalizer\n")
            super().__init__(*args, **kwargs)

        def start(self) -> None:
            started.append(self)
            super().start()

    reentered = threading.Event()
    with mock.patch(
        "application_sdk.observability.console_sink.threading.Thread",
        _ReenteringThread,
    ):
        writer.put(stream, "first line\n")

    assert reentered.is_set()
    assert len(started) == 1
    assert writer._thread is started[0]
    assert writer.flush(5.0)
    assert sorted(stream.lines) == ["first line\n", "logged from a finalizer\n"]


def test_flush_console_logs_timeout_is_deprecated_and_still_seconds() -> None:
    """``timeout`` (keyword or positional) keeps working for one release and warns."""
    with mock.patch(
        "application_sdk.observability.console_sink.console_writer"
    ) as writer:
        writer.flush.return_value = True
        with pytest.warns(
            DeprecationWarning, match=r"flush_console_logs\(timeout=.*4\.0\.0"
        ):
            assert flush_console_logs(timeout=1.5)
        with pytest.warns(DeprecationWarning, match=r"timeout_seconds"):
            assert flush_console_logs(0.25)
    assert writer.flush.call_args_list == [mock.call(1.5), mock.call(0.25)]


def test_flush_console_logs_timeout_seconds_does_not_warn() -> None:
    with mock.patch(
        "application_sdk.observability.console_sink.console_writer"
    ) as writer:
        writer.flush.return_value = True
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            assert flush_console_logs(timeout_seconds=0.5)
            assert flush_console_logs()
    assert writer.flush.call_args_list == [mock.call(0.5), mock.call(5.0)]
