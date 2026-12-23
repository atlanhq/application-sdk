"""Tests for generate_workflow_class: the generated Temporal workflow class.

Exercises the whole ``_run`` lifecycle end to end (input validation, context
setup and teardown, task dispatch, gate handling) without a Temporal worker.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any as _Any
from unittest import mock

import pytest
from temporalio.exceptions import FailureError as _FailureError

from application_sdk.app.base import (
    App,
    RetryableError,
)
from application_sdk.app.entrypoint import (
    EntryPointMetadata,
)
from application_sdk.contracts.base import Input, Output, PublishInputMixin
from application_sdk.execution._temporal.app_workflow import (
    _validate_workflow_input,
    generate_workflow_class,
)
from application_sdk.handler.contracts import PreflightGateMode
from tests.unit.app._base_support import (  # noqa: F401
    _BLDXInput,
    _BLDXOutput,
    _reset_app_base_state,
)


class _GateEligibleInput(Input, allow_unbounded_fields=True):
    """Declares the three CredentialResolvable fields top-level — gate-eligible."""

    extraction_method: str = ""
    credential_guid: str = ""
    agent_json: _Any = None


class _PubOut(PublishInputMixin, Output):
    pass


# =============================================================================
# generate_workflow_class — exercises the whole _run lifecycle end to end
# =============================================================================


class TestGenerateWorkflowClass:
    """Tests for generate_workflow_class."""

    def _make_ep(self, input_type: type, output_type: type) -> EntryPointMetadata:
        return EntryPointMetadata(
            name="run",
            input_type=input_type,
            output_type=output_type,
            method_name="run",
            implicit=True,
        )

    async def test_generate_workflow_returns_cached_class(self) -> None:
        # Build a real App via __init_subclass__ to keep types valid.
        class _CachedApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result=input.value)

        ep = self._make_ep(_BLDXInput, _BLDXOutput)
        with (
            mock.patch(
                "application_sdk.app.base.workflow.run", side_effect=lambda f: f
            ),
            mock.patch(
                "application_sdk.app.base.workflow.defn",
                side_effect=lambda **_: lambda c: c,
            ),
        ):
            wf_cls_a = generate_workflow_class(_CachedApp, ep)
            wf_cls_b = generate_workflow_class(_CachedApp, ep)
        assert wf_cls_a is wf_cls_b

    async def test_warns_at_boot_when_input_not_gate_eligible(self) -> None:
        # _BLDXInput is a bare Input — not credential-resolvable — so the gate
        # would silently skip at runtime. Boot must surface that once, loudly.
        class _NotResolvableApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="ok")

        ep = self._make_ep(_BLDXInput, _BLDXOutput)
        with (
            mock.patch(
                "application_sdk.app.base.workflow.run", side_effect=lambda f: f
            ),
            mock.patch(
                "application_sdk.app.base.workflow.defn",
                side_effect=lambda **_: lambda c: c,
            ),
            mock.patch(
                "application_sdk.execution._temporal.app_workflow._task_logger"
            ) as log,
        ):
            generate_workflow_class(_NotResolvableApp, ep)

        assert log.warning.called
        assert "Preflight gate will not run" in log.warning.call_args.args[0]

    async def test_no_boot_warn_when_input_gate_eligible(self) -> None:
        class _ResolvableApp(App):
            async def run(self, input: _GateEligibleInput) -> _BLDXOutput:
                return _BLDXOutput(result="ok")

        ep = self._make_ep(_GateEligibleInput, _BLDXOutput)
        with (
            mock.patch(
                "application_sdk.app.base.workflow.run", side_effect=lambda f: f
            ),
            mock.patch(
                "application_sdk.app.base.workflow.defn",
                side_effect=lambda **_: lambda c: c,
            ),
            mock.patch(
                "application_sdk.execution._temporal.app_workflow._task_logger"
            ) as log,
        ):
            generate_workflow_class(_ResolvableApp, ep)

        assert not log.warning.called

    async def test_run_happy_path_executes_entry_method(self) -> None:
        results: list[str] = []

        class HappyApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                results.append("ran:" + input.value)
                return _BLDXOutput(result="ok")

        ep = self._make_ep(_BLDXInput, _BLDXOutput)

        with (
            mock.patch(
                "application_sdk.app.base.workflow.run", side_effect=lambda f: f
            ),
            mock.patch(
                "application_sdk.app.base.workflow.defn",
                side_effect=lambda **_: lambda c: c,
            ),
        ):
            wf_cls = generate_workflow_class(HappyApp, ep)

        run_fn = wf_cls.run
        info_mock = mock.MagicMock(run_id="run-1", workflow_id="wf-1")

        with (
            self._patched_workflow_layer(info_mock),
            mock.patch.object(
                HappyApp, "on_complete", new_callable=mock.AsyncMock
            ) as on_complete,
            mock.patch(
                "application_sdk.observability.correlation.get_correlation_context",
                return_value=None,
            ),
        ):
            out = await run_fn(mock.MagicMock(), _BLDXInput(value="hi"))

        assert isinstance(out, _BLDXOutput)
        assert results == ["ran:hi"]
        on_complete.assert_awaited_once()

    async def test_run_restores_a_continue_with_carry(self) -> None:
        """Fetch failures carried across a hop reach the merge and the stamped count."""

        class CarryApp(App):
            async def run(self, input: _BLDXInput) -> _PubOut:
                return _PubOut()

        ep = self._make_ep(_BLDXInput, _PubOut)
        with (
            mock.patch(
                "application_sdk.app.base.workflow.run", side_effect=lambda f: f
            ),
            mock.patch(
                "application_sdk.app.base.workflow.defn",
                side_effect=lambda **_: lambda c: c,
            ),
        ):
            wf_cls = generate_workflow_class(CarryApp, ep)

        info_mock = mock.MagicMock(run_id="run-2", workflow_id="wf-1")
        carry = {"runs": ["run-1"], "metrics": {"fetch-failures": 3}, "lines": [3]}
        with (
            self._patched_workflow_layer(info_mock),
            mock.patch(
                "application_sdk.app.base.workflow.memo_value", return_value=carry
            ),
            mock.patch.object(CarryApp, "on_complete", new_callable=mock.AsyncMock),
            mock.patch(
                "application_sdk.execution._temporal.app_workflow._merge_fetch_failures"
            ) as merge,
            mock.patch(
                "application_sdk.observability.correlation.get_correlation_context",
                return_value=None,
            ),
        ):
            out = await wf_cls.run(mock.MagicMock(), _BLDXInput(value="hi"))

        assert merge.await_args.args[1].runs == ("run-1",)
        assert merge.await_args.args[1].lines == (3,)
        assert out.fetch_failure_count == 3

    async def test_run_raw_dict_payload_is_validated_into_typed_model(self) -> None:
        """A raw wire payload (dict) is validated into the typed contract before the
        entry method runs — the entry point still receives a typed model, so the
        permissive Any annotation is not a bypass of the typed contract."""
        seen: list[object] = []

        class DictApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                seen.append(input)
                return _BLDXOutput(result="ok")

        ep = self._make_ep(_BLDXInput, _BLDXOutput)
        with (
            mock.patch(
                "application_sdk.app.base.workflow.run", side_effect=lambda f: f
            ),
            mock.patch(
                "application_sdk.app.base.workflow.defn",
                side_effect=lambda **_: lambda c: c,
            ),
        ):
            wf_cls = generate_workflow_class(DictApp, ep)

        info_mock = mock.MagicMock(run_id="r", workflow_id="w")
        with (
            self._patched_workflow_layer(info_mock),
            mock.patch.object(DictApp, "on_complete", new_callable=mock.AsyncMock),
            mock.patch(
                "application_sdk.observability.correlation.get_correlation_context",
                return_value=None,
            ),
        ):
            # Pass a dict, as Temporal's data converter yields under the Any annotation.
            out = await wf_cls.run(mock.MagicMock(), {"value": "hi"})

        assert isinstance(out, _BLDXOutput)
        assert len(seen) == 1
        # Entry method received a fully typed, validated model — not the raw dict.
        assert isinstance(seen[0], _BLDXInput)
        assert seen[0].value == "hi"

    async def test_run_invalid_payload_fails_fast_non_retryable(self) -> None:
        """An invalid payload fails as a non-retryable workflow *execution* error
        (fast) rather than an unvalidated decode failure that Temporal would retry
        as a Workflow Task indefinitely."""
        ran: list[object] = []

        class StrictApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                ran.append(input)
                return _BLDXOutput(result="ok")

        ep = self._make_ep(_BLDXInput, _BLDXOutput)
        with (
            mock.patch(
                "application_sdk.app.base.workflow.run", side_effect=lambda f: f
            ),
            mock.patch(
                "application_sdk.app.base.workflow.defn",
                side_effect=lambda **_: lambda c: c,
            ),
        ):
            wf_cls = generate_workflow_class(StrictApp, ep)

        from application_sdk.execution.errors import ApplicationError

        info_mock = mock.MagicMock(run_id="r", workflow_id="w")
        with (
            self._patched_workflow_layer(info_mock),
            mock.patch.object(StrictApp, "on_complete", new_callable=mock.AsyncMock),
            mock.patch(
                "application_sdk.observability.correlation.get_correlation_context",
                return_value=None,
            ),
            pytest.raises(ApplicationError) as exc,
        ):
            # A bare string where an object is required — mirrors the observed
            # "Input should be an object [input_value='', input_type=str]" failure.
            await wf_cls.run(mock.MagicMock(), "not-an-object")

        # Direct attribute access (not getattr-with-default): a contract-drift
        # rename should surface as an AttributeError, not a silent None mismatch.
        assert exc.value.non_retryable is True
        assert exc.value.type == "InputValidationError"
        # The entry method never ran — we failed before any app code.
        assert ran == []

    def test_validate_workflow_input_returns_typed_instance_unchanged(self) -> None:
        """An already-typed instance is returned as the same object (fast-path),
        not re-validated into a copy. Guards against a future refactor silently
        dropping the ``isinstance`` early return."""
        instance = _BLDXInput(value="hi")
        result = _validate_workflow_input(instance, _BLDXInput)
        assert result is instance

    def _patched_workflow_layer(self, info_mock: mock.MagicMock):
        """Returns a contextlib.ExitStack wired with the patches every _run test needs."""
        import contextlib

        stack = contextlib.ExitStack()
        ipt = stack.enter_context(
            mock.patch(
                "application_sdk.app.base.workflow.unsafe.imports_passed_through"
            )
        )
        ipt.return_value.__enter__ = mock.MagicMock()
        ipt.return_value.__exit__ = mock.MagicMock(return_value=False)
        stack.enter_context(
            mock.patch("application_sdk.app.base.workflow.info", return_value=info_mock)
        )
        # No fetch failures carried in from a continue_with hop.
        stack.enter_context(
            mock.patch(
                "application_sdk.app.base.workflow.memo_value", return_value=None
            )
        )
        # Preflight gate (HYP-1883) runs at the head of _run; these tests target
        # the entry-method path, so disable the gate via the unpatched branch.
        stack.enter_context(
            mock.patch("application_sdk.app.base.workflow.patched", return_value=False)
        )
        # The generated _run and the gate glue it calls each log through
        # their own module's binding of _safe_log.
        stack.enter_context(
            mock.patch("application_sdk.execution._temporal.app_workflow._safe_log")
        )
        stack.enter_context(mock.patch("application_sdk.app.base._safe_log"))
        stack.enter_context(
            mock.patch(
                "application_sdk.execution._temporal.app_workflow._safe_now",
                return_value=datetime(2025, 1, 1, tzinfo=UTC),
            )
        )
        stack.enter_context(
            mock.patch(
                "application_sdk.execution._temporal.app_workflow._wrap_instance_tasks"
            )
        )
        return stack

    async def test_run_wraps_raw_exceptions_in_application_error(self) -> None:
        class BoomApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                raise ValueError("boom!")

        ep = self._make_ep(_BLDXInput, _BLDXOutput)
        with (
            mock.patch(
                "application_sdk.app.base.workflow.run", side_effect=lambda f: f
            ),
            mock.patch(
                "application_sdk.app.base.workflow.defn",
                side_effect=lambda **_: lambda c: c,
            ),
        ):
            wf_cls = generate_workflow_class(BoomApp, ep)

        from application_sdk.execution.errors import ApplicationError

        info_mock = mock.MagicMock(run_id="rid", workflow_id="wfid")
        with (
            self._patched_workflow_layer(info_mock),
            mock.patch.object(BoomApp, "on_complete", new_callable=mock.AsyncMock),
            mock.patch(
                "application_sdk.observability.correlation.get_correlation_context",
                return_value=None,
            ),
            pytest.raises(ApplicationError) as exc,
        ):
            await wf_cls.run(mock.MagicMock(), _BLDXInput())

        # FND-6125: the cause is the redacted mirror of the original, keeping
        # its class name as the wire type, never the original exception.
        assert isinstance(exc.value.__cause__, ApplicationError)
        assert exc.value.__cause__.type == "ValueError"
        assert getattr(exc.value, "non_retryable", None) is True

    async def _run_raising(self, err: Exception) -> BaseException:
        """Fail a generated workflow's ``run()`` with ``err``; return what ``_run`` raises."""
        from application_sdk.execution.errors import ApplicationError

        class _FailingApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                raise err

        ep = self._make_ep(_BLDXInput, _BLDXOutput)
        with (
            mock.patch(
                "application_sdk.app.base.workflow.run", side_effect=lambda f: f
            ),
            mock.patch(
                "application_sdk.app.base.workflow.defn",
                side_effect=lambda **_: lambda c: c,
            ),
        ):
            wf_cls = generate_workflow_class(_FailingApp, ep)

        info_mock = mock.MagicMock(run_id="rid", workflow_id="wfid")
        with (
            self._patched_workflow_layer(info_mock),
            mock.patch.object(_FailingApp, "on_complete", new_callable=mock.AsyncMock),
            mock.patch(
                "application_sdk.observability.correlation.get_correlation_context",
                return_value=None,
            ),
            pytest.raises(ApplicationError) as exc,
        ):
            await wf_cls.run(mock.MagicMock(), _BLDXInput())
        return exc.value

    @pytest.mark.parametrize("kind", ["app_error", "plain"])
    async def test_run_failure_is_redacted_and_capped_on_every_link(
        self, kind: str
    ) -> None:
        """FND-6125: a failure escaping ``run()`` reaches history redacted.

        The workflow-side translation used to build its ``ApplicationError``
        from ``str(e)`` verbatim and chain the original exception, so a DSN in
        an error escaping ``run()`` landed in workflow history and the
        Temporal UI in full, while the same error raised in a ``@task`` was
        redacted at the activity boundary.
        """
        from application_sdk.errors.leaves import InvalidInputError
        from application_sdk.execution.errors import ApplicationError

        dsn = "postgres://svc:hunter2@db/x?password=abc123"
        padding = "x" * 20_000
        driver_error = RuntimeError(f"driver could not connect to {dsn}")
        err: Exception
        if kind == "app_error":
            err = InvalidInputError(message=f"bad source {dsn} {padding}")
            wire_type = "InvalidInputError"
        else:
            err = ValueError(f"bad source {dsn} {padding}")
            wire_type = "ValueError"
        err.__cause__ = driver_error

        raised = await self._run_raising(err)

        assert isinstance(raised, ApplicationError)
        assert raised.type == wire_type
        assert raised.non_retryable is True
        links: list[BaseException] = []
        link: BaseException | None = raised
        while link is not None:
            links.append(link)
            link = link.__cause__
        # Non-vacuous: the driver error's link is there, as its mirror.
        assert [getattr(x, "type", None) for x in links][-1] == "RuntimeError"
        for link in links:
            assert isinstance(link, ApplicationError), link
            assert "hunter2" not in link.message
            assert "abc123" not in link.message
            assert len(link.message) < 4_000
        assert "chars elided]" in raised.message

    async def test_run_failure_whose_details_raise_keeps_its_own_type(self) -> None:
        """FND-6125: a broken ``to_failure_details()`` costs the details, not the run.

        Unguarded, the secondary error escaped the workflow as a non-Temporal
        exception, which fails the workflow task, and Temporal retries the task
        instead of failing the run.
        """
        from application_sdk.errors.leaves import InvalidInputError
        from application_sdk.execution.errors import ApplicationError

        class _BrokenDetailsError(InvalidInputError):
            def to_failure_details(self):  # type: ignore[no-untyped-def]
                raise TypeError("evidence is not serialisable")

        raised = await self._run_raising(_BrokenDetailsError(message="bad input"))

        assert isinstance(raised, ApplicationError)
        assert raised.type == "_BrokenDetailsError"
        assert raised.details == ()
        assert raised.non_retryable is True

    async def test_run_reuses_binding_from_wf_init(self) -> None:
        """When __init__ already bound the instance to the run, _run does not
        wrap the tasks again: it sets the resolved correlation id on the same
        context dict the task wrappers hold and on the instance's context."""
        seen: dict[str, str] = {}

        class CorrApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                seen["correlation_id"] = self.context.correlation_id
                return _BLDXOutput(result="ok")

        ep = self._make_ep(_BLDXInput, _BLDXOutput)
        with (
            mock.patch(
                "application_sdk.app.base.workflow.run", side_effect=lambda f: f
            ),
            mock.patch(
                "application_sdk.app.base.workflow.defn",
                side_effect=lambda **_: lambda c: c,
            ),
        ):
            wf_cls = generate_workflow_class(CorrApp, ep)

        context_data = {"run_id": "r", "workflow_id": "w", "correlation_id": "r"}
        wf_self = mock.MagicMock()
        wf_self._app_instance = CorrApp()
        wf_self._run_context_data = context_data
        info_mock = mock.MagicMock(run_id="r", workflow_id="w")
        with (
            self._patched_workflow_layer(info_mock),
            mock.patch(
                "application_sdk.observability.correlation.get_correlation_context",
                return_value=mock.MagicMock(correlation_id="corr"),
            ),
        ):
            from application_sdk.execution._temporal import app_workflow

            await wf_cls.run(wf_self, _BLDXInput())
            wrap_mock = app_workflow._wrap_instance_tasks
            wrap_mock.assert_not_called()

        assert context_data["correlation_id"] == "corr"
        assert seen["correlation_id"] == "corr"

    async def test_run_lets_failure_error_propagate_unchanged(self) -> None:
        from temporalio.exceptions import FailureError

        class _OrigFail(FailureError):
            pass

        class FailApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                raise _OrigFail("temporal-native")

        ep = self._make_ep(_BLDXInput, _BLDXOutput)
        with (
            mock.patch(
                "application_sdk.app.base.workflow.run", side_effect=lambda f: f
            ),
            mock.patch(
                "application_sdk.app.base.workflow.defn",
                side_effect=lambda **_: lambda c: c,
            ),
        ):
            wf_cls = generate_workflow_class(FailApp, ep)

        info_mock = mock.MagicMock(run_id="r", workflow_id="w")
        with (
            self._patched_workflow_layer(info_mock),
            mock.patch.object(FailApp, "on_complete", new_callable=mock.AsyncMock),
            mock.patch(
                "application_sdk.observability.correlation.get_correlation_context",
                return_value=None,
            ),
            pytest.raises(_OrigFail),
        ):
            await wf_cls.run(mock.MagicMock(), _BLDXInput())

    async def test_run_retryable_error_marked_retryable(self) -> None:
        class _Retry(RetryableError):
            pass

        class RApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                raise _Retry("transient")

        ep = self._make_ep(_BLDXInput, _BLDXOutput)
        with (
            mock.patch(
                "application_sdk.app.base.workflow.run", side_effect=lambda f: f
            ),
            mock.patch(
                "application_sdk.app.base.workflow.defn",
                side_effect=lambda **_: lambda c: c,
            ),
        ):
            wf_cls = generate_workflow_class(RApp, ep)

        from application_sdk.execution.errors import ApplicationError

        info_mock = mock.MagicMock(run_id="r", workflow_id="w")
        with (
            self._patched_workflow_layer(info_mock),
            mock.patch.object(RApp, "on_complete", new_callable=mock.AsyncMock),
            mock.patch(
                "application_sdk.observability.correlation.get_correlation_context",
                return_value=None,
            ),
            pytest.raises(ApplicationError) as exc,
        ):
            await wf_cls.run(mock.MagicMock(), _BLDXInput())

        assert getattr(exc.value, "non_retryable", None) is False

    async def test_run_swallows_on_complete_failure(self) -> None:
        class OCFail(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

            async def on_complete(self) -> None:
                raise RuntimeError("oc boom")

        ep = self._make_ep(_BLDXInput, _BLDXOutput)
        with (
            mock.patch(
                "application_sdk.app.base.workflow.run", side_effect=lambda f: f
            ),
            mock.patch(
                "application_sdk.app.base.workflow.defn",
                side_effect=lambda **_: lambda c: c,
            ),
        ):
            wf_cls = generate_workflow_class(OCFail, ep)

        info_mock = mock.MagicMock(run_id="r", workflow_id="w")
        with (
            self._patched_workflow_layer(info_mock),
            mock.patch(
                "application_sdk.observability.correlation.get_correlation_context",
                return_value=None,
            ),
        ):
            # Must complete without raising — on_complete failures are swallowed.
            out = await wf_cls.run(mock.MagicMock(), _BLDXInput())

        assert isinstance(out, _BLDXOutput)

    async def test_run_continues_when_correlation_import_fails(self) -> None:
        """Failure inside the inline get_correlation_context import path falls back to run_id."""

        class CCApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput(result="ok")

        ep = self._make_ep(_BLDXInput, _BLDXOutput)
        with (
            mock.patch(
                "application_sdk.app.base.workflow.run", side_effect=lambda f: f
            ),
            mock.patch(
                "application_sdk.app.base.workflow.defn",
                side_effect=lambda **_: lambda c: c,
            ),
        ):
            wf_cls = generate_workflow_class(CCApp, ep)

        info_mock = mock.MagicMock(run_id="rid-fallback", workflow_id="wid")
        with (
            self._patched_workflow_layer(info_mock),
            mock.patch.object(CCApp, "on_complete", new_callable=mock.AsyncMock),
            mock.patch(
                "application_sdk.observability.correlation.get_correlation_context",
                side_effect=RuntimeError("correlation lookup blew up"),
            ),
        ):
            out = await wf_cls.run(mock.MagicMock(), _BLDXInput())

        assert isinstance(out, _BLDXOutput)

    async def test_preflight_block_logs_warning_not_error(self) -> None:
        """A PreflightFailed gate block must log at warning (no stack), not error."""

        class BlockedApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

        ep = self._make_ep(_BLDXInput, _BLDXOutput)
        with (
            mock.patch(
                "application_sdk.app.base.workflow.run", side_effect=lambda f: f
            ),
            mock.patch(
                "application_sdk.app.base.workflow.defn",
                side_effect=lambda **_: lambda c: c,
            ),
        ):
            wf_cls = generate_workflow_class(BlockedApp, ep)

        from application_sdk.execution._temporal.preflight_gate import (
            PREFLIGHT_FAILED_ERROR_TYPE,
        )
        from application_sdk.execution.errors import ApplicationError

        info_mock = mock.MagicMock(run_id="r", workflow_id="w")
        safe_log_mock = mock.MagicMock()
        preflight_error = ApplicationError(
            "source unreachable",
            type=PREFLIGHT_FAILED_ERROR_TYPE,
            non_retryable=True,
        )
        with (
            self._patched_workflow_layer(info_mock),
            mock.patch(
                "application_sdk.execution._temporal.app_workflow._safe_log",
                safe_log_mock,
            ),
            mock.patch.object(BlockedApp, "on_complete", new_callable=mock.AsyncMock),
            mock.patch(
                "application_sdk.observability.correlation.get_correlation_context",
                return_value=None,
            ),
            mock.patch(
                "application_sdk.execution._temporal.app_workflow._run_preflight_gate",
                side_effect=preflight_error,
            ),
            pytest.raises(ApplicationError),
        ):
            await wf_cls.run(mock.MagicMock(), _BLDXInput())

        warning_calls = [
            c
            for c in safe_log_mock.call_args_list
            if c.args
            and c.args[0] == "warning"
            and "blocked by preflight" in str(c.args[1] if len(c.args) > 1 else "")
        ]
        assert warning_calls, (
            "_safe_log('warning', 'App blocked by preflight gate', ...) was not called"
        )
        for call in warning_calls:
            assert not call.kwargs.get("exc_info"), (
                "Preflight block must not include exc_info=True"
            )
            # The reason is the block's own line — not Temporal's rendering of
            # the wrapper, which prefixes the type or says "Activity task failed".
            assert call.kwargs.get("reason") == "source unreachable"
        # Also confirm no error-level call was made for the gate block
        error_calls = [
            c
            for c in safe_log_mock.call_args_list
            if c.args
            and c.args[0] == "error"
            and "blocked by preflight" in str(c.args[1] if len(c.args) > 1 else "")
        ]
        assert not error_calls, "Preflight block must not log at error level"

    def _counting_gate_app(self):
        """An app whose entry method counts its calls and declares gate ClassVars."""

        class GatedApp(App):
            preflight_gate_timeout_seconds = 42
            preflight_gate_max_attempts = 2
            preflight_gate_mode = "hard"
            calls = 0

            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                type(self).calls += 1
                return _BLDXOutput(result="extracted")

        ep = self._make_ep(_BLDXInput, _BLDXOutput)
        with (
            mock.patch(
                "application_sdk.app.base.workflow.run", side_effect=lambda f: f
            ),
            mock.patch(
                "application_sdk.app.base.workflow.defn",
                side_effect=lambda **_: lambda c: c,
            ),
        ):
            wf_cls = generate_workflow_class(GatedApp, ep)
        return GatedApp, wf_cls

    @pytest.mark.parametrize("wrapped", [False, True], ids=["bare", "activity_error"])
    async def test_preflight_block_never_reaches_the_entry_method(
        self, wrapped: bool
    ) -> None:
        """A gate block — bare or as an ActivityError's cause — stops the run
        before extraction: the entry method is never called."""
        from temporalio.exceptions import ActivityError

        from application_sdk.execution._temporal.preflight_gate import (
            PREFLIGHT_FAILED_ERROR_TYPE,
            is_preflight_block,
        )
        from application_sdk.execution.errors import ApplicationError

        GatedApp, wf_cls = self._counting_gate_app()
        block: BaseException = ApplicationError(
            "source unreachable", type=PREFLIGHT_FAILED_ERROR_TYPE, non_retryable=True
        )
        if wrapped:
            wrapper = ActivityError(
                "Activity task failed",
                scheduled_event_id=1,
                started_event_id=2,
                identity="worker",
                activity_type="gatedapp:preflight",
                activity_id="1",
                retry_state=None,
            )
            wrapper.__cause__ = block
            block = wrapper

        info_mock = mock.MagicMock(run_id="r", workflow_id="w")
        with (
            self._patched_workflow_layer(info_mock),
            mock.patch.object(GatedApp, "on_complete", new_callable=mock.AsyncMock),
            mock.patch(
                "application_sdk.observability.correlation.get_correlation_context",
                return_value=None,
            ),
            mock.patch(
                "application_sdk.execution._temporal.app_workflow._run_preflight_gate",
                side_effect=block,
            ),
            pytest.raises(ApplicationError) as excinfo,
        ):
            await wf_cls.run(mock.MagicMock(), _BLDXInput())

        if wrapped:
            # Lifted to the top level so the workflow-level RetryPolicy does not
            # re-run a blocked workflow; the wrapper stays on the chain.
            assert excinfo.value.non_retryable is True
            assert excinfo.value.type == PREFLIGHT_FAILED_ERROR_TYPE
            assert excinfo.value.__cause__ is block
            assert is_preflight_block(excinfo.value)
        else:
            assert excinfo.value is block, "the block must propagate unchanged"
        assert GatedApp.calls == 0

    @staticmethod
    def _activity_error(cause: BaseException) -> BaseException:
        from temporalio.exceptions import ActivityError

        wrapper = ActivityError(
            "Activity task failed",
            scheduled_event_id=1,
            started_event_id=2,
            identity="worker",
            activity_type="gatedapp:do_work",
            activity_id="1",
            retry_state=None,
        )
        wrapper.__cause__ = cause
        return wrapper

    async def _run_with_entry_failure(self, failure: BaseException) -> BaseException:
        GatedApp, wf_cls = self._counting_gate_app()
        info_mock = mock.MagicMock(run_id="r", workflow_id="w")
        with (
            self._patched_workflow_layer(info_mock),
            mock.patch.object(GatedApp, "on_complete", new_callable=mock.AsyncMock),
            mock.patch(
                "application_sdk.observability.correlation.get_correlation_context",
                return_value=None,
            ),
            mock.patch(
                "application_sdk.execution._temporal.app_workflow._run_preflight_gate",
                mock.AsyncMock(return_value=None),
            ),
            mock.patch.object(GatedApp, "run", side_effect=failure),
            pytest.raises(_FailureError) as excinfo,
        ):
            await wf_cls.run(mock.MagicMock(), _BLDXInput())
        return excinfo.value

    async def test_non_retryable_task_failure_is_lifted_to_a_non_retryable_workflow_failure(
        self,
    ) -> None:
        """A task's non-retryable failure ends the workflow non-retryably: Temporal
        reads ``non_retryable`` only on the top-level failure, so an unchanged
        ActivityError would let the workflow RetryPolicy re-run the run."""
        from application_sdk.execution.errors import ApplicationError

        details = {"category": "PRECONDITION", "code": "APP_NON_RETRYABLE"}
        cause = ApplicationError(
            "Deterministic failure",
            details,
            type="NonRetryableError",
            non_retryable=True,
        )
        wrapper = self._activity_error(cause)

        raised = await self._run_with_entry_failure(wrapper)

        assert isinstance(raised, ApplicationError)
        assert raised.non_retryable is True
        assert raised.type == "NonRetryableError"
        assert raised.message == "Deterministic failure"
        assert list(raised.details) == [details]
        assert raised.__cause__ is wrapper

    @pytest.mark.parametrize(
        ("error_type", "non_retryable"),
        [("ValueError", False), ("WorkerEvicted", True)],
        ids=["retryable_cause", "worker_evicted"],
    )
    async def test_other_activity_failures_propagate_unchanged(
        self, error_type: str, non_retryable: bool
    ) -> None:
        """A retryable cause (task retries exhausted) and an eviction that outlasted
        the re-dispatch loop stay ActivityErrors, so a workflow retry still applies."""
        from application_sdk.execution.errors import ApplicationError

        wrapper = self._activity_error(
            ApplicationError("boom", type=error_type, non_retryable=non_retryable)
        )

        raised = await self._run_with_entry_failure(wrapper)

        assert raised is wrapper

    async def test_a_proceeding_gate_runs_the_entry_method_exactly_once(
        self,
    ) -> None:
        """When the gate returns (READY, PARTIAL, soft would_block, fail-open),
        extraction runs once, and the gate is handed the app's declared
        budget, attempts, mode and warmup ceiling / probe timeout / posture
        (the SDK defaults here) — the same ClassVars the worker reads."""
        GatedApp, wf_cls = self._counting_gate_app()
        gate = mock.AsyncMock(return_value=None)

        info_mock = mock.MagicMock(run_id="r", workflow_id="w")
        with (
            self._patched_workflow_layer(info_mock),
            mock.patch.object(GatedApp, "on_complete", new_callable=mock.AsyncMock),
            mock.patch(
                "application_sdk.observability.correlation.get_correlation_context",
                return_value=None,
            ),
            mock.patch(
                "application_sdk.execution._temporal.app_workflow._run_preflight_gate",
                gate,
            ),
        ):
            out = await wf_cls.run(mock.MagicMock(), _BLDXInput())

        assert isinstance(out, _BLDXOutput) and out.result == "extracted"
        assert GatedApp.calls == 1
        gate.assert_awaited_once()
        assert gate.await_args.args[3:] == (
            42,
            2,
            "hard",
            600,
            10,
            PreflightGateMode.SOFT,
        )
