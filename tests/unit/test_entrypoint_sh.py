"""Tests for the daprd flags ``entrypoint.sh`` passes.

Runs the real script with a stub ``daprd`` on ``PATH`` that records its
arguments and exits, so the script stops at its startup check. The image's
``/bin/sh`` is busybox ash and has no bash (``Dockerfile`` removes it), so every
script-running test runs under each POSIX shell found here: bash, ``sh`` and
dash (``/bin/sh`` on Debian/Ubuntu CI runners).
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ENTRYPOINT = REPO_ROOT / "entrypoint.sh"
DOCKERFILE = REPO_ROOT / "Dockerfile"

# The daprd flag each Dockerfile-owned DAPR_* variable is handed to.
_DAPRD_FLAG = {
    "DAPR_APP_ID": "--app-id",
    "DAPR_HTTP_PORT": "--dapr-http-port",
    "DAPR_GRPC_PORT": "--dapr-grpc-port",
    "DAPR_LOG_LEVEL": "--log-level",
    "DAPR_METRICS_PORT": "--metrics-port",
    "DAPR_MAX_BODY_SIZE": "--max-body-size",
    "DAPR_GRACEFUL_SHUTDOWN_SECONDS": "--dapr-graceful-shutdown-seconds",
}

_SHELLS = [s for s in ("bash", "sh", "dash") if shutil.which(s)]

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not _SHELLS,
    reason="entrypoint.sh is a POSIX shell script; needs a POSIX shell",
)


@pytest.fixture(params=_SHELLS)
def shell(request: pytest.FixtureRequest) -> str:
    """Each POSIX shell available here; the script must run under all of them."""
    return request.param


def _run_entrypoint(
    tmp_path: Path, shell: str, env: dict[str, str] | None = None
) -> tuple[subprocess.CompletedProcess[str], Path]:
    args_file = tmp_path / "daprd-args"
    stub = tmp_path / "daprd"
    stub.write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$@" > "{args_file}.tmp"\n'
        f'mv "{args_file}.tmp" "{args_file}"\nexit 1\n'
    )
    stub.chmod(0o755)
    # On a busy machine the stub can outlast the 0.5s startup check, and the app
    # is launched. It then waits for the arguments, so its exit cannot stop the
    # stub before they are recorded.
    app = tmp_path / "uv"
    app.write_text(
        f"#!/bin/sh\nwhile [ ! -e '{args_file}' ]; do sleep 0.1; done\nexit 1\n"
    )
    app.chmod(0o755)

    result = subprocess.run(
        [shell, str(ENTRYPOINT)],
        env={"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", **(env or {})},
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result, args_file


def _daprd_args(
    tmp_path: Path, shell: str, env: dict[str, str] | None = None
) -> list[str]:
    _, args_file = _run_entrypoint(tmp_path, shell, env)
    return args_file.read_text().splitlines()


def _flag_value(args: list[str], flag: str) -> str:
    assert flag in args, f"daprd was started without {flag}: {args}"
    return args[args.index(flag) + 1]


def test_pins_internal_grpc_port_apart_from_api_port(
    tmp_path: Path, shell: str
) -> None:
    args = _daprd_args(tmp_path, shell)

    assert _flag_value(args, "--dapr-internal-grpc-port") == "50002"
    assert _flag_value(args, "--dapr-grpc-port") == "50001"


@pytest.mark.parametrize(
    "flag", ["--dapr-listen-addresses", "--dapr-internal-grpc-listen-address"]
)
def test_dapr_apis_listen_on_loopback_only(
    tmp_path: Path, shell: str, flag: str
) -> None:
    """Without these flags daprd binds its APIs on every interface, so anything
    that can reach the pod IP can read the pod's secrets. ``[::1]`` must stay
    out: with IPv6 disabled in the pod, daprd 1.18 fails that bind and its HTTP
    API never serves."""
    args = _daprd_args(tmp_path, shell)

    assert _flag_value(args, flag) == "127.0.0.1"


def test_metrics_listen_address_left_at_default(tmp_path: Path, shell: str) -> None:
    """Prometheus scrapes daprd metrics from off the pod, so they stay on 0.0.0.0."""
    args = _daprd_args(tmp_path, shell)

    assert "--metrics-listen-address" not in args


def test_internal_grpc_port_follows_overridden_api_port(
    tmp_path: Path, shell: str
) -> None:
    args = _daprd_args(tmp_path, shell, {"DAPR_GRPC_PORT": "50002"})

    assert _flag_value(args, "--dapr-grpc-port") == "50002"
    assert _flag_value(args, "--dapr-internal-grpc-port") == "50003"


def test_forwards_internal_grpc_port_override(tmp_path: Path, shell: str) -> None:
    args = _daprd_args(tmp_path, shell, {"DAPR_INTERNAL_GRPC_PORT": "51234"})

    assert _flag_value(args, "--dapr-internal-grpc-port") == "51234"


@pytest.mark.parametrize(
    "env",
    [
        {"DAPR_INTERNAL_GRPC_PORT": "50001"},
        {"DAPR_GRPC_PORT": "50005", "DAPR_INTERNAL_GRPC_PORT": "50005"},
        {"DAPR_INTERNAL_GRPC_PORT": "3500"},
        {"DAPR_INTERNAL_GRPC_PORT": "3100"},
    ],
    ids=["default-api", "overridden-api", "http", "metrics"],
)
def test_refuses_internal_grpc_port_clash(
    tmp_path: Path, shell: str, env: dict[str, str]
) -> None:
    result, args_file = _run_entrypoint(tmp_path, shell, env)

    assert result.returncode == 1
    assert "clashes with another daprd port" in result.stderr
    assert not args_file.exists(), "daprd must not start with a clashing port"


def test_kills_daprd_that_ignores_sigterm_after_app_exits(
    tmp_path: Path, shell: str
) -> None:
    """A daprd that outlives the app must not hold the container up."""
    daprd = tmp_path / "daprd"
    daprd.write_text("#!/bin/sh\ntrap '' TERM\nwhile :; do sleep 1; done\n")
    daprd.chmod(0o755)
    uv = tmp_path / "uv"
    uv.write_text("#!/bin/sh\nexit 0\n")
    uv.chmod(0o755)

    result = subprocess.run(
        [shell, str(ENTRYPOINT)],
        env={
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "DAPR_STOP_TIMEOUT_SECONDS": "1",
        },
        capture_output=True,
        text=True,
        timeout=20,
    )

    assert result.returncode == 0, result.stderr
    assert "daprd still running after 1s, killing it" in result.stdout


def _run_entrypoint_with_failing_app(
    tmp_path: Path, shell: str, app_exit: int
) -> subprocess.CompletedProcess[str]:
    """Run the normal (no-signal) path with an app that exits ``app_exit``."""
    daprd_pid = tmp_path / "daprd-pid"
    daprd = tmp_path / "daprd"
    # Detach from the captured pipes: on a failing exit the script leaves daprd
    # to the container teardown, and an inherited pipe would hold run() open.
    daprd.write_text(
        f"#!/bin/sh\necho $$ > '{daprd_pid}'\nexec >/dev/null 2>&1\n"
        "while :; do sleep 1; done\n"
    )
    daprd.chmod(0o755)
    uv = tmp_path / "uv"
    uv.write_text(f"#!/bin/sh\nexit {app_exit}\n")
    uv.chmod(0o755)

    try:
        return subprocess.run(
            [shell, str(ENTRYPOINT)],
            env={
                "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
                "DAPR_STOP_TIMEOUT_SECONDS": "1",
            },
            capture_output=True,
            text=True,
            timeout=20,
        )
    finally:
        if daprd_pid.exists():
            try:
                os.kill(int(daprd_pid.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_app_killed_by_sigkill_prints_oom_hint(tmp_path: Path, shell: str) -> None:
    """Exit 137 is almost always an OOM kill; the operator hint must reach the log."""
    result = _run_entrypoint_with_failing_app(tmp_path, shell, app_exit=137)

    assert result.returncode == 137
    assert "App exited with code 137" in result.stdout
    assert "CRITICAL: exit code 137 = SIGKILL" in result.stderr


def test_failing_app_exit_is_logged_and_passed_through(
    tmp_path: Path, shell: str
) -> None:
    result = _run_entrypoint_with_failing_app(tmp_path, shell, app_exit=1)

    assert result.returncode == 1
    assert "App exited with code 1" in result.stdout
    assert "CRITICAL" not in result.stderr
    # A crashed app has nothing in flight; don't spend the daprd stop timeout.
    assert "Stopping daprd" not in result.stdout


def _run_entrypoint_and_sigterm(
    tmp_path: Path, shell: str, app_exit_on_term: int
) -> int:
    """Start the entrypoint, SIGTERM it once the app runs, return its exit code."""
    daprd = tmp_path / "daprd"
    daprd.write_text("#!/bin/sh\nwhile :; do sleep 1; done\n")
    daprd.chmod(0o755)
    ready = tmp_path / "app-ready"
    uv = tmp_path / "uv"
    # `sleep & wait`, not a foreground `sleep`: sh runs a trap only once the
    # foreground command returns, but `wait` returns as soon as the signal
    # lands, so the trap fires on delivery instead of up to a second later.
    uv.write_text(
        f"#!/bin/sh\ntrap 'exit {app_exit_on_term}' TERM\n"
        f"touch '{ready}'\n"
        'while :; do sleep 1 & wait "$!"; done\n'
    )
    uv.chmod(0o755)

    proc = subprocess.Popen(
        [shell, str(ENTRYPOINT)],
        env={
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "DAPR_STOP_TIMEOUT_SECONDS": "1",
        },
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        # Signal only once the stub app has installed its TERM trap; earlier,
        # the default action kills it with 143 instead of the code under test.
        deadline = time.monotonic() + 15
        while not ready.exists():
            if proc.poll() is not None or time.monotonic() > deadline:
                pytest.fail("entrypoint did not start the app")
            time.sleep(0.05)
        proc.send_signal(signal.SIGTERM)
        return proc.wait(timeout=20)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_sigterm_path_passes_through_post_drain_exit_code(
    tmp_path: Path, shell: str
) -> None:
    """An app cut short by its post-drain deadline (code 3) is not reported as 0."""
    assert _run_entrypoint_and_sigterm(tmp_path, shell, app_exit_on_term=3) == 3


def test_sigterm_path_graceful_stop_exits_zero(tmp_path: Path, shell: str) -> None:
    assert _run_entrypoint_and_sigterm(tmp_path, shell, app_exit_on_term=0) == 0


def _supervision_stubs(tmp_path: Path, *, deaths: int) -> tuple[Path, Path]:
    """Stub daprd and app for the daprd supervisor.

    daprd counts its starts in a file. Each of the first *deaths* starts waits
    until the app is running, so it always dies after the entrypoint's startup
    check however slow the machine is, then exits 1; later starts stay up until
    SIGTERM. The app runs until daprd has been started ``deaths + 1`` times,
    then exits 0, and records a SIGTERM if it gets one.
    """
    starts = tmp_path / "daprd-starts"
    stopped = tmp_path / "app-stopped"
    app_started = tmp_path / "app-started"
    daprd = tmp_path / "daprd"
    daprd.write_text(
        "#!/bin/sh\n"
        f"n=$(cat '{starts}' 2>/dev/null || echo 0)\n"
        "n=$((n + 1))\n"
        # Write then rename, so a reader never sees the file empty mid-write.
        f"echo \"$n\" > '{starts}.tmp' && mv '{starts}.tmp' '{starts}'\n"
        f'if [ "$n" -le {deaths} ]; then\n'
        f"    while [ ! -e '{app_started}' ]; do sleep 0.1; done\n"
        "    exit 1\n"
        "fi\n"
        "trap 'exit 0' TERM\n"
        'while :; do sleep 1 & wait "$!"; done\n'
    )
    daprd.chmod(0o755)
    uv = tmp_path / "uv"
    uv.write_text(
        "#!/bin/sh\n"
        f"trap \"touch '{stopped}'; exit 143\" TERM\n"
        f"touch '{app_started}'\n"
        "while :; do\n"
        f"    n=$(cat '{starts}' 2>/dev/null || true)\n"
        f'    [ "${{n:-0}}" -ge {deaths + 1} ] && break\n'
        '    sleep 1 & wait "$!"\n'
        "done\n"
        'sleep 1 & wait "$!"\n'
        "exit 0\n"
    )
    uv.chmod(0o755)
    return starts, stopped


def _run_supervised(tmp_path: Path, shell: str, env: dict[str, str]) -> tuple[int, str]:
    proc = subprocess.Popen(
        [shell, str(ENTRYPOINT)],
        env={
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "DAPR_STOP_TIMEOUT_SECONDS": "2",
            "DAPR_RESTART_BACKOFF_SECONDS": "0",
            **env,
        },
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        try:
            _, stderr = proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            pytest.fail("entrypoint did not finish")
        return proc.returncode, stderr
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()


def test_restarts_daprd_in_place_when_it_dies_after_startup(
    tmp_path: Path, shell: str
) -> None:
    """daprd dying after the startup check is started again; the app keeps running."""
    starts, stopped = _supervision_stubs(tmp_path, deaths=2)

    returncode, stderr = _run_supervised(tmp_path, shell, {})

    assert returncode == 0, stderr
    assert starts.read_text().strip() == "3"
    assert (
        "WARN: daprd exited with code 1 while the app was running; "
        "restarting it in 0s (restart 1 in a row)"
    ) in stderr
    assert "(restart 2 in a row)" in stderr
    assert not stopped.exists(), "the app was stopped although daprd came back"


def test_keeps_restarting_daprd_and_escalates_to_error(
    tmp_path: Path, shell: str
) -> None:
    """A daprd that keeps dying is restarted every time; the app and the
    container are never stopped for it, and the log turns ERROR from the 4th
    restart in a row."""
    starts, stopped = _supervision_stubs(tmp_path, deaths=5)

    returncode, stderr = _run_supervised(tmp_path, shell, {})

    assert returncode == 0, stderr
    assert starts.read_text().strip() == "6"
    assert "WARN: daprd exited with code 1" in stderr
    assert (
        "WARN: "
        + "daprd exited with code 1 while the app was running; restarting it in 0s (restart 3 in a row)"
        in stderr
    )
    for n in (4, 5):
        assert (
            "ERROR: daprd exited with code 1 while the app was running; "
            f"restarting it in 0s (restart {n} in a row)"
        ) in stderr
    assert "(restart 6 in a row)" not in stderr
    assert not stopped.exists(), "the app was stopped because daprd kept dying"


def test_sigterm_during_restart_backoff_stops_at_once(
    tmp_path: Path, shell: str
) -> None:
    """A SIGTERM that lands in the backoff runs the shutdown trap on delivery.

    A 100s step also shows the backoff is capped at 60s."""
    starts, stopped = _supervision_stubs(tmp_path, deaths=1)
    stderr_file = tmp_path / "stderr"
    # stderr goes to a file, not a pipe: the backoff's `sleep 60` outlives the
    # script and would hold a pipe open. In a container PID 1 exiting reaps it.
    with stderr_file.open("w") as stderr_out:
        proc = subprocess.Popen(
            [shell, str(ENTRYPOINT)],
            env={
                "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
                "DAPR_STOP_TIMEOUT_SECONDS": "2",
                "DAPR_RESTART_BACKOFF_SECONDS": "100",
            },
            stdout=subprocess.DEVNULL,
            stderr=stderr_out,
            start_new_session=True,
        )
    try:
        deadline = time.monotonic() + 15
        while not starts.exists():
            if time.monotonic() > deadline:
                pytest.fail("daprd never started")
            time.sleep(0.1)
        # daprd's first start dies once the app is up; the backoff starts within ~1s.
        time.sleep(3)
        proc.send_signal(signal.SIGTERM)
        try:
            returncode = proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pytest.fail("the trap waited out the 60s backoff")
        stderr = stderr_file.read_text()
        assert "restarting it in 60s" in stderr
        assert returncode == 0, stderr
        assert stopped.exists(), "the app was not told to stop"
        assert starts.read_text().strip() == "1", (
            "daprd was started after the app exited"
        )
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()


def _run_with_stubs(
    tmp_path: Path,
    shell: str,
    *,
    daprd: str,
    app: str,
    backoff: str,
    sigterm_when: Path | None = None,
) -> tuple[int, str, float]:
    """Run the entrypoint with these stub bodies; return exit code, stderr and
    how long it took. SIGTERMs it once *sigterm_when* exists, if given."""
    for name, body in (("daprd", daprd), ("uv", app)):
        stub = tmp_path / name
        stub.write_text(f"#!/bin/sh\n{body}")
        stub.chmod(0o755)
    # A file, not a pipe: a leftover backoff sleep would hold a pipe open.
    stderr_file = tmp_path / "stderr"
    start = time.monotonic()
    with stderr_file.open("w") as stderr_out:
        proc = subprocess.Popen(
            [shell, str(ENTRYPOINT)],
            env={
                "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
                "DAPR_STOP_TIMEOUT_SECONDS": "2",
                "DAPR_RESTART_BACKOFF_SECONDS": backoff,
            },
            stdout=subprocess.DEVNULL,
            stderr=stderr_out,
            start_new_session=True,
        )
    try:
        if sigterm_when is not None:
            while not sigterm_when.exists():
                if proc.poll() is not None or time.monotonic() - start > 15:
                    pytest.fail(f"never got to SIGTERM: {stderr_file.read_text()}")
                time.sleep(0.05)
            proc.send_signal(signal.SIGTERM)
        try:
            returncode = proc.wait(timeout=25)
        except subprocess.TimeoutExpired:
            pytest.fail(f"entrypoint did not finish: {stderr_file.read_text()}")
        return returncode, stderr_file.read_text(), time.monotonic() - start
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        proc.wait()


def test_restarts_daprd_that_dies_while_the_app_drains(
    tmp_path: Path, shell: str
) -> None:
    """A worker can drain for hours after SIGTERM and still needs daprd."""
    ready, draining, second = (tmp_path / n for n in ("ready", "draining", "second"))
    returncode, stderr, _ = _run_with_stubs(
        tmp_path,
        shell,
        daprd=(
            f"if [ -e '{draining}' ]; then\n"
            f"    touch '{second}'; trap 'exit 0' TERM\n"
            '    while :; do sleep 1 & wait "$!"; done\n'
            "fi\n"
            f"while [ ! -e '{draining}' ]; do sleep 0.1; done\n"
            "exit 1\n"
        ),
        # The drain ends, with 0, only once a second daprd is up.
        app=(
            f"trap \"touch '{draining}'\" TERM\n"
            f"touch '{ready}'\n"
            f"while [ ! -e '{second}' ]; do sleep 0.1; done\n"
            "exit 0\n"
        ),
        backoff="1",
        sigterm_when=ready,
    )

    assert returncode == 0, stderr
    assert "restarting it in 1s (restart 1 in a row)" in stderr


def test_app_crash_during_restart_backoff_ends_the_container_at_once(
    tmp_path: Path, shell: str
) -> None:
    """The backoff must not delay noticing that the app itself is gone."""
    app_started = tmp_path / "app-started"
    returncode, stderr, elapsed = _run_with_stubs(
        tmp_path,
        shell,
        daprd=f"while [ ! -e '{app_started}' ]; do sleep 0.1; done\nexit 1\n",
        app=(
            f"touch '{app_started}'\n"
            f"while ! grep -q restarting '{tmp_path}/stderr'; do sleep 0.1; done\n"
            "exit 7\n"
        ),
        backoff="100",
    )

    assert returncode == 7, stderr
    assert "restarting it in 60s" in stderr
    assert elapsed < 20, "the app's exit waited for the backoff"


def test_losing_the_supervisor_does_not_stop_the_app(
    tmp_path: Path, shell: str
) -> None:
    """Supervision is best effort: if it dies, the app must run on to its own exit."""
    supervisor, finished = tmp_path / "supervisor-pid", tmp_path / "app-finished"
    returncode, stderr, _ = _run_with_stubs(
        tmp_path,
        shell,
        daprd=f"echo \"$PPID\" > '{supervisor}'\nwhile :; do sleep 1; done\n",
        app=(
            f"kill -KILL \"$(cat '{supervisor}')\" || exit 9\n"
            f"sleep 2\ntouch '{finished}'\nexit 0\n"
        ),
        backoff="1",
    )

    assert returncode == 0, stderr
    assert finished.exists(), "the container ended before the app did"


@pytest.mark.parametrize("value", ["-1", "two", "1.5", "08"])
def test_rejects_malformed_restart_backoff(
    tmp_path: Path, shell: str, value: str
) -> None:
    var = "DAPR_RESTART_BACKOFF_SECONDS"
    result, args_file = _run_entrypoint(tmp_path, shell, {var: value})

    assert result.returncode == 1
    assert f"{var}={value} is not a non-negative integer" in result.stderr
    assert not args_file.exists(), "daprd was started despite a bad setting"


def _dockerfile_dapr_env() -> dict[str, str]:
    """``DAPR_*`` values the image's ``ENV`` instructions set."""
    text = DOCKERFILE.read_text().replace("\\\n", " ")
    env: dict[str, str] = {}
    for line in text.splitlines():
        if line.startswith("ENV "):
            env.update(re.findall(r"(DAPR_\w+)=(\S+)", line))
    return env


