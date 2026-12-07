"""Unit tests for the LogInterceptor's activity inbound interceptor."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from temporalio.exceptions import ApplicationError

from application_sdk.errors.leaves import AuthError
from application_sdk.execution._temporal.interceptors.log import (
    _HEADER_APP_NAME,
    _LogActivityInboundInterceptor,
)
from application_sdk.observability.context import (
    ExecutionContext,
    _execution_ctx,
    _replay_predicate,
    get_execution_context,
)
from application_sdk.observability.correlation import (
    CorrelationContext,
    _correlation_ctx,
    get_correlation_context,
    set_correlation_context,
)
from tests.unit._doubles import (
    ActivityInfo,
    ExecuteInput,
)
from tests.unit.execution._temporal.interceptors._log_interceptor_support import (
    _encode_header,
)

# ---------------------------------------------------------------------------
# Reset ContextVars before/after every test
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def reset_context():
    _correlation_ctx.set(None)
    _execution_ctx.set(ExecutionContext())
    _replay_predicate.set(None)
    yield
    _correlation_ctx.set(None)
    _execution_ctx.set(ExecutionContext())
    _replay_predicate.set(None)


# ---------------------------------------------------------------------------
# TestLogActivityInboundInterceptor
# ---------------------------------------------------------------------------


class TestLogActivityInboundInterceptor:
    @pytest.fixture
    def interceptor(self, mock_next):
        return _LogActivityInboundInterceptor(mock_next)

    async def test_inherits_app_name_from_workflow_header(self, interceptor):
        # activity.Info exposes no app_name; the activity inherits the parent
        # workflow's via the x-app-name header so activity + @task logs stamp
        # the same per-entrypoint app_name (CNCT-93).
        headers = {_HEADER_APP_NAME: _encode_header("powerbi-crawler")}
        with patch(
            "application_sdk.execution._temporal.interceptors.log.activity"
        ) as mock_act:
            mock_act.info.return_value = ActivityInfo()
            await interceptor.execute_activity(ExecuteInput(headers=headers))
        assert get_execution_context().app_name == "powerbi-crawler"

    async def test_no_app_name_header_leaves_context_without_app_name(
        self, interceptor
    ):
        # Older apps propagate no x-app-name header → the activity's execution
        # context carries no app_name (the logger falls back to
        # ATLAN_APPLICATION_NAME), while correlation still resolves. Backward
        # compatible.
        payload = _encode_header("corr-1")
        with patch(
            "application_sdk.execution._temporal.interceptors.log.activity"
        ) as mock_act:
            mock_act.info.return_value = ActivityInfo()
            await interceptor.execute_activity(
                ExecuteInput(headers={"x-correlation-id": payload})
            )
        assert get_correlation_context().correlation_id == "corr-1"
        assert get_execution_context().app_name == ""

    async def test_app_name_header_decode_swallows_exception(self, interceptor):
        # A malformed x-app-name header payload must not blow up the activity;
        # the decode failure is swallowed and app_name stays "" (env fallback).
        with patch(
            "application_sdk.execution._temporal.interceptors.log.activity"
        ) as mock_act:
            mock_act.info.return_value = ActivityInfo()
            await interceptor.execute_activity(
                ExecuteInput(headers={_HEADER_APP_NAME: object()})
            )
        assert get_execution_context().app_name == ""

    async def test_task_code_reads_workflow_type_from_execution_context(
        self, mock_next
    ):
        # App task code reads the running workflow's type through the public
        # get_execution_context() seam, so it never needs `temporalio.activity`.
        # Captured inside the activity body: that is where @task code runs.
        seen: list[str] = []

        async def _body(_input):
            seen.append(get_execution_context().workflow_type)
            return "act-result"

        mock_next.execute_activity = AsyncMock(side_effect=_body)
        interceptor = _LogActivityInboundInterceptor(mock_next)
        with patch(
            "application_sdk.execution._temporal.interceptors.log.activity"
        ) as mock_act:
            mock_act.info.return_value = ActivityInfo(
                workflow_type="ExtractionWorkflow"
            )
            await interceptor.execute_activity(ExecuteInput())
        assert seen == ["ExtractionWorkflow"]

    async def test_emits_activity_started_log(self, interceptor):
        with patch(
            "application_sdk.execution._temporal.interceptors.log.activity"
        ) as mock_act:
            mock_act.info.return_value = ActivityInfo()
            with patch(
                "application_sdk.execution._temporal.interceptors.log.logger"
            ) as mock_logger:
                await interceptor.execute_activity(ExecuteInput())

        started_calls = [
            c
            for c in mock_logger.info.call_args_list
            if c[0][0].startswith("activity.started")
        ]
        assert len(started_calls) == 1
        kwargs = started_calls[0][1]
        assert kwargs["temporal.activity.type"] == "TestActivity"
        assert kwargs["temporal.workflow.id"] == "wf-id"
        assert "atlan.correlation_id" in kwargs

    async def test_emits_activity_ended_ok(self, interceptor):
        with patch(
            "application_sdk.execution._temporal.interceptors.log.activity"
        ) as mock_act:
            mock_act.info.return_value = ActivityInfo()
            with patch(
                "application_sdk.execution._temporal.interceptors.log.logger"
            ) as mock_logger:
                await interceptor.execute_activity(ExecuteInput())

        ended_calls = [
            c
            for c in mock_logger.info.call_args_list
            if c[0][0].startswith("activity.ended")
        ]
        assert len(ended_calls) == 1
        kwargs = ended_calls[0][1]
        assert kwargs["otel.status_code"] == "OK"
        assert kwargs["temporal.activity.duration_ms"] >= 0

    async def test_preflight_block_body_carries_the_reason(self, mock_next):
        mock_next.execute_activity = AsyncMock(
            side_effect=ApplicationError(
                "Preflight failed: The admin API (admin/workspaces/modified) returned 403.",
                type="PreflightFailed",
                non_retryable=True,
            )
        )
        interceptor = _LogActivityInboundInterceptor(mock_next)
        with patch(
            "application_sdk.execution._temporal.interceptors.log.activity"
        ) as mock_act:
            mock_act.info.return_value = ActivityInfo()
            with (
                patch(
                    "application_sdk.execution._temporal.interceptors.log.logger"
                ) as mock_logger,
                pytest.raises(ApplicationError),
            ):
                await interceptor.execute_activity(ExecuteInput())
        (ended,) = [
            c
            for c in mock_logger.warning.call_args_list
            if c.args and c.args[0].startswith("activity.ended")
        ]
        assert "BLOCKED (preflight gate)" in ended.args[0]
        assert "admin/workspaces/modified" in ended.args[0]

    async def test_emits_activity_ended_error(self, mock_next):
        mock_next.execute_activity = AsyncMock(
            side_effect=RuntimeError("activity fail")
        )
        interceptor = _LogActivityInboundInterceptor(mock_next)

        with patch(
            "application_sdk.execution._temporal.interceptors.log.activity"
        ) as mock_act:
            mock_act.info.return_value = ActivityInfo()
            with (
                patch(
                    "application_sdk.execution._temporal.interceptors.log.logger"
                ) as mock_logger,
                pytest.raises(RuntimeError, match="activity fail"),
            ):
                await interceptor.execute_activity(ExecuteInput())

        ended_calls = [
            c
            for c in mock_logger.error.call_args_list
            if c[0][0].startswith("activity.ended")
        ]
        assert len(ended_calls) == 1
        kwargs = ended_calls[0][1]
        assert kwargs["otel.status_code"] == "ERROR"
        assert kwargs["exc_info"] is True

    async def test_preflight_block_activity_ended_terse(self, mock_next):
        # A deliberate preflight-gate block is an expected, typed outcome —
        # activity.ended logs at WARNING with no stack (mirrors workflow.ended).
        mock_next.execute_activity = AsyncMock(
            side_effect=ApplicationError(
                "Preflight failed", type="PreflightFailed", non_retryable=True
            )
        )
        interceptor = _LogActivityInboundInterceptor(mock_next)
        with patch(
            "application_sdk.execution._temporal.interceptors.log.activity"
        ) as mock_act:
            mock_act.info.return_value = ActivityInfo()
            with (
                patch(
                    "application_sdk.execution._temporal.interceptors.log.logger"
                ) as mock_logger,
                pytest.raises(ApplicationError),
            ):
                await interceptor.execute_activity(ExecuteInput())
        warn = [
            c
            for c in mock_logger.warning.call_args_list
            if c[0][0].startswith("activity.ended")
        ]
        err = [
            c
            for c in mock_logger.error.call_args_list
            if c[0][0].startswith("activity.ended")
        ]
        assert warn, "preflight block should log activity.ended at warning"
        assert not err, "preflight block must not log activity.ended at error"
        assert "exc_info" not in warn[0][1]

    async def test_cause_wrapped_preflight_block_activity_ended_terse(self, mock_next):
        # Temporal may wrap the raised error; the marker sits on a cause.
        inner = ApplicationError(
            "Preflight failed", type="PreflightFailed", non_retryable=True
        )
        wrapper = RuntimeError("activity task failed")
        wrapper.__cause__ = inner
        mock_next.execute_activity = AsyncMock(side_effect=wrapper)
        interceptor = _LogActivityInboundInterceptor(mock_next)
        with patch(
            "application_sdk.execution._temporal.interceptors.log.activity"
        ) as mock_act:
            mock_act.info.return_value = ActivityInfo()
            with (
                patch(
                    "application_sdk.execution._temporal.interceptors.log.logger"
                ) as mock_logger,
                pytest.raises(RuntimeError),
            ):
                await interceptor.execute_activity(ExecuteInput())
        warn = [
            c
            for c in mock_logger.warning.call_args_list
            if c[0][0].startswith("activity.ended")
        ]
        err = [
            c
            for c in mock_logger.error.call_args_list
            if c[0][0].startswith("activity.ended")
        ]
        assert warn, (
            "cause-wrapped preflight block should log activity.ended at warning"
        )
        assert not err
        assert "exc_info" not in warn[0][1]

    async def test_activity_ended_flattens_failure_attrs_for_apperror(self, mock_next):
        mock_next.execute_activity = AsyncMock(
            side_effect=AuthError(message="bad creds")
        )
        interceptor = _LogActivityInboundInterceptor(mock_next)

        with patch(
            "application_sdk.execution._temporal.interceptors.log.activity"
        ) as mock_act:
            mock_act.info.return_value = ActivityInfo()
            with (
                patch(
                    "application_sdk.execution._temporal.interceptors.log.logger"
                ) as mock_logger,
                pytest.raises(AuthError),
            ):
                await interceptor.execute_activity(ExecuteInput())

        ended_calls = [
            c
            for c in mock_logger.error.call_args_list
            if c[0][0].startswith("activity.ended")
        ]
        kwargs = ended_calls[0][1]
        assert kwargs["failure.category"] == "AUTH"
        assert kwargs["failure.audience"] == "USER"
        assert kwargs["failure.code"] == "AUTH"

    async def test_reads_correlation_id_from_header(self, interceptor):
        payload = _encode_header("from-header")
        headers = {"x-correlation-id": payload}

        with patch(
            "application_sdk.execution._temporal.interceptors.log.activity"
        ) as mock_act:
            mock_act.info.return_value = ActivityInfo()
            await interceptor.execute_activity(ExecuteInput(headers=headers))

        ctx = get_correlation_context()
        assert ctx is not None
        assert ctx.correlation_id == "from-header"

    async def test_reads_correlation_id_from_legacy_header(self, interceptor):
        # A legacy-only ``correlation_id`` header still sets the activity's
        # correlation context.
        headers = {"correlation_id": _encode_header("from-legacy-header")}

        with patch(
            "application_sdk.execution._temporal.interceptors.log.activity"
        ) as mock_act:
            mock_act.info.return_value = ActivityInfo()
            await interceptor.execute_activity(ExecuteInput(headers=headers))

        ctx = get_correlation_context()
        assert ctx is not None
        assert ctx.correlation_id == "from-legacy-header"

    async def test_falls_back_to_context_var_when_no_header(self, interceptor):
        set_correlation_context(CorrelationContext(correlation_id="ctx-id"))

        with patch(
            "application_sdk.execution._temporal.interceptors.log.activity"
        ) as mock_act:
            mock_act.info.return_value = ActivityInfo()
            with patch(
                "application_sdk.execution._temporal.interceptors.log.logger"
            ) as mock_logger:
                await interceptor.execute_activity(ExecuteInput(headers={}))

        started_calls = [
            c
            for c in mock_logger.info.call_args_list
            if c[0][0].startswith("activity.started")
        ]
        assert len(started_calls) == 1
        assert started_calls[0][1]["atlan.correlation_id"] == "ctx-id"
