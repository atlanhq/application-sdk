"""Lifecycle logging by the LogInterceptor.

The replay predicate injected into the workflow logger and the
self-describing lifecycle message bodies (CNCT-105).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from application_sdk.execution._temporal.interceptors.log import (
    _LogActivityInboundInterceptor,
    _LogWorkflowInboundInterceptor,
)
from application_sdk.observability.context import (
    ExecutionContext,
    _execution_ctx,
    _replay_predicate,
)
from application_sdk.observability.correlation import (
    _correlation_ctx,
)
from tests.unit._doubles import (
    ActivityInfo,
    ExecuteInput,
    WorkflowInfo,
)
from tests.unit.execution._temporal.interceptors._log_interceptor_support import (
    _NOW,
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
# TestReplayPredicateInjection
# ---------------------------------------------------------------------------


class TestReplayPredicateInjection:
    """The workflow log interceptor must inject the replay predicate into the
    replay_predicate ContextVar so the SDK logger can suppress workflow-body
    logs during replay without importing temporalio."""

    @pytest.fixture(autouse=True)
    def reset_replay_predicate(self):
        _replay_predicate.set(None)
        yield
        _replay_predicate.set(None)

    @pytest.fixture
    def interceptor(self, mock_next):
        return _LogWorkflowInboundInterceptor(mock_next)

    async def test_injects_predicate_on_live_execution(self, interceptor, mock_next):
        """On a live (non-replay) execution the predicate must be set to the
        ``workflow.unsafe.is_replaying_history_events`` callable."""
        with patch(
            "application_sdk.execution._temporal.interceptors.log.workflow"
        ) as mock_wf:
            mock_wf.unsafe.is_replaying.return_value = False
            mock_wf.unsafe.is_replaying_history_events = lambda: False
            mock_wf.info.return_value = WorkflowInfo()
            mock_wf.now.return_value = _NOW
            mock_wf.memo.return_value = {}
            await interceptor.execute_workflow(ExecuteInput())

        pred = _replay_predicate.get()
        assert pred is not None, "Replay predicate must be set after execute_workflow"
        assert callable(pred)

    async def test_injects_predicate_on_replay(self, interceptor, mock_next):
        """On replay the predicate must also be set (before the is_replaying()
        early-return gate) so the logger can check live state for workflow-tail
        log calls once replay finishes."""
        with patch(
            "application_sdk.execution._temporal.interceptors.log.workflow"
        ) as mock_wf:
            mock_wf.unsafe.is_replaying.return_value = True
            mock_wf.unsafe.is_replaying_history_events = lambda: True
            mock_wf.info.return_value = WorkflowInfo()
            mock_wf.now.return_value = _NOW
            mock_wf.memo.return_value = {}
            await interceptor.execute_workflow(ExecuteInput())

        pred = _replay_predicate.get()
        assert pred is not None, (
            "Replay predicate must be set even during replay so logger can "
            "check live state once the replay tail completes"
        )
        assert callable(pred)

    async def test_predicate_is_injected_before_replay_gate(
        self, interceptor, mock_next
    ):
        """set_replay_predicate must be called before is_replaying() is checked
        so the predicate is always present when user workflow code runs.

        Patches the module-level ``set_replay_predicate`` name in the
        interceptor module (not the ContextVar.set method, which is read-only)
        to track call order vs the ``is_replaying()`` gate.
        """
        injection_order: list[str] = []

        from application_sdk.observability.context import (
            set_replay_predicate as _orig_srp,
        )

        def _tracking_srp(pred: object) -> None:
            injection_order.append("predicate_set")
            _orig_srp(pred)  # type: ignore[arg-type]

        with (
            patch(
                "application_sdk.execution._temporal.interceptors.log.workflow"
            ) as mock_wf,
            patch(
                "application_sdk.execution._temporal.interceptors.log.set_replay_predicate",
                side_effect=_tracking_srp,
            ),
        ):
            mock_wf.unsafe.is_replaying.side_effect = lambda: (
                injection_order.append("is_replaying_checked") or True
            )
            mock_wf.unsafe.is_replaying_history_events = lambda: True
            mock_wf.info.return_value = WorkflowInfo()
            mock_wf.now.return_value = _NOW
            mock_wf.memo.return_value = {}
            await interceptor.execute_workflow(ExecuteInput())

        assert "predicate_set" in injection_order, (
            "set_replay_predicate was never called"
        )
        pred_idx = injection_order.index("predicate_set")
        gate_idx = injection_order.index("is_replaying_checked")
        assert pred_idx < gate_idx, (
            f"Predicate must be injected before is_replaying() gate; "
            f"got order {injection_order}"
        )


class TestLifecycleMessageBodies:
    """CNCT-105: lifecycle messages are self-describing.

    The event token stays the exact message PREFIX (compat contract for
    dashboards/alerts matching on it); the subject makes the line readable
    without the structured attributes (which many renderers drop).
    """

    @pytest.fixture
    def wf_next(self):
        n = AsyncMock()
        n.execute_workflow = AsyncMock(return_value="wf-result")
        return n

    @pytest.fixture
    def act_next(self):
        n = AsyncMock()
        n.execute_activity = AsyncMock(return_value="act-result")
        return n

    async def test_activity_started_message_names_the_activity(self, act_next):
        interceptor = _LogActivityInboundInterceptor(act_next)
        with patch(
            "application_sdk.execution._temporal.interceptors.log.activity"
        ) as mock_act:
            mock_act.info.return_value = ActivityInfo()
            with patch(
                "application_sdk.execution._temporal.interceptors.log.logger"
            ) as mock_logger:
                await interceptor.execute_activity(ExecuteInput())
        started = [
            c[0][0]
            for c in mock_logger.info.call_args_list
            if c[0][0].startswith("activity.started")
        ]
        assert started == ["activity.started TestActivity"]

    async def test_activity_ended_ok_message_has_type_and_duration(self, act_next):
        interceptor = _LogActivityInboundInterceptor(act_next)
        with patch(
            "application_sdk.execution._temporal.interceptors.log.activity"
        ) as mock_act:
            mock_act.info.return_value = ActivityInfo()
            with patch(
                "application_sdk.execution._temporal.interceptors.log.logger"
            ) as mock_logger:
                await interceptor.execute_activity(ExecuteInput())
        ended = [
            c[0][0]
            for c in mock_logger.info.call_args_list
            if c[0][0].startswith("activity.ended")
        ]
        assert len(ended) == 1
        assert ended[0].startswith("activity.ended TestActivity OK (")
        assert ended[0].endswith("ms)")

    async def test_activity_ended_error_message_carries_reason_and_frame(
        self, act_next
    ):
        act_next.execute_activity = AsyncMock(
            side_effect=ValueError("could not connect: timeout after 30s")
        )
        interceptor = _LogActivityInboundInterceptor(act_next)
        with patch(
            "application_sdk.execution._temporal.interceptors.log.activity"
        ) as mock_act:
            mock_act.info.return_value = ActivityInfo()
            with patch(
                "application_sdk.execution._temporal.interceptors.log.logger"
            ) as mock_logger:
                with pytest.raises(ValueError, match="could not connect"):
                    await interceptor.execute_activity(ExecuteInput())
        errors = [
            c[0][0]
            for c in mock_logger.error.call_args_list
            if c[0][0].startswith("activity.ended")
        ]
        assert len(errors) == 1
        msg = errors[0]
        # activity.ended TestActivity FAILED (ValueError): could not connect… — at file:line in fn
        assert msg.startswith("activity.ended TestActivity FAILED (ValueError):")
        assert "could not connect: timeout after 30s" in msg
        assert " — at " in msg and " in " in msg

    async def test_activity_ended_error_message_redacts_secrets(self, act_next):
        # A driver error quotes its connection string; Body is the most
        # searchable field, so neither the userinfo password nor the query
        # param may reach it.
        act_next.execute_activity = AsyncMock(
            side_effect=RuntimeError(
                "connect failed: postgres://u:pw@h/db?password=x timed out"
            )
        )
        interceptor = _LogActivityInboundInterceptor(act_next)
        with patch(
            "application_sdk.execution._temporal.interceptors.log.activity"
        ) as mock_act:
            mock_act.info.return_value = ActivityInfo()
            with patch(
                "application_sdk.execution._temporal.interceptors.log.logger"
            ) as mock_logger:
                with pytest.raises(RuntimeError):
                    await interceptor.execute_activity(ExecuteInput())
        (body,) = [
            c[0][0]
            for c in mock_logger.error.call_args_list
            if c[0][0].startswith("activity.ended")
        ]
        assert "***" in body
        assert "pw" not in body
        assert "password=x" not in body
        assert "postgres://" in body and "timed out" in body

    async def test_workflow_started_and_ended_messages_name_the_workflow(self, wf_next):
        interceptor = _LogWorkflowInboundInterceptor(wf_next)
        with patch(
            "application_sdk.execution._temporal.interceptors.log.workflow"
        ) as mock_wf:
            mock_wf.unsafe.is_replaying.return_value = False
            mock_wf.info.return_value = WorkflowInfo()
            mock_wf.now.return_value = _NOW
            mock_wf.memo.return_value = {}
            with patch(
                "application_sdk.execution._temporal.interceptors.log.logger"
            ) as mock_logger:
                await interceptor.execute_workflow(ExecuteInput())
        infos = [c[0][0] for c in mock_logger.info.call_args_list]
        assert "workflow.started TestWorkflow" in infos
        assert any(m.startswith("workflow.ended TestWorkflow OK (") for m in infos)

    async def test_failure_suffix_prefers_typed_failure_code(self):
        from application_sdk.execution._temporal.interceptors.log import _failure_suffix

        exc = ValueError("boom")
        suffix = _failure_suffix(exc, {"failure.code": "auth_error"})
        assert suffix.startswith("FAILED (auth_error): boom")

    async def test_failure_suffix_without_exception_reports_unknown(self):
        # The ended log is built in a `finally`, so a status of ERROR with no
        # captured exception is reachable; the body must still name a reason.
        from application_sdk.execution._temporal.interceptors.log import _failure_suffix

        assert _failure_suffix(None, {}) == "FAILED (unknown)"

    async def test_failure_suffix_truncates_long_message(self):
        # Full text still ships via exc_info -> exception.message; the body is
        # capped so one huge message cannot dominate the log line.
        from application_sdk.execution._temporal.interceptors.log import (
            _FAILURE_MSG_MAX_CHARS,
            _failure_suffix,
        )

        suffix = _failure_suffix(ValueError("x" * 500), {})
        assert "x" * _FAILURE_MSG_MAX_CHARS in suffix
        assert "x" * (_FAILURE_MSG_MAX_CHARS + 1) not in suffix

    async def test_failure_suffix_redacts_before_truncating(self):
        # Truncating first can cut a URL's ``@`` off the retained head while
        # keeping the password before it; without the ``@`` the userinfo regex
        # no longer matches, so the secret would ship verbatim.
        from application_sdk.execution._temporal.interceptors.log import (
            _FAILURE_MSG_MAX_CHARS,
            _failure_suffix,
        )

        head = "postgres://u:hunter2"
        pad = "x" * (_FAILURE_MSG_MAX_CHARS - len(head))
        suffix = _failure_suffix(ValueError(f"{pad}{head}@h/db"), {})
        assert "hunter2" not in suffix
        assert "postgres://***@" in suffix

    async def test_failure_suffix_omits_frame_when_traceback_missing(self):
        # An exception that never propagated (or whose traceback was cleared)
        # has no frame to name — degrade to code+message, not a crash.
        from application_sdk.execution._temporal.interceptors.log import _failure_suffix

        exc = ValueError("no frames here")
        exc.__traceback__ = None
        suffix = _failure_suffix(exc, {})
        assert suffix == "FAILED (ValueError): no frames here"
        assert " — at " not in suffix

    async def test_failure_suffix_survives_whitespace_only_message(self):
        # str(exc) is truthy but strips to empty, so splitlines() yields [] —
        # indexing that would raise IndexError, and the caller's best-effort
        # guard would swallow it and drop the entire ended log.
        from application_sdk.execution._temporal.interceptors.log import _failure_suffix

        suffix = _failure_suffix(ValueError("\n  \n"), {"failure.code": "blank"})
        assert suffix.startswith("FAILED (blank)")
        assert "FAILED (blank):" not in suffix  # no empty ": " tail
