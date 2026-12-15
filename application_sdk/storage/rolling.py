"""Format-agnostic rolling file writer.

``RollingFileWriter`` is the recommended replacement for the v4.0-deprecated
``ParquetFileWriter`` / ``JsonFileWriter``. It rolls over to a new output
file whenever any of its configured rollover policies fire — time elapsed,
buffer size in bytes, buffer size in records, or any composition of those.

The default policy bundle (time + bytes) gives a predictable Temporal
heartbeat cadence regardless of upstream rate while bounding memory:

* A slow JDBC fetch streaming 200 rows/min checkpoints once per
  ``chunk_interval_seconds`` (default 30 s).
* A fast in-memory msgspec transform streaming 10 000 records/ms hits the
  byte ceiling first (default 50 MB) and rolls over before the time
  interval — bounding peak memory.
* Apps that think in rows can opt into ``max_buffer_records`` for a third
  guard.

Format is open. The caller supplies a ``flush_fn(buffer, path)`` that knows
how to serialise the buffered batches to a single output file, so the same
helper drives parquet, JSON, CSV, msgpack, or anything else.

The name follows the standard logging-world convention (Python's
``logging.handlers.RotatingFileHandler`` / ``TimedRotatingFileHandler``,
log4j's ``RollingFileAppender``, logback's ``RollingPolicy``) — anyone
familiar with server-side logging recognises what a "rolling file" is.

Example — parquet (pandas), default policy bundle::

    import pandas as pd
    from application_sdk.contracts.types import FileReference
    from application_sdk.storage.rolling import RollingFileWriter

    def _flush_parquet(batches: list[pd.DataFrame], path: str) -> None:
        pd.concat(batches, ignore_index=True).to_parquet(path)

    async with RollingFileWriter[pd.DataFrame](
        base_path="/tmp/extract",
        extension=".parquet",
        flush_fn=_flush_parquet,
        # chunk_interval_seconds=30.0       # default
        # max_buffer_bytes=50 * 1024 * 1024 # default 50 MB
        # max_buffer_records=None           # default; opt-in
    ) as writer:
        async for df in stream_dataframes():
            await writer.append(df)
    return MyOutput(data=writer.file_reference)

Example — custom policy (e.g. size-only for a fixed-size export)::

    from application_sdk.storage.rolling import (
        RollingFileWriter, SizePolicy,
    )

    async with RollingFileWriter[bytes](
        base_path="/tmp/export",
        extension=".bin",
        flush_fn=_flush_bytes,
        rollover_policy=SizePolicy(max_bytes=64 * 1024 * 1024),
    ) as writer:
        ...
"""

from __future__ import annotations

import asyncio
import inspect
import itertools
import os
import sys
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Generic, TypeVar

from application_sdk._runtime.offload import run_in_thread
from application_sdk._runtime.progress import current_progress_tracker
from application_sdk.common.file_ops import SafeFileOps
from application_sdk.contracts.types import FileReference
from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.storage.rolling_errors import (
    InvalidRollingFileWriterError,
    InvalidRolloverPolicyError,
    RollingWriterClosedError,
)

__all__ = [
    "AnyOfPolicy",
    "BufferState",
    "ChunkCompleteFn",
    "CountPolicy",
    "FlushFn",
    "RollingFileWriter",
    "RolloverPolicy",
    "SizeEstimatorFn",
    "SizePolicy",
    "TimePolicy",
]


logger = get_logger(__name__)

T = TypeVar("T")


def _monotonic() -> float:
    """Monotonic clock seam for the writer.

    The writer reads the clock through this indirection instead of calling
    ``time.monotonic`` directly so tests can drive rollover deterministically
    by patching ``application_sdk.storage.rolling._monotonic`` in isolation.

    Patching the global ``time.monotonic`` instead would also intercept
    asyncio's event-loop clock (``BaseEventLoop.time`` reads ``time.monotonic``),
    whose read count during ``await`` scheduling is nondeterministic and
    platform-dependent. A finite fake clock then gets exhausted mid-test —
    ``next(iter)`` raises ``StopIteration`` which PEP 479 surfaces as
    ``RuntimeError: generator raised StopIteration``. That is exactly what
    flaked ``test_time_rollover_after_interval_elapsed`` on Python 3.13.
    """
    return time.monotonic()


