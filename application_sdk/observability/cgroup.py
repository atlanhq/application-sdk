"""Container (cgroup) readings for sizing: the OOM killer acts on the container,
not the process. Readers return ``None``, never a guessed zero.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import errno
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass

from typing_extensions import deprecated

from application_sdk._runtime import cgroup as _runtime_cgroup
from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.observability.resource_sampler import parse_pod_memory_limit

__all__ = [
    "ContainerTrace",
    "cpu_quota_cores",
    "cpu_stat",
    "CpuStat",
    "memory_fraction",
    "memory_limit_bytes",
    "memory_peak_bytes",
    "memory_usage_bytes",
    "memory_working_set_bytes",
    "prepare_memory_watermark",
    "reset_memory_peak",
    "track_container_usage",
]


_logger = get_logger(__name__)

# v2 first: a host with both mounted must read v2, which is what the kernel enforces.
_MEMORY_CURRENT_PATHS = (
    "/sys/fs/cgroup/memory.current",
    "/sys/fs/cgroup/memory/memory.usage_in_bytes",
)
_MEMORY_LIMIT_PATHS = (
    "/sys/fs/cgroup/memory.max",
    "/sys/fs/cgroup/memory/memory.limit_in_bytes",
)
# v2 memory.peak: readable from 5.19, writable from 6.12, and a write resets the
# peak only for reads through the descriptor that wrote it; other descriptors
# keep the cgroup-lifetime peak. Before 6.12 the write fails (EPERM on 6.8).
_MEMORY_PEAK_V2 = "/sys/fs/cgroup/memory.peak"
# v1 max_usage_in_bytes: always writable, and a write resets it for every reader.
_MEMORY_PEAK_V1 = "/sys/fs/cgroup/memory/memory.max_usage_in_bytes"
# Read for the inactive file cache, which the kernel reclaims before any OOM kill.
_MEMORY_STAT_PATHS = (
    "/sys/fs/cgroup/memory.stat",
    "/sys/fs/cgroup/memory/memory.stat",
)
_CPU_STAT_V2 = "/sys/fs/cgroup/cpu.stat"
_CPU_STAT_V1 = "/sys/fs/cgroup/cpu/cpu.stat"
_CPUACCT_USAGE_V1 = "/sys/fs/cgroup/cpuacct/cpuacct.usage"
_CPU_MAX_V2 = _runtime_cgroup.CPU_MAX_V2
_CPU_QUOTA_V1 = _runtime_cgroup.CPU_QUOTA_V1
_CPU_PERIOD_V1 = _runtime_cgroup.CPU_PERIOD_V1

# v1 spells "no limit" as a near-2**63 sentinel; unlimited means unknown here.
_V1_UNLIMITED_FLOOR = 1 << 62


def _read_first(paths: tuple[str, ...]) -> str | None:
    """Contents of the first readable path, stripped, or ``None``."""
    for path in paths:
        try:
            with open(path, encoding="utf-8") as fh:
                return fh.read().strip()
        # conformance: ignore[E014] a missing cgroup file is the expected case off Linux and under partial hierarchies; None is the meaningful answer, and logging per read would fire on every call
        except OSError:
            continue
    return None


def _read_int(paths: tuple[str, ...]) -> int | None:
    """First readable path parsed as a non-negative int, or ``None``."""
    for path in paths:
        try:
            with open(path, encoding="utf-8") as fh:
                raw = fh.read().strip()
        # conformance: ignore[E014] see _read_first; a partial hierarchy must not raise and must not log per read
        except OSError:
            continue
        try:
            value = int(raw)
        # conformance: ignore[E014] "max" (v2 unlimited) and an empty file both land here; both mean "no usable number" and must let a later path be tried
        except ValueError:
            continue
        if value >= 0:
            return value
    return None


def memory_usage_bytes() -> int | None:
    """Current container memory usage, page cache included — the counter the
    limit is charged against. See :func:`memory_working_set_bytes` for the part
    the kernel cannot reclaim before an OOM kill.
    """
    return _read_int(_MEMORY_CURRENT_PATHS)


def memory_working_set_bytes(current: int | None = None) -> int | None:
    """Usage less the inactive file cache — the kubelet's working set, and what
    the OOM path acts on. ``memory.current`` also counts page cache, so an
    activity that only writes files reads near its limit while holding little.

    ``current`` is a ``memory.current`` reading taken just before, so a caller
    that already has one subtracts from that instant instead of a second read.
    Page cache on tmpfs is shmem, not ``inactive_file``, so it stays in the
    working set: it cannot be reclaimed without swap.
    """
    raw = _read_first(_MEMORY_STAT_PATHS)
    if raw is None:
        return None
    fields = _parse_kv(raw)
    # v1's total_ key is hierarchical (the kubelet's choice); v2 has only inactive_file.
    inactive = fields.get("total_inactive_file", fields.get("inactive_file"))
    if inactive is None:
        return None
    if current is None:
        current = memory_usage_bytes()
        if current is None:
            return None
    # Floored like the kubelet's: the two files are not read atomically.
    return max(0, current - int(inactive))


def memory_limit_bytes() -> int | None:
    """Memory limit, or ``None``. cgroup first (enforced) then the env var
    (requested) — they diverge under a VPA or mutating webhook.
    """
    value = _read_int(_MEMORY_LIMIT_PATHS)
    if value is not None and 0 < value < _V1_UNLIMITED_FLOOR:
        return value
    env = parse_pod_memory_limit(os.environ.get("K8S_POD_MEMORY_LIMIT", ""))
    return env if env > 0 else None


@deprecated(
    "memory_fraction is deprecated; call memory_usage_bytes() and "
    "memory_limit_bytes(), treat the fraction as unknown when either returns "
    "None or the limit is not positive, and otherwise divide usage by limit — "
    "it has no caller in the SDK. Will be removed in v4.0.0."
)
def memory_fraction() -> float | None:
    """Usage as a fraction of the limit, or ``None`` if either side is unknown.

    .. deprecated:: 3.59
        Call :func:`memory_usage_bytes` and :func:`memory_limit_bytes`;
        either can return ``None``, so guard before dividing. Will be
        removed in v4.0.0.
    """
    limit = memory_limit_bytes()
    if not limit or limit <= 0:
        return None
    used = memory_usage_bytes()
    if used is None:
        return None
    return used / limit


def memory_peak_bytes() -> int | None:
    """Kernel high-water mark, as a fresh descriptor sees it. Un-reset it is
    pod-lifetime, so attributable to no single activity — see
    :func:`reset_memory_peak`. On cgroup v2 a fresh descriptor always sees the
    lifetime peak: a reset there is visible only through the descriptor that
    wrote it, which :func:`track_container_usage` holds for its block.
    """
    return _read_int((_MEMORY_PEAK_V2, _MEMORY_PEAK_V1))


def reset_memory_peak() -> bool:
    """Reset the cgroup v1 high-water mark; ``True`` only if *proven* by reading
    it back. A write can silently no-op, and an unproven reset reports a
    lifetime peak.

    v1 only: a v2 ``memory.peak`` write resets nothing a later reader can see
    through another descriptor, so it can never be proven here. Always
    ``False`` on a v2 host.
    """
    if _read_int((_MEMORY_PEAK_V2,)) is not None:
        return False
    before = memory_peak_bytes()
    if before is None:
        return False
    current = memory_usage_bytes()
    if current is None or before <= current:
        # No headroom, so a real reset is indistinguishable from a no-op.
        return False
    try:
        with open(_MEMORY_PEAK_V1, "w", encoding="utf-8") as fh:
            fh.write("0")
    # conformance: ignore[E014] absent off Linux and refused without write access; both are expected and mean "fall back to polling"
    except OSError:
        return False
    after = memory_peak_bytes()
    return after is not None and after < before


#: Set once a cgroup v2 ``memory.peak`` open-for-write or write has failed in a
#: way that cannot change for this process (EPERM before Linux 6.12, or no
#: write access): every later block skips the write rather than retrying it per
#: activity.
_v2_peak_reset_unsupported = False

#: Errors that mean the kernel or the mount will never let this process reset
#: ``memory.peak``. Anything else (``EMFILE`` under descriptor pressure, say)
#: may clear, so it costs that block its watermark and is tried again.
_PEAK_RESET_REFUSED_ERRNOS = frozenset(
    {errno.EPERM, errno.EACCES, errno.EROFS, errno.EINVAL}
)


def _peak_reset_failed(action: str, exc: OSError) -> None:
    """Remember a permanent refusal; let a transient failure be retried."""
    global _v2_peak_reset_unsupported
    if exc.errno in _PEAK_RESET_REFUSED_ERRNOS:
        _v2_peak_reset_unsupported = True
        _logger.info(
            "memory.peak %s refused (errno %s; a kernel before 6.12, or no write "
            "access); sizing reads the shared peak where nothing stale is left, "
            "and polls otherwise",
            action,
            exc.errno,
        )
    else:
        # DEBUG: transient, and can fire per activity while the pressure lasts.
        _logger.debug(
            "memory.peak %s failed (errno %s); this block polls, the next retries",
            action,
            exc.errno,
        )


class _PeakDescriptor:
    """One open cgroup v2 ``memory.peak``. A write to it resets the peak for
    later reads through this descriptor only, so each measured block holds its
    own: concurrent blocks cannot reset each other's peak.
    """

    def __init__(self, fd: int) -> None:
        self._fd = fd

    def reset(self) -> None:
        """Reset this descriptor's peak to current usage. Raises ``OSError``."""
        # The kernel ignores the offset; rewinding keeps a read-then-write sane.
        os.lseek(self._fd, 0, os.SEEK_SET)
        os.write(self._fd, b"0")

    def read(self) -> int | None:
        """Peak since the last :meth:`reset` through this descriptor, or ``None``."""
        try:
            os.lseek(self._fd, 0, os.SEEK_SET)
            raw = os.read(self._fd, 64)
        # conformance: ignore[E014] a cgroup removed under the block; None is the meaningful answer
        except OSError:
            return None
        try:
            value = int(raw.strip())
        # conformance: ignore[E014] an unparseable read is "no usable number", as in _read_int
        except ValueError:
            return None
        return value if value >= 0 else None

    def close(self) -> None:
        # conformance: ignore[E003] closing a descriptor we own; a failure leaves nothing to recover
        with contextlib.suppress(OSError):
            os.close(self._fd)