def test_every_dockerfile_dapr_var_maps_to_a_daprd_flag() -> None:
    """A new ``DAPR_*`` ``ENV`` line must be added to the drift check below."""
    dockerfile_env = _dockerfile_dapr_env()

    assert "DAPR_APP_ID" in dockerfile_env, "Dockerfile ENV parse found nothing"
    assert set(dockerfile_env) == set(_DAPRD_FLAG)


def test_unset_defaults_match_dockerfile_env(tmp_path: Path, shell: str) -> None:
    """The Dockerfile ``ENV`` owns these defaults; the script's own fallbacks
    must resolve to the same values, or a run outside the image (and any
    reader of the script) sees a default the image never uses."""
    args = _daprd_args(tmp_path, shell)

    for var, value in _dockerfile_dapr_env().items():
        assert _flag_value(args, _DAPRD_FLAG[var]) == value, var


def test_app_id_does_not_fall_back_to_service_name(tmp_path: Path, shell: str) -> None:
    """Inside the image ``DAPR_APP_ID`` is always set, so the app-id never came
    from ``ATLAN_SERVICE_NAME``; outside it, it must not either."""
    args = _daprd_args(tmp_path, shell, {"ATLAN_SERVICE_NAME": "some-service"})

    assert _flag_value(args, "--app-id") == "app"


def test_dapr_log_forwarder_fallback_matches_dockerfile_env() -> None:
    """The forwarder mirrors the entrypoint's ``DAPR_LOG_LEVEL`` fallback."""
    from application_sdk.observability import dapr_log_forwarder

    assert (
        dapr_log_forwarder._ENTRYPOINT_DAPR_LOG_LEVEL_FALLBACK
        == _dockerfile_dapr_env()["DAPR_LOG_LEVEL"]
    )
