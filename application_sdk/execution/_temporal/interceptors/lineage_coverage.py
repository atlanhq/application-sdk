"""Open a lineage coverage recorder around each activity and save what it held.

The sizing interceptor's pattern (ADR-0024): app code reports from anywhere in
the activity through a context variable (``coverage.missing(...)``), and this
interceptor collects it when the activity ends. Registered only when
``APPLICATION_SDK_ENABLE_LINEAGE_COVERAGE`` is on.

It must never fail or change the activity it wraps. Opening the recorder cannot
raise. Saving runs after the activity has finished, is bounded by what the
attempt has left, and swallows every error, including a cancel that lands
after the activity's own outcome is known: the activity's result (or its real
error) is always what Temporal sees.

An activity that recorded nothing saves nothing, so an app that makes no
``coverage.*`` call pays one context-variable set and reset per activity.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import orjson
from temporalio import activity
from temporalio.worker import (
    ActivityInboundInterceptor,
    ExecuteActivityInput,
    Interceptor,
)

from application_sdk.observability.lineage import _collector
from application_sdk.observability.lineage._task import part_key
from application_sdk.observability.lineage.recorder import CoverageRecorder
from application_sdk.observability.logger_adaptor import get_logger

logger = get_logger(__name__)

#: Most time saving a part may take. Never more than the attempt has left.
SAVE_PART_TIMEOUT_SECONDS = 10.0
_DEADLINE_MARGIN_SECONDS = 1.0


def _utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _save_budget_seconds(info: Any, now: datetime) -> float:
    """Seconds the save may take: running past the attempt's deadline would
    let Temporal time out, and retry, work that already completed."""
    budget = SAVE_PART_TIMEOUT_SECONDS
    now = _utc(now)
    for started, limit in (
        (info.started_time, info.start_to_close_timeout),
        (info.scheduled_time, info.schedule_to_close_timeout),
    ):
        if limit is not None:
            left = (_utc(started) + limit - now).total_seconds()
            budget = min(budget, left - _DEADLINE_MARGIN_SECONDS)
    if info.heartbeat_timeout is not None:
        budget = min(budget, info.heartbeat_timeout.total_seconds() / 2)
    return budget


def _part_bytes(recorder: CoverageRecorder, info: Any) -> bytes:
    """The recorder file, plus when and where it was recorded."""
    payload = orjson.loads(recorder.dumps())
    payload["startedAt"] = _utc(info.started_time).isoformat()
    payload["activity"] = info.activity_type or ""
    payload["attempt"] = info.attempt
    return orjson.dumps(payload)


class _LineageCoverageActivityInboundInterceptor(ActivityInboundInterceptor):
    async def execute_activity(self, input: ExecuteActivityInput) -> Any:
        # Neither call can raise: the recorder is plain attributes and
        # open_recorder guards itself (a failure leaves coverage off).
        recorder = CoverageRecorder()
        opened = _collector.open_recorder(recorder)
        try:
            return await self.next.execute_activity(input)
        finally:
            _collector.close(opened)
            if opened is not None:
                await self._save_safely(recorder)

    async def _save_safely(self, recorder: CoverageRecorder) -> None:
        """Save the part. Never raises, including on cancel."""
        info = None
        try:
            if not recorder.has_records():
                return
            info = activity.info()
            budget = _save_budget_seconds(info, datetime.now(UTC))
            if budget <= 0:
                logger.warning(
                    "No time left before activity %s's deadline to save its "
                    "lineage coverage reasons; they are dropped",
                    info.activity_type,
                )
                return
            await asyncio.wait_for(self._save(recorder, info), timeout=budget)
        # conformance: ignore[E004] coverage after the activity finished; raising
        # would turn a completed activity into a retry.
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task is not None:
                task.uncancel()
            logger.warning(
                "Saving lineage coverage reasons was cancelled after the "
                "activity finished; they are dropped, the activity outcome kept",
                exc_info=True,
            )
        # conformance: ignore[E004] coverage after the activity finished; raising
        # would turn a completed activity into a retry.
        except Exception:
            logger.warning(
                "Saving lineage coverage reasons failed for activity %s; they "
                "are dropped, the activity outcome kept",
                getattr(info, "activity_type", ""),
                exc_info=True,
            )

    async def _save(self, recorder: CoverageRecorder, info: Any) -> None:
        from application_sdk.execution._temporal.activity_utils import (  # noqa: PLC0415 — cold path: only when something was recorded
            build_output_path,
        )

        # v3.58.1: ``upload_bytes`` arrives in 3.60; this is the same byte put.
        from application_sdk.storage import (  # noqa: PLC0415 — cold path: only when something was recorded
            upload_file_from_bytes,
        )

        key = part_key(build_output_path(), info.activity_id)
        await upload_file_from_bytes(key, _part_bytes(recorder, info))


class LineageCoverageInterceptor(Interceptor):
    """Collects what each activity's lineage code recorded. Opt-in, and not
    accepted via ``create_worker(interceptors=...)``."""

    def intercept_activity(
        self, next: ActivityInboundInterceptor
    ) -> ActivityInboundInterceptor:
        return _LineageCoverageActivityInboundInterceptor(next)