def _open_peak_descriptor(path: str) -> _PeakDescriptor | None:
    """``path`` opened read-write, or ``None`` when it cannot be."""
    try:
        fd = os.open(path, os.O_RDWR | getattr(os, "O_CLOEXEC", 0))
    # conformance: ignore[E014] no v2 memory.peak (v1 host, off Linux); the caller tries the shared counter instead
    except FileNotFoundError:
        return None
    except OSError as exc:
        _peak_reset_failed("open for writing", exc)
        return None
    return _PeakDescriptor(fd)


def _private_watermark(current: int) -> _PeakDescriptor | None:
    """A v2 ``memory.peak`` descriptor whose peak was reset for this block, or
    ``None`` (v1, no cgroup, or a kernel that cannot reset it).

    The reset is proven where it can be: with a stale peak above current usage,
    a reset that took reads back below it. With nothing stale, the descriptor's
    peak is this block's either way.
    """
    if _v2_peak_reset_unsupported:
        return None
    before = _read_int((_MEMORY_PEAK_V2,))
    if before is None:
        return None
    descriptor = _open_peak_descriptor(_MEMORY_PEAK_V2)
    if descriptor is None:
        return None
    try:
        descriptor.reset()
    except OSError as exc:
        descriptor.close()
        _peak_reset_failed("reset", exc)
        return None
    after = descriptor.read()
    if after is None or (before > current and after >= before):
        descriptor.close()
        return None
    return descriptor


