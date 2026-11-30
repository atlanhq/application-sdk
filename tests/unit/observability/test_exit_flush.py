"""A short-lived script's final observability flush, at interpreter exit (FND-5464).

Interpreter exit closes every ``ThreadPoolExecutor`` (``threading._shutdown``)
before it runs ``atexit`` handlers. The final flushes used to run from
``atexit``, so their upload, which reads its file through ``run_in_thread``,
failed: the script ended on a traceback and the last batch was lost. These run
a fresh interpreter, because only a real exit runs that order.
"""

from __future__ import annotations

import gzip
import os
import subprocess
import sys
import threading
import warnings
from pathlib import Path

import orjson
import pytest

from application_sdk.observability import background_loop

_FAILURE_MARKERS = (
    "Traceback",
    "Error flushing records batch",
    "cannot schedule new futures",
    "can't register atexit after shutdown",
)


def _run(code: str, cwd: Path, extra_env: dict[str, str]) -> str:
    """Run *code* in a fresh interpreter in *cwd*; return its stderr."""
    env = {**os.environ, **extra_env}
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=cwd,
        env=env,
    )
    assert result.returncode == 0, result.stderr[-4000:]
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
            messages.extend(orjson.loads(line).get("message", "") for line in fh)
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
