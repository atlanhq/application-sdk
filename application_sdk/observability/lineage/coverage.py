"""The calls an app's lineage code makes to say why lineage is missing.

No recorder is passed in. The SDK opens one around each activity (when lineage
coverage is on) and these calls reach it through a context variable::

    from application_sdk.observability.lineage import coverage, CustomSqlParserFailure

    for ds in datasources:
        with coverage.asset(ds.qualified_name):
            try:
                tables = parse_custom_sql(ds.custom_sql)
            except SqlParseError:
                coverage.missing(CustomSqlParserFailure)
                continue
            emit_datasource_lineage(ds, tables)

With coverage off, or outside an activity, every call returns at once.

Nothing here raises, and nothing here changes what the app does: an error in a
call is swallowed and stops recording; an exception that leaves a
:func:`asset` block is recorded and raised again, unchanged.

Where the calls reach the activity's recorder:

- the activity's own code, and anything it runs through ``run_in_thread``
  (which copies the context);
- a bare ``threading.Thread`` or ``ThreadPoolExecutor``: only through
  :func:`bound`;
- a process pool: not at all. The child records into its own recorder
  (:func:`collect`), returns :func:`export`'s bytes with its result, and the
  parent calls :func:`merge`.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Mapping
from contextvars import Token
from types import TracebackType
from typing import Any, ParamSpec, TypeVar

from application_sdk.observability.lineage import _collector
from application_sdk.observability.lineage.guard import stop_recording
from application_sdk.observability.lineage.recorder import (
    CoverageRecorder,
    Reason,
    Recorded,
)
from application_sdk.observability.lineage.taxonomy import EdgeBuildFailed

__all__ = [
    "asset",
    "bound",
    "collect",
    "export",
    "failed",
    "field_missing",
    "merge",
    "missing",
    "missing_for_type",
    "note",
    "partial",
    "recorded",
    "recording",
    "unusable",
    "use",
]

_P = ParamSpec("_P")
_R = TypeVar("_R")


def recording() -> bool:
    """Whether a call made here would be recorded."""
    recorder = _collector.current()
    return recorder is not None and bool(getattr(recorder, "enabled", False))


def _record(
    method: str,
    reason: Reason,
    asset_key: str | None,
    details: Mapping[str, Any] | None,
) -> None:
    recorder = None
    try:
        recorder = _collector.current()
        if recorder is None:
            return
        key = asset_key if asset_key is not None else _collector.scope()
        if key is None:
            # No asset to record against: counted, so the run reads DEGRADED.
            recorder.skip_call()
            return
        getattr(recorder, method)(key, reason, details)
    except Exception as exc:  # noqa: BLE001 - coverage must not fail the step
        stop_recording(recorder, exc)


def missing(
    reason: Reason,
    *,
    asset: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> None:
    """This path built no lineage for the asset, and why.

    ``asset`` is the asset's key (its qualifiedName, unless the spec's
    ``key_for`` says otherwise); inside a :func:`asset` block it can be left
    out. Ignored for the verdict if the output shows lineage after all.
    """
    _record("missing", reason, asset, details)


def partial(
    reason: Reason,
    *,
    asset: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> None:
    """Lineage was built for the asset but is incomplete or may be wrong."""
    _record("partial", reason, asset, details)


def unusable(
    reason: Reason,
    *,
    asset: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> None:
    """The output carries a Process for the asset that the app knows can't
    resolve."""
    _record("unusable", reason, asset, details)


def note(asset: str | None = None, **attributes: object) -> None:
    """Dimensions for the asset's row (connection types, kind)."""
    recorder = None
    try:
        recorder = _collector.current()
        if recorder is None:
            return
        key = asset if asset is not None else _collector.scope()
        if key is None:
            recorder.skip_call()
            return
        recorder.note(key, **attributes)
    except Exception as exc:  # noqa: BLE001 - coverage must not fail the step
        stop_recording(recorder, exc)


def field_missing(reason: Reason, *, parent: str | None = None, count: int = 1) -> None:
    """``count`` fields of ``parent`` have no lineage, and why. Fields get no
    row of their own; the count is kept on the parent's."""
    recorder = None
    try:
        recorder = _collector.current()
        if recorder is None:
            return
        key = parent if parent is not None else _collector.scope()
        if key is None:
            recorder.skip_call()
            return
        recorder.field_missing(key, reason, count)
    except Exception as exc:  # noqa: BLE001 - coverage must not fail the step
        stop_recording(recorder, exc)


