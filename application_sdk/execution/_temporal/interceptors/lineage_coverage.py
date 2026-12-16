"""Open a lineage coverage recorder around each activity and save what it held.

The sizing interceptor's pattern (ADR-0024): app code reports from anywhere in
the activity through a context variable (``coverage.missing(...)``), and this
interceptor collects it when the activity ends. Registered only when
``APPLICATION_SDK_ENABLE_LINEAGE_COVERAGE`` is on.

It must never fail or change the activity it wraps. Opening the recorder cannot
raise. Saving runs after the activity has finished, is bounded by what the
attempt has left, and swallows every error. A cancel that lands during the
save is consumed, so the activity's own outcome is what Temporal sees: its
result, its error, or its own cancel. The save after an error gets a short
budget, so that outcome is not held up.

Only an app that declares ``App.lineage_coverage`` gets a recorder: the
activity's type (``<app name>:<task>``) names the app. Any other activity on
the worker runs as if coverage were off, so its ``coverage.*`` calls do
nothing and it writes nothing. For an app with a spec, an activity that
recorded nothing saves nothing, except on a retry: that always saves, so an
empty part replaces whatever an earlier attempt of the same activity saved.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime

import orjson
from temporalio import activity
from temporalio.worker import (
    ActivityInboundInterceptor,
    ExecuteActivityInput,
    Interceptor,
)

from application_sdk import storage
from application_sdk.app.registry import AppRegistry
from application_sdk.execution._temporal import activity_utils
from application_sdk.observability.lineage import _collector
from application_sdk.observability.lineage._task import part_key
from application_sdk.observability.lineage.recorder import CoverageRecorder
from application_sdk.observability.logger_adaptor import get_logger

logger = get_logger(__name__)

#: Most time saving a part may take. Never more than the attempt has left.
SAVE_PART_TIMEOUT_SECONDS = 10.0
#: The same, after the activity raised: its error waits on the save, so keep
#: the wait short.
SAVE_PART_AFTER_ERROR_TIMEOUT_SECONDS = 1.0
_DEADLINE_MARGIN_SECONDS = 1.0


def _utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _save_budget_seconds(
    info: activity.Info, now: datetime, ceiling: float = SAVE_PART_TIMEOUT_SECONDS
) -> float:
    """Seconds the save may take, at most ``ceiling``: running past the
    attempt's deadline would let Temporal time out, and retry, work that
    already completed."""
    budget = ceiling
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


def _part_bytes(recorder: CoverageRecorder, info: activity.Info) -> bytes:
    """The recorder file, plus when and where it was recorded."""
    payload = orjson.loads(recorder.dumps())
    payload["startedAt"] = _utc(info.started_time).isoformat()
    payload["activity"] = info.activity_type or ""
    payload["attempt"] = info.attempt
    return orjson.dumps(payload)


def _declares_coverage(activity_type: str) -> bool:
    """Whether the app an activity type belongs to (``<app name>:<task>``)
    declares a lineage coverage spec. ``False`` for an SDK activity with no
    app prefix, an app this worker doesn't know, or any error. Never raises."""
    try:
        app_name, sep, _ = str(activity_type).partition(":")
        if not sep:
            return False
        app_cls = AppRegistry.get_instance().get(app_name).app_cls
        return app_cls.lineage_coverage is not None
    except Exception:  # noqa: BLE001 - unknown app: coverage stays off for it
        return False


class _LineageCoverageActivityInboundInterceptor(ActivityInboundInterceptor):
    async def execute_activity(self, input: ExecuteActivityInput) -> object:
        try:
            declared = _declares_coverage(activity.info().activity_type)
        except Exception:  # noqa: BLE001 - no activity context: coverage off
            declared = False
        if not declared:
            return await self.next.execute_activity(input)
        # Neither call can raise: the recorder is plain attributes and
        # open_recorder guards itself (a failure leaves coverage off).
        recorder = CoverageRecorder()
        opened = _collector.open_recorder(recorder)
        try:
            result = await self.next.execute_activity(input)
        except BaseException:
            _collector.close(opened)
            if opened is not None:
                await self._save_safely(recorder, keep_result=False)
            raise
        _collector.close(opened)
        if opened is not None:
            await self._save_safely(recorder, keep_result=True)
        return result

    async def _save_safely(
        self, recorder: CoverageRecorder, *, keep_result: bool
    ) -> None:
        """Save the part. Never raises. A cancel that lands here is consumed
        (``uncancel``), so the caller returns the activity's result or re-raises
        its own exception. ``keep_result``: the activity returned, so the save
        gets the full budget; after an error it gets one second."""
        info = None
        try:
            if not recorder.has_records():
                info = activity.info()
                if info.attempt <= 1:
                    return
            info = info or activity.info()
            budget = _save_budget_seconds(
                info,
                datetime.now(UTC),
                SAVE_PART_TIMEOUT_SECONDS
                if keep_result
                else SAVE_PART_AFTER_ERROR_TIMEOUT_SECONDS,
            )
            if budget <= 0:
                # A logger that raises must not fail the activity either.
                with contextlib.suppress(Exception):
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
            with contextlib.suppress(Exception):
                logger.warning(
                    "Saving lineage coverage reasons was cancelled after the "
                    "activity ended; they are dropped, the activity outcome kept",
                    exc_info=True,
                )
        # conformance: ignore[E004] coverage after the activity finished; raising
        # would turn a completed activity into a retry.
        except Exception:
            with contextlib.suppress(Exception):
                logger.warning(
                    "Saving lineage coverage reasons failed for activity %s; they "
                    "are dropped, the activity outcome kept",
                    getattr(info, "activity_type", ""),
                    exc_info=True,
                )

    async def _save(self, recorder: CoverageRecorder, info: activity.Info) -> None:

        key = part_key(activity_utils.build_output_path(), info.activity_id)
        await storage.upload_bytes(key, _part_bytes(recorder, info), compute_hash=False)


class LineageCoverageInterceptor(Interceptor):
    """Collects what each activity's lineage code recorded. Opt-in, and not
    accepted via ``create_worker(interceptors=...)``."""

    def intercept_activity(
        self, next: ActivityInboundInterceptor
    ) -> ActivityInboundInterceptor:
        return _LineageCoverageActivityInboundInterceptor(next)