def prepare_memory_watermark(current: int | None = None) -> bool:
    """Whether the shared peak (a fresh descriptor's read) can later be read as
    this block's peak: either a stale v1 peak was cleared and proven, or there
    was nothing stale to clear. Only for a block that is the process's sole
    occupant, since it reads and may reset the cgroup-wide counter.
    """
    before = memory_peak_bytes()
    if before is None:
        return False
    if current is None:
        current = memory_usage_bytes()
        if current is None:
            return False
    if before <= current:
        return True
    return reset_memory_peak()


@dataclass(frozen=True)
class CpuStat:
    """Point-in-time CPU accounting. ``throttled_seconds`` is the sizing signal —
    unlike ``usage_seconds`` it cannot be mistaken for cheapness.
    """

    usage_seconds: float
    nr_periods: int
    nr_throttled: int
    throttled_seconds: float


def cpu_stat() -> CpuStat | None:
    """CPU usage and throttling, or ``None``. v1 splits the two across files,
    read separately so a missing ``cpuacct`` still yields throttling.
    """
    raw = _read_first((_CPU_STAT_V2,))
    if raw:
        fields = _parse_kv(raw)
        usage_usec = fields.get("usage_usec")
        if usage_usec is not None:
            return CpuStat(
                usage_seconds=usage_usec / 1e6,
                nr_periods=int(fields.get("nr_periods", 0)),
                nr_throttled=int(fields.get("nr_throttled", 0)),
                throttled_seconds=fields.get("throttled_usec", 0) / 1e6,
            )

    raw = _read_first((_CPU_STAT_V1,))
    if raw is None:
        return None
    fields = _parse_kv(raw)
    usage_ns = _read_int((_CPUACCT_USAGE_V1,))
    return CpuStat(
        usage_seconds=(usage_ns / 1e9) if usage_ns is not None else 0.0,
        nr_periods=int(fields.get("nr_periods", 0)),
        nr_throttled=int(fields.get("nr_throttled", 0)),
        throttled_seconds=fields.get("throttled_time", 0) / 1e9,
    )


