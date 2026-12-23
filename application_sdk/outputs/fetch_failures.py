"""Fetch-failure capture: one SDK path for an item the app could not fetch.

An app that fetches items in parallel (one request per report, per page, per
dashboard) records each *expected* per-item failure where it happens, inside
the per-item coroutine, and lets everything else propagate::

    from application_sdk.outputs import FetchFailureReason, record_fetch_failure

    async def fetch_report(report_id: str) -> Report | None:
        try:
            return await client.get_report(report_id)
        except ReportNotFound as exc:  # typed and expected: record it here
            record_fetch_failure(
                FetchFailureReason.NOT_FOUND,
                entity_type="Report",
                record_id=report_id,
                endpoint="/reports/{id}",
                http_status=404,
                detail=str(exc),
            )
            return None

    async with asyncio.TaskGroup() as tg:  # anything else fails the activity
        tasks = [tg.create_task(fetch_report(r)) for r in report_ids]

When the failure leaves a whole *part* of the source unfetched (one database,
one data model), pass ``scope=`` so the Publish App keeps the cached assets
under that qualified-name prefix instead of deleting them::

    record_fetch_failure(
        FetchFailureReason.SOURCE_UNAVAILABLE,
        entity_type="Database",
        record_id="DB1",
        http_status=503,
        scope=FetchFailureScope(prefix="default/snowflake/1700000000/DB1"),
    )

The line then carries ``"scope": {"prefix": ..., "types": ...}``; without
``scope=`` it carries ``"scope": null`` and protects nothing. ``types`` narrows
the scope to some Atlan type names (``("Table", "View")``); ``None`` means all.
Publish treats an asset as in scope when its qualified name equals the prefix
or starts with ``prefix + "/"``; a ``not_found`` line protects nothing. Scoped
lines are kept outside :data:`MAX_SKIPPED_RECORDS`, once per (prefix, types,
reason), up to :data:`MAX_SCOPED_FETCH_FAILURES` distinct per activity and per
run (per ``continue_with`` chain, see below).

This is the sibling of :func:`~application_sdk.outputs.skip_record`, for a
different question. ``skip_record`` keeps a record the app *received* and chose
not to emit; a fetch failure has no record, only the id of what is missing, so
its reasons describe the source (:class:`FetchFailureReason`), not the data's
shape.

:func:`record_fetch_failure` is a plain function, safe to call from the event
loop, from ``asyncio.gather`` / ``TaskGroup`` child tasks, and from a sync
function run through ``run_in_thread`` — all of which see the activity's sink
through the copied context. A line holds ids only, never source data, so the
activity's lines are kept in memory (bounded by :data:`MAX_SKIPPED_RECORDS`
and :data:`MAX_SCOPED_FETCH_FAILURES`) and written once when the activity
returns.

When the activity returns, the output interceptor:

* adds ``fetch-failures`` and ``fetch-failures-<reason>`` to the activity's
  metrics (here, on the event loop, never from a worker thread);
* uploads the activity's lines as a part under
  ``{run prefix}/fetch-failures/parts/``.

After ``run()`` returns, the framework task ``App.merge_fetch_failures``
concatenates the parts into ``{run prefix}/fetch-failures.ndjson``, adds it as
the run artifact ``fetch-failures``, and the workflow result is marked
:attr:`~application_sdk.contracts.base.OutputStatus.PARTIAL_SUCCESS`. Before
merging it writes ``{run prefix}/fetch-failures.incomplete.json`` =
``{"pending": true}`` (plus ``"unpersisted"`` when scoped lines are known lost).
After the merge it overwrites the marker with ``{"truncated": N,
"unpersisted": M}`` -- *scoped* lines dropped past the bound or lost to a
storage failure -- when a scoped line may be missing, and deletes it otherwise.
A lost unscoped line protects nothing, so it is a metric only. A reader can so
tell from storage alone whether the file holds every scope; a marker left by a
failed merge or delete only makes it keep more. The workflow sets
``fetch_failures_path`` and ``fetch_failure_count`` on a
:class:`~application_sdk.contracts.base.PublishInputMixin` result to the merged
file's key under ``build_output_path()`` and the run's ``fetch-failures``
count.

``App.continue_with`` starts a new run with a new run ID. So that the final
run still sees earlier runs' failures, the hop carries a
:class:`_FetchFailureCarry` in the continue-as-new memo: the chain's cumulative
fetch-failure metrics and the IDs of earlier runs that recorded any. The next
run adds those metrics to its collector at start, and the final run's merge
reads the earlier runs' parts (first, oldest run first) with its own, so the
count, the merged file, the bounds and the marker cover the whole chain. A
carry that cannot be read (including one without ``lines``), or an earlier run
whose parts hold fewer *scoped* lines than it uploaded (``lines``), leaves the
marker so Publish keeps everything. Unscoped lines are not checked: one an
earlier run lost to the cap counts as ``fetch-failures-truncated``, as in a
single run. An app that calls ``workflow.continue_as_new`` itself carries
nothing.

A run that records nothing produces none of this. An activity that raises
records nothing either: its failures are dropped with it, and the retry that
re-runs the body records its own. A call that lands after its activity returned
(the sink is closed) is lost: it is logged but neither counted nor written, so
no metric or marker reflects it.

Bounding is ADR-0020's two tiers, as for skipped records: the counts are
unbounded; the kept lines and the per-failure warnings are capped by
:data:`MAX_SKIPPED_RECORDS`. Every failure lands in exactly one of: a line in
the merged file, ``fetch-failures-truncated``, ``fetch-failures-unpersisted``,
or, for a scoped line, ``fetch-failures-scoped-duplicates`` (its scope was
already kept) or ``fetch-failures-scoped-truncated``.

The SDK applies no failure threshold. An app that loses *every* item has an
outage, not a partial run, and should raise; only the app knows its
denominator. See ``docs/concepts/apps.md``.
"""

