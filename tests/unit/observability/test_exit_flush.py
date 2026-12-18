"""A short-lived script's final observability flush, at interpreter exit (FND-5464).

Interpreter exit closes every ``ThreadPoolExecutor`` (``threading._shutdown``)
before it runs ``atexit`` handlers. The final flushes used to run from
``atexit``, so their upload, which reads its file through ``run_in_thread``,
failed: the script ended on a traceback and the last batch was lost. These run
a fresh interpreter, because only a real exit runs that order.
"""

from __future__ import annotations

import asyncio
import gzip
import os
import subprocess
import sys
import threading
import warnings
from pathlib import Path

import msgspec
import pytest

from application_sdk.observability import background_loop
from application_sdk.observability import observability as observability_module
from tests.unit.private_stdlib import private_stdlib

_FAILURE_MARKERS = (
    "Traceback",
    "Error flushing records batch",
    "cannot schedule new futures",
    "can't register atexit after shutdown",
)


def _run(code: str, cwd: Path, extra_env: dict[str, str]) -> str:
    """Run *code* in a fresh interpreter in *cwd*; return its stdout and stderr.

    faulthandler is on, so a native crash in the child (a signal such as
    SIGABRT, -6) leaves the Python stack of every thread in its stderr.
    """
    env = {**os.environ, "PYTHONFAULTHANDLER": "1", **extra_env}
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=cwd,
        env=env,
    )
    assert result.returncode == 0, (
        f"exit code {result.returncode}\n"
        f"--- stdout ---\n{result.stdout[-4000:]}\n"
        f"--- stderr ---\n{result.stderr[-4000:]}"
    )
    return result.stdout + result.stderr


def _assert_clean_exit(output: str) -> None:
    found = [marker for marker in _FAILURE_MARKERS if marker in output]
    assert not found, f"exit output has {found}:\n{output[-4000:]}"


def _objectstore_component(components: Path, root: Path) -> None:
    components.mkdir()
    (components / "objectstore.yaml").write_text(
        "apiVersion: dapr.io/v1alpha1\n"
        "kind: Component\n"
        "metadata:\n"
        "  name: objectstore\n"
        "spec:\n"
        "  type: bindings.localstorage\n"
        "  version: v1\n"
        "  metadata:\n"
        "    - name: rootPath\n"
        f'      value: "{root.as_posix()}"\n'
    )


def _uploaded_messages(root: Path) -> list[str]:
    messages = []
    for path in root.rglob("*.json.gz"):
        if "/logs/" not in path.as_posix():
            continue
        with gzip.open(path, "rb") as fh:
            messages.extend(msgspec.json.decode(line).get("message", "") for line in fh)
    return messages


def test_logging_one_liner_exits_cleanly(tmp_path: Path) -> None:
    """The issue's reproduction: no sink installed, one log line."""
    output = _run(
        "from application_sdk.observability.logger_adaptor import get_logger\n"
        "get_logger(__name__).info('hi')\n",
        tmp_path,
        {},
    )
    _assert_clean_exit(output)


_LATE_LINES = 300

# The handler is registered before console_sink is imported, and atexit runs
# handlers last-in first-out, so it runs after the console writer's own exit
# handler: every record it logs arrives after that handler returned. Each
# write sleeps 1 ms before it reaches stdout, so writing them all takes far
# longer than the interpreter takes to finalize once the handler returns.
_LATE_WRITER = f"""\
import atexit, sys, threading, time

class SlowStdout:
    def write(self, text):
        time.sleep(0.001)
        return sys.stdout.write(text)

    def flush(self):
        sys.stdout.flush()

def late_logger():
    def emit():
        for i in range({_LATE_LINES}):
            sink(f"late {{i}}\\n")
    thread = threading.Thread(target=emit)
    thread.start()
    thread.join()

atexit.register(late_logger)
from application_sdk.observability.console_sink import console_writer
sink = console_writer.sink(SlowStdout())
sink("early\\n")
"""


def test_console_records_logged_from_a_thread_during_atexit(tmp_path: Path) -> None:
    """A record queued after the console writer's exit handler used to be
    written by the daemon writer while the interpreter finalized. Frozen
    inside ``stdout.write``, it held the stream's lock, and the final flush
    aborted the process: ``Fatal Python error: _enter_buffered_busy``, exit
    134, or else the lines were lost (FND-5722)."""
    output = _run(_LATE_WRITER, tmp_path, {})
    _assert_clean_exit(output)
    late = [line for line in output.splitlines() if line.startswith("late ")]
    assert len(late) == _LATE_LINES


