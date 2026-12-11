"""Unit tests for env-var loaders in :mod:`application_sdk.constants`."""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

import application_sdk.constants as constants
from application_sdk.constants import (
    _load_application_version,
    _load_commit_sha,
    _load_dirty_restart_max_wait_seconds,
    _load_non_negative_finite_float,
    _load_oom_restart_check,
    _load_storage_lock_wait_progress_seconds,
    _load_use_server_side_cursor,
    _load_worker_liveness_max_idle_seconds,
    _load_worker_liveness_max_zero_poller_readings,
)


class TestLoadWorkerLivenessMaxIdleSeconds:
    """Cover the ``ATLAN_WORKER_LIVENESS_MAX_IDLE_SECONDS`` loader."""

    def test_default_when_unset(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("ATLAN_WORKER_LIVENESS_MAX_IDLE_SECONDS", raising=False)
        assert _load_worker_liveness_max_idle_seconds() == 0.0

    def test_valid_positive_value(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("ATLAN_WORKER_LIVENESS_MAX_IDLE_SECONDS", "30")
        assert _load_worker_liveness_max_idle_seconds() == 30.0

    def test_negative_clamped_to_zero(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("ATLAN_WORKER_LIVENESS_MAX_IDLE_SECONDS", "-5")
        assert _load_worker_liveness_max_idle_seconds() == 0.0

    def test_non_numeric_falls_back_to_zero(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("ATLAN_WORKER_LIVENESS_MAX_IDLE_SECONDS", "abc")
        with pytest.warns(RuntimeWarning, match="not a number"):
            assert _load_worker_liveness_max_idle_seconds() == 0.0

    def test_inf_falls_back_to_zero(self, monkeypatch: pytest.MonkeyPatch):
        # ``inf`` parses but a window that can never trip is silently useless.
        monkeypatch.setenv("ATLAN_WORKER_LIVENESS_MAX_IDLE_SECONDS", "inf")
        with pytest.warns(RuntimeWarning, match="not finite"):
            assert _load_worker_liveness_max_idle_seconds() == 0.0

    def test_nan_falls_back_to_zero(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("ATLAN_WORKER_LIVENESS_MAX_IDLE_SECONDS", "nan")
        with pytest.warns(RuntimeWarning, match="not finite"):
            assert _load_worker_liveness_max_idle_seconds() == 0.0


class TestLoadWorkerLivenessPollLoopChecks:
    """Cover the FND-4641 ``/live`` poll-loop env loaders."""

    def test_zero_poller_readings_default(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv(
            "ATLAN_WORKER_LIVENESS_MAX_ZERO_POLLER_READINGS", raising=False
        )
        assert _load_worker_liveness_max_zero_poller_readings() == 5

    @pytest.mark.parametrize(("raw", "expected"), [("0", 0), ("8", 8), ("-2", 0)])
    def test_zero_poller_readings_values(
        self, monkeypatch: pytest.MonkeyPatch, raw: str, expected: int
    ):
        monkeypatch.setenv("ATLAN_WORKER_LIVENESS_MAX_ZERO_POLLER_READINGS", raw)
        assert _load_worker_liveness_max_zero_poller_readings() == expected

    @pytest.mark.parametrize("raw", ["five", "0.5", "2.9", "inf", "nan"])
    def test_non_integer_keeps_the_check_on(
        self, monkeypatch: pytest.MonkeyPatch, raw: str
    ):
        """A typo or a fraction must not silently disable a default-on check.

        Regression: a float parse truncated ``0.5`` to ``0`` (disabled).
        """
        monkeypatch.setenv("ATLAN_WORKER_LIVENESS_MAX_ZERO_POLLER_READINGS", raw)
        with pytest.warns(RuntimeWarning, match="not an integer"):
            assert _load_worker_liveness_max_zero_poller_readings() == 5

    def test_fatal_recovery_default(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv(
            "ATLAN_WORKER_LIVENESS_FATAL_RECOVERY_SECONDS", raising=False
        )
        assert (
            _load_non_negative_finite_float(
                "ATLAN_WORKER_LIVENESS_FATAL_RECOVERY_SECONDS", 600.0
            )
            == 600.0
        )

    def test_fatal_recovery_inf_falls_back_to_default(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("ATLAN_WORKER_LIVENESS_FATAL_RECOVERY_SECONDS", "inf")
        with pytest.warns(RuntimeWarning, match="not finite"):
            assert (
                _load_non_negative_finite_float(
                    "ATLAN_WORKER_LIVENESS_FATAL_RECOVERY_SECONDS", 600.0
                )
                == 600.0
            )


class TestUseServerSideCursor:
    """Cover the ``ATLAN_SQL_USE_SERVER_SIDE_CURSOR`` opt-out.

    The flag is a module-level constant evaluated at import time, so each case
    calls its loader under a patched environment. Reloading the module instead
    would re-create every class and enum in it for the rest of the xdist worker.
    """

    def _load(self) -> bool:
        return _load_use_server_side_cursor()

    def test_default_enabled_when_unset(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("ATLAN_SQL_USE_SERVER_SIDE_CURSOR", raising=False)
        assert self._load() is True

    @pytest.mark.parametrize("value", ["false", "False", "FALSE", " false ", "0", "no"])
    def test_opt_out_disables(self, monkeypatch: pytest.MonkeyPatch, value: str):
        # Regression: ``bool(os.getenv(...))`` made every non-empty string —
        # including "false" — truthy, so the documented opt-out could not
        # disable server-side cursors.
        monkeypatch.setenv("ATLAN_SQL_USE_SERVER_SIDE_CURSOR", value)
        assert self._load() is False

    @pytest.mark.parametrize("value", ["true", "True", "TRUE", " true "])
    def test_explicit_true_enables(self, monkeypatch: pytest.MonkeyPatch, value: str):
        monkeypatch.setenv("ATLAN_SQL_USE_SERVER_SIDE_CURSOR", value)
        assert self._load() is True

    def test_empty_string_still_disables(self, monkeypatch: pytest.MonkeyPatch):
        # The only opt-out that worked before the fix must keep working — the
        # one flag where an explicitly empty value is not the default.
        monkeypatch.setenv("ATLAN_SQL_USE_SERVER_SIDE_CURSOR", "")
        assert self._load() is False

    def test_sql_client_default_is_the_constant(self):
        """BaseSQLClient binds the constant as its default at import time."""
        from application_sdk.clients.sql import BaseSQLClient

        assert BaseSQLClient.use_server_side_cursor is constants.USE_SERVER_SIDE_CURSOR


class TestStorageLockWaitProgressSeconds:
    """Cover the ``ATLAN_STORAGE_LOCK_WAIT_PROGRESS_SECONDS`` clamp.

    The value is load-bearing config, not a cosmetic interval: a waiter queued
    behind another activity's multi-GB download makes no transfer progress of
    its own, so it marks progress on this interval to avoid being killed by the
    stall watchdog. The interval must therefore stay under the watchdog budget
    an operator configured — which is why the default is capped at a quarter of
    ``ATLAN_MAX_NO_PROGRESS_SECONDS`` rather than a bare 30. Evaluated at import
    time, so each case calls the loader under a patched environment.
    (CONNECT-1126)
    """

    def _load(self, monkeypatch: pytest.MonkeyPatch, **env: str | None) -> float:
        for name in (
            "ATLAN_STORAGE_LOCK_WAIT_PROGRESS_SECONDS",
            "ATLAN_MAX_NO_PROGRESS_SECONDS",
        ):
            monkeypatch.delenv(name, raising=False)
        for name, value in env.items():
            if value is not None:
                monkeypatch.setenv(name, value)
        return _load_storage_lock_wait_progress_seconds()

    def test_default_when_unset(self, monkeypatch: pytest.MonkeyPatch):
        # 30 sits well under a quarter of the 900s default budget, so the cap
        # is inactive and the documented default survives.
        assert self._load(monkeypatch) == 30.0

    def test_custom_value_under_the_cap_is_honoured(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        assert (
            self._load(monkeypatch, ATLAN_STORAGE_LOCK_WAIT_PROGRESS_SECONDS="10")
            == 10.0
        )

    def test_lowered_watchdog_budget_pulls_the_interval_down(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        # The invariant this constant exists for: an operator who lowers the
        # budget below the interval would otherwise get the exact failure the
        # marking prevents — a correctly-waiting activity killed as stalled.
        assert self._load(monkeypatch, ATLAN_MAX_NO_PROGRESS_SECONDS="20") == 5.0

    def test_explicit_value_above_the_cap_is_clamped(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        assert (
            self._load(
                monkeypatch,
                ATLAN_STORAGE_LOCK_WAIT_PROGRESS_SECONDS="600",
                ATLAN_MAX_NO_PROGRESS_SECONDS="120",
            )
            == 30.0
        )

    @pytest.mark.parametrize("value", ["0", "-5", "0.25"])
    def test_sub_second_values_are_floored(
        self, monkeypatch: pytest.MonkeyPatch, value: str
    ):
        # A zero or negative timeout on the guard's ``asyncio.wait_for`` would
        # turn the queued wait into a busy spin.
        assert (
            self._load(monkeypatch, ATLAN_STORAGE_LOCK_WAIT_PROGRESS_SECONDS=value)
            == 1.0
        )

    @pytest.mark.parametrize("budget", ["0", "-60", "0.5"])
    def test_an_unusable_watchdog_budget_caps_from_the_default(
        self, monkeypatch: pytest.MonkeyPatch, budget: str
    ):
        # Under 1s (zero and negative included) is "use the default 900" for the watchdog, so the
        # cap is a quarter of 900 and the 30s default survives. Reading the raw
        # value instead would cap at 1s and mark progress every second.
        with pytest.warns(RuntimeWarning, match="below 1s"):
            assert self._load(monkeypatch, ATLAN_MAX_NO_PROGRESS_SECONDS=budget) == 30.0

    def test_a_float_watchdog_budget_is_read_as_a_float(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        assert (
            self._load(
                monkeypatch,
                ATLAN_STORAGE_LOCK_WAIT_PROGRESS_SECONDS="600",
                ATLAN_MAX_NO_PROGRESS_SECONDS="1200.0",
            )
            == 300.0
        )

    def test_tiny_watchdog_budget_still_floors_at_one_second(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        # The floor wins over the cap: better a waiter that marks too often
        # than one that spins.
        assert self._load(monkeypatch, ATLAN_MAX_NO_PROGRESS_SECONDS="2") == 1.0

    async def test_a_contended_guard_marks_progress_at_the_interval(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """The clamp is only worth anything if the guard actually uses it.

        Pins the wiring end to end: a second caller blocked on a held lock
        marks progress once per interval rather than waiting silently.
        """
        import asyncio
        from unittest.mock import MagicMock, patch

        from application_sdk.storage._locks import PathLockRegistry

        registry = PathLockRegistry("test.lock_wait")
        tracker = MagicMock()
        marked_twice = asyncio.Event()

        def _count_mark(*_args: object) -> None:
            if tracker.mark_progress.call_count >= 2:
                marked_twice.set()

        tracker.mark_progress.side_effect = _count_mark

        with (
            patch.object(constants, "STORAGE_LOCK_WAIT_PROGRESS_SECONDS", 0.01),
            patch(
                "application_sdk.storage._locks.current_progress_tracker",
                return_value=tracker,
            ),
        ):
            async with registry.guard("/tmp/contended"):
                waiter = asyncio.create_task(
                    self._hold_briefly(registry, "/tmp/contended")
                )
                # Wait for the marks, not for a fixed sleep. A starved runner
                # can fire fewer than two 10ms intervals in any fixed window
                # (FND-4018). A waiter that never marks still fails, at the
                # timeout. The interval stays 0.01s, so passing still proves
                # the guard reads the patched constant: the 30s default would
                # not mark twice before the timeout.
                try:
                    await asyncio.wait_for(marked_twice.wait(), timeout=10)
                except TimeoutError:
                    pytest.fail(
                        "a queued waiter marked progress "
                        f"{tracker.mark_progress.call_count} times in 10s at a "
                        "0.01s interval — the stall watchdog would kill it"
                    )
                assert tracker.mark_progress.call_args[0][0] == "test.lock_wait"
            await waiter

    @staticmethod
    async def _hold_briefly(registry, path: str) -> None:
        async with registry.guard(path):
            pass


class TestLoadDirtyRestartMaxWaitSeconds:
    """Cover the ``ATLAN_DIRTY_RESTART_IDLE_MAX_SECONDS`` loader."""

    ENV = "ATLAN_DIRTY_RESTART_IDLE_MAX_SECONDS"

    def test_default_when_unset(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv(self.ENV, raising=False)
        assert _load_dirty_restart_max_wait_seconds() == 150

    def test_valid_positive_value(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv(self.ENV, "900")
        assert _load_dirty_restart_max_wait_seconds() == 900

    def test_zero_is_the_kill_switch(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv(self.ENV, "0")
        assert _load_dirty_restart_max_wait_seconds() == 0

    def test_negative_clamped_to_zero(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv(self.ENV, "-30")
        assert _load_dirty_restart_max_wait_seconds() == 0

    def test_non_numeric_falls_back_to_the_default(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """A typo in a deployment must not stop a worker from running at all."""
        monkeypatch.setenv(self.ENV, "abc")
        with pytest.warns(RuntimeWarning, match="not an integer"):
            assert _load_dirty_restart_max_wait_seconds() == 150


class TestLoadBuildInfo:
    """Cover the baked ``app/atlan_build.json`` identity loader."""

    def test_reads_baked_identity(self, tmp_path):
        p = tmp_path / "atlan_build.json"
        p.write_text(
            '{"app_version": "1.4.0", "commit_sha": "abc1234def", '
            '"image": "ghcr.io/atlanhq/x:1.4.0", "built_at": "2026-09-10T00:00:00+00:00"}'
        )
        info = constants.load_build_info(str(p))
        assert info["app_version"] == "1.4.0"
        assert info["commit_sha"] == "abc1234def"
        assert info["image"] == "ghcr.io/atlanhq/x:1.4.0"

    def test_missing_file_is_empty(self, tmp_path):
        assert constants.load_build_info(str(tmp_path / "nope.json")) == {}

    def test_malformed_file_is_empty(self, tmp_path):
        p = tmp_path / "atlan_build.json"
        p.write_text("{not json")
        assert constants.load_build_info(str(p)) == {}

    def test_non_object_is_empty(self, tmp_path):
        p = tmp_path / "atlan_build.json"
        p.write_text('["a", "b"]')
        assert constants.load_build_info(str(p)) == {}

    def test_env_override_path(self, tmp_path, monkeypatch: pytest.MonkeyPatch):
        p = tmp_path / "custom.json"
        p.write_text('{"app_version": "9.9.9", "commit_sha": "feedface"}')
        monkeypatch.setenv("ATLAN_BUILD_INFO_PATH", str(p))
        assert constants.load_build_info()["app_version"] == "9.9.9"

    def test_baked_wins_over_env(self, tmp_path, monkeypatch: pytest.MonkeyPatch):
        """The file describes the image; the env var describes what the deployer
        thinks it deployed. When both exist the image is the truth."""
        p = tmp_path / "atlan_build.json"
        p.write_text('{"app_version": "1.4.0", "commit_sha": "abc1234"}')
        monkeypatch.setenv("ATLAN_BUILD_INFO_PATH", str(p))
        monkeypatch.setenv("ATLAN_APPLICATION_VERSION", "1.3.0")
        info = constants.load_build_info()
        assert _load_application_version(info) == "1.4.0"
        assert _load_commit_sha(info) == "abc1234"

    def test_env_fallback_when_no_file(self, tmp_path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("ATLAN_BUILD_INFO_PATH", str(tmp_path / "absent.json"))
        monkeypatch.setenv("ATLAN_APPLICATION_VERSION", "1.3.0")
        monkeypatch.delenv("ATLAN_COMMIT_SHA", raising=False)
        info = constants.load_build_info()
        assert _load_application_version(info) == "1.3.0"
        assert _load_commit_sha(info) == ""


class TestLoadOomRestartCheck:
    """Cover the ``ATLAN_OOM_RESTART_CHECK`` loader."""

    ENV = "ATLAN_OOM_RESTART_CHECK"

    def test_default_when_unset(self, monkeypatch: pytest.MonkeyPatch):
        """The default asks nothing, so a restart resumes as it always did."""
        monkeypatch.delenv(self.ENV, raising=False)
        assert _load_oom_restart_check() == "none"

    def test_the_api_check_is_opted_into(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv(self.ENV, "api")
        assert _load_oom_restart_check() == "api"

    def test_case_and_padding_are_tolerated(self, monkeypatch: pytest.MonkeyPatch):
        """Helm renders values with whatever whitespace the template had."""
        monkeypatch.setenv(self.ENV, " API\n")
        assert _load_oom_restart_check() == "api"

    def test_an_unknown_word_falls_back_and_says_so(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """Without this the typo would land on whichever branch is the else, and
        a fleet would quietly be running handling nobody selected."""
        monkeypatch.setenv(self.ENV, "apiserver")
        with pytest.warns(RuntimeWarning, match="is not one of"):
            assert _load_oom_restart_check() == "none"


_SDK_ROOT = Path(constants.__file__).parent


def _guarded_sources() -> list[Path]:
    """Every SDK module the env-read guard covers.

    Everything under ``application_sdk/`` except ``_env.py`` itself (the one
    place allowed to read the environment raw) and ``testing/`` (the test
    harness, whose variables CI sets and a deployed app never reads).
    """
    return sorted(
        path
        for path in _SDK_ROOT.rglob("*.py")
        if path != _SDK_ROOT / "_env.py" and _SDK_ROOT / "testing" not in path.parents
    )


def _is_env_read(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and ast.unparse(node.func) in {
        "os.getenv",
        "os.environ.get",
    }


_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _walk_scope(scope: ast.AST) -> list[ast.AST]:
    """The nodes of *scope*, not descending into nested functions.

    Each function is its own scope, so a ``raw`` assigned from an env read in
    one function does not mark an unrelated ``raw`` in another.
    """
    nodes: list[ast.AST] = []
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        nodes.append(node)
        if not isinstance(node, _FUNCTION_NODES):
            stack.extend(ast.iter_child_nodes(node))
    return nodes


def _env_fed_names(scope: ast.AST) -> set[str]:
    """Names assigned from an expression that contains an env read in *scope*.

    So ``raw = os.getenv(K)`` followed by ``int(raw)`` counts as a numeric
    conversion of an env read, as ``int(os.getenv(K))`` does.
    """
    names: set[str] = set()
    for node in _walk_scope(scope):
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            value = node.value
            if value is None or not any(_is_env_read(n) for n in ast.walk(value)):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(t.id for t in targets if isinstance(t, ast.Name))
    return names


def _numeric_conversions_of_env_reads(tree: ast.Module) -> list[ast.Call]:
    scopes: list[ast.AST] = [tree]
    scopes += [n for n in ast.walk(tree) if isinstance(n, _FUNCTION_NODES)]
    found: list[ast.Call] = []
    for scope in scopes:
        fed = _env_fed_names(scope)
        for node in _walk_scope(scope):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in {"int", "float"}
                and node.args
            ):
                continue
            arg = node.args[0]
            if any(_is_env_read(n) for n in ast.walk(arg)) or any(
                isinstance(n, ast.Name) and n.id in fed for n in ast.walk(arg)
            ):
                found.append(node)
    return sorted(found, key=lambda n: (n.lineno, n.col_offset))


def _string_reads_with_a_default(tree: ast.Module) -> list[ast.Call]:
    """Two-argument env reads whose default is not provably ``""`` or ``None``.

    ``os.getenv(K, "x")`` returns ``""`` for an empty value, so the default is
    skipped exactly when a Helm value is left unset. ``env_str`` keeps it.
    """
    found = []
    for node in ast.walk(tree):
        if not _is_env_read(node):
            continue
        if len(node.args) >= 2:
            default = node.args[1]
        else:
            keyword = next((k for k in node.keywords if k.arg == "default"), None)
            if keyword is None:
                continue
            default = keyword.value
        if isinstance(default, ast.Constant) and default.value in ("", None):
            continue
        found.append(node)
    return found


class TestEveryEnvReadIsTolerant:
    """Guard for FND-4891 and FND-5223, over every module in the package.

    A bare ``int(os.getenv(...))`` turns one empty Helm value into a process
    that cannot start (or, read through a variable, a hand-rolled parser that
    drifts from the shared rules: negatives and ``inf`` let through). A
    two-argument ``os.getenv(K, default)`` skips the default on an empty value.
    A hand-written ``== "true"`` brings back a second boolean vocabulary. All of
    them go through ``application_sdk._env`` instead.
    """

    @staticmethod
    def _offenders(finder) -> list[str]:
        offenders = []
        for path in _guarded_sources():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            rel = path.relative_to(_SDK_ROOT.parent)
            offenders += [
                f"{rel}:{node.lineno}: {ast.unparse(node)}" for node in finder(tree)
            ]
        return sorted(offenders)

    def test_the_guard_covers_the_whole_package(self) -> None:
        """A guard that parses one file reports nothing about the others."""
        covered = {p.relative_to(_SDK_ROOT).as_posix() for p in _guarded_sources()}
        assert {
            "constants.py",
            "_obstore_config.py",
            "storage/preflight.py",
            "execution/settings.py",
        } <= covered
        assert "_env.py" not in covered

    def test_the_finders_catch_each_shape(self) -> None:
        """The finders flag what they exist for, so an empty result means clean."""
        tree = ast.parse(
            "import os\n"
            "a = int(os.getenv('A'))\n"
            "def f():\n"
            "    raw = os.environ.get('B', '').strip()\n"
            "    return float(raw)\n"
            "c = os.getenv('C', 'default')\n"
            "d = os.environ.get('D', name)\n"
            "e = os.getenv('E', '')\n"
            "g = os.getenv('G')\n"
            "k = os.getenv('K', default='fallback')\n"
            "n = os.environ.get('N', default=None)\n"
            "def h(raw):\n"
            "    return int(raw)\n"
        )
        assert [ast.unparse(n) for n in _numeric_conversions_of_env_reads(tree)] == [
            "int(os.getenv('A'))",
            "float(raw)",
        ]
        assert [ast.unparse(n) for n in _string_reads_with_a_default(tree)] == [
            "os.getenv('C', 'default')",
            "os.environ.get('D', name)",
            "os.getenv('K', default='fallback')",
        ]

    def test_no_numeric_conversion_of_an_env_read(self) -> None:
        assert self._offenders(_numeric_conversions_of_env_reads) == []

    def test_no_string_read_whose_default_an_empty_value_skips(self) -> None:
        assert self._offenders(_string_reads_with_a_default) == []

    def test_no_hand_written_boolean_comparison_of_an_env_read(self) -> None:
        tree = ast.parse(Path(constants.__file__).read_text())
        offenders = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Compare):
                continue
            calls = [n for n in ast.walk(node.left) if _is_env_read(n)]
            words = {
                c.value
                for c in node.comparators
                if isinstance(c, ast.Constant) and isinstance(c.value, str)
            }
            if calls and words & {"true", "false"}:
                offenders.append(ast.unparse(node))
        assert offenders == []


class TestDeprecatedApplicationMode:
    """``APPLICATION_MODE`` and friends: served lazily, never fail the import."""

    @pytest.mark.parametrize("value", ["combined", "handler", "bogus", "", "  "])
    def test_any_value_imports_the_module(
        self, monkeypatch: pytest.MonkeyPatch, value: str
    ):
        """Before FND-4890 any value outside LOCAL/WORKER/SERVER raised at import.

        A fresh interpreter, because reloading the module in-process would
        rebind every constant other tests already hold.
        """
        monkeypatch.setenv("APPLICATION_MODE", value)
        result = subprocess.run(
            [sys.executable, "-c", "import application_sdk.constants"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("LOCAL", "LOCAL"),
            ("worker", "WORKER"),
            (" Server ", "SERVER"),
            ("combined", "LOCAL"),
            ("handler", "SERVER"),
            ("bogus", "LOCAL"),
        ],
    )
    def test_value_is_parsed_tolerantly_on_access(
        self, monkeypatch: pytest.MonkeyPatch, value: str, expected: str
    ):
        monkeypatch.setenv("APPLICATION_MODE", value)
        with pytest.warns(DeprecationWarning, match="APPLICATION_MODE is deprecated"):
            mode = constants.APPLICATION_MODE
        assert mode == expected

    def test_unset_defaults_to_local(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("APPLICATION_MODE", raising=False)
        with pytest.warns(DeprecationWarning):
            assert constants.APPLICATION_MODE == "LOCAL"

    def test_enum_is_still_importable(self):
        with pytest.warns(DeprecationWarning, match="ApplicationMode is deprecated"):
            from application_sdk.constants import ApplicationMode
        assert [m.value for m in ApplicationMode] == ["LOCAL", "WORKER", "SERVER"]

    def test_dapr_binding_operation_create_still_importable(self):
        with pytest.warns(
            DeprecationWarning, match="DAPR_BINDING_OPERATION_CREATE is deprecated"
        ):
            from application_sdk.constants import DAPR_BINDING_OPERATION_CREATE
        assert DAPR_BINDING_OPERATION_CREATE == "create"

    @pytest.mark.parametrize(
        "name", ["APPLICATION_MODE", "ApplicationMode", "DAPR_BINDING_OPERATION_CREATE"]
    )
    def test_not_bound_at_module_scope(self, name: str):
        """A real binding would shadow ``__getattr__`` and skip the warning."""
        assert name not in vars(constants)
        assert name in constants._DEPRECATED_CONSTANTS

    def test_unknown_name_still_raises_attribute_error(self):
        with pytest.raises(AttributeError):
            constants.NOT_A_CONSTANT  # noqa: B018 — the access is the test


def test_deployment_name_identity_default_is_local_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``DEPLOYMENT_NAME``'s default is the one ``_env.deployment_name`` reads."""
    from application_sdk import _env

    monkeypatch.delenv("ATLAN_DEPLOYMENT_NAME", raising=False)
    assert _env.deployment_name() == constants.LOCAL_ENVIRONMENT == "local"


class TestResolveLogLevel:
    """FND-6143: ``LOG_LEVEL`` is normalised once, and never raises."""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("DEBUG", "DEBUG"),
            ("debug", "DEBUG"),
            (" INFO ", "INFO"),
            ("WARNING", "WARNING"),
            ("WARN", "WARNING"),
            ("warn", "WARNING"),
            ("ERROR", "ERROR"),
            ("CRITICAL", "CRITICAL"),
            ("FATAL", "CRITICAL"),
        ],
    )
    def test_known_names_and_aliases(
        self, monkeypatch: pytest.MonkeyPatch, value: str, expected: str
    ):
        monkeypatch.setenv("ATLAN_LOG_LEVEL", value)
        assert constants._resolve_log_level() == expected

    @pytest.mark.parametrize("value", ["TRACE", "bogus", "NOTSET", "METRIC"])
    def test_unknown_value_warns_and_falls_back_to_info(
        self, monkeypatch: pytest.MonkeyPatch, value: str
    ):
        monkeypatch.setenv("ATLAN_LOG_LEVEL", value)
        with pytest.warns(RuntimeWarning, match=f"ATLAN_LOG_LEVEL='{value}'"):
            assert constants._resolve_log_level() == "INFO"

    def test_unknown_value_is_silent_when_asked(
        self, monkeypatch: pytest.MonkeyPatch, recwarn: pytest.WarningsRecorder
    ):
        monkeypatch.setenv("ATLAN_LOG_LEVEL", "bogus")
        assert constants._resolve_log_level(warn=False) == "INFO"
        assert not [w for w in recwarn if "bogus" in str(w.message)]

    def test_falls_back_to_log_level_and_names_it(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("ATLAN_LOG_LEVEL", "  ")
        monkeypatch.setenv("LOG_LEVEL", "warn")
        assert constants._resolve_log_level() == "WARNING"
        monkeypatch.setenv("LOG_LEVEL", "TRACE")
        with pytest.warns(RuntimeWarning, match="LOG_LEVEL='TRACE'"):
            assert constants._resolve_log_level() == "INFO"

    def test_atlan_log_level_wins(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("ATLAN_LOG_LEVEL", "ERROR")
        monkeypatch.setenv("LOG_LEVEL", "DEBUG")
        assert constants._resolve_log_level() == "ERROR"

    def test_unset_is_info(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("ATLAN_LOG_LEVEL", raising=False)
        monkeypatch.delenv("LOG_LEVEL", raising=False)
        assert constants._resolve_log_level() == "INFO"