from __future__ import annotations

import contextvars
import tempfile
import threading
import unicodedata
import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Final

import msgspec

from application_sdk._logging import get_logger
from application_sdk._storage_keys import has_unsafe_segment
from application_sdk.outputs.collector import OutputCollector, get_outputs
from application_sdk.outputs.models import Metric
from application_sdk.outputs.skipped import (
    MAX_SKIPPED_RECORDS,
    RunLogLayout,
    _cap_detail,
    activity_part_stem,
)

__all__ = [
    "current_fetch_failures",
    "FETCH_FAILURES_ARTIFACT",
    "FETCH_FAILURES_FILE",
    "FETCH_FAILURES_INCOMPLETE_FILE",
    "FETCH_FAILURES_LAYOUT",
    "FETCH_FAILURES_METRIC",
    "FETCH_FAILURES_PARTS_DIR",
    "FETCH_FAILURES_SCOPED_DUPLICATES_METRIC",
    "FETCH_FAILURES_SCOPED_TRUNCATED_METRIC",
    "FETCH_FAILURES_SCOPED_UNPERSISTED_METRIC",
    "FETCH_FAILURES_TRUNCATED_METRIC",
    "FETCH_FAILURES_UNPERSISTED_METRIC",
    "MAX_SCOPED_FETCH_FAILURES",
    "FetchFailureReason",
    "FetchFailureScope",
    "FetchFailureSink",
    "FetchFailureSnapshot",
    "persist_activity_fetch_failures",
    "reason_metric_name",
    "record_fetch_failure",
]


_logger = get_logger(__name__)

