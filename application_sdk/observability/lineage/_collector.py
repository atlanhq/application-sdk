"""The recorder the current activity records into, and the asset in scope.

Both are context variables. The SDK's coverage interceptor opens a recorder
around each activity; ``run_in_thread`` copies the caller's context, so code it
offloads records into the same one. A bare thread or a process pool starts with
neither set (see :func:`..coverage.bound` and :func:`..coverage.collect`).

Nothing here raises.
"""

from __future__ import annotations

from contextvars import ContextVar, Token

from application_sdk.observability.lineage.recorder import CoverageRecorder

__all__ = ["close", "current", "open_recorder", "scope"]

_current: ContextVar[CoverageRecorder | None] = ContextVar(
    "lineage_coverage_recorder", default=None
)
_scope: ContextVar[str | None] = ContextVar("lineage_coverage_asset", default=None)

#: What :func:`open_recorder` returns and :func:`close` takes back.
Opened = tuple[Token[CoverageRecorder | None], Token[str | None]]


def current() -> CoverageRecorder | None:
    """The recorder in this context, or ``None`` when coverage is off here."""
    try:
        return _current.get()
    except Exception:  # noqa: BLE001
        return None


def scope() -> str | None:
    """The asset key the innermost ``coverage.asset`` block named, if any."""
    try:
        return _scope.get()
    except Exception:  # noqa: BLE001
        return None


def open_recorder(
    recorder: CoverageRecorder | None, key: str | None = None
) -> Opened | None:
    """Make ``recorder`` the one this context records into. ``None`` on failure."""
    try:
        return _current.set(recorder), _scope.set(key)
    except Exception:  # noqa: BLE001
        return None


def close(opened: Opened | None) -> None:
    """Undo :func:`open_recorder`. A token from another context is ignored."""
    if opened is None:
        return
    reset_scope(opened[1])
    try:
        _current.reset(opened[0])
    except Exception:  # noqa: BLE001, S110 - leaving the block must not raise
        pass


def set_scope(key: str | None) -> Token[str | None] | None:
    try:
        return _scope.set(key)
    except Exception:  # noqa: BLE001
        return None


def reset_scope(token: Token[str | None] | None) -> None:
    if token is None:
        return
    try:
        _scope.reset(token)
    except Exception:  # noqa: BLE001, S110 - leaving the block must not raise
        pass