async def _call_maybe_blocking(fn: Callable[..., Any], *args: Any) -> Any:
    """Invoke a caller-supplied callback without risking the event loop.

    ``flush_fn`` and ``on_chunk_complete`` may be either async or plain
    functions. An ``async def`` yields at its own await points, so it is called
    directly. A plain function does not yield at all — and the documented
    parquet example (``pd.concat(...).to_parquet(path)``) is seconds of
    CPU-bound conversion and blocking disk I/O per chunk. Calling that inline
    holds the event loop for the whole flush, which stops the enclosing
    activity's auto-heartbeat and gets a healthy activity killed. So a plain
    function is dispatched to the SDK's blocking pool instead (ADR-0010).

    ``run_in_thread`` copies the current ``contextvars`` context into the
    worker thread, so a plain ``on_chunk_complete`` calling the SDK heartbeat
    (``self.heartbeat`` / ``task_context.heartbeat``) still finds its task, and
    that heartbeat hands itself back to the loop when called off it.

    A plain function that *returns* an awaitable keeps working: the awaitable
    is produced in the thread and returned unawaited for the caller to await
    back on the loop.
    """
    if inspect.iscoroutinefunction(fn):
        return await fn(*args)
    return await run_in_thread(fn, *args)


FlushFn = Callable[[list[T], str], Awaitable[None] | None]
ChunkCompleteFn = Callable[[int, str], Awaitable[None] | None]
SizeEstimatorFn = Callable[[Any], int]

# Default ceiling on in-memory buffer size between rollovers.
# Conservative for pod-constrained environments (Automation Engine typically
# runs tasks at 256-512 MB); 50 MB leaves plenty of headroom while catching
# runaway-fast-upstream scenarios before they OOM.
_DEFAULT_MAX_BUFFER_BYTES = 50 * 1024 * 1024  # 50 MB

# Default rollover cadence. Halved from a naïve 60 s to align better with
# typical Temporal heartbeat timeouts; still generous for slow JDBC streams
# (a 200 rows/min source produces ~100 rows per chunk at 30 s).
_DEFAULT_CHUNK_INTERVAL_SECONDS = 30.0


# ---------------------------------------------------------------------------
# Buffer state + rollover policies
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BufferState:
    """Snapshot of the writer's buffer at the moment a rollover decision is made.

    Passed to ``RolloverPolicy.should_roll`` after each ``append``. Policies
    inspect whichever fields they care about — time-based looks at
    ``chunk_start_monotonic``, size-based at ``buffered_bytes``, etc.

    Attributes:
        chunk_start_monotonic: ``time.monotonic()`` reading when the current
            chunk's first append happened. ``None`` between flushes.
        buffered_batches: Number of items currently held in the in-memory
            buffer (count of ``append`` calls since the last flush).
        buffered_bytes: Best-effort byte estimate of the buffer's payload
            (sum of per-batch estimates from the configured size estimator).
        buffered_records: Sum of per-batch record counts since the last
            flush. ``len(batch)`` when batches are sized; ``1`` otherwise.
    """

    chunk_start_monotonic: float
    buffered_batches: int
    buffered_bytes: int
    buffered_records: int


class RolloverPolicy(ABC):
    """Decides when ``RollingFileWriter`` should flush the current buffer."""

    @abstractmethod
    def should_roll(self, state: BufferState) -> bool:
        """Return True to trigger a rollover after the current ``append``."""

    def on_flush(self) -> None:  # noqa: B027 — optional hook, no-op by default
        """Hook fired after every successful flush.

        Override to reset any policy-internal state (e.g. a counter that
        tracks events since the last rollover). The default is a no-op
        because the writer already resets the canonical ``BufferState``.
        """