FETCH_FAILURES_METRIC: Final = "fetch-failures"
FETCH_FAILURES_TRUNCATED_METRIC: Final = "fetch-failures-truncated"
FETCH_FAILURES_UNPERSISTED_METRIC: Final = "fetch-failures-unpersisted"
#: Scoped lines dropped past :data:`MAX_SCOPED_FETCH_FAILURES`, and scoped lines
#: in a part that failed to upload. Either makes the merge keep the marker.
FETCH_FAILURES_SCOPED_TRUNCATED_METRIC: Final = "fetch-failures-scoped-truncated"
FETCH_FAILURES_SCOPED_UNPERSISTED_METRIC: Final = "fetch-failures-scoped-unpersisted"
#: Scoped calls not kept because the same (scope, reason) already was. Not a
#: loss; the merge subtracts it so ``fetch-failures-truncated`` counts only
#: lines lost to the cap.
FETCH_FAILURES_SCOPED_DUPLICATES_METRIC: Final = "fetch-failures-scoped-duplicates"
#: Private: scoped lines in parts that uploaded. Activity metrics are the only
#: way a count reaches the workflow; ``App.continue_with`` writes this one into
#: the carry's ``lines`` and the workflow drops it from its result, so it is
#: never a run output. Not in ``__all__``.
_FETCH_FAILURES_SCOPED_UPLOADED_METRIC: Final = "_fetch-failures-scoped-uploaded"
FETCH_FAILURES_ARTIFACT: Final = "fetch-failures"

#: Object-store layout under the run prefix (``build_output_path()``).
FETCH_FAILURES_PARTS_DIR: Final = "fetch-failures/parts"
FETCH_FAILURES_FILE: Final = "fetch-failures.ndjson"
FETCH_FAILURES_INCOMPLETE_FILE: Final = "fetch-failures.incomplete.json"

FETCH_FAILURES_LAYOUT: Final = RunLogLayout(
    parts_dir=FETCH_FAILURES_PARTS_DIR,
    file_name=FETCH_FAILURES_FILE,
    artifact=FETCH_FAILURES_ARTIFACT,
    display_name="Fetch failures",
)


class FetchFailureReason(StrEnum):
    """Why an item could not be fetched. A closed set, so failures aggregate across the fleet.

    Adding a member is an SDK change: pick the closest existing reason and put
    the specifics in ``detail``, which lands in the file only.

    Attributes:
        SOURCE_UNAVAILABLE: The source failed to serve the item — a 5xx, a
            timeout, a dropped connection — after the app's own retries.
        NOT_FOUND: The item was listed but is gone when fetched (404, or a
            deleted object).
        FORBIDDEN: The credential may not read the item (401/403, or a
            source-side permission error).
        RATE_LIMITED: The source kept throttling the request (429) past the
            app's retry budget.
        INVALID_REQUEST: The source rejected the request as malformed or
            unsupported (400/422).
    """

    SOURCE_UNAVAILABLE = "source_unavailable"
    NOT_FOUND = "not_found"
    FORBIDDEN = "forbidden"
    RATE_LIMITED = "rate_limited"
    INVALID_REQUEST = "invalid_request"


#: Distinct scoped lines kept per activity and per run, deduplicated by
#: (prefix, types, reason). Scoped lines are kept outside
#: :data:`MAX_SKIPPED_RECORDS`; past this bound the run's file is incomplete.
MAX_SCOPED_FETCH_FAILURES: Final = 1000

_MAX_SCOPE_PREFIX_LEN: Final = 1024
_MAX_SCOPE_TYPES: Final = 50