def _parse_kv(raw: str) -> dict[str, float]:
    """Parse ``key value`` lines, skipping anything non-numeric."""
    out: dict[str, float] = {}
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        try:
            out[parts[0]] = float(parts[1])
        # conformance: ignore[E014] cpu.stat gains keys across kernel versions and some carry non-numeric values; skipping one malformed line must not lose the rest of the file, and there is nothing to report — the caller sees the key as absent
        except ValueError:
            continue
    return out


def cpu_quota_cores() -> float | None:
    """CPU limit in cores, or ``None``. The denominator for throttling.

    Parsed by :func:`application_sdk._runtime.cgroup.cpu_quota_cores`, the same
    reader that sizes the fault-isolation pool, so telemetry and sizing agree.
    """
    return _runtime_cgroup.cpu_quota_cores(_CPU_MAX_V2, _CPU_QUOTA_V1, _CPU_PERIOD_V1)


@dataclass
class ContainerTrace:
    """What one activity consumed. ``peak_source`` is recorded because watermark
    and polled peaks have different blind spots and must not be pooled blindly.
    """

    peak_memory_bytes: int | None = None
    peak_memory_fraction: float | None = None
    peak_source: str = "unavailable"
    memory_limit_bytes: int | None = None
    #: Memory already resident at entry. ``memory.current`` is pod-wide and
    #: cumulative, so the Nth activity starts from what the (N-1)th left pooled.
    start_memory_bytes: int | None = None
    cpu_seconds: float | None = None
    cpu_throttled_seconds: float | None = None
    cpu_throttled_periods: int | None = None
    cpu_periods: int | None = None
    cpu_quota_cores: float | None = None
    # Appended, not grouped with the usage peak: a public dataclass's field
    # order is its positional constructor, and an inserted field rebinds it.
    #: Peak of usage less inactive file cache (the kubelet's working set). Always
    #: polled — the kernel keeps no working-set watermark — so it can miss a
    #: spike shorter than the poll interval that ``peak_memory_bytes`` catches.
    peak_working_set_bytes: int | None = None
    peak_working_set_fraction: float | None = None

    def observe(self, used: int | None, limit: int | None) -> None:
        """Fold one memory reading into the peak."""
        if used is None:
            return
        if self.peak_memory_bytes is None or used > self.peak_memory_bytes:
            self.peak_memory_bytes = used
            if limit:
                self.peak_memory_fraction = used / limit

    def observe_working_set(self, working_set: int | None, limit: int | None) -> None:
        """Fold one working-set reading into its peak."""
        if working_set is None:
            return
        if (
            self.peak_working_set_bytes is None
            or working_set > self.peak_working_set_bytes
        ):
            self.peak_working_set_bytes = working_set
            if limit:
                self.peak_working_set_fraction = working_set / limit

    async def _sample(self, *, usage_peak: bool) -> None:
        """One poll: the working set always, usage only when polling is its source."""
        used = memory_usage_bytes()
        if usage_peak:
            self.observe(used, self.memory_limit_bytes)
        if used is not None:
            self.observe_working_set(
                await _read_working_set(used), self.memory_limit_bytes
            )

    @property
    def peak_delta_bytes(self) -> int | None:
        """Peak above the entry baseline — fit on this, provision on the absolute
        peak. Floored at zero, since freeing mid-block can leave peak < start.
        """
        if self.peak_memory_bytes is None or self.start_memory_bytes is None:
            return None
        return max(0, self.peak_memory_bytes - self.start_memory_bytes)

    @property
    def throttled_fraction(self) -> float | None:
        """Share of CFS periods that exhausted the quota — the starvation number."""
        if not self.cpu_periods or self.cpu_throttled_periods is None:
            return None
        return self.cpu_throttled_periods / self.cpu_periods