class TimePolicy(RolloverPolicy):
    """Roll when wall clock has advanced ``interval_seconds`` since chunk start.

    The first ``append`` after a flush starts the timer; subsequent appends
    check elapsed time and trigger a rollover once the interval is crossed.
    """

    def __init__(self, interval_seconds: float) -> None:
        if interval_seconds <= 0:
            raise InvalidRolloverPolicyError(
                field="interval_seconds", received_value=str(interval_seconds)
            )
        self.interval_seconds = interval_seconds

    def should_roll(self, state: BufferState) -> bool:
        elapsed = _monotonic() - state.chunk_start_monotonic
        return elapsed >= self.interval_seconds


class SizePolicy(RolloverPolicy):
    """Roll when the buffered byte estimate reaches ``max_bytes``.

    The estimate is best-effort and bounded in cost (a sampled recursive
    ``sys.getsizeof`` walk for builtin containers; pandas DataFrames are sized
    via ``memory_usage(deep=True)`` on a row sample). Accuracy matters less
    than triggering *before* the pod OOMs.
    """

    def __init__(self, max_bytes: int) -> None:
        if max_bytes <= 0:
            raise InvalidRolloverPolicyError(
                field="max_bytes", received_value=str(max_bytes)
            )
        self.max_bytes = max_bytes

    def should_roll(self, state: BufferState) -> bool:
        return state.buffered_bytes >= self.max_bytes


class CountPolicy(RolloverPolicy):
    """Roll when buffered record count reaches ``max_records``.

    "Records" defaults to ``len(batch)`` per ``append`` (so passing a list
    of 100 rows counts as 100); for batches that don't support ``len`` the
    count increments by 1 per append.
    """

    def __init__(self, max_records: int) -> None:
        if max_records <= 0:
            raise InvalidRolloverPolicyError(
                field="max_records", received_value=str(max_records)
            )
        self.max_records = max_records

    def should_roll(self, state: BufferState) -> bool:
        return state.buffered_records >= self.max_records


class AnyOfPolicy(RolloverPolicy):
    """Composite — roll when *any* of the constituent policies trigger.

    First-hit-wins semantics. The constituent ``on_flush`` hooks are all
    called after every flush so size/count counters reset together.
    """

    def __init__(self, *policies: RolloverPolicy) -> None:
        if not policies:
            raise InvalidRolloverPolicyError(field="policies")
        self.policies = policies

    def should_roll(self, state: BufferState) -> bool:
        return any(p.should_roll(state) for p in self.policies)

    def on_flush(self) -> None:
        for p in self.policies:
            p.on_flush()


# ---------------------------------------------------------------------------
# Size estimation
# ---------------------------------------------------------------------------


# The estimator runs inline in `append()`, on the event loop, so its cost must
# not grow with the batch. Containers are sized from at most this many evenly
# spaced items (scaled to the full length), nesting is walked this deep, and
# one estimate visits at most this many objects in total.
_SIZE_SAMPLE_ITEMS = 64
_SIZE_MAX_DEPTH = 4
_SIZE_MAX_NODES = 16_384
# Rows of a DataFrame sized with `memory_usage(deep=True)`, which walks every
# Python object in object-dtype columns (~150 ms for 100k x 20 string cells).
_SIZE_SAMPLE_ROWS = 256