@dataclass(frozen=True)
class FetchFailureScope:
    """The part of the source a fetch failure left unfetched, by qualified-name prefix.

    Attributes:
        prefix: A qualified-name prefix, e.g. ``default/snowflake/1700000000/DB1``.
            Non-empty, at most 1024 characters, with no ``*``, no control
            character, no ``.`` or ``..`` segment (``has_unsafe_segment``) and
            no trailing ``/``. Spaces are allowed (``.../My DB``).
        types: Atlan type names the scope is limited to, e.g.
            ``("Table", "View")``; ``None`` means every type. When set, 1 to 50
            non-empty names without whitespace or control characters, stored
            sorted and deduplicated so the same set always makes the same
            scope. A typed scope protects only the listed types: with
            ``types=("Table",)`` the Table is kept but its Columns are still
            deleted. To keep the children too, list their types as well, or
            leave ``types`` as ``None``.

    Raises:
        ValueError: If ``prefix`` or ``types`` breaks the rules above.
    """

    prefix: str
    types: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        prefix = self.prefix
        if (
            not isinstance(prefix, str)
            or not prefix
            or len(prefix) > _MAX_SCOPE_PREFIX_LEN
            or "*" in prefix
            or any(unicodedata.category(c) == "Cc" for c in prefix)
            or has_unsafe_segment(prefix)
            or prefix.endswith("/")
        ):
            raise ValueError(
                f"scope prefix must be a non-empty qualified-name prefix of at most "
                f"{_MAX_SCOPE_PREFIX_LEN} characters with no '*', control character, "
                f"'.' or '..' segment or trailing '/', got {prefix!r}"
            )
        types = self.types
        if types is None:
            return
        if isinstance(types, str) or not 0 < len(types) <= _MAX_SCOPE_TYPES:
            raise ValueError(
                f"scope types must be None or a list of 1 to {_MAX_SCOPE_TYPES} "
                f"type names, got {types!r}"
            )
        types = tuple(types)
        if not all(
            isinstance(t, str)
            and t
            and not any(c.isspace() or unicodedata.category(c) == "Cc" for c in t)
            for t in types
        ):
            raise ValueError(f"scope types must be non-empty type names, got {types!r}")
        object.__setattr__(self, "types", tuple(sorted(set(types))))


def reason_metric_name(reason: FetchFailureReason) -> str:
    """The per-reason metric name, e.g. ``fetch-failures-not-found``."""
    return f"{FETCH_FAILURES_METRIC}-{reason.value.replace('_', '-')}"


#: Memo key a run's fetch-failure state crosses ``App.continue_with`` under.
_FETCH_FAILURES_CARRY_MEMO: Final = "fetch_failures_carry"

#: Every metric the activities emit; carried across ``continue_with`` as
#: cumulative totals. The merge's own metrics are not here: only the final run
#: merges.
_CARRIED_METRICS: Final = (
    FETCH_FAILURES_METRIC,
    FETCH_FAILURES_UNPERSISTED_METRIC,
    FETCH_FAILURES_SCOPED_TRUNCATED_METRIC,
    FETCH_FAILURES_SCOPED_UNPERSISTED_METRIC,
    FETCH_FAILURES_SCOPED_DUPLICATES_METRIC,
    *(reason_metric_name(reason) for reason in FetchFailureReason),
)


