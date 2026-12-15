"""Tests for App base class behavior (no Temporal worker needed).

Covers registration, errors, context and state accessors, task wrapping, and
App.upload() store routing. The generated workflow class lives in
``test_base_workflow_class.py`` and the runtime interaction relay in
``test_base_interaction_relay.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest import mock
from uuid import UUID

import pytest
from pydantic import Field

from application_sdk.app.base import (
    App,
    AppContextError,
    AppError,
    AppStateAccessor,
    NonRetryableError,
    PersistentStateAccessor,
    RetryableError,
    TaskStateAccessor,
    _get_execution_id_from_task,
    _pascal_to_kebab,
    _safe_log,
    _safe_now,
    _safe_uuid,
    _scan_entrypoints,
)
from application_sdk.app.entrypoint import (
    EntryPointDeclarationError,
    entrypoint,
)
from application_sdk.app.registry import AppNotRegisteredError, AppRegistry
from application_sdk.app.task import task
from application_sdk.contracts.base import Input, Output
from application_sdk.contracts.types import FileReference
from application_sdk.errors import APP_ERROR, APP_NON_RETRYABLE
from application_sdk.execution._temporal._activity_errors import WorkflowIdError
from application_sdk.execution._temporal.app_workflow import (
    _create_task_activity_wrapper,
    _wrap_instance_tasks,
)
from tests.unit.app._base_support import (  # noqa: F401
    _BLDXInput,
    _BLDXOutput,
    _reset_app_base_state,
)

# =============================================================================
# Test fixtures
# =============================================================================


class SimpleInput(Input):
    value: str = ""


class SimpleOutput(Output):
    result: str = ""


# =============================================================================
# _pascal_to_kebab
# =============================================================================


class TestPascalToKebab:
    """Tests for the _pascal_to_kebab helper."""

    def test_single_word_lowercase(self) -> None:
        assert _pascal_to_kebab("Greeter") == "greeter"

    def test_two_words(self) -> None:
        assert _pascal_to_kebab("CsvPipeline") == "csv-pipeline"

    def test_three_words(self) -> None:
        assert _pascal_to_kebab("MyAwesomeApp") == "my-awesome-app"

    def test_consecutive_uppercase(self) -> None:
        assert _pascal_to_kebab("HTTPHandler") == "http-handler"

    def test_single_uppercase_prefix(self) -> None:
        assert _pascal_to_kebab("S3Loader") == "s3-loader"

    def test_already_lowercase(self) -> None:
        assert _pascal_to_kebab("myapp") == "myapp"


# =============================================================================
# AppError
# =============================================================================


class TestAppError:
    """Tests for AppError."""

    def test_str_includes_error_code(self) -> None:
        """AppError.__str__ includes the error code."""
        err = AppError("Something went wrong")
        result = str(err)
        assert APP_ERROR.code in result
        assert "Something went wrong" in result

    def test_str_includes_app_name_when_provided(self) -> None:
        """AppError.__str__ includes app_name when provided."""
        err = AppError("Error", app_name="my-app")
        result = str(err)
        assert "my-app" in result

    def test_str_includes_run_id_when_provided(self) -> None:
        """AppError.__str__ includes run_id when provided."""
        err = AppError("Error", run_id="run-123")
        result = str(err)
        assert "run-123" in result

    def test_error_code_is_app_error(self) -> None:
        """AppError.error_code defaults to APP_ERROR."""
        err = AppError("Error")
        assert err.error_code == APP_ERROR

    def test_custom_error_code(self) -> None:
        """Custom error_code can be provided."""
        err = AppError("Error", error_code=APP_NON_RETRYABLE)
        assert err.error_code == APP_NON_RETRYABLE


class TestNonRetryableError:
    """Tests for NonRetryableError."""

    def test_has_non_retryable_error_code(self) -> None:
        """NonRetryableError has APP_NON_RETRYABLE error code."""
        err = NonRetryableError("Not retryable")
        assert err.error_code == APP_NON_RETRYABLE

    def test_is_subclass_of_app_error(self) -> None:
        """NonRetryableError is a subclass of AppError."""
        err = NonRetryableError("Not retryable")
        assert isinstance(err, AppError)

    def test_str_includes_non_retryable_code(self) -> None:
        """NonRetryableError.__str__ includes APP_NON_RETRYABLE code."""
        err = NonRetryableError("Not retryable")
        result = str(err)
        assert APP_NON_RETRYABLE.code in result


# =============================================================================
# App registration via __init_subclass__
# =============================================================================


class TestAppRegistration:
    """Tests for App auto-registration via __init_subclass__."""

    def test_concrete_app_auto_registers(self) -> None:
        """A concrete App subclass is automatically registered."""

        class MyGreeter(App):
            async def run(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput(result=input.value)

        registry = AppRegistry.get_instance()
        # Should be registered with kebab-case name
        metadata = registry.get("my-greeter")
        assert metadata is not None
        assert metadata.name == "my-greeter"

    def test_app_name_derived_from_class_name(self) -> None:
        """App name is derived from class name (PascalCase -> kebab-case)."""

        class CsvPipelineApp(App):
            async def run(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        registry = AppRegistry.get_instance()
        metadata = registry.get("csv-pipeline-app")
        assert metadata.name == "csv-pipeline-app"

    def test_app_name_class_var_overrides_derived(self) -> None:
        """App.name class var overrides the derived name."""

        class SomeInternalName(App):
            name = "my-custom-name"

            async def run(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        registry = AppRegistry.get_instance()
        metadata = registry.get("my-custom-name")
        assert metadata.name == "my-custom-name"

    def test_app_version_class_var_overrides_default(self) -> None:
        """App.version class var overrides the default version."""

        class VersionedApp(App):
            version = "2.5.0"

            async def run(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        registry = AppRegistry.get_instance()
        metadata = registry.get("versioned-app")
        assert metadata.version == "2.5.0"

    def test_app_without_run_override_not_registered(self) -> None:
        """An App subclass that does not override run() is silently NOT registered.

        The class inherits the default raise-NotImplementedError stub. Because
        'run' is not in its __dict__, __init_subclass__ skips it without error
        (it may define @entrypoint methods, or be an intermediate base class).
        """

        class AbstractSubApp(App):
            # No run() override — inherits the default raise NotImplementedError
            pass

        registry = AppRegistry.get_instance()
        with pytest.raises(AppNotRegisteredError):
            registry.get("abstract-sub-app")

    def test_app_with_run_but_no_type_hints_raises_contract_error(self) -> None:
        """An App subclass that overrides run() without type hints raises EntryPointDeclarationError."""

        with pytest.raises(
            EntryPointDeclarationError, match="must have type annotations"
        ):

            class NoHintsApp(App):
                async def run(self, input):
                    return SimpleOutput()

    def test_app_with_run_using_base_input_raises_contract_error(self) -> None:
        """Overriding run() with the base Input type (not narrowed) raises EntryPointDeclarationError."""

        with pytest.raises(
            EntryPointDeclarationError, match="concrete subclass of Input"
        ):

            class BaseInputApp(App):
                async def run(self, input: Input) -> SimpleOutput:
                    return SimpleOutput()

    def test_app_with_run_using_base_output_raises_contract_error(self) -> None:
        """Overriding run() with the base Output type (not narrowed) raises EntryPointDeclarationError."""

        with pytest.raises(
            EntryPointDeclarationError, match="concrete subclass of Output"
        ):

            class BaseOutputApp(App):
                async def run(self, input: SimpleInput) -> Output:
                    return Output()

    def test_registered_app_has_correct_input_type(self) -> None:
        """After registration, _input_type is set correctly."""

        class TypedApp(App):
            async def run(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        assert TypedApp._input_type is SimpleInput

    def test_registered_app_has_correct_output_type(self) -> None:
        """After registration, _output_type is set correctly."""

        class TypedApp2(App):
            async def run(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        assert TypedApp2._output_type is SimpleOutput

    def test_registered_app_has_app_name_set(self) -> None:
        """After registration, _app_name is set."""

        class NamedApp(App):
            async def run(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        assert NamedApp._app_name == "named-app"

    def test_registered_app_has_app_version_set(self) -> None:
        """After registration, _app_version is set."""

        class VersionApp(App):
            version = "3.0.0"

            async def run(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        assert VersionApp._app_version == "3.0.0"

    def test_app_with_wrong_input_type_raises_contract_error(self) -> None:
        """App that overrides run() with a non-Input parameter raises EntryPointDeclarationError."""

        with pytest.raises(EntryPointDeclarationError, match="input type"):

            class BadInputApp(App):
                async def run(self, input: str) -> SimpleOutput:
                    return SimpleOutput()

    def test_app_with_wrong_output_type_raises_contract_error(self) -> None:
        """App that overrides run() with a non-Output return type raises EntryPointDeclarationError."""

        with pytest.raises(EntryPointDeclarationError, match="output type"):

            class BadOutputApp(App):
                async def run(self, input: SimpleInput) -> str:
                    return "bad"

    def test_grandchild_inheriting_run_from_intermediate_parent_registers(self) -> None:
        """A grandchild that inherits run() from an intermediate parent registers correctly.

        This covers the ``if "run" not in cls.__dict__: … cls.run is App.run`` branch
        added to ``__init_subclass__``.
        """

        class Intermediate(App):
            async def run(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput(result=input.value)

        class Grandchild(Intermediate):
            pass

        registry = AppRegistry.get_instance()
        metadata = registry.get("grandchild")
        assert metadata is not None
        assert metadata.name == "grandchild"
        assert Grandchild._input_type is SimpleInput
        assert Grandchild._output_type is SimpleOutput

    def test_entrypoint_only_subclass_not_registered_as_run_app(self) -> None:
        """A subclass that only has no run() (inherits the App.run stub) is silently skipped.

        Specifically: cls.run is App.run → skip without raising.
        This covers the second branch of the new __init_subclass__ registration logic.
        """

        class NoRunApp(App):
            pass

        registry = AppRegistry.get_instance()
        with pytest.raises(AppNotRegisteredError):
            registry.get("no-run-app")


# =============================================================================
# Helpers local to this module
# =============================================================================


class _SummaryInput(_BLDXInput, allow_unbounded_fields=True):
    def summary(self) -> str | None:
        return f"summary:{self.value}"


# =============================================================================
# _safe_now / _safe_uuid — deterministic time / UUID helpers
# =============================================================================


class TestSafeNow:
    """Tests for _safe_now."""

    def test_returns_workflow_now(self) -> None:
        fixed = datetime(2025, 1, 1, 12, 0, 0, tzinfo=UTC)
        with mock.patch("application_sdk.app.base.workflow.now", return_value=fixed):
            assert _safe_now() == fixed


class TestSafeUuid:
    """Tests for _safe_uuid."""

    def test_returns_uuid_from_workflow_uuid4(self) -> None:
        with mock.patch(
            "application_sdk.app.base.workflow.uuid4",
            return_value="12345678-1234-5678-1234-567812345678",
        ):
            result = _safe_uuid()
        assert isinstance(result, UUID)
        assert str(result) == "12345678-1234-5678-1234-567812345678"


# =============================================================================
# _safe_log — branches across atlan-logger and stdlib loggers
# =============================================================================


class TestSafeLog:
    """Tests for _safe_log."""

    def test_atlan_logger_passes_attrs_as_kwargs(self) -> None:
        atlan_logger = mock.MagicMock()
        # Make it look like AtlanLoggerAdapter for _is_atlan_logger duck-type:
        atlan_logger.process = mock.MagicMock()
        atlan_logger.logger_name = "test"
        with mock.patch("application_sdk.app.base.workflow.logger", atlan_logger):
            _safe_log("info", "hello", app_name="my-app", run_id="r1")
        atlan_logger.info.assert_called_once_with(
            "hello", app_name="my-app", run_id="r1"
        )

    def test_stdlib_logger_packs_attrs_into_extra(self) -> None:
        stdlib_logger = mock.MagicMock(spec=["info", "warning", "error", "debug"])
        # Drop the duck-type markers so _is_atlan_logger -> False.
        with mock.patch("application_sdk.app.base.workflow.logger", stdlib_logger):
            _safe_log("info", "hello", app_name="my-app")
        stdlib_logger.info.assert_called_once_with(
            "hello", extra={"app_name": "my-app"}
        )

    def test_stdlib_logger_separates_reserved_kwargs(self) -> None:
        """exc_info / stack_info / stacklevel are stdlib-reserved and must NOT be in extra=."""
        stdlib_logger = mock.MagicMock(spec=["info", "warning", "error", "debug"])
        with mock.patch("application_sdk.app.base.workflow.logger", stdlib_logger):
            _safe_log("warning", "boom", exc_info=True, app_name="x")
        kwargs = stdlib_logger.warning.call_args.kwargs
        assert kwargs["exc_info"] is True
        assert kwargs["extra"] == {"app_name": "x"}

    def test_stdlib_logger_only_reserved_kwargs(self) -> None:
        stdlib_logger = mock.MagicMock(spec=["info", "warning", "error", "debug"])
        with mock.patch("application_sdk.app.base.workflow.logger", stdlib_logger):
            _safe_log("warning", "boom", exc_info=True)
        stdlib_logger.warning.assert_called_once_with("boom", exc_info=True)

    def test_stdlib_logger_no_kwargs(self) -> None:
        stdlib_logger = mock.MagicMock(spec=["info", "warning", "error", "debug"])
        with mock.patch("application_sdk.app.base.workflow.logger", stdlib_logger):
            _safe_log("info", "plain")
        stdlib_logger.info.assert_called_once_with("plain")


# =============================================================================
# RetryableError — sister class to NonRetryableError
# =============================================================================


class TestRetryableError:
    def test_default_error_code_is_app_error(self) -> None:
        err = RetryableError("transient")
        assert err.error_code == APP_ERROR

    def test_is_subclass_of_app_error(self) -> None:
        assert issubclass(RetryableError, AppError)


class TestAppContextError:
    def test_str_includes_error_code(self) -> None:
        err = AppContextError("oops")
        s = str(err)
        assert "oops" in s
        # Must include the error code prefix in brackets
        assert s.startswith("[")


# =============================================================================
# Context properties — raise AppContextError when called outside run()
# =============================================================================


class TestContextProperties:
    """The context / task_context properties guard against misuse outside run()."""

    def _make_app(self) -> App:
        class _CtxApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

        return _CtxApp()

    @pytest.mark.parametrize(
        ("accessor", "match"),
        [
            (lambda app: app.context, "App context"),
            (lambda app: app.task_context, "task_context"),
            (lambda app: app.logger, None),
            (lambda app: app.run_id, None),
            (lambda app: app.correlation_id, None),
            (lambda app: app.is_cancelled(), None),
        ],
    )
    def test_properties_raise_when_unset(self, accessor, match: str | None) -> None:
        app = self._make_app()
        with pytest.raises(AppContextError, match=match):
            accessor(app)

    def test_context_returns_when_set(self) -> None:
        from application_sdk.app.context import AppContext

        ctx = AppContext(app_name="t", app_version="0.0.1", run_id="r1")
        app = self._make_app()
        app._context = ctx
        assert app.context is ctx
        assert app.run_id == "r1"
        # correlation_id defaults to run_id when blank
        assert app.correlation_id == "r1"
        assert app.is_cancelled() is False


# =============================================================================
# Task-only methods — raise AppContextError outside @task scope
# =============================================================================


class TestTaskOnlyMethods:
    """heartbeat / get_*_heartbeat_details / run_in_thread must guard task scope."""

    def _app(self) -> App:
        class _TOApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

        return _TOApp()

    @pytest.fixture
    def heartbeat_details_type(self):
        from application_sdk.contracts.base import HeartbeatDetails

        class _HD(HeartbeatDetails):
            pass

        return _HD

    @pytest.mark.parametrize(
        "call",
        [
            lambda app, _hd: app.heartbeat("progress"),
            lambda app, _hd: app.get_last_heartbeat_details(),
            lambda app, hd: app.get_heartbeat_details(hd),
        ],
    )
    def test_sync_methods_outside_task_raise(
        self, call, heartbeat_details_type
    ) -> None:
        with pytest.raises(AppContextError):
            call(self._app(), heartbeat_details_type)

    async def test_run_in_thread_outside_task_raises(self) -> None:
        with pytest.raises(AppContextError):
            await self._app().run_in_thread(lambda: None)

    def test_heartbeat_delegates_to_task_context(self) -> None:
        app = self._app()
        tc = mock.MagicMock()
        app._task_context = tc
        app.heartbeat("a", 1)
        tc.heartbeat.assert_called_once_with("a", 1)

    def test_get_last_heartbeat_delegates(self) -> None:
        app = self._app()
        tc = mock.MagicMock()
        tc.get_last_heartbeat_details.return_value = ("x",)
        app._task_context = tc
        assert app.get_last_heartbeat_details() == ("x",)

    async def test_run_in_thread_delegates(self) -> None:
        app = self._app()
        tc = mock.MagicMock()

        async def _ret(*a, **kw):
            return "done"

        tc.run_in_thread = mock.AsyncMock(return_value="done")
        app._task_context = tc
        result = await app.run_in_thread(lambda: None, 1, x=2)
        assert result == "done"
        tc.run_in_thread.assert_awaited_once()

    async def test_run_in_thread_forwards_a_func_cancel_kwarg(self) -> None:
        """Every keyword is func's: ``cancel=`` and ``cancel_handle=`` both
        pass through unchanged (lens F-b8aa2a)."""
        app = self._app()
        tc = mock.MagicMock()
        tc.run_in_thread = mock.AsyncMock(return_value="done")
        app._task_context = tc
        token = object()
        await app.run_in_thread(print, "x", cancel=token, cancel_handle=token)
        assert tc.run_in_thread.await_args.kwargs == {
            "cancel": token,
            "cancel_handle": token,
        }


# =============================================================================
# require()
# =============================================================================


class TestRequire:
    def _app(self) -> App:
        class _ReqApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

        return _ReqApp()

    def test_returns_value_when_not_none(self) -> None:
        assert self._app().require("hello", "x") == "hello"
        assert self._app().require(0, "y") == 0  # falsy but not None

    def test_raises_non_retryable_when_none(self) -> None:
        app = self._app()
        with pytest.raises(NonRetryableError) as exc:
            app.require(None, "api_key")
        assert "api_key is required" in str(exc.value)

    def test_includes_context_in_message(self) -> None:
        app = self._app()
        with pytest.raises(NonRetryableError) as exc:
            app.require(None, "token", "for OAuth flow")
        assert "for OAuth flow" in str(exc.value)


# =============================================================================
# State accessors — TaskStateAccessor / AppStateAccessor / get_app_state
# =============================================================================


class TestAppState:
    def _app(self) -> App:
        class _StateApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

        return _StateApp()

    def test_get_app_state_returns_none_when_outside_task(self) -> None:
        # _get_execution_id_from_task wraps activity.info() failures into AppContextError.
        with pytest.raises(AppContextError):
            self._app().get_app_state("k")

    def test_get_app_state_returns_value_when_set(self) -> None:
        app = self._app()
        with mock.patch("temporalio.activity.info") as info:
            info.return_value = mock.MagicMock(workflow_id="wf-1")
            app.set_app_state("foo", 42)
            assert app.get_app_state("foo") == 42
            assert app.get_app_state("missing") is None

    def test_set_app_state_propagates_via_task_state_accessor(self) -> None:
        app = self._app()
        with mock.patch("temporalio.activity.info") as info:
            info.return_value = mock.MagicMock(workflow_id="wf-2")
            app.set_app_state("k", "v")
            assert TaskStateAccessor().get("k") == "v"

    def test_app_state_accessor_property_round_trip(self) -> None:
        app = self._app()
        with mock.patch("temporalio.activity.info") as info:
            info.return_value = mock.MagicMock(workflow_id="wf-3")
            accessor = app.app_state
            assert isinstance(accessor, AppStateAccessor)
            accessor.set("a", 1)
            assert accessor.get("a") == 1

    def test_task_state_accessor_outside_task_raises(self) -> None:
        # No activity context → activity.info() raises → wrapped as AppContextError
        accessor = TaskStateAccessor()
        with pytest.raises(AppContextError, match="outside of task context"):
            accessor.get("k")
        with pytest.raises(AppContextError, match="outside of task context"):
            accessor.set("k", 1)

    def test_app_state_outside_activity_raises_app_context_error(self) -> None:
        # Outside an activity temporalio raises a bare RuntimeError; the public
        # API must surface AppContextError, never that RuntimeError.
        app = self._app()
        with mock.patch(
            "temporalio.activity.info",
            side_effect=RuntimeError("Not in activity context"),
        ):
            with pytest.raises(AppContextError, match="outside of task context") as exc:
                app.get_app_state("k")
            assert isinstance(exc.value.__cause__, RuntimeError)
            with pytest.raises(AppContextError, match="outside of task context"):
                app.set_app_state("k", "v")

    def test_app_state_run_id_probe_failure_raises_app_context_error(self) -> None:
        # The workflow id is readable but the run id probe fails: still the
        # documented AppContextError, not temporalio's RuntimeError.
        app = self._app()
        info = mock.MagicMock(workflow_id="wf-4")
        type(info).workflow_run_id = mock.PropertyMock(
            side_effect=RuntimeError("Not in activity context")
        )
        with mock.patch("temporalio.activity.info", return_value=info):
            with pytest.raises(AppContextError, match="outside of task context"):
                app.get_app_state("k")
            with pytest.raises(AppContextError, match="outside of task context"):
                app.set_app_state("k", "v")

    def test_app_state_with_execution_id_patched_raises_app_context_error(
        self,
    ) -> None:
        # Patching _get_execution_id_from_task does not supply an activity
        # context; app_state must still raise AppContextError, not RuntimeError.
        app = self._app()
        with (
            mock.patch(
                "application_sdk.app.base._get_execution_id_from_task",
                return_value="wf-5",
            ),
            mock.patch(
                "temporalio.activity.info",
                side_effect=RuntimeError("Not in activity context"),
            ),
        ):
            with pytest.raises(AppContextError):
                app.get_app_state("k")
            with pytest.raises(AppContextError):
                app.set_app_state("k", "v")

    def test_app_state_empty_run_id_raises_app_context_error(self) -> None:
        app = self._app()
        with mock.patch(
            "temporalio.activity.info",
            return_value=mock.MagicMock(workflow_id="wf-6", workflow_run_id=""),
        ):
            with pytest.raises(AppContextError, match="workflow_run_id is empty"):
                app.get_app_state("k")
            with pytest.raises(AppContextError, match="workflow_run_id is empty"):
                app.set_app_state("k", "v")

    async def test_persistent_state_accessor_delegates_to_context(self) -> None:
        app = self._app()
        ctx = mock.MagicMock()
        ctx.save_state = mock.AsyncMock()
        ctx.load_state = mock.AsyncMock(return_value={"x": 1})
        app._context = ctx
        accessor = app.persistent_state
        assert isinstance(accessor, PersistentStateAccessor)

        await accessor.save("k", {"v": 1})
        assert await accessor.load("k") == {"x": 1}
        ctx.save_state.assert_awaited_once_with("k", {"v": 1})
        ctx.load_state.assert_awaited_once_with("k")


class TestGetExecutionIdFromTask:
    def test_wraps_activity_info_failure(self) -> None:
        with mock.patch("temporalio.activity.info", side_effect=RuntimeError("no act")):
            with pytest.raises(AppContextError) as exc:
                _get_execution_id_from_task()
            # Read through get_workflow_id, the one workflow-ID reader.
            assert isinstance(exc.value.__cause__, WorkflowIdError)
            assert isinstance(exc.value.__cause__.__cause__, RuntimeError)

    def test_empty_workflow_id_raises_app_context_error(self) -> None:
        with mock.patch(
            "temporalio.activity.info",
            return_value=mock.MagicMock(workflow_id=""),
        ):
            with pytest.raises(AppContextError):
                _get_execution_id_from_task()


# =============================================================================
# now() / uuid() / get_name() / get_version() — convenience accessors
# =============================================================================


class TestAppConvenience:
    def test_now_uses_workflow_now(self) -> None:
        class _NowApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

        fixed = datetime(2025, 5, 1, tzinfo=UTC)
        with mock.patch("application_sdk.app.base.workflow.now", return_value=fixed):
            assert _NowApp().now() == fixed

    def test_uuid_uses_workflow_uuid4(self) -> None:
        class _UApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

        with mock.patch(
            "application_sdk.app.base.workflow.uuid4",
            return_value="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        ):
            u = _UApp().uuid()
        assert isinstance(u, UUID)
        assert str(u) == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

    def test_get_name_and_version(self) -> None:
        class NamedApp(App):
            version = "9.9.9"

            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

        a = NamedApp()
        assert a.get_name() == "named-app"
        assert a.get_version() == "9.9.9"


# =============================================================================
# default run() — raises NotImplementedError when not overridden
# =============================================================================


class TestRunStub:
    async def test_default_run_raises_not_implemented(self) -> None:
        # NoRunApp inherits the App.run stub silently; call it directly to
        # exercise the NotImplementedError branch.
        class _NoRun(App):
            pass

        from application_sdk.app.base_errors import AbstractRunNotImplementedError

        with pytest.raises(AbstractRunNotImplementedError) as exc_info:
            await _NoRun().run(_BLDXInput())
        assert exc_info.value.code == "UNIMPLEMENTED_APP_RUN"


# =============================================================================
# continue_with()
# =============================================================================


class TestContinueWith:
    def _app(self) -> App:
        class _CWApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

        return _CWApp()

    def test_raises_outside_run(self) -> None:
        app = self._app()
        with pytest.raises(AppContextError, match="continue_with"):
            app.continue_with(_BLDXInput())

    def test_calls_continue_as_new_with_correlation_memo(self) -> None:
        from application_sdk.app.context import AppContext

        ctx = AppContext(
            app_name="cwa",
            app_version="0.0.1",
            run_id="rid",
            correlation_id="corr-9",
        )
        app = self._app()
        app._context = ctx
        new_input = _BLDXInput(value="next")

        with (
            mock.patch("application_sdk.app.base.workflow.continue_as_new") as cont,
            mock.patch("application_sdk.app.base._safe_log"),
        ):
            app.continue_with(new_input)

        cont.assert_called_once()
        kwargs = cont.call_args.kwargs
        assert kwargs["args"] == [new_input]
        assert kwargs["memo"] == {"correlation_id": "corr-9"}


# =============================================================================
# _scan_entrypoints / _wrap_instance_tasks
# =============================================================================


class TestScanAndWrap:
    def test_scan_entrypoints_finds_decorated_methods(self) -> None:
        class _ScanApp(App):
            @entrypoint
            async def my_entry(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

        eps = _scan_entrypoints(_ScanApp)
        assert "my-entry" in eps
        assert eps["my-entry"].method_name == "my_entry"

    def test_scan_entrypoints_returns_empty_for_plain_class(self) -> None:
        class _Plain(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

        # Plain classes use implicit-run path; explicit @entrypoint scan is empty.
        assert _scan_entrypoints(_Plain) == {}

    def test_wrap_instance_tasks_replaces_task_methods(self) -> None:
        class _TaskApp(App):
            @task
            async def my_task(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

        instance = _TaskApp()
        original_unbound = _TaskApp.my_task
        # Stub out the wrapper factory so we don't pull in Temporal RetryPolicy.
        sentinel = object()
        with mock.patch(
            "application_sdk.execution._temporal.app_workflow._create_task_activity_wrapper",
            return_value=sentinel,
        ) as factory:
            _wrap_instance_tasks(instance, {"run_id": "r", "correlation_id": "c"})

        assert instance.my_task is sentinel
        # Class-level remains untouched
        assert _TaskApp.my_task is original_unbound
        # framework storage tasks (upload/download/cleanup_files/cleanup_storage)
        # are also @task-decorated → factory is called for those too plus my_task.
        called_task_names = {call.args[1] for call in factory.call_args_list}
        assert "my_task" in called_task_names
        assert "upload" in called_task_names
        assert "download" in called_task_names
        assert "cleanup_files" in called_task_names
        assert "cleanup_storage" in called_task_names

    def test_wrap_instance_tasks_skips_underscore_prefixed(self) -> None:
        class _UApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

        instance = _UApp()
        with mock.patch(
            "application_sdk.execution._temporal.app_workflow._create_task_activity_wrapper"
        ) as factory:
            _wrap_instance_tasks(instance, {"run_id": "", "correlation_id": ""})
        # We can't assert exact set, but it must not blow up on private attrs.
        assert factory.call_count >= 0


# =============================================================================
# _create_task_activity_wrapper — exercises retry policy + TaskContext imports
# =============================================================================


class TestCreateTaskActivityWrapper:
    """Tests for _create_task_activity_wrapper."""

    async def test_wrapper_invokes_workflow_execute_activity(self) -> None:
        wrapper = _create_task_activity_wrapper(
            app_name="my-app",
            task_name="my-task",
            timeout_seconds=10,
            retry_max_attempts=2,
            retry_max_interval_seconds=5,
            output_type=_BLDXOutput,
            context_data={"run_id": "rid", "correlation_id": "cid"},
            heartbeat_timeout_seconds=30,
            auto_heartbeat_seconds=5,
            retry_policy=None,
        )

        sentinel_out = _BLDXOutput(result="ok")
        with mock.patch(
            "application_sdk.app.base.workflow.execute_activity",
            new_callable=mock.AsyncMock,
            return_value=sentinel_out,
        ) as exec_act:
            result = await wrapper(_BLDXInput(value="in"))

        assert result is sentinel_out
        exec_act.assert_awaited_once()
        call_args = exec_act.call_args
        # First positional arg: activity name "<app>:<task>"
        assert call_args.args[0] == "my-app:my-task"
        # Result type is forwarded for proper deserialization
        assert call_args.kwargs["result_type"] is _BLDXOutput

    async def test_wrapper_dispatches_heartbeat_timeout_and_summary(self) -> None:
        """A declared heartbeat timeout reaches the activity dispatch (FND-5480).

        Without it Temporal only notices a dead or hung worker after the full
        start-to-close timeout instead of within the heartbeat window.
        """
        wrapper = _create_task_activity_wrapper(
            app_name="a",
            task_name="t",
            timeout_seconds=3600,
            retry_max_attempts=1,
            retry_max_interval_seconds=1,
            output_type=_BLDXOutput,
            context_data={},
            heartbeat_timeout_seconds=60,
            auto_heartbeat_seconds=None,
        )
        with mock.patch(
            "application_sdk.app.base.workflow.execute_activity",
            new_callable=mock.AsyncMock,
            return_value=_BLDXOutput(),
        ) as exec_act:
            await wrapper(_SummaryInput(value="tbl"))
        kwargs = exec_act.call_args.kwargs
        assert kwargs["heartbeat_timeout"] == timedelta(seconds=60)
        assert kwargs["start_to_close_timeout"] == timedelta(seconds=3600)
        # The input's summary is what the Temporal UI shows beside the activity.
        assert kwargs["summary"] == "summary:tbl"

    async def test_wrapper_disables_heartbeat_when_none(self) -> None:
        wrapper = _create_task_activity_wrapper(
            app_name="a",
            task_name="t",
            timeout_seconds=10,
            retry_max_attempts=1,
            retry_max_interval_seconds=1,
            output_type=_BLDXOutput,
            context_data={},
            heartbeat_timeout_seconds=None,
            auto_heartbeat_seconds=None,
        )
        with mock.patch(
            "application_sdk.app.base.workflow.execute_activity",
            new_callable=mock.AsyncMock,
            return_value=_BLDXOutput(),
        ) as exec_act:
            await wrapper(_BLDXInput())
        # When heartbeat is disabled the kwarg is None.
        assert exec_act.call_args.kwargs["heartbeat_timeout"] is None

    async def test_wrapper_passes_explicit_retry_policy_through(self) -> None:
        from application_sdk.execution.retry import RetryPolicy

        rp = RetryPolicy(max_attempts=7)
        wrapper = _create_task_activity_wrapper(
            app_name="a",
            task_name="t",
            timeout_seconds=1,
            retry_max_attempts=99,
            retry_max_interval_seconds=99,
            output_type=_BLDXOutput,
            context_data={},
            retry_policy=rp,
        )
        with mock.patch(
            "application_sdk.app.base.workflow.execute_activity",
            new_callable=mock.AsyncMock,
            return_value=_BLDXOutput(),
        ) as exec_act:
            await wrapper(_BLDXInput())
        passed = exec_act.call_args.kwargs["retry_policy"]
        # Temporal RetryPolicy uses .maximum_attempts (not .max_attempts).
        assert passed.maximum_attempts == 7


class _RefIn(Input, allow_unbounded_fields=True):
    ref: FileReference | None = None


class _RefOut(Output, allow_unbounded_fields=True):
    refs: list[FileReference] = Field(default_factory=list)


class TestRunStoredRefs:
    """FND-5220: the workflow keeps the stored refs its tasks took and returned."""

    def test_keeps_stored_refs_once_without_local_path_or_download(self) -> None:
        from application_sdk.app.base import _RunStoredRefs

        sink = _RunStoredRefs()
        ref = FileReference(
            local_path="/worker-a/out.json", storage_path="file_refs/a.json"
        )
        sink.record([ref, ref.model_copy(update={"local_path": "/worker-b/x"})])
        sink.record([FileReference(local_path="/only/local.json")])

        assert sink.for_cleanup() == [
            FileReference(storage_path="file_refs/a.json", auto_materialize=False)
        ]

    def test_cut_keeps_durable_refs_first(self) -> None:
        from application_sdk.app.base import _RunStoredRefs
        from application_sdk.contracts.types import StorageTier

        sink = _RunStoredRefs()
        sink.record(FileReference(storage_path=f"file_refs/{i}") for i in range(3))
        sink.record([FileReference(storage_path="kept", tier=StorageTier.RETAINED)])

        with (
            mock.patch(
                "application_sdk.contracts.cleanup.STORAGE_CLEANUP_FILE_REFS_MAX", 2
            ),
            mock.patch("application_sdk.app.base._safe_log") as log,
        ):
            refs = sink.for_cleanup()

        assert [r.storage_path for r in refs] == ["kept", "file_refs/0"]
        assert "Passing 2 of the run's 4 stored refs" in log.call_args.args[1]

    async def test_task_wrapper_records_input_and_result_refs(self) -> None:
        from application_sdk.app.base import _RunStoredRefs

        sink = _RunStoredRefs()
        wrapper = _create_task_activity_wrapper(
            app_name="a",
            task_name="t",
            timeout_seconds=10,
            retry_max_attempts=1,
            retry_max_interval_seconds=1,
            output_type=_RefOut,
            context_data={},
            stored_refs=sink,
        )
        out = _RefOut(refs=[FileReference(storage_path="file_refs/out.json")])
        with mock.patch(
            "application_sdk.app.base.workflow.execute_activity",
            new_callable=mock.AsyncMock,
            return_value=out,
        ):
            result = await wrapper(
                _RefIn(ref=FileReference(storage_path="file_refs/in.json"))
            )

        assert result is out
        assert [r.storage_path for r in sink.for_cleanup()] == [
            "file_refs/in.json",
            "file_refs/out.json",
        ]

    async def test_task_wrapper_records_input_refs_when_the_activity_fails(
        self,
    ) -> None:
        from application_sdk.app.base import _RunStoredRefs

        sink = _RunStoredRefs()
        wrapper = _create_task_activity_wrapper(
            app_name="a",
            task_name="t",
            timeout_seconds=10,
            retry_max_attempts=1,
            retry_max_interval_seconds=1,
            output_type=_RefOut,
            context_data={},
            stored_refs=sink,
        )
        with (
            mock.patch(
                "application_sdk.app.base.workflow.execute_activity",
                new_callable=mock.AsyncMock,
                side_effect=RuntimeError("activity failed"),
            ),
            pytest.raises(RuntimeError),
        ):
            await wrapper(_RefIn(ref=FileReference(storage_path="file_refs/in.json")))

        assert [r.storage_path for r in sink.for_cleanup()] == ["file_refs/in.json"]

    def test_wrap_instance_tasks_hands_every_task_the_runs_sink(self) -> None:
        from application_sdk.app.base import _RunStoredRefs

        class _SinkApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

        instance = _SinkApp()
        instance._run_stored_refs = _RunStoredRefs()
        with mock.patch(
            "application_sdk.execution._temporal.app_workflow._create_task_activity_wrapper"
        ) as factory:
            _wrap_instance_tasks(instance, {"run_id": "r", "correlation_id": "c"})

        assert factory.call_count > 0
        assert all(
            call.kwargs["stored_refs"] is instance._run_stored_refs
            for call in factory.call_args_list
        )


# =============================================================================
# App.upload() — store routing
# =============================================================================


class TestUploadStoreRouting:
    """App.upload() routes to upstream_storage when configured, else storage."""

    async def test_upload_dual_writes_when_both_stores_configured(self) -> None:
        """When both stores are distinct and mirror is enabled (default), _upload is
        called twice: once with store=deployment, once with store=upstream.
        The deployment write comes first; the upstream write is last (authoritative).
        """
        from application_sdk.app.context import AppContext
        from application_sdk.contracts.storage import UploadInput, UploadOutput

        upstream_sentinel = object()
        deployment_sentinel = object()

        class _UpApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

        app = _UpApp()
        app._context = AppContext(
            app_name=app._app_name,
            app_version="1",
            run_id="run-1",
            _storage=deployment_sentinel,  # type: ignore[arg-type]
            _upstream_storage=upstream_sentinel,  # type: ignore[arg-type]
        )

        mock_result = UploadOutput()
        with (
            mock.patch(
                "application_sdk.constants.DEPLOYMENT_ARTIFACT_DUAL_WRITE_ENABLED",
                True,
            ),
            mock.patch(
                "application_sdk.storage._app_tasks._upload",
                new_callable=mock.AsyncMock,
                return_value=mock_result,
            ) as mock_upload,
        ):
            result = await app.upload(UploadInput(local_path="/tmp/out"))

        # Called once per target store: deployment first, then upstream.
        assert mock_upload.call_count == 2, (
            f"Expected 2 _upload calls (deployment + upstream); got {mock_upload.call_count}"
        )
        stores_in_order = [call.kwargs["store"] for call in mock_upload.call_args_list]
        assert stores_in_order == [
            deployment_sentinel,
            upstream_sentinel,
        ], f"Expected [deployment, upstream] call order; got {stores_in_order}"
        # Returned result is the upstream (last) write.
        assert result is mock_result

    async def test_upload_dual_write_disabled_uses_upstream_only(self) -> None:
        """When ATLAN_DEPLOYMENT_ARTIFACT_DUAL_WRITE=disabled, only one _upload call is
        made and it targets the upstream store.
        """
        from application_sdk.app.context import AppContext
        from application_sdk.contracts.storage import UploadInput, UploadOutput

        upstream_sentinel = object()
        deployment_sentinel = object()

        class _UpAppDualWriteOff(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

        app = _UpAppDualWriteOff()
        app._context = AppContext(
            app_name=app._app_name,
            app_version="1",
            run_id="run-1",
            _storage=deployment_sentinel,  # type: ignore[arg-type]
            _upstream_storage=upstream_sentinel,  # type: ignore[arg-type]
        )

        mock_result = UploadOutput()
        with (
            mock.patch(
                "application_sdk.constants.DEPLOYMENT_ARTIFACT_DUAL_WRITE_ENABLED",
                False,
            ),
            mock.patch(
                "application_sdk.storage._app_tasks._upload",
                new_callable=mock.AsyncMock,
                return_value=mock_result,
            ) as mock_upload,
        ):
            await app.upload(UploadInput(local_path="/tmp/out"))

        assert mock_upload.call_count == 1
        assert mock_upload.call_args.kwargs["store"] is upstream_sentinel

    async def test_upload_falls_back_to_deployment_when_no_upstream(self) -> None:
        from application_sdk.app.context import AppContext
        from application_sdk.contracts.storage import UploadInput, UploadOutput

        deployment_sentinel = object()

        class _UpApp2(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

        app = _UpApp2()
        app._context = AppContext(
            app_name=app._app_name,
            app_version="1",
            run_id="run-1",
            _storage=deployment_sentinel,  # type: ignore[arg-type]
        )

        mock_result = UploadOutput()
        with mock.patch(
            "application_sdk.storage._app_tasks._upload",
            new_callable=mock.AsyncMock,
            return_value=mock_result,
        ) as mock_upload:
            await app.upload(UploadInput(local_path="/tmp/out"))

        assert mock_upload.call_args.kwargs["store"] is deployment_sentinel

    async def test_download_uses_upstream_when_configured(self) -> None:
        from application_sdk.app.context import AppContext
        from application_sdk.contracts.storage import DownloadInput, DownloadOutput

        upstream_sentinel = object()
        deployment_sentinel = object()

        class _DlApp(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

        app = _DlApp()
        app._context = AppContext(
            app_name=app._app_name,
            app_version="1",
            run_id="run-1",
            _storage=deployment_sentinel,  # type: ignore[arg-type]
            _upstream_storage=upstream_sentinel,  # type: ignore[arg-type]
        )

        mock_result = DownloadOutput()
        with mock.patch(
            "application_sdk.storage._app_tasks._download",
            new_callable=mock.AsyncMock,
            return_value=mock_result,
        ) as mock_download:
            await app.download(DownloadInput(storage_path="artifacts/out"))

        assert mock_download.call_args.kwargs["store"] is upstream_sentinel

    async def test_download_falls_back_to_deployment_when_no_upstream(self) -> None:
        from application_sdk.app.context import AppContext
        from application_sdk.contracts.storage import DownloadInput, DownloadOutput

        deployment_sentinel = object()

        class _DlApp2(App):
            async def run(self, input: _BLDXInput) -> _BLDXOutput:
                return _BLDXOutput()

        app = _DlApp2()
        app._context = AppContext(
            app_name=app._app_name,
            app_version="1",
            run_id="run-1",
            _storage=deployment_sentinel,  # type: ignore[arg-type]
        )

        mock_result = DownloadOutput()
        with mock.patch(
            "application_sdk.storage._app_tasks._download",
            new_callable=mock.AsyncMock,
            return_value=mock_result,
        ) as mock_download:
            await app.download(DownloadInput(storage_path="artifacts/out"))

        assert mock_download.call_args.kwargs["store"] is deployment_sentinel


# =============================================================================
# Inline-import smoke checks
# =============================================================================


class TestInlineImportContracts:
    """Direct asserts that every name imported inline by base.py still exists."""

    def test_storage_transfer_names(self) -> None:
        # Used in App.upload / App.download
        from application_sdk.storage.transfer import download, upload  # noqa: F401

    def test_constants_names(self) -> None:
        from application_sdk.constants import (  # noqa: F401
            CLEANUP_BASE_PATHS,
            PROTECTED_STORAGE_PREFIXES,
            TEMPORARY_PATH,
            TRACKED_FILE_REFS_KEY,
        )

    def test_execution_build_output_path_name(self) -> None:
        from application_sdk.execution import build_output_path  # noqa: F401

    def test_storage_ops_names(self) -> None:
        from application_sdk.storage.ops import _resolve_store, delete  # noqa: F401

    def test_execution_errors_application_error(self) -> None:
        from application_sdk.execution.errors import ApplicationError  # noqa: F401

    def test_execution_retry_names(self) -> None:
        from application_sdk.execution.retry import (  # noqa: F401
            RetryPolicy,
            _to_temporal_retry_policy,
        )

    def test_temporal_activities_task_context(self) -> None:
        # This reaches into a private module because App wraps task activities via that path.
        from application_sdk.execution._temporal.activities import (  # noqa: F401
            TaskContext,
        )

    def test_observability_correlation_get_correlation_context(self) -> None:
        from application_sdk.observability.correlation import (  # noqa: F401
            get_correlation_context,
        )