#: Most time one memory.stat read may take before its sample is dropped. A
#: healthy read takes microseconds; this only bounds a hung cgroup filesystem.
_STAT_READ_TIMEOUT_SECONDS = 1.0

# memory.stat is read on its own thread, not the event loop: it is read once per
# poll per measured activity, and a slow cgroup filesystem would stall every
# coroutine on the worker. Its own pool, not run_in_thread's: a telemetry read
# must not take an app's offload slots or suspend its stall watchdog. One
# worker, and every wait is bounded, so a read queued behind a hung one is
# cancelled before it starts and a hung read pins this thread only.
_STAT_READ_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="sdk-cgroup-stat-"
)


async def _read_working_set(current: int) -> int | None:
    """:func:`memory_working_set_bytes` off the event loop, or ``None`` past the bound."""
    try:
        async with asyncio.timeout(_STAT_READ_TIMEOUT_SECONDS):
            return await asyncio.get_running_loop().run_in_executor(
                _STAT_READ_EXECUTOR, memory_working_set_bytes, current
            )
    except TimeoutError:
        # DEBUG: it costs one telemetry sample, and fires every poll while the
        # filesystem stays slow.
        _logger.debug(
            "memory.stat read exceeded %.1fs; working-set sample dropped",
            _STAT_READ_TIMEOUT_SECONDS,
        )
        return None


def _choose_peak_source(
    trace: ContainerTrace, poll_interval_seconds: float, allow_watermark_reset: bool
) -> _PeakDescriptor | None:
    """Set ``trace.peak_source``; return the block's private v2 watermark
    descriptor when that is the source, for the caller to read and close.
    """
    start = trace.start_memory_bytes
    if start is None:
        trace.peak_source = "unavailable"
        return None
    descriptor = _private_watermark(start)
    if descriptor is not None:
        trace.peak_source = "watermark"
    elif allow_watermark_reset and prepare_memory_watermark(start):
        trace.peak_source = "watermark"
    elif poll_interval_seconds > 0:
        trace.peak_source = "poll"
        # Seed with the baseline (a real t=0 reading) so peak >= start even
        # for a block shorter than one poll interval.
        trace.observe(start, trace.memory_limit_bytes)
    else:
        trace.peak_source = "unavailable"
    return descriptor