@dataclass(frozen=True)
class _FetchFailureCarry:
    """The fetch-failure state one run hands the next across ``App.continue_with``.

    A new run has a new run ID and a new output collector, so without this an
    earlier run's failures would be missing from the final run's count and
    merged file, and Publish would delete what they should keep.

    Attributes:
        runs: Run IDs of earlier runs in the chain that recorded failures,
            oldest first. The final run's merge reads their parts too.
        metrics: The chain's cumulative fetch-failure metrics so far. The next
            run adds them to its collector once, at start, so every later
            count is a chain total and nothing is counted twice.
        lines: Scoped lines each of ``runs`` uploaded in its parts, in the
            same order. The final merge compares them with the scoped lines it
            reads, so a lost scoped part keeps the marker and counts as
            unpersisted. Unscoped lines are not compared: losing one protects
            nothing, so it is classified as in a single run.
    """

    runs: tuple[str, ...] = ()
    metrics: dict[str, int] = field(default_factory=dict)
    lines: tuple[int, ...] = ()

    @classmethod
    def from_memo(cls, value: object) -> _FetchFailureCarry:
        """Parse the memo value :meth:`next_memo` wrote.

        Unknown metric names are dropped. Run IDs are checked by the merge,
        which builds keys from them.

        Raises:
            ValueError: If *value* has any other shape, including no ``lines``.
        """
        runs = value.get("runs") if isinstance(value, dict) else None
        metrics = value.get("metrics") if isinstance(value, dict) else None
        lines = value.get("lines") if isinstance(value, dict) else None
        if not (
            isinstance(runs, list)
            and all(isinstance(run, str) for run in runs)
            and isinstance(metrics, dict)
            and all(type(v) is int and v >= 0 for v in metrics.values())
            and isinstance(lines, list)
            and len(lines) == len(runs)
            and all(type(n) is int and n >= 0 for n in lines)
        ):
            raise ValueError(
                "fetch-failure carry is not "
                "{runs: [str], metrics: {str: int}, lines: [int]}"
            )
        return cls(
            runs=tuple(runs),
            metrics={k: v for k, v in metrics.items() if k in _CARRIED_METRICS},
            lines=tuple(lines),
        )

    @classmethod
    def unreadable(cls) -> _FetchFailureCarry:
        """What a run uses when its carry cannot be read: one lost scoped failure.

        A count above zero and a scoped unpersisted line make the merge run
        and leave the incomplete marker, so Publish keeps everything rather
        than reading zero failures.
        """
        return cls(
            metrics={
                FETCH_FAILURES_METRIC: 1,
                FETCH_FAILURES_UNPERSISTED_METRIC: 1,
                FETCH_FAILURES_SCOPED_UNPERSISTED_METRIC: 1,
            }
        )

    def next_memo(
        self, run_id: str, outputs: OutputCollector
    ) -> dict[str, object] | None:
        """The memo value for the hop out of *run_id*; ``None`` when the chain recorded nothing.

        *outputs* is the run's collector, which already holds this carry's
        metrics, so its totals are the chain's. *run_id* is listed only when
        this run recorded failures of its own, with the scoped lines its parts
        hold (the private uploaded-scoped metric, which is not carried, so it
        is this run's own).
        """
        metrics = {name: int(outputs.numeric_metric(name)) for name in _CARRIED_METRICS}
        metrics = {name: value for name, value in metrics.items() if value > 0}
        if not metrics:
            return None
        runs, lines = list(self.runs), list(self.lines)
        if metrics.get(FETCH_FAILURES_METRIC, 0) > self.metrics.get(
            FETCH_FAILURES_METRIC, 0
        ):
            runs.append(run_id)
            lines.append(
                int(outputs.numeric_metric(_FETCH_FAILURES_SCOPED_UPLOADED_METRIC))
            )
        return {"runs": runs, "metrics": metrics, "lines": lines}


@dataclass(frozen=True)
class FetchFailureSnapshot:
    """What one activity recorded, taken once when its sink is closed.

    Attributes:
        seen: Every failure recorded, including those past the cap.
        by_reason: ``seen`` split by reason.
        lines: The kept NDJSON lines, scoped first: every distinct scoped line
            (at most :data:`MAX_SCOPED_FETCH_FAILURES`), then at most
            :data:`MAX_SKIPPED_RECORDS` unscoped ones.
        scoped: How many of ``lines`` are scoped.
        scoped_truncated: Scoped lines dropped past the bound.
        scoped_duplicates: Scoped calls not kept because their (scope,
            reason) already was.
    """

    seen: int
    by_reason: dict[FetchFailureReason, int]
    lines: tuple[bytes, ...]
    scoped: int = 0
    scoped_truncated: int = 0
    scoped_duplicates: int = 0