class _DeepSizer:
    """Sampled, depth- and node-bounded recursive ``sys.getsizeof``.

    Shared objects (e.g. the same key strings in every row) are counted once
    per reference, which over-counts. That is the safe direction: the writer
    rolls a little early instead of letting the buffer outgrow the pod. Once
    the node budget is spent, each open container extrapolates from the items
    it has sized so far.
    """

    def __init__(self) -> None:
        self._nodes_left = _SIZE_MAX_NODES

    def size(self, obj: object, depth: int) -> int:
        size = sys.getsizeof(obj)
        self._nodes_left -= 1
        if depth <= 0 or self._nodes_left <= 0:
            return size
        if isinstance(obj, dict):
            pairs = itertools.islice(obj.items(), _SIZE_SAMPLE_ITEMS)
            return size + self._scaled(pairs, len(obj), depth - 1, pairs=True)
        if isinstance(obj, (list, tuple)):
            n = len(obj)
            if n <= _SIZE_SAMPLE_ITEMS:
                sample: Iterable[Any] = obj
            else:
                step = n / _SIZE_SAMPLE_ITEMS
                sample = (obj[int(i * step)] for i in range(_SIZE_SAMPLE_ITEMS))
            return size + self._scaled(sample, n, depth - 1)
        if isinstance(obj, (set, frozenset)):
            sample = itertools.islice(obj, _SIZE_SAMPLE_ITEMS)
            return size + self._scaled(sample, len(obj), depth - 1)
        return size

    def _scaled(
        self, sample: Iterable[Any], total: int, depth: int, *, pairs: bool = False
    ) -> int:
        """Deep size of *total* items, extrapolated from those sized in *sample*."""
        sized = 0
        count = 0
        for item in sample:
            if self._nodes_left <= 0:
                break
            if pairs:
                key, value = item
                sized += self.size(key, depth) + self.size(value, depth)
            else:
                sized += self.size(item, depth)
            count += 1
        return sized * total // count if count else 0


def _is_categorical(dtype: object) -> bool:
    return getattr(dtype, "name", None) == "category"