@contextlib.asynccontextmanager
async def track_container_usage(
    poll_interval_seconds: float = 1.0,
    allow_watermark_reset: bool = True,
) -> AsyncIterator[ContainerTrace]:
    """Measure peak memory and CPU throttling across a block; never raises.

    On cgroup v2 (Linux 6.12+) the usage peak comes from a ``memory.peak``
    descriptor this block opens and resets for itself, so it is used under
    concurrency too. Otherwise it comes from the shared counter, which only a
    block that may reset and read it alone can use: ``allow_watermark_reset=False``
    forbids that, and the block polls instead.

    The working-set peak has no kernel watermark, so where ``memory.stat`` is
    readable a poll task runs in watermark mode too, reading ``memory.current``
    and ``memory.stat`` every ``poll_interval_seconds``. ``0`` stops it, and
    the working set is then read only at entry and exit.
    """
    trace = ContainerTrace()
    start_cpu: CpuStat | None = None
    task: asyncio.Task[None] | None = None
    descriptor: _PeakDescriptor | None = None

    # The descriptor is closed here, outside everything else: a cancel during
    # setup's awaits skips both the setup guard and the yield's finally, and
    # would leak one descriptor per cancelled activity.
    try:
        # Guarded as a whole: an unguarded setup read is the one place this could
        # still fail the activity it measures.
        try:
            trace.memory_limit_bytes = memory_limit_bytes()
            start_cpu = cpu_stat()
            trace.cpu_quota_cores = cpu_quota_cores()

            # One read: it is both the cgroup-present test and the baseline, and two
            # reads would sample two different instants.
            trace.start_memory_bytes = memory_usage_bytes()

            descriptor = _choose_peak_source(
                trace, poll_interval_seconds, allow_watermark_reset
            )

            # The working set has no watermark, so it is polled in watermark mode
            # too — but only where memory.stat exists, so a host without it pays
            # nothing extra. Seeded from the same baseline reading.
            start_working_set = (
                await _read_working_set(trace.start_memory_bytes)
                if trace.start_memory_bytes is not None
                else None
            )
            trace.observe_working_set(start_working_set, trace.memory_limit_bytes)
            usage_peak = trace.peak_source == "poll"
            if poll_interval_seconds > 0 and (
                usage_peak or start_working_set is not None
            ):

                async def _poll() -> None:
                    while True:
                        await asyncio.sleep(poll_interval_seconds)
                        await trace._sample(usage_peak=usage_peak)

                task = asyncio.create_task(_poll())
        # conformance: ignore[E004] telemetry setup; an instrument must never fail the block it measures
        except Exception:
            _logger.debug("container usage setup failed", exc_info=True)

        try:
            yield trace
        finally:
            if task is not None:
                task.cancel()
                # Exception too: a failed cgroup read would be re-raised by await.
                # conformance: ignore[E003] deliberate; the poller's failure is telemetry loss and must not become the activity's failure
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            await _finalise(trace, start_cpu, descriptor)
    finally:
        if descriptor is not None:
            descriptor.close()


async def _finalise(
    trace: ContainerTrace,
    start_cpu: CpuStat | None,
    descriptor: _PeakDescriptor | None = None,
) -> None:
    """Read the watermark and difference the CPU counters. Never raises."""
    try:
        if trace.peak_source == "watermark":
            # Through the block's own descriptor when it has one: a fresh one
            # would see the cgroup-lifetime peak.
            peak = descriptor.read() if descriptor is not None else memory_peak_bytes()
            trace.observe(peak, trace.memory_limit_bytes)
        if trace.peak_source != "unavailable":
            # Final reading, so a block shorter than the interval still yields a
            # number: the usage peak in poll mode, the working set in both.
            await trace._sample(usage_peak=trace.peak_source == "poll")

        end_cpu = cpu_stat()
        if start_cpu is not None and end_cpu is not None:
            trace.cpu_seconds = max(
                0.0, end_cpu.usage_seconds - start_cpu.usage_seconds
            )
            trace.cpu_throttled_seconds = max(
                0.0, end_cpu.throttled_seconds - start_cpu.throttled_seconds
            )
            trace.cpu_throttled_periods = max(
                0, end_cpu.nr_throttled - start_cpu.nr_throttled
            )
            trace.cpu_periods = max(0, end_cpu.nr_periods - start_cpu.nr_periods)
    # conformance: ignore[E004] telemetry finalisation; runs after a successful activity and must not turn it into a failure
    except Exception:
        _logger.debug("container usage finalisation failed", exc_info=True)