@dataclass
class FetchFailureSink:
    """One activity's fetch failures, held in memory until the activity returns.

    Thread-safe: a sync function run through ``run_in_thread`` records into the
    same sink as the event loop. The output interceptor installs a fresh sink
    per activity and persists it when the activity returns. A test that drives
    an activity body directly can install its own with
    ``current_fetch_failures.set(FetchFailureSink())``.
    """

    _seen: int = 0
    _by_reason: dict[FetchFailureReason, int] = field(default_factory=dict)
    _lines: list[bytes] = field(default_factory=list)
    _scoped: dict[tuple[FetchFailureScope, FetchFailureReason], bytes] = field(
        default_factory=dict
    )
    _scoped_truncated: int = 0
    _scoped_duplicates: int = 0
    _closed: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def add(
        self,
        reason: FetchFailureReason,
        line: bytes,
        scope: FetchFailureScope | None = None,
    ) -> int | None:
        """Count one failure and keep ``line``.

        An unscoped line is kept while under :data:`MAX_SKIPPED_RECORDS`. A
        scoped line is kept outside that cap, once per (scope, reason), up to
        :data:`MAX_SCOPED_FETCH_FAILURES` distinct.

        Returns the activity's running count, or ``None`` when the sink was
        already closed (the activity returned before the call landed).
        """
        with self._lock:
            if self._closed:
                return None
            self._seen += 1
            self._by_reason[reason] = self._by_reason.get(reason, 0) + 1
            if scope is None:
                if len(self._lines) < MAX_SKIPPED_RECORDS:
                    self._lines.append(line)
            elif (scope, reason) in self._scoped:
                self._scoped_duplicates += 1
            elif len(self._scoped) < MAX_SCOPED_FETCH_FAILURES:
                self._scoped[(scope, reason)] = line
            else:
                self._scoped_truncated += 1
            return self._seen

    @property
    def seen(self) -> int:
        with self._lock:
            return self._seen

    def close(self) -> FetchFailureSnapshot:
        """Stop accepting failures and return what was recorded."""
        with self._lock:
            self._closed = True
            return FetchFailureSnapshot(
                seen=self._seen,
                by_reason=dict(self._by_reason),
                # Scoped first: the merge reads scopes up to the first unscoped line.
                lines=(*self._scoped.values(), *self._lines),
                scoped=len(self._scoped),
                scoped_truncated=self._scoped_truncated,
                scoped_duplicates=self._scoped_duplicates,
            )


current_fetch_failures: contextvars.ContextVar[FetchFailureSink | None] = (
    contextvars.ContextVar("fetch_failures", default=None)
)


def record_fetch_failure(
    reason: FetchFailureReason,
    *,
    entity_type: str,
    record_id: str,
    endpoint: str | None = None,
    http_status: int | None = None,
    detail: str | None = None,
    scope: FetchFailureScope | None = None,
) -> None:
    """Record that one item could not be fetched, keeping its id for review after the run.

    Call from inside a ``@task`` (activity), at the point the per-item fetch
    failed — in the per-item coroutine, or in a sync function run through
    ``run_in_thread``. Record only typed, expected failures; let anything else
    propagate so the activity fails and Temporal retries it. See the module
    docstring for what the SDK does with the failure when the activity returns.

    Args:
        reason: Why the fetch failed, from the closed :class:`FetchFailureReason` set.
        entity_type: The entity the item would have become, e.g. ``"Report"``.
        record_id: A non-sensitive identifier for the item (a source key or
            name), used in the warning log and the file.
        endpoint: The endpoint or operation that failed, as a template
            (``/reports/{id}``) rather than a URL with ids or query strings.
            Written to the file only.
        http_status: The HTTP status the source returned, when there was one.
        detail: Optional specifics for the reviewer. Written to the file only,
            cut to 2 KB of UTF-8 with a ``…[truncated N bytes]`` marker when
            longer, so ``str(exc)`` holding a whole error body is safe to pass;
            a long ``detail`` never raises.
        scope: The part of the source this failure left unfetched, when it is
            more than the one item. The Publish App keeps cached assets in
            scope instead of deleting them. Written to the file only.

    Raises:
        TypeError: If ``reason`` is not a :class:`FetchFailureReason`, or
            ``scope`` is neither ``None`` nor a :class:`FetchFailureScope`.
    """
    if not isinstance(reason, FetchFailureReason):
        raise TypeError(
            f"reason must be a FetchFailureReason, got {type(reason).__name__}; "
            "free-string reasons cannot be aggregated across the fleet"
        )
    if scope is not None and not isinstance(scope, FetchFailureScope):
        raise TypeError(
            f"scope must be a FetchFailureScope, got {type(scope).__name__}; "
            "an unvalidated scope could keep the wrong assets"
        )
    sink = current_fetch_failures.get()
    if sink is None:
        # Outside the output interceptor (an app test calling its own code
        # directly). Inside an activity the interceptor installs one up front,
        # so every child task and thread shares it.
        sink = FetchFailureSink()
        current_fetch_failures.set(sink)

    line = (
        msgspec.json.encode(
            {
                "record_id": record_id,
                "entity_type": entity_type,
                "reason": reason.value,
                "endpoint": endpoint,
                "http_status": http_status,
                "detail": _cap_detail(detail),
                "scope": scope,
            },
        )
        + b"\n"
    )
    seen = sink.add(reason, line, scope)

    if seen is None:
        _logger.warning(
            "Fetch failure for %s (%s) recorded after its activity returned; "
            "it is not counted",
            record_id,
            entity_type,
        )
    elif seen <= MAX_SKIPPED_RECORDS:
        _logger.warning(
            "Failed to fetch %s (%s): %s",
            record_id,
            entity_type,
            reason.value,
        )
    elif seen == MAX_SKIPPED_RECORDS + 1:
        _logger.warning(
            "More than %d fetch failures in this activity; further failures are "
            "counted but neither logged nor kept",
            MAX_SKIPPED_RECORDS,
        )