def test_final_batch_reaches_the_store(tmp_path: Path) -> None:
    """With a sink and a resolvable store, the last batch is uploaded at exit.

    Covers both exit-time uploads: the log sink's final flush and the OTel
    object-store metric reader's last export (``MeterProvider.shutdown``),
    which the log upload's own transfer metric brings into being.
    """
    root = tmp_path / "objectstore"
    components = tmp_path / "components"
    _objectstore_component(components, root)
    output = _run(
        "from application_sdk.storage._observability_sink import (\n"
        "    install_observability_store_sink,\n"
        ")\n"
        "install_observability_store_sink()\n"
        "from application_sdk.observability.logger_adaptor import get_logger\n"
        "get_logger(__name__).info('fnd-5464 last words')\n",
        tmp_path,
        {
            "DAPR_COMPONENTS_PATH": str(components),
            "ATLAN_ENABLE_OBSERVABILITY_STORE_SINK": "true",
        },
    )
    _assert_clean_exit(output)
    assert "fnd-5464 last words" in _uploaded_messages(root)
    assert any(
        "/prometheus-metrics/" in p.as_posix() for p in root.rglob("*.json.gz")
    ), "the metric reader's final export was not uploaded"


class TestRunExitFlushes:
    @pytest.fixture(autouse=True)
    def _isolated(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(background_loop, "_exit_flushes", [])
        monkeypatch.setattr(background_loop, "_exit_flushes_lock", threading.Lock())
        monkeypatch.setattr(
            background_loop, "observability_loop", background_loop.ObservabilityLoop()
        )

    def test_flushes_run_newest_first_before_the_loop_stops(self) -> None:
        calls: list[str] = []
        loop = background_loop.observability_loop
        for name in ("first", "second"):
            background_loop._register_exit_flush(
                lambda name=name: calls.append(f"{name}:{loop.closed}")
            )
        background_loop._run_exit_flushes()
        assert calls == ["second:False", "first:False"]
        assert loop.closed

    def test_flush_registered_during_loop_shutdown_still_runs(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A sink first built inside a final flush registers its exit flush then.
        calls: list[str] = []
        loop = background_loop.observability_loop
        real_shutdown = loop.shutdown

        def shutdown_registering_late() -> bool:
            background_loop._register_exit_flush(lambda: calls.append("late"))
            return real_shutdown()

        monkeypatch.setattr(loop, "shutdown", shutdown_registering_late)
        background_loop._run_exit_flushes()
        assert calls == ["late"]

    def test_a_failing_flush_does_not_stop_the_rest(self) -> None:
        calls: list[str] = []

        def boom() -> None:
            raise RuntimeError("boom")

        background_loop._register_exit_flush(lambda: calls.append("ran"))
        background_loop._register_exit_flush(boom)
        background_loop._run_exit_flushes()
        assert calls == ["ran"]
        assert background_loop.observability_loop.closed

    @pytest.mark.skipif(not hasattr(os, "fork"), reason="no fork() on this platform")
    def test_child_forked_while_the_lock_is_held_still_exits(self) -> None:
        """Another thread held the exit-flush lock at the fork. The child's
        copy must not stay locked, or its exit hook would wait forever."""
        held, release = threading.Event(), threading.Event()

        def hold_lock() -> None:
            with background_loop._exit_flushes_lock:
                held.set()
                release.wait(10)

        holder = threading.Thread(target=hold_lock, daemon=True)
        holder.start()
        assert held.wait(5)
        try:
            with warnings.catch_warnings():
                # 3.12+ warns that forking a multi-threaded process may
                # deadlock; the fork hook exists for exactly that case.
                warnings.simplefilter("ignore", DeprecationWarning)
                pid = os.fork()
            if pid == 0:  # pragma: no cover — runs in the child
                code = 1
                try:
                    ran: list[bool] = []

                    def register_and_run() -> None:
                        background_loop._register_exit_flush(lambda: ran.append(True))
                        background_loop._run_exit_flushes()

                    # Off the main thread, so a lock left held fails the
                    # test by timeout instead of hanging it.
                    done = threading.Thread(target=register_and_run, daemon=True)
                    done.start()
                    done.join(5)
                    if not done.is_alive() and ran == [True]:
                        code = 0
                finally:
                    os._exit(code)
            _, status = os.waitpid(pid, 0)
            assert os.waitstatus_to_exitcode(status) == 0
        finally:
            release.set()
            holder.join(5)


class TestThreadsafeCallsAtExit:
    """FND-5618: obstore resolves each ``*_async`` call's future from a tokio
    thread through ``loop.call_soon_threadsafe``, whose self-pipe write
    releases the GIL. If the process finalizes before that thread takes the
    GIL back, Python 3.13 and earlier end it with ``pthread_exit``, which
    aborts the process from inside Rust. The exit hook waits for such threads.
    """

    @pytest.fixture(autouse=True)
    def _isolated(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(background_loop, "_exit_flushes", [])
        monkeypatch.setattr(background_loop, "_exit_flushes_lock", threading.Lock())
        monkeypatch.setattr(
            background_loop, "observability_loop", background_loop.ObservabilityLoop()
        )

    @staticmethod
    def _thread_inside_call(
        loop: asyncio.AbstractEventLoop, release: threading.Event
    ) -> tuple[threading.Thread, threading.Event]:
        """Start a thread that stays inside ``loop.call_soon_threadsafe``
        until *release* is set: where obstore's thread is while its self-pipe
        write has the GIL released."""
        inside = threading.Event()
        real_write_to_self = loop._write_to_self  # type: ignore[attr-defined]

        def blocking_write_to_self() -> None:
            inside.set()
            release.wait(10)
            real_write_to_self()

        loop._write_to_self = blocking_write_to_self  # type: ignore[attr-defined]
        thread = threading.Thread(
            target=loop.call_soon_threadsafe, args=(lambda: None,), daemon=True
        )
        thread.start()
        assert inside.wait(5)
        return thread, inside

    def test_wait_returns_only_once_no_thread_is_inside(self) -> None:
        loop = background_loop._new_event_loop()
        release = threading.Event()
        try:
            thread, _ = self._thread_inside_call(loop, release)
            assert not background_loop._wait_for_threadsafe_calls(0.05)
            release.set()
            assert background_loop._wait_for_threadsafe_calls(5)
            thread.join(5)
        finally:
            release.set()
            loop.close()

    def test_exit_hook_waits_for_a_thread_inside_the_call(self) -> None:
        loop = background_loop._new_event_loop()
        release = threading.Event()
        try:
            thread, _ = self._thread_inside_call(loop, release)
            threading.Timer(0.2, release.set).start()
            background_loop._run_exit_flushes()
            assert release.is_set()
            assert background_loop._wait_for_threadsafe_calls(0)
            thread.join(5)
        finally:
            release.set()
            loop.close()

    def test_close_waits_for_a_thread_inside_the_call_on_that_loop(self) -> None:
        # A temporary loop can run after the exit barrier (an executor worker
        # logging an error makes the logger flush synchronously): its own
        # close must wait for the obstore thread, or the worker's thread ends
        # and the interpreter finalizes with that thread still mid-call.
        loop = background_loop._new_event_loop()
        release = threading.Event()
        try:
            thread, _ = self._thread_inside_call(loop, release)
            threading.Timer(0.2, release.set).start()
            loop.close()
            assert release.is_set()
            assert loop.is_closed()
            thread.join(5)
        finally:
            release.set()
            if not loop.is_closed():
                loop.close()

    def test_close_does_not_wait_for_another_loops_call(self) -> None:
        busy = background_loop._new_event_loop()
        idle = background_loop._new_event_loop()
        release = threading.Event()
        try:
            thread, _ = self._thread_inside_call(busy, release)
            idle.close()
            assert not release.is_set()
            release.set()
            thread.join(5)
        finally:
            release.set()
            busy.close()
            idle.close()

    def test_a_policy_loop_is_kept_and_left_untracked(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A host's event-loop policy (uvloop, a custom loop) still decides the
        # loop; only the stdlib default loop gains the tracking.
        class PolicyLoop(background_loop._DefaultEventLoop):
            pass

        policy_loop = PolicyLoop()
        try:
            with private_stdlib(background_loop, "asyncio") as local_asyncio:
                monkeypatch.setattr(
                    local_asyncio, "new_event_loop", lambda: policy_loop
                )
                assert background_loop._new_event_loop() is policy_loop
            assert type(policy_loop) is PolicyLoop
        finally:
            policy_loop.close()

    def test_the_default_loop_is_tracked(self) -> None:
        loop = background_loop._new_event_loop()
        try:
            assert type(loop) is background_loop._ExitSafeEventLoop
        finally:
            loop.close()

    def test_wait_restores_the_switch_interval(self) -> None:
        before = sys.getswitchinterval()
        assert background_loop._wait_for_threadsafe_calls(0.5)
        assert sys.getswitchinterval() == before

    def test_observability_loop_is_tracked(self) -> None:
        loop = background_loop.observability_loop

        async def running_loop_type() -> type:
            return type(asyncio.get_running_loop())

        future = loop.submit(running_loop_type())
        assert future is not None
        try:
            assert future.result(5) is background_loop._ExitSafeEventLoop
        finally:
            loop.shutdown(5)

    def test_upload_after_loop_shutdown_runs_on_a_tracked_loop(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The last upload before exit, once the observability loop is closed:
        # the metric reader's final export from ``MeterProvider.shutdown``.
        closed = background_loop.ObservabilityLoop()
        closed.shutdown()
        monkeypatch.setattr(observability_module, "observability_loop", closed)
        loop_types: list[type] = []

        async def fake_upload(
            local_path: str, *_args: object, **_kwargs: object
        ) -> None:
            loop_types.append(type(asyncio.get_running_loop()))
            os.unlink(local_path)

        monkeypatch.setattr(
            observability_module, "_upload_to_observability_stores", fake_upload
        )
        observability_module._write_and_upload_batch(
            [{"message": "x"}],
            signal="metrics",
            data_dir=str(tmp_path),
            seq=0,
            timeout=5,
        )
        assert loop_types == [background_loop._ExitSafeEventLoop]