def missing_for_type(
    type_name: str, reason: Reason, *, basis: str | None = None
) -> None:
    """Every asset of ``type_name`` with no Process has no lineage for this
    reason: a workflow setting that turns the type's lineage off. Say it once.

    An asset of the type that does have a Process is read from the output as
    usual. ``basis`` (which setting) is kept on the rows as ``expectedBasis``.
    """
    recorder = None
    try:
        recorder = _collector.current()
        if recorder is not None:
            recorder.missing_for_type(type_name, reason, basis)
    except Exception as exc:  # noqa: BLE001 - coverage must not fail the step
        stop_recording(recorder, exc)


def failed(exc: BaseException) -> None:
    """The app's own coverage code (an adapter around these calls) raised
    ``exc`` and swallowed it: stop recording and keep the error's type, so the
    run reads DEGRADED instead of quietly missing reasons. Never raises."""
    stop_recording(_collector.current(), exc)


def recorded(asset: str) -> Recorded | None:
    """What has been recorded for the asset so far; ``None`` if nothing, or if
    coverage is off."""
    try:
        recorder = _collector.current()
        return recorder.get(asset) if recorder is not None else None
    except Exception:  # noqa: BLE001
        return None


class asset:
    """``with coverage.asset(key):`` names the asset the calls inside are about.

    Helpers deep in the call stack can then record without being told which
    asset they serve. Blocks nest; the innermost wins.

    An exception that leaves the block is recorded against the asset as a
    partial failure (:class:`EdgeBuildFailed`, with the exception's type name)
    and raised again, unchanged: an asset built from whatever was emitted
    before the error reads ``INVALID``, and one with nothing reads ``MISSING``.
    An exception the app catches inside the block is the app's to explain.
    """

    __slots__ = ("_key", "_token")

    def __init__(self, key: str) -> None:
        self._key = key
        self._token: Token[str | None] | None = None

    def __enter__(self) -> None:
        try:
            if _collector.current() is not None and self._key is not None:
                self._token = _collector.set_scope(str(self._key))
        except Exception:  # noqa: BLE001, S110 - the block must run as without it
            pass

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        try:
            if self._token is not None and isinstance(exc, Exception):
                partial(EdgeBuildFailed, details={"exception": type(exc).__name__})
        finally:
            _collector.reset_scope(self._token)
            self._token = None
        return False  # never swallows: the app's exception goes on as it was


class use:
    """``with coverage.use(recorder):`` makes ``recorder`` the one calls in the
    block reach. For code the SDK's interceptor does not cover: a test, a bare
    thread, a script. ``None`` switches recording off for the block."""

    __slots__ = ("_opened", "_recorder")

    def __init__(self, recorder: CoverageRecorder | None) -> None:
        self._recorder = recorder
        self._opened: _collector.Opened | None = None

    def __enter__(self) -> CoverageRecorder | None:
        self._opened = _collector.open_recorder(self._recorder)
        return self._recorder

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        _collector.close(self._opened)
        self._opened = None
        return False


def collect() -> use:
    """``with coverage.collect() as recorder:`` records into a new recorder.
    For a process-pool child, which then returns :func:`export`'s bytes."""
    try:
        return use(CoverageRecorder())
    except Exception:  # noqa: BLE001
        return use(None)


def bound(func: Callable[_P, _R]) -> Callable[_P, _R]:
    """``func``, recording into the recorder and asset in scope right now.

    For a function handed to a bare thread or a ``ThreadPoolExecutor``, which
    start with an empty context::

        pool.submit(coverage.bound(build_one), dataset)

    Safe to call from many threads at once. With coverage off it returns a
    wrapper that only calls ``func``.
    """
    recorder, key = _collector.current(), _collector.scope()

    @functools.wraps(func)
    def run(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        opened = _collector.open_recorder(recorder, key) if recorder else None
        try:
            return func(*args, **kwargs)
        finally:
            _collector.close(opened)

    return run


def export() -> bytes:
    """What has been recorded in this context, as bytes for :func:`merge`.
    Empty when coverage is off. Never raises."""
    try:
        recorder = _collector.current()
        return recorder.dumps() if recorder is not None else b""
    except Exception:  # noqa: BLE001
        return b""


def merge(data: bytes | CoverageRecorder | None) -> None:
    """Add what a process-pool child recorded (:func:`export`'s bytes, or a
    recorder) to this context's recorder. Never raises."""
    recorder = None
    try:
        recorder = _collector.current()
        if recorder is None or not data:
            return
        other = (
            data if isinstance(data, CoverageRecorder) else CoverageRecorder.loads(data)
        )
        recorder.merge(other)
    except Exception as exc:  # noqa: BLE001 - coverage must not fail the step
        stop_recording(recorder, exc)