def _part_location() -> tuple[Path, str]:
    """The local file and part name for the current activity's failures.

    The local file is per attempt; the part name is per activity, so a retry's
    upload replaces an earlier attempt's part rather than adding to it.
    """
    from temporalio import activity  # noqa: PLC0415 — lazy: workflow sandbox

    if activity.in_activity():
        from application_sdk.execution._temporal.activity_utils import (  # noqa: PLC0415 — circular: execution imports app, which imports outputs
            run_temp_dir,
        )

        info = activity.info()
        name = activity_part_stem(info.activity_id)
        return (
            Path(run_temp_dir())
            / "fetch-failures"
            / f"{name}-attempt-{info.attempt}.ndjson",
            f"{name}.ndjson",
        )
    name = f"fetch-failures-{uuid.uuid4().hex}.ndjson"
    return Path(tempfile.gettempdir()) / name, name


def _write_lines(path: Path, lines: tuple[bytes, ...]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"".join(lines))


@dataclass
class _ScopedFirst:
    """``merge_run_log`` appender: a part's new scoped lines, then unscoped ones up to the cap.

    A part lists its scoped lines first (:meth:`FetchFailureSink.close`), so
    lines are parsed only until the first unscoped one; the rest are copied.
    Scoped lines sit outside the cap: one already merged (same prefix, types and
    reason) is counted in ``duplicates``, one past
    :data:`MAX_SCOPED_FETCH_FAILURES` distinct in ``dropped``. Returns the
    unscoped and scoped lines written, and every scoped line read (written,
    duplicate or dropped), which the ``continue_with`` check compares.
    """

    keys: set[tuple[object, ...]] = field(default_factory=set)
    duplicates: int = 0
    dropped: int = 0

    def __call__(self, part: Path, merged: Path, room: int) -> tuple[int, int, int]:
        unscoped = scoped = read = 0
        with part.open("rb") as src, merged.open("ab") as dst:
            for line in src:
                record = msgspec.json.decode(line)
                scope = record.get("scope")
                if scope is None:
                    if unscoped < room:
                        dst.write(line)
                        unscoped += 1
                    break
                read += 1
                types = tuple(sorted(scope["types"] or ()))
                key = (scope["prefix"], types, record["reason"])
                if key in self.keys:
                    self.duplicates += 1
                elif len(self.keys) >= MAX_SCOPED_FETCH_FAILURES:
                    self.dropped += 1
                else:
                    self.keys.add(key)
                    dst.write(line)
                    scoped += 1
            for line in src:
                if unscoped >= room:
                    break
                dst.write(line)
                unscoped += 1
        return unscoped, scoped, read