def _frame_size(batch: Any, memory_usage: Callable[..., Any]) -> int:
    """Deep byte size of a pandas DataFrame/Series from a strided row sample.

    Row-proportional memory is measured on the sample and scaled to the full
    row count. A categorical column is the exception: a sample keeps the whole
    category pool, a fixed cost that scaling would multiply by
    ``rows / len(sample)``. Categorical columns are therefore sized whole —
    integer codes plus the pool, O(categories) rather than O(rows).
    """
    rows = len(batch)
    if rows <= _SIZE_SAMPLE_ROWS:
        usage = memory_usage(deep=True)
        return int(getattr(usage, "sum", lambda: usage)())

    dtypes = getattr(batch, "dtypes", None)
    if dtypes is None or not hasattr(dtypes, "items"):  # a Series
        if _is_categorical(batch.dtype):
            return int(memory_usage(deep=True))
        sample = batch.iloc[:: rows // _SIZE_SAMPLE_ROWS]
        return int(sample.memory_usage(deep=True)) * rows // len(sample)

    sample = batch.iloc[:: rows // _SIZE_SAMPLE_ROWS]
    scale = rows / len(sample)
    # Index first, then one entry per column in order — positional, so
    # duplicate column names cannot mis-attribute a column's bytes.
    sampled = list(sample.memory_usage(index=True, deep=True))
    total = int(sampled[0] * scale)
    for position, (_, dtype) in enumerate(dtypes.items()):
        if _is_categorical(dtype):
            total += int(batch.iloc[:, position].memory_usage(index=False, deep=True))
        else:
            total += int(sampled[position + 1] * scale)
    return total


def _default_size_estimator(batch: Any) -> int:
    """Best-effort byte estimate for a single appended batch, at bounded cost.

    pandas DataFrames and Series are sized with ``memory_usage(deep=True)``
    over an evenly strided sample of at most ~2 x ``_SIZE_SAMPLE_ROWS`` rows,
    scaled to the full row count. Builtin containers (dict / list / tuple /
    set / frozenset) are walked recursively up to ``_SIZE_MAX_DEPTH`` levels,
    sizing at most ``_SIZE_SAMPLE_ITEMS`` items per container and
    ``_SIZE_MAX_NODES`` objects in total — so a
    ``list[dict]`` of rows counts the row values, not just the row pointers.

    Accuracy is intentionally best-effort. The writer uses this only to
    decide *when* to roll over. Callers that need precision can pass their
    own ``size_estimator`` to ``RollingFileWriter``.
    """
    memory_usage = getattr(batch, "memory_usage", None)
    if callable(memory_usage):
        try:
            if hasattr(batch, "iloc"):
                return _frame_size(batch, memory_usage)
            usage = memory_usage(deep=True)
            return int(getattr(usage, "sum", lambda: usage)())
        except Exception:  # noqa: S110, BLE001 — best-effort sizer; pandas can raise on exotic dtypes
            pass

    return _DeepSizer().size(batch, _SIZE_MAX_DEPTH)


def _record_count(batch: Any) -> int:
    """Best-effort record-count for a single appended batch.

    Uses ``len(batch)`` when defined; falls back to 1 otherwise (the batch
    is itself the single record).
    """
    try:
        return len(batch)
    except TypeError:
        logger.warning(
            "Failed to get record count for batch; returning 1", exc_info=True
        )
        return 1


# ---------------------------------------------------------------------------
# Writer
# ---------------------------------------------------------------------------


class RollingFileWriter(Generic[T]):
    """Roll over to a new chunk file when any configured policy fires.

    Buffers appended batches in memory; rolls the buffer to a single new
    chunk file once a configured rollover policy triggers (or on
    ``__aexit__`` / explicit ``flush()``).

    If the ``async with`` block raises (or is cancelled), ``__aexit__`` does
    not flush: the unflushed buffer is dropped, the writer is closed, and the
    block's exception propagates unchanged. Chunks rolled before the failure
    stay on disk. If ``flush_fn`` raises, the writer tries to remove the chunk
    file it was writing before its exception propagates. The removal is
    best-effort: if it fails, a WARNING is logged and the partial file stays
    in ``output_dir``, where ``file_reference`` would include it.

    The simplest usage takes the three convenience kwargs:

    * ``chunk_interval_seconds`` — wall-clock interval (default 30 s).
    * ``max_buffer_bytes`` — buffer ceiling in bytes (default 50 MB).
    * ``max_buffer_records`` — buffer ceiling in records (default ``None`` —
      opt-in only).

    The writer composes these into an :class:`AnyOfPolicy` internally and
    rolls when *any* limit is hit. Set a kwarg to ``None`` to disable it; at
    least one of the three must stay set, so the buffer is always bounded.

    For advanced cases (e.g. fixed-size exports, custom hybrid logic) pass
    a ``rollover_policy`` directly — when set, the convenience kwargs are
    ignored.

    Args:
        base_path: Parent directory under which the writer creates its own
            scoped sub-directory. The returned :pyattr:`file_reference`
            covers only that sub-directory, so it is safe to pass a shared
            path (``/tmp`` etc.) — sibling content is never included in
            the upload.
        extension: File suffix for each chunk (e.g. ``".parquet"``,
            ``".json"``). Include the leading dot.
        flush_fn: Callback ``(buffered_batches, output_path) -> None`` (sync
            or async) that serialises the current buffer to a single file.
            Receives all batches accumulated since the last rollover so the
            caller controls how they are combined (e.g. ``pd.concat`` for
            parquet, line-delimited writes for JSONL).
        chunk_interval_seconds: Wall-clock interval after which the next
            ``append`` triggers a rollover. Defaults to 30 s; set to ``None``
            to disable. Ignored when ``rollover_policy`` is set.
        max_buffer_bytes: Best-effort byte ceiling on the in-memory buffer.
            Defaults to 50 MB; set to ``None`` to disable. Ignored when
            ``rollover_policy`` is set.
        max_buffer_records: Record-count ceiling on the in-memory buffer.
            Defaults to ``None`` (opt-in). Ignored when ``rollover_policy``
            is set.
        rollover_policy: Advanced override. When set, the three convenience
            kwargs above are ignored and this policy decides every rollover.
            Use one of :class:`TimePolicy`, :class:`SizePolicy`,
            :class:`CountPolicy`, :class:`AnyOfPolicy`, or a custom
            :class:`RolloverPolicy` subclass.
        size_estimator: Optional ``(batch) -> int`` callback used by the
            built-in :class:`SizePolicy` (and any custom size-based policy
            that reads :pyattr:`BufferState.buffered_bytes`). Defaults to
            :func:`_default_size_estimator` which understands pandas
            DataFrames and common Python containers.
        on_chunk_complete: Optional callback ``(chunk_index, chunk_path) ->
            None`` (sync or async) invoked after every successful chunk
            flush. Useful for heartbeats — inside a ``@task`` pass
            ``lambda idx, path: self.heartbeat(f"chunk {idx}")``. A plain
            function runs in the SDK's blocking pool, like ``flush_fn``, and
            the SDK heartbeat is safe to call from there.
            Callback exceptions are logged but never abort the write loop.
        scoped_subdir_name: Optional explicit name for the writer-owned
            sub-directory. Defaults to ``f"rolling_{uuid.uuid4().hex[:8]}"``.
            Override when the directory name needs to be deterministic
            (e.g. for tests).
    """

    def __init__(
        self,
        base_path: str,
        extension: str,
        flush_fn: FlushFn[T],
        *,
        chunk_interval_seconds: float | None = _DEFAULT_CHUNK_INTERVAL_SECONDS,
        max_buffer_bytes: int | None = _DEFAULT_MAX_BUFFER_BYTES,
        max_buffer_records: int | None = None,
        rollover_policy: RolloverPolicy | None = None,
        size_estimator: SizeEstimatorFn | None = None,
        on_chunk_complete: ChunkCompleteFn | None = None,
        scoped_subdir_name: str | None = None,
    ) -> None:
        if not base_path:
            raise InvalidRollingFileWriterError(field="base_path")
        if not extension.startswith("."):
            raise InvalidRollingFileWriterError(
                field="extension", received_value=extension
            )

        self.output_dir = os.path.join(
            base_path,
            scoped_subdir_name or f"rolling_{uuid.uuid4().hex[:8]}",
        )
        SafeFileOps.makedirs(self.output_dir, exist_ok=True)

        self.extension = extension
        self.flush_fn = flush_fn
        self.on_chunk_complete = on_chunk_complete
        self._size_estimator: SizeEstimatorFn = (
            size_estimator if size_estimator is not None else _default_size_estimator
        )
        self.rollover_policy: RolloverPolicy = _resolve_rollover_policy(
            chunk_interval_seconds=chunk_interval_seconds,
            max_buffer_bytes=max_buffer_bytes,
            max_buffer_records=max_buffer_records,
            override=rollover_policy,
        )

        self._buffer: list[T] = []
        self._buffered_bytes = 0
        self._buffered_records = 0
        self._chunk_start_monotonic: float | None = None
        self._chunk_index = 0
        self._closed = False
        self._lock = asyncio.Lock()

    async def __aenter__(self) -> RollingFileWriter[T]:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if exc_type is None:
            await self.close()
            return
        # The block raised (or was cancelled): its exception is the reason the
        # write failed and must reach the caller unchanged. Flushing now would
        # spend disk and time on a chunk nothing will upload, start a fresh
        # blocking flush during cancellation, and — if that flush fails —
        # replace the original exception with a local write error.
        await self._discard()

    async def _discard(self) -> None:
        """Drop the buffered batches unwritten and mark the writer closed.

        Chunks already rolled to disk are left in place; only the buffer that
        has not been flushed is dropped.
        """
        async with self._lock:
            if self._closed:
                return
            if self._buffer:
                logger.warning(
                    "RollingFileWriter block raised; discarding unflushed buffer: chunk_index=%d buffered_batches=%d buffered_records=%d",
                    self._chunk_index,
                    len(self._buffer),
                    self._buffered_records,
                )
            self._reset_buffer()
            self._closed = True

    async def append(self, batch: T) -> None:
        """Append a batch; trigger a rollover if any policy fires.

        Thread-safe within a single event loop via an internal asyncio Lock.
        """
        if self._closed:
            raise RollingWriterClosedError()

        async with self._lock:
            if self._chunk_start_monotonic is None:
                self._chunk_start_monotonic = _monotonic()
            self._buffer.append(batch)

            try:
                self._buffered_bytes += int(self._size_estimator(batch))
            except Exception:
                # Defensive — a buggy estimator must not abort the write loop.
                logger.warning(
                    "RollingFileWriter size_estimator raised; treating batch "
                    "as zero bytes",
                    exc_info=True,
                )
            self._buffered_records += _record_count(batch)

            state = BufferState(
                chunk_start_monotonic=self._chunk_start_monotonic,
                buffered_batches=len(self._buffer),
                buffered_bytes=self._buffered_bytes,
                buffered_records=self._buffered_records,
            )
            if self.rollover_policy.should_roll(state):
                await self._flush_locked()

    async def flush(self) -> None:
        """Force-flush the current buffer to a new chunk file.

        Useful at activity boundaries when the caller wants a known
        checkpoint regardless of policy state.
        """
        async with self._lock:
            await self._flush_locked()

    async def close(self) -> None:
        """Flush the remaining buffer and mark the writer closed.

        Idempotent — safe to call multiple times. Called automatically by
        ``__aexit__`` when the ``async with`` block exits without raising.
        """
        async with self._lock:
            if self._closed:
                return
            await self._flush_locked()
            self._closed = True

    async def _flush_locked(self) -> None:
        """Internal flush. Caller must hold ``self._lock``."""
        if not self._buffer:
            return

        chunk_path = os.path.join(
            self.output_dir, f"chunk-{self._chunk_index}{self.extension}"
        )
        try:
            result = await _call_maybe_blocking(self.flush_fn, self._buffer, chunk_path)
            if inspect.isawaitable(result):
                await result
        except Exception:
            # conformance: ignore[L009] flush failure log carries chunk_index/path and buffered batch/byte/record counts not present on the re-raised exception
            logger.error(
                "RollingFileWriter flush failed: chunk_index=%d chunk_path=%s buffered_batches=%d buffered_bytes=%d buffered_records=%d",
                self._chunk_index,
                chunk_path,
                len(self._buffer),
                self._buffered_bytes,
                self._buffered_records,
                exc_info=True,
            )
            # flush_fn has returned (it raised), so nothing is still writing
            # the file: remove whatever it left so a partial chunk is never
            # uploaded as if it were complete. A cancelled flush is not
            # handled here — a sync flush_fn's thread runs on after the
            # cancel, and unlinking under it would race its writes.
            await self._remove_partial_chunk(chunk_path)
            raise

        # One rolled chunk on disk is one observable unit (ADR-0018). This class
        # is not a `Writer` subclass, so it does not inherit
        # `Writer._flush_buffer`'s hook — and since it is the *recommended*
        # replacement for the v4.0-deprecated writers, leaving it unhooked would
        # mean the migration target had less stall coverage than what it
        # replaces. Marked before `on_chunk_complete` so a slow callback is
        # measured as the quiet window it is.
        current_progress_tracker().mark_progress("writer.rolling_flush")

        completed_index = self._chunk_index
        self._chunk_index += 1
        self._reset_buffer()
        self.rollover_policy.on_flush()

        if self.on_chunk_complete is not None:
            try:
                cb_result = await _call_maybe_blocking(
                    self.on_chunk_complete, completed_index, chunk_path
                )
                if inspect.isawaitable(cb_result):
                    await cb_result
            except Exception:
                # on_chunk_complete is best-effort (heartbeat etc.); never
                # let it abort the write loop.
                logger.warning(
                    "RollingFileWriter on_chunk_complete callback raised",
                    exc_info=True,
                )

    def _reset_buffer(self) -> None:
        self._buffer = []
        self._buffered_bytes = 0
        self._buffered_records = 0
        self._chunk_start_monotonic = None

    @staticmethod
    async def _remove_partial_chunk(chunk_path: str) -> None:
        """Delete a chunk file a failed ``flush_fn`` may have partly written.

        Best-effort: a failed removal is logged, not raised. The unlink runs
        in the SDK's blocking pool so a slow filesystem cannot hold the event
        loop (and the activity's heartbeat) on the failure path.
        """
        try:
            await run_in_thread(SafeFileOps.unlink, chunk_path, missing_ok=True)
        except OSError:
            # The flush error is what the caller needs; a failed cleanup must
            # not replace it.
            logger.warning(
                "RollingFileWriter could not remove partial chunk: chunk_path=%s",
                chunk_path,
                exc_info=True,
            )

    @property
    def file_reference(self) -> FileReference:
        """Ephemeral FileReference covering this writer's output directory.

        Return this from your task's typed Output and the Temporal activity
        interceptor uploads the directory on task return (SHA-256 sidecars
        + parallel transfers). No caller-side ``persist_file_reference``
        call is required.
        """
        return FileReference.from_local(self.output_dir)

    @property
    def chunk_count(self) -> int:
        """Number of chunk files written so far."""
        return self._chunk_index


def _resolve_rollover_policy(
    *,
    chunk_interval_seconds: float | None,
    max_buffer_bytes: int | None,
    max_buffer_records: int | None,
    override: RolloverPolicy | None,
) -> RolloverPolicy:
    """Build the writer's rollover policy from convenience kwargs.

    If ``override`` is set, the three threshold kwargs are ignored entirely
    and the override decides every rollover. Otherwise the kwargs compose
    into an :class:`AnyOfPolicy` of whichever time/size/count limits are
    set. At least one must be set: with none, nothing but ``close()`` would
    ever flush and the buffer would grow without bound.
    """
    if override is not None:
        return override

    # Validate convenience kwargs with their user-facing names so error
    # messages match what the caller actually passed (the policy classes'
    # internal field names would be confusing here).
    if (
        chunk_interval_seconds is None
        and max_buffer_bytes is None
        and max_buffer_records is None
    ):
        raise InvalidRolloverPolicyError(
            message=(
                "Rollover policy needs at least one limit: set "
                "chunk_interval_seconds, max_buffer_bytes or max_buffer_records"
            ),
            field="chunk_interval_seconds",
            received_value="None",
        )
    if chunk_interval_seconds is not None and chunk_interval_seconds <= 0:
        raise InvalidRolloverPolicyError(
            field="chunk_interval_seconds", received_value=str(chunk_interval_seconds)
        )
    if max_buffer_bytes is not None and max_buffer_bytes <= 0:
        raise InvalidRolloverPolicyError(
            field="max_buffer_bytes", received_value=str(max_buffer_bytes)
        )
    if max_buffer_records is not None and max_buffer_records <= 0:
        raise InvalidRolloverPolicyError(
            field="max_buffer_records", received_value=str(max_buffer_records)
        )

    policies: list[RolloverPolicy] = []
    if chunk_interval_seconds is not None:
        policies.append(TimePolicy(chunk_interval_seconds))
    if max_buffer_bytes is not None:
        policies.append(SizePolicy(max_buffer_bytes))
    if max_buffer_records is not None:
        policies.append(CountPolicy(max_buffer_records))
    return AnyOfPolicy(*policies) if len(policies) > 1 else policies[0]
