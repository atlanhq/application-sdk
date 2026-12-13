"""Width of the ``sdk-blocking-`` pool and its startup warning (FND-6222).

The pool is built once at import, so these tests call the builder the module
uses for it, ``_build_blocking_executor``, rather than reloading the module.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from application_sdk._runtime import offload
from application_sdk._runtime.offload import (
    OFFLOAD_BLOCKING_POOL_WIDTH_ENV,
    OFFLOAD_MAX_THREADS_PER_APP_ENV,
)


class _RecordingLogger:
    """Stands in for the module logger: ``caplog`` cannot see SDK loggers."""

    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warning(self, message: str, *args: object, **kwargs: object) -> None:
        self.warnings.append(message % args if args else message)

    def _ignore(self, message: str, *args: object, **kwargs: object) -> None:
        return None

    info = debug = error = _ignore


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> _RecordingLogger:
    recorder = _RecordingLogger()
    monkeypatch.setattr(offload, "logger", recorder)
    return recorder


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.delenv(OFFLOAD_BLOCKING_POOL_WIDTH_ENV, raising=False)
    monkeypatch.delenv(OFFLOAD_MAX_THREADS_PER_APP_ENV, raising=False)
    monkeypatch.setattr(offload, "_REPORTED_BAD_CAPS", set())
    return monkeypatch


@pytest.fixture
def built() -> Iterator[list]:
    """Pools a test builds, shut down afterwards so no threads leak."""
    pools: list = []
    yield pools
    for pool in pools:
        pool.shutdown(wait=False)


def _formula(cpus: int) -> int:
    return min(32, max(16, cpus + 4))


def _pool_width_warnings(recorded: _RecordingLogger) -> list[str]:
    return [w for w in recorded.warnings if "per-app cap" in w]


class TestWidth:
    def test_the_pool_uses_the_configured_width(
        self, clean_env: pytest.MonkeyPatch, built: list
    ) -> None:
        clean_env.setenv(OFFLOAD_BLOCKING_POOL_WIDTH_ENV, "48")

        pool = offload._build_blocking_executor()
        built.append(pool)

        assert pool._max_workers == 48
        assert pool._thread_name_prefix == "sdk-blocking-"

    @pytest.mark.parametrize("cpus", [1, 13, 64])
    def test_unset_the_width_is_todays_cpu_derived_default(
        self, clean_env: pytest.MonkeyPatch, built: list, cpus: int
    ) -> None:
        clean_env.setattr(offload, "available_cpus", lambda: cpus)

        pool = offload._build_blocking_executor()
        built.append(pool)

        assert pool._max_workers == _formula(cpus)

    @pytest.mark.parametrize("raw", ["0", "-3", "wide"])
    def test_an_invalid_width_warns_and_falls_back_to_the_default(
        self,
        clean_env: pytest.MonkeyPatch,
        recorded: _RecordingLogger,
        raw: str,
    ) -> None:
        clean_env.setattr(offload, "available_cpus", lambda: 4)
        clean_env.setenv(OFFLOAD_BLOCKING_POOL_WIDTH_ENV, raw)

        assert offload._blocking_pool_width() == _formula(4)
        assert any(
            OFFLOAD_BLOCKING_POOL_WIDTH_ENV in w and "CPU-derived" in w
            for w in recorded.warnings
        )


class TestStartupWarning:
    def test_warns_when_the_width_is_below_the_per_app_cap(
        self,
        clean_env: pytest.MonkeyPatch,
        recorded: _RecordingLogger,
        built: list,
    ) -> None:
        clean_env.setenv(OFFLOAD_BLOCKING_POOL_WIDTH_ENV, "4")
        clean_env.setenv(OFFLOAD_MAX_THREADS_PER_APP_ENV, "8")

        built.append(offload._build_blocking_executor())

        [warning] = _pool_width_warnings(recorded)
        assert "width 4" in warning
        assert "cap 8" in warning
        assert OFFLOAD_BLOCKING_POOL_WIDTH_ENV in warning
        assert OFFLOAD_MAX_THREADS_PER_APP_ENV in warning

    @pytest.mark.parametrize(("width", "cap"), [("8", "8"), ("32", "8")])
    def test_silent_when_the_width_is_at_or_above_the_cap(
        self,
        clean_env: pytest.MonkeyPatch,
        recorded: _RecordingLogger,
        built: list,
        width: str,
        cap: str,
    ) -> None:
        clean_env.setenv(OFFLOAD_BLOCKING_POOL_WIDTH_ENV, width)
        clean_env.setenv(OFFLOAD_MAX_THREADS_PER_APP_ENV, cap)

        built.append(offload._build_blocking_executor())

        assert _pool_width_warnings(recorded) == []

    def test_silent_without_a_cap(
        self,
        clean_env: pytest.MonkeyPatch,
        recorded: _RecordingLogger,
        built: list,
    ) -> None:
        clean_env.setenv(OFFLOAD_BLOCKING_POOL_WIDTH_ENV, "1")

        built.append(offload._build_blocking_executor())

        assert _pool_width_warnings(recorded) == []