async def _write_incomplete_marker(
    run_prefix: str, scratch_dir: str, body: dict[str, object]
) -> None:
    """Upload ``{run prefix}/fetch-failures.incomplete.json`` holding *body*.

    Called by ``App.merge_fetch_failures`` before the merge (``pending``) and
    after it when the merged file does not hold every failure. Raises on a
    storage failure, so the task retries.
    """
    from application_sdk._runtime.offload import (  # noqa: PLC0415 — keep the workflow sandbox import set small
        run_in_thread,
    )
    from application_sdk.storage import (  # noqa: PLC0415 — lazy: heavy
        upload_file,
    )

    path = Path(scratch_dir) / FETCH_FAILURES_INCOMPLETE_FILE
    await run_in_thread(_write_lines, path, (msgspec.json.encode(body),))
    await upload_file(f"{run_prefix}/{FETCH_FAILURES_INCOMPLETE_FILE}", local_path=path)


async def _clear_incomplete_marker(run_prefix: str) -> None:
    """Delete the marker after a complete merge. Fails open.

    A marker left behind only makes a reader keep everything for the run, so a
    failed delete is logged rather than failing a task whose file is already
    uploaded.
    """
    from application_sdk.storage import delete  # noqa: PLC0415 — lazy: heavy

    try:
        await delete(f"{run_prefix}/{FETCH_FAILURES_INCOMPLETE_FILE}")
    # conformance: ignore[E004] fail-open by design: a leftover marker is the safe outcome (readers keep everything)
    except Exception:
        _logger.warning(
            "Failed to delete the fetch-failures incomplete marker; readers "
            "will treat this run's fetch failures as incomplete",
            exc_info=True,
        )


async def persist_activity_fetch_failures(sink: FetchFailureSink) -> None:
    """Close the activity's sink: add its metrics and upload its part. Fails open.

    Called by the output interceptor when the activity returns. The counts
    always land as metrics; a write or upload failure is logged and recorded
    as ``fetch-failures-unpersisted`` (the lines that part held).
    """
    snapshot = sink.close()
    if snapshot.seen == 0:
        return

    outputs = get_outputs()
    outputs.add_metric(Metric(name=FETCH_FAILURES_METRIC, value=snapshot.seen))
    for reason, count in snapshot.by_reason.items():
        outputs.add_metric(Metric(name=reason_metric_name(reason), value=count))

    for name, value in (
        (FETCH_FAILURES_SCOPED_TRUNCATED_METRIC, snapshot.scoped_truncated),
        (FETCH_FAILURES_SCOPED_DUPLICATES_METRIC, snapshot.scoped_duplicates),
    ):
        if value:
            outputs.add_metric(Metric(name=name, value=value))
    kept = len(snapshot.lines)
    try:
        from application_sdk._runtime.offload import (  # noqa: PLC0415 — keep the workflow sandbox import set small
            run_in_thread,
        )
        from application_sdk.execution._temporal.activity_utils import (  # noqa: PLC0415 — circular: execution imports app, which imports outputs
            build_output_path,
        )
        from application_sdk.storage import (  # noqa: PLC0415 — lazy: heavy
            upload_file,
        )

        path, part_name = _part_location()
        await run_in_thread(_write_lines, path, snapshot.lines)
        key = f"{build_output_path()}/{FETCH_FAILURES_PARTS_DIR}/{part_name}"
        await upload_file(key, local_path=path)
    # conformance: ignore[E004] fail-open by design (FND-5294): logged at ERROR and counted in fetch-failures-unpersisted
    except Exception:
        # conformance: ignore[L022] the persist failed and these failures are lost from the run's file; fail-open keeps the run going (FND-5294)
        _logger.error(
            "Failed to persist %d fetch failure(s); they are counted but "
            "missing from the run's fetch-failures file",
            kept,
            exc_info=True,
        )
        outputs.add_metric(Metric(name=FETCH_FAILURES_UNPERSISTED_METRIC, value=kept))
        if snapshot.scoped:
            outputs.add_metric(
                Metric(
                    name=FETCH_FAILURES_SCOPED_UNPERSISTED_METRIC,
                    value=snapshot.scoped,
                )
            )
    else:
        if snapshot.scoped:
            outputs.add_metric(
                Metric(
                    name=_FETCH_FAILURES_SCOPED_UPLOADED_METRIC, value=snapshot.scoped
                )
            )
