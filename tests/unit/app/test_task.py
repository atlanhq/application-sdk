"""Tests for the @task decorator and TaskMetadata."""

import functools
import inspect
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from application_sdk.app.task import (
    TaskDeclarationError,
    TaskMetadata,
    get_task_metadata,
    is_task,
    task,
)
from application_sdk.contracts.base import Input, Output

# =============================================================================
# Test fixtures
# =============================================================================


class SimpleInput(Input):
    value: str = ""


class SimpleOutput(Output):
    result: str = ""


# =============================================================================
# @task decorator - basic usage
# =============================================================================


class TestTaskDecoratorBasicUsage:
    """Tests for @task decorator syntax variants."""

    def test_task_without_parens(self) -> None:
        """@task without parens works."""

        class MyApp:
            @task
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput(result=input.value)

        assert is_task(MyApp.my_task)

    def test_task_with_empty_parens(self) -> None:
        """@task() with parens works."""

        class MyApp:
            @task()
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput(result=input.value)

        assert is_task(MyApp.my_task)

    def test_task_with_timeout(self) -> None:
        """@task(timeout_seconds=300) sets timeout."""

        class MyApp:
            @task(timeout_seconds=300)
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput(result=input.value)

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.timeout_seconds == 300

    def test_task_with_name_override(self) -> None:
        """@task(name='custom') overrides the default name."""

        class MyApp:
            @task(name="custom-name")
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput(result=input.value)

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.name == "custom-name"

    def test_task_default_name_is_function_name(self) -> None:
        """Default task name is function name."""

        class MyApp:
            @task
            async def fetch_data(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.fetch_data)
        assert metadata is not None
        assert metadata.name == "fetch_data"


# =============================================================================
# @task decorator - metadata
# =============================================================================


class TestTaskMetadata:
    """Tests for TaskMetadata content."""

    def test_task_metadata_has_correct_fields(self) -> None:
        """TaskMetadata has correct fields."""

        class MyApp:
            @task(timeout_seconds=120, retry_max_attempts=5)
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert isinstance(metadata, TaskMetadata)
        assert metadata.name == "my_task"
        assert metadata.timeout_seconds == 120
        assert metadata.retry_max_attempts == 5

    def test_task_metadata_input_type(self) -> None:
        """TaskMetadata records input_type correctly."""

        class MyApp:
            @task
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.input_type is SimpleInput

    def test_task_metadata_output_type(self) -> None:
        """TaskMetadata records output_type correctly."""

        class MyApp:
            @task
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.output_type is SimpleOutput

    def test_task_metadata_app_name_initially_empty(self) -> None:
        """TaskMetadata app_name is empty until set by App registration."""

        class MyApp:
            @task
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.app_name == ""

    def test_task_default_heartbeat_settings(self) -> None:
        """Default heartbeat settings are correct."""

        class MyApp:
            @task
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.heartbeat_timeout_seconds == 60
        assert metadata.auto_heartbeat_seconds == 10

    def test_task_custom_heartbeat_settings(self) -> None:
        """Custom heartbeat settings are preserved."""

        class MyApp:
            @task(heartbeat_timeout_seconds=120, auto_heartbeat_seconds=20)
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.heartbeat_timeout_seconds == 120
        assert metadata.auto_heartbeat_seconds == 20

    def test_task_disable_heartbeat(self) -> None:
        """Setting heartbeat_timeout_seconds=None disables heartbeating."""

        class MyApp:
            @task(heartbeat_timeout_seconds=None)
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.heartbeat_timeout_seconds is None


# =============================================================================
# @task decorator - contract validation
# =============================================================================


class TestTaskContractValidation:
    """Tests for task contract enforcement."""

    def test_task_contract_error_no_params(self) -> None:
        """TaskDeclarationError raised when task has no params."""
        with pytest.raises(
            TaskDeclarationError, match="must have exactly one parameter"
        ):

            class MyApp:
                @task
                async def my_task(self) -> SimpleOutput:
                    return SimpleOutput()

    def test_task_contract_error_too_many_params(self) -> None:
        """TaskDeclarationError raised when task has more than one param."""
        with pytest.raises(
            TaskDeclarationError, match="must have exactly one parameter"
        ):

            class MyApp:
                @task
                async def my_task(
                    self, input1: SimpleInput, input2: SimpleInput
                ) -> SimpleOutput:
                    return SimpleOutput()

    def test_task_contract_error_wrong_input_type(self) -> None:
        """TaskDeclarationError raised when input does not extend Input."""
        with pytest.raises(TaskDeclarationError, match="must extend Input base class"):

            class MyApp:
                @task
                async def my_task(self, input: str) -> SimpleOutput:
                    return SimpleOutput()

    def test_task_contract_error_no_return_annotation(self) -> None:
        """TaskDeclarationError raised when return type is missing."""
        with pytest.raises(
            TaskDeclarationError, match="must have a return type annotation"
        ):

            class MyApp:
                @task
                async def my_task(self, input: SimpleInput):  # type: ignore[return]
                    return SimpleOutput()

    def test_dataclass_input_rejected_at_decoration(self) -> None:
        """A ``@dataclass`` Input fails at ``@task``, not at first construction.

        Input is a pydantic model; ``@dataclass`` swaps in an ``__init__`` that
        never sets pydantic's state, so building one with a field raises
        ``AttributeError`` deep inside the run.
        """

        @dataclass
        class DcInput(Input):
            value: str = ""

        with pytest.raises(TaskDeclarationError, match=r"DcInput.*@dataclass"):

            class MyApp:
                @task
                async def my_task(self, input: DcInput) -> SimpleOutput:
                    return SimpleOutput()

    def test_dataclass_output_rejected_at_decoration(self) -> None:
        """A ``@dataclass`` Output fails at ``@task`` too."""

        @dataclass
        class DcOutput(Output):
            result: str = ""

        with pytest.raises(TaskDeclarationError, match=r"DcOutput.*@dataclass"):

            class MyApp:
                @task
                async def my_task(self, input: SimpleInput) -> DcOutput:
                    return DcOutput()

    def test_subclass_of_dataclass_input_rejected(self) -> None:
        """A plain subclass of a ``@dataclass`` Input inherits its broken init."""

        @dataclass
        class DcBase(Input):
            value: str = ""

        class Child(DcBase):
            other: str = ""

        with pytest.raises(TaskDeclarationError, match=r"Child.*@dataclass"):

            class MyApp:
                @task
                async def my_task(self, input: Child) -> SimpleOutput:
                    return SimpleOutput()

    def test_sync_task_rejected_at_class_definition(self) -> None:
        """A plain ``def`` task fails at declaration, naming the task and async."""
        with pytest.raises(
            TaskDeclarationError, match="Task 'work' must be declared 'async def'"
        ):

            class MyApp:
                @task(timeout_seconds=60)
                def work(self, input: SimpleInput) -> SimpleOutput:
                    return SimpleOutput()

    def test_sync_wrapper_around_async_task_accepted(self) -> None:
        """A ``functools.wraps`` sync wrapper of an ``async def`` still returns an awaitable."""

        def passthrough(fn):  # type: ignore[no-untyped-def]
            @functools.wraps(fn)
            def wrapper(*args, **kwargs):  # type: ignore[no-untyped-def]
                return fn(*args, **kwargs)

            return wrapper

        class MyApp:
            @task
            @passthrough
            async def work(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        assert is_task(MyApp.work)

    def test_sync_wrapper_without_wraps_rejected_with_the_escape_hatch(
        self,
    ) -> None:
        """A wrapper that hides what it wraps is indistinguishable from a sync task.

        The error names ``functools.wraps`` so the decorator's author can fix it.
        """

        def passthrough(fn):  # type: ignore[no-untyped-def]
            def wrapper(self, input: SimpleInput) -> SimpleOutput:  # type: ignore[no-untyped-def]
                return fn(self, input)

            return wrapper

        with pytest.raises(TaskDeclarationError, match=r"functools\.wraps\(fn\)"):

            class MyApp:
                @task
                @passthrough
                async def work(self, input: SimpleInput) -> SimpleOutput:
                    return SimpleOutput()

    @pytest.mark.skipif(
        sys.version_info < (3, 12), reason="inspect.markcoroutinefunction is 3.12+"
    )
    def test_sync_wrapper_marked_as_coroutine_function_accepted(self) -> None:
        """``inspect.markcoroutinefunction`` declares a sync wrapper awaitable."""

        def passthrough(fn):  # type: ignore[no-untyped-def]
            def wrapper(self, input: SimpleInput) -> SimpleOutput:  # type: ignore[no-untyped-def]
                return fn(self, input)

            return inspect.markcoroutinefunction(wrapper)  # type: ignore[attr-defined]

        class MyApp:
            @task
            @passthrough
            async def work(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        assert is_task(MyApp.work)

    def test_task_contract_error_wrong_return_type(self) -> None:
        """TaskDeclarationError raised when return type does not extend Output."""
        with pytest.raises(TaskDeclarationError, match="must extend Output base class"):

            class MyApp:
                @task
                async def my_task(self, input: SimpleInput) -> str:  # type: ignore[return-value]
                    return "result"


# =============================================================================
# is_task / get_task_metadata helpers
# =============================================================================


class TestTaskHelpers:
    """Tests for is_task() and get_task_metadata() helpers."""

    def test_is_task_returns_true_for_decorated(self) -> None:
        """is_task() returns True for decorated function."""

        class MyApp:
            @task
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        assert is_task(MyApp.my_task) is True

    def test_is_task_returns_false_for_plain_function(self) -> None:
        """is_task() returns False for non-decorated function."""

        async def plain_fn() -> None:
            pass

        assert is_task(plain_fn) is False

    def test_is_task_returns_false_for_non_callable(self) -> None:
        """is_task() returns False for non-callable."""
        assert is_task(42) is False
        assert is_task("string") is False
        assert is_task(None) is False

    def test_get_task_metadata_returns_metadata(self) -> None:
        """get_task_metadata() returns TaskMetadata for decorated function."""

        class MyApp:
            @task
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert isinstance(metadata, TaskMetadata)

    def test_get_task_metadata_returns_none_for_plain(self) -> None:
        """get_task_metadata() returns None for non-decorated function."""

        async def plain_fn() -> None:
            pass

        assert get_task_metadata(plain_fn) is None


# =============================================================================
# @task with retry policy
# =============================================================================


class TestTaskRetryPolicy:
    """Tests for @task with retry_policy parameter."""

    def test_task_with_retry_policy(self) -> None:
        """@task can accept a RetryPolicy."""
        from application_sdk.execution.retry import RetryPolicy

        policy = RetryPolicy(max_attempts=5)

        class MyApp:
            @task(retry_policy=policy)
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.retry_policy is policy

    def test_task_without_retry_policy_is_none(self) -> None:
        """Default retry_policy is None (uses retry_max_attempts instead)."""

        class MyApp:
            @task
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.retry_policy is None


class TestTaskRetryPolicyConflict:
    """retry_policy makes the three retry_* scalars dead; @task says so."""

    def test_policy_with_max_attempts_warns_at_decoration(self) -> None:
        """The author's retry_max_attempts=5 would vanish behind the policy's 2."""
        from application_sdk.execution.retry import RetryPolicy

        policy = RetryPolicy(max_attempts=2)

        with pytest.warns(
            DeprecationWarning,
            match="with retry_policy and retry_max_attempts is deprecated",
        ):

            class MyApp:
                @task(retry_policy=policy, retry_max_attempts=5)
                async def my_task(self, input: SimpleInput) -> SimpleOutput:
                    return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.retry_policy is policy

    def test_warning_points_at_the_decorator_line(self) -> None:
        from application_sdk.execution.retry import RetryPolicy

        with pytest.warns(DeprecationWarning) as record:

            @task(retry_policy=RetryPolicy(), retry_max_attempts=5)
            async def my_task(self: object, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        assert record[0].filename == __file__

    def test_passing_the_default_value_explicitly_still_warns(self) -> None:
        """A sentinel, not a compare against 3, decides whether it was passed."""
        from application_sdk.execution.retry import RetryPolicy

        with pytest.warns(DeprecationWarning, match="retry_max_attempts"):

            @task(retry_policy=RetryPolicy(), retry_max_attempts=3)
            async def my_task(self: object, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

    def test_every_conflicting_argument_is_named(self) -> None:
        from application_sdk.execution.retry import RetryPolicy

        with pytest.warns(DeprecationWarning) as record:

            @task(
                name="fetch",
                retry_policy=RetryPolicy(),
                retry_initial_interval_seconds=5,
                retry_max_interval_seconds=60,
            )
            async def my_task(self: object, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        message = str(record[0].message)
        assert "@task(name='fetch')" in message
        assert (
            "with retry_policy and retry_initial_interval_seconds, "
            "retry_max_interval_seconds is deprecated" in message
        )
        assert "retry_max_attempts" not in message
        assert "v4.0.0" in message

    @pytest.mark.parametrize(
        "kwargs",
        [
            pytest.param({"retry_policy": None}, id="policy-only-none"),
            pytest.param(
                {
                    "retry_max_attempts": 5,
                    "retry_initial_interval_seconds": 2,
                    "retry_max_interval_seconds": 60,
                },
                id="scalars-only",
            ),
            pytest.param({}, id="nothing"),
        ],
    )
    def test_no_conflict_no_warning(self, kwargs: dict[str, object]) -> None:
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("error")

            @task(**kwargs)  # pyright: ignore[reportArgumentType]
            async def my_task(self: object, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

    def test_policy_alone_does_not_warn(self) -> None:
        import warnings

        from application_sdk.execution.retry import RetryPolicy

        with warnings.catch_warnings():
            warnings.simplefilter("error")

            @task(retry_policy=RetryPolicy(max_attempts=2))
            async def my_task(self: object, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

    def test_unpassed_scalars_resolve_to_documented_defaults(self) -> None:
        @task
        async def my_task(self: object, input: SimpleInput) -> SimpleOutput:
            return SimpleOutput()

        metadata = get_task_metadata(my_task)
        assert metadata is not None
        assert metadata.retry_max_attempts == 3
        assert metadata.retry_initial_interval_seconds == 1
        assert metadata.retry_max_interval_seconds == 30

    def test_passed_scalars_are_stored(self) -> None:
        @task(
            retry_max_attempts=7,
            retry_initial_interval_seconds=4,
            retry_max_interval_seconds=90,
        )
        async def my_task(self: object, input: SimpleInput) -> SimpleOutput:
            return SimpleOutput()

        metadata = get_task_metadata(my_task)
        assert metadata is not None
        assert metadata.retry_max_attempts == 7
        assert metadata.retry_initial_interval_seconds == 4
        assert metadata.retry_max_interval_seconds == 90


# =============================================================================
# Env-var-driven defaults
# =============================================================================


class TestTaskEnvVarDefaults:
    """Tests for env-var-driven timeout defaults."""

    @staticmethod
    def _task_module():
        import sys

        # application_sdk/app/__init__.py re-exports `task` as an attribute,
        # so `import application_sdk.app.task as m` gives the function, not the
        # module. sys.modules always holds the real module object.
        return sys.modules["application_sdk.app.task"]

    def test_heartbeat_timeout_from_env_var(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """ATLAN_HEARTBEAT_TIMEOUT_SECONDS overrides heartbeat_timeout_seconds default."""
        monkeypatch.setattr(
            self._task_module(), "_DEFAULT_HEARTBEAT_TIMEOUT_SECONDS", 300
        )

        class MyApp:
            @task
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.heartbeat_timeout_seconds == 300

    def test_start_to_close_timeout_from_env_var(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """ATLAN_START_TO_CLOSE_TIMEOUT_SECONDS overrides timeout_seconds default."""
        monkeypatch.setattr(self._task_module(), "_DEFAULT_TIMEOUT_SECONDS", 1800)

        class MyApp:
            @task
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.timeout_seconds == 1800

    def test_explicit_task_param_overrides_env_var(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Explicit @task parameter takes precedence over env-var default."""
        monkeypatch.setattr(
            self._task_module(), "_DEFAULT_HEARTBEAT_TIMEOUT_SECONDS", 300
        )

        class MyApp:
            @task(heartbeat_timeout_seconds=120)
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.heartbeat_timeout_seconds == 120

    def test_invalid_env_var_falls_back_to_default(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A non-integer env var value falls back to the hardcoded default."""
        from application_sdk.common._env import env_int

        monkeypatch.setenv("ATLAN_HEARTBEAT_TIMEOUT_SECONDS", "not-a-number")
        result = env_int("ATLAN_HEARTBEAT_TIMEOUT_SECONDS", 60)
        assert result == 60

    @staticmethod
    def _capture_env_warnings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
        """Record what the reader reports. It warns through the SDK logger,
        which caplog cannot see, so swap the one reporting seam instead."""
        import application_sdk.common._env as common_env

        reported: list[str] = []
        monkeypatch.setattr(common_env, "_report", reported.append)
        return reported

    @pytest.mark.parametrize("raw", ["0", "-5", "10"])
    def test_an_unusable_heartbeat_timeout_falls_back_to_60_with_a_warning(
        self, monkeypatch: pytest.MonkeyPatch, raw: str
    ) -> None:
        """A window at or below the default 10 s beat fails every long attempt.

        Taking it from the env would make every ``@task`` that inherits both
        defaults raise at import, so the reader refuses it instead: the worker
        boots on 60 s and the warning names the rejected value.
        """
        warnings = self._capture_env_warnings(monkeypatch)
        monkeypatch.setenv("ATLAN_HEARTBEAT_TIMEOUT_SECONDS", raw)
        assert self._task_module()._load_default_heartbeat_timeout_seconds() == 60
        assert warnings == [
            f"ATLAN_HEARTBEAT_TIMEOUT_SECONDS={raw} is below 11; using the default 60"
        ]

    def test_a_heartbeat_timeout_above_the_beat_is_taken(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("ATLAN_HEARTBEAT_TIMEOUT_SECONDS", "11")
        assert self._task_module()._load_default_heartbeat_timeout_seconds() == 11

    @pytest.mark.parametrize("raw", ["0", "-5"])
    def test_an_unusable_start_to_close_falls_back_to_the_backstop_with_a_warning(
        self, monkeypatch: pytest.MonkeyPatch, raw: str
    ) -> None:
        module = self._task_module()
        warnings = self._capture_env_warnings(monkeypatch)
        monkeypatch.setenv("ATLAN_START_TO_CLOSE_TIMEOUT_SECONDS", raw)
        assert (
            module._load_default_timeout_seconds()
            == module._START_TO_CLOSE_BACKSTOP_SECONDS
        )
        assert warnings == [
            f"ATLAN_START_TO_CLOSE_TIMEOUT_SECONDS={raw} is below 1; "
            "using the default 86400"
        ]


# =============================================================================
# @task timing values that cannot work (FND-6138)
# =============================================================================


class TestTaskTimingValidation:
    """Values that only ever fail in a production run are rejected at decoration."""

    @pytest.mark.parametrize(
        ("kwargs", "match"),
        [
            # The default 10 s beat never lands inside a 5 s window.
            ({"heartbeat_timeout_seconds": 5}, "must be less than"),
            ({"auto_heartbeat_seconds": 0}, "auto_heartbeat_seconds=0 must be"),
            ({"auto_heartbeat_seconds": -1}, "auto_heartbeat_seconds=-1 must be"),
            ({"timeout_seconds": 0}, "timeout_seconds=0 must be"),
            ({"timeout_seconds": -5}, "timeout_seconds=-5 must be"),
            ({"heartbeat_timeout_seconds": 0}, "heartbeat_timeout_seconds=0 must be"),
            ({"retry_max_attempts": -1}, "retry_max_attempts=-1 must be"),
            (
                {"heartbeat_timeout_seconds": 10, "auto_heartbeat_seconds": 30},
                "must be less than",
            ),
        ],
    )
    def test_an_unworkable_declaration_is_rejected(
        self, kwargs: dict[str, int], match: str
    ) -> None:
        with pytest.raises(TaskDeclarationError, match=match):

            class MyApp:
                @task(**kwargs)
                async def my_task(self, input: SimpleInput) -> SimpleOutput:
                    return SimpleOutput()

    def test_a_beat_equal_to_the_window_is_rejected(self) -> None:
        """A beat exactly at the window races it, and loses whenever it is late."""
        with pytest.raises(TaskDeclarationError, match="must be less than"):

            class MyApp:
                @task(heartbeat_timeout_seconds=30, auto_heartbeat_seconds=30)
                async def my_task(self, input: SimpleInput) -> SimpleOutput:
                    return SimpleOutput()

    def test_a_negative_count_in_a_supplied_retry_policy_is_rejected(self) -> None:
        """The policy replaces the scalar knobs, so its count is the one to check."""
        from application_sdk.execution.retry import RetryPolicy

        with pytest.raises(
            TaskDeclarationError, match=r"retry_policy\.max_attempts=-1 must be"
        ):

            class MyApp:
                @task(retry_policy=RetryPolicy(max_attempts=-1))
                async def my_task(self, input: SimpleInput) -> SimpleOutput:
                    return SimpleOutput()

    def test_an_unlimited_retry_policy_is_accepted(self) -> None:
        from application_sdk.execution.retry import RetryPolicy

        class MyApp:
            @task(retry_policy=RetryPolicy(max_attempts=0))
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.retry_policy is not None

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"heartbeat_timeout_seconds": None},
            {"auto_heartbeat_seconds": None},
            {"heartbeat_timeout_seconds": None, "auto_heartbeat_seconds": 600},
            {"heartbeat_timeout_seconds": 11},
            {"heartbeat_timeout_seconds": 120, "auto_heartbeat_seconds": 119},
            {"retry_max_attempts": 0},
            {"timeout_seconds": 1},
        ],
    )
    def test_the_boundaries_and_opt_outs_are_accepted(
        self, kwargs: dict[str, int | None]
    ) -> None:
        """``None`` disables, ``0`` attempts is Temporal's "unlimited"."""

        class MyApp:
            @task(**kwargs)
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        assert get_task_metadata(MyApp.my_task) is not None


# =============================================================================
# @task stall watchdog (ADR-0018 / FND-296)
# =============================================================================


class TestTaskDurationBackstop:
    """``timeout_seconds`` stops being a duration budget and becomes a backstop."""

    def test_the_default_is_the_24h_backstop(self) -> None:
        """The relief half of FND-296, and the one thing that changes on upgrade.

        It ships in the same release as warn mode on purpose: coupling it to
        ``enforce`` would leave every app dying at its guessed ceiling while the
        fleet gathered data, so "no upgrade task" would buy nobody anything
        (ADR-0018 → *Migration*).
        """
        from application_sdk.app.task import _START_TO_CLOSE_BACKSTOP_SECONDS

        class MyApp:
            @task
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.timeout_seconds == _START_TO_CLOSE_BACKSTOP_SECONDS == 86_400

    def test_an_app_that_still_declares_one_keeps_it(self) -> None:
        """Deleting the guesses is an optimisation, not a migration step."""

        class MyApp:
            @task(timeout_seconds=7200)
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.timeout_seconds == 7200


class TestTaskProgressWatchdog:
    """``@task(progress_watchdog=..., max_no_progress_seconds=...)``."""

    def test_declaring_nothing_stores_nothing(self) -> None:
        """``None``, not ``WARN``.

        "Declares nothing" and "declares warn" are different facts: only the
        first one follows an operator moving the fleet, and only the first one
        yields to the ``off`` kill-switch without argument.
        """

        class MyApp:
            @task
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.progress_watchdog is None
        assert metadata.max_no_progress_seconds is None

    @pytest.mark.parametrize("declared", ["off", "warn", "enforce"])
    def test_a_string_mode_is_coerced_to_the_enum(self, declared: str) -> None:
        """The enum is a ``StrEnum``, so the string form is the ergonomic one."""
        from application_sdk.execution.progress import ProgressWatchdogMode

        class MyApp:
            @task(progress_watchdog=declared)
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.progress_watchdog is ProgressWatchdogMode(declared)

    def test_the_enum_is_accepted_directly(self) -> None:
        from application_sdk.execution.progress import ProgressWatchdogMode

        class MyApp:
            @task(progress_watchdog=ProgressWatchdogMode.ENFORCE)
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.progress_watchdog is ProgressWatchdogMode.ENFORCE

    def test_an_unknown_mode_is_rejected_at_decoration(self) -> None:
        """Loud at import, unlike the env-var reader next door.

        A typo in a deployment manifest must not stop a worker booting; a typo in
        an app's own source is a bug its author should see immediately.
        """
        with pytest.raises(TaskDeclarationError, match="not a valid mode"):

            class MyApp:
                @task(progress_watchdog="enfroce")
                async def my_task(self, input: SimpleInput) -> SimpleOutput:
                    return SimpleOutput()

    def test_a_declared_allowance_is_stored_as_seconds(self) -> None:
        class MyApp:
            @task(max_no_progress_seconds=1800)
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.max_no_progress_seconds == 1800.0

    @pytest.mark.parametrize("bad", [0, -1, float("nan"), float("inf")])
    def test_an_unusable_allowance_is_rejected(self, bad: float) -> None:
        """Zero stalls every attempt on its first tick; NaN slips past ``<= 0``.

        In an enforcing task either one is a kill switch wearing a config knob's
        clothes, so neither is allowed to reach a decoration.
        """
        with pytest.raises(TaskDeclarationError, match="finite positive"):

            class MyApp:
                @task(max_no_progress_seconds=bad)
                async def my_task(self, input: SimpleInput) -> SimpleOutput:
                    return SimpleOutput()


# =============================================================================
# @task pool field
# =============================================================================


class TestTaskPool:
    """Tests for @task(pool=...) — logical worker-pool routing."""

    def test_task_without_pool_has_none(self) -> None:
        """Tasks without pool default to None."""

        class MyApp:
            @task
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.pool is None

    def test_task_with_pool_stores_it(self) -> None:
        """@task(pool='main') stores the pool string."""

        class MyApp:
            @task(pool="main")
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.pool == "main"

    def test_task_pool_empty_parens_is_none(self) -> None:
        """@task() without pool= still defaults to None."""

        class MyApp:
            @task()
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.pool is None

    def test_pool_queue_threaded_to_execute_activity(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Wrapper passes task_queue='qi-app-queue-heavy' for pool='heavy'.

        This is the definitive end-to-end check: it calls through
        _create_task_activity_wrapper (not a re-implementation) so it catches
        regressions in resolution order, closure capture, .upper() casing, and
        kwarg-threading shape in one shot.
        """
        from unittest.mock import AsyncMock, MagicMock, patch

        from application_sdk.execution._temporal.app_workflow import (
            _create_task_activity_wrapper,
        )

        monkeypatch.delenv("ATLAN_POOL_HEAVY_QUEUE", raising=False)
        monkeypatch.setenv("ATLAN_TASK_QUEUE", "qi-app-queue")

        with patch(
            "application_sdk.execution._temporal.app_workflow.execute_activity_with_eviction_retry",
            new_callable=AsyncMock,
        ) as mock_exec:
            mock_exec.return_value = MagicMock()
            wrapper = _create_task_activity_wrapper(
                app_name="qi-app",
                task_name="analyse-heavy",
                timeout_seconds=600,
                retry_max_attempts=3,
                retry_max_interval_seconds=30,
                output_type=SimpleOutput,
                context_data={"run_id": "r1", "correlation_id": "c1"},
                pool="heavy",
            )
            import asyncio

            asyncio.run(wrapper(MagicMock()))

        assert mock_exec.call_args.kwargs["task_queue"] == "qi-app-queue-heavy"

    @pytest.mark.parametrize("typed", [False, True], ids=["dict", "input"])
    def test_a_non_input_task_argument_still_dispatches(self, typed: bool) -> None:
        """Only the task's declared type is checked, not what run() passes; a
        dict decodes into the declared Input on the activity side. The wrapper
        must dispatch it (no summary) rather than raise inside the workflow,
        where an exception is a workflow-task failure retried forever."""
        import asyncio
        from unittest.mock import AsyncMock, MagicMock, patch

        from application_sdk.execution._temporal.app_workflow import (
            _create_task_activity_wrapper,
        )

        class _TaskInput(Input):
            value: str = ""

        task_input: object = _TaskInput(value="x") if typed else {"value": "x"}
        expected_summary = (
            task_input.summary() if isinstance(task_input, _TaskInput) else None
        )
        with patch(
            "application_sdk.execution._temporal.app_workflow.execute_activity_with_eviction_retry",
            new_callable=AsyncMock,
        ) as mock_exec:
            mock_exec.return_value = MagicMock()
            wrapper = _create_task_activity_wrapper(
                app_name="qi-app",
                task_name="analyse",
                timeout_seconds=600,
                retry_max_attempts=3,
                retry_max_interval_seconds=30,
                output_type=SimpleOutput,
                context_data={"run_id": "r1", "correlation_id": "c1"},
            )
            asyncio.run(wrapper(task_input))  # pyright: ignore[reportArgumentType]

        assert mock_exec.await_count == 1
        assert mock_exec.call_args.kwargs["summary"] == expected_summary

    def test_pool_explicit_env_var_overrides_derived_queue(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Explicit ATLAN_POOL_<POOL>_QUEUE takes precedence over derived queue."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from application_sdk.execution._temporal.app_workflow import (
            _create_task_activity_wrapper,
        )

        monkeypatch.setenv("ATLAN_POOL_HEAVY_QUEUE", "custom-heavy-queue")
        monkeypatch.setenv("ATLAN_TASK_QUEUE", "qi-app-queue")

        with patch(
            "application_sdk.execution._temporal.app_workflow.execute_activity_with_eviction_retry",
            new_callable=AsyncMock,
        ) as mock_exec:
            mock_exec.return_value = MagicMock()
            wrapper = _create_task_activity_wrapper(
                app_name="qi-app",
                task_name="analyse-heavy",
                timeout_seconds=600,
                retry_max_attempts=3,
                retry_max_interval_seconds=30,
                output_type=SimpleOutput,
                context_data={"run_id": "r1", "correlation_id": "c1"},
                pool="heavy",
            )
            import asyncio

            asyncio.run(wrapper(MagicMock()))

        assert mock_exec.call_args.kwargs["task_queue"] == "custom-heavy-queue"

    def test_no_pool_no_task_queue_kwarg(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Wrapper without pool passes no task_queue kwarg (backward-compatible)."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from application_sdk.execution._temporal.app_workflow import (
            _create_task_activity_wrapper,
        )

        with patch(
            "application_sdk.execution._temporal.app_workflow.execute_activity_with_eviction_retry",
            new_callable=AsyncMock,
        ) as mock_exec:
            mock_exec.return_value = MagicMock()
            wrapper = _create_task_activity_wrapper(
                app_name="qi-app",
                task_name="analyse",
                timeout_seconds=600,
                retry_max_attempts=3,
                retry_max_interval_seconds=30,
                output_type=SimpleOutput,
                context_data={"run_id": "r1", "correlation_id": "c1"},
            )
            import asyncio

            asyncio.run(wrapper(MagicMock()))

        assert "task_queue" not in mock_exec.call_args.kwargs

    def test_pool_uppercase_raises_error(self) -> None:
        """@task(pool='HotPool') raises TaskDeclarationError — pool must be lowercase kebab-case."""
        with pytest.raises(TaskDeclarationError, match="lowercase kebab-case"):

            class MyApp:
                @task(pool="HotPool")
                async def my_task(self, input: SimpleInput) -> SimpleOutput:
                    return SimpleOutput()

    def test_pool_empty_string_raises_error(self) -> None:
        """@task(pool='') raises TaskDeclarationError."""
        with pytest.raises(TaskDeclarationError, match="empty or whitespace"):

            class MyApp:
                @task(pool="")
                async def my_task(self, input: SimpleInput) -> SimpleOutput:
                    return SimpleOutput()

    def test_pool_whitespace_only_raises_error(self) -> None:
        """@task(pool='  ') raises TaskDeclarationError."""
        with pytest.raises(TaskDeclarationError, match="empty or whitespace"):

            class MyApp:
                @task(pool="  ")
                async def my_task(self, input: SimpleInput) -> SimpleOutput:
                    return SimpleOutput()

    def test_pool_trailing_dash_raises_error(self) -> None:
        """@task(pool='pool-') raises TaskDeclarationError — trailing dash is not kebab-case."""
        with pytest.raises(TaskDeclarationError, match="lowercase kebab-case"):

            class MyApp:
                @task(pool="pool-")
                async def my_task(self, input: SimpleInput) -> SimpleOutput:
                    return SimpleOutput()

    def test_pool_consecutive_dashes_raises_error(self) -> None:
        """@task(pool='pool--name') raises TaskDeclarationError — consecutive dashes rejected."""
        with pytest.raises(TaskDeclarationError, match="lowercase kebab-case"):

            class MyApp:
                @task(pool="pool--name")
                async def my_task(self, input: SimpleInput) -> SimpleOutput:
                    return SimpleOutput()

    def test_pool_valid_kebab_with_hyphen_accepted(self) -> None:
        """@task(pool='cold-tier') is valid kebab-case."""

        class MyApp:
            @task(pool="cold-tier")
            async def my_task(self, input: SimpleInput) -> SimpleOutput:
                return SimpleOutput()

        metadata = get_task_metadata(MyApp.my_task)
        assert metadata is not None
        assert metadata.pool == "cold-tier"

    def test_pool_hyphen_normalised_to_underscore_in_env_key(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """pool='cold-tier' resolves ATLAN_POOL_COLD_TIER_QUEUE, not ATLAN_POOL_COLD-TIER_QUEUE."""
        from unittest.mock import AsyncMock, MagicMock, patch

        from application_sdk.execution._temporal.app_workflow import (
            _create_task_activity_wrapper,
        )

        monkeypatch.setenv("ATLAN_POOL_COLD_TIER_QUEUE", "explicit-cold-queue")
        monkeypatch.setenv("ATLAN_TASK_QUEUE", "base-queue")

        with patch(
            "application_sdk.execution._temporal.app_workflow.execute_activity_with_eviction_retry",
            new_callable=AsyncMock,
        ) as mock_exec:
            mock_exec.return_value = MagicMock()
            wrapper = _create_task_activity_wrapper(
                app_name="qi-app",
                task_name="cold-export",
                timeout_seconds=600,
                retry_max_attempts=3,
                retry_max_interval_seconds=30,
                output_type=SimpleOutput,
                context_data={"run_id": "r1", "correlation_id": "c1"},
                pool="cold-tier",
            )
            import asyncio

            asyncio.run(wrapper(MagicMock()))

        assert mock_exec.call_args.kwargs["task_queue"] == "explicit-cold-queue"


class TestTaskPoolChartEnv:
    """Pool routing under the env the `atlan-app` chart actually sets.

    The chart sets neither ``ATLAN_POOL_<POOL>_QUEUE`` nor ``ATLAN_TASK_QUEUE``.
    It sets ``ATLAN_APPLICATION_NAME`` + ``ATLAN_DEPLOYMENT_NAME``, and renders a
    pool's queue as ``atlan-<app>-<deployment>-<pool>``. Before the
    ``task_queue_from_env`` fallback, every chart-deployed ``@task(pool=...)``
    resolved to ``None`` and its activities silently ran on the workflow's
    default queue — the dedicated pool idle while the main worker absorbed the
    load it existed to offload.
    """

    @staticmethod
    def _chart_env(monkeypatch: pytest.MonkeyPatch) -> None:
        """Exactly the queue-relevant env a chart-deployed pool pod receives."""
        monkeypatch.delenv("ATLAN_POOL_HEAVY_QUEUE", raising=False)
        monkeypatch.delenv("ATLAN_TASK_QUEUE", raising=False)
        monkeypatch.setenv("ATLAN_APPLICATION_NAME", "automation-engine")
        monkeypatch.setenv("ATLAN_DEPLOYMENT_NAME", "default")

    def test_pool_queue_matches_the_chart_derivation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Derived queue is byte-identical to the chart's own formula.

        The chart renders ``atlan-%s-%s-%s`` from name/deploymentName/pool
        (``subcharts/atlan-app/templates/deployment.yaml``). Pinning the literal
        here is the point: if either side's formula changes, routed activities
        land on a queue no worker polls, and that is invisible at deploy time.
        """
        from application_sdk.app.registry import resolve_pool_queue

        self._chart_env(monkeypatch)
        assert resolve_pool_queue("heavy") == "atlan-automation-engine-default-heavy"

    def test_hyphenated_pool_name_survives_derivation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A kebab-case pool key is appended verbatim, not underscore-normalised.

        Underscore normalisation applies only to the env-var KEY lookup; the
        queue itself keeps the hyphen so it matches the chart, which interpolates
        the pool name straight into the queue string.
        """
        from application_sdk.app.registry import resolve_pool_queue

        self._chart_env(monkeypatch)
        monkeypatch.delenv("ATLAN_POOL_COLD_TIER_QUEUE", raising=False)
        assert (
            resolve_pool_queue("cold-tier")
            == "atlan-automation-engine-default-cold-tier"
        )

    def test_explicit_env_still_outranks_the_chart_derivation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The new fallback is last, so it cannot shadow an explicit override."""
        from application_sdk.app.registry import resolve_pool_queue

        self._chart_env(monkeypatch)
        monkeypatch.setenv("ATLAN_POOL_HEAVY_QUEUE", "operator-pinned-queue")
        assert resolve_pool_queue("heavy") == "operator-pinned-queue"

    def test_atlan_task_queue_still_outranks_the_chart_derivation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An explicit base queue keeps winning over the derived one."""
        from application_sdk.app.registry import resolve_pool_queue

        self._chart_env(monkeypatch)
        monkeypatch.setenv("ATLAN_TASK_QUEUE", "local-dev-queue")
        assert resolve_pool_queue("heavy") == "local-dev-queue-heavy"

    def test_no_app_name_still_returns_none(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Nothing nameable in the env → None, not a manufactured queue.

        ``derive_task_queue`` refuses to invent a queue without an app name, and
        the fallback must not paper over that with a bare ``-heavy``.
        """
        from application_sdk.app.registry import resolve_pool_queue

        monkeypatch.delenv("ATLAN_POOL_HEAVY_QUEUE", raising=False)
        monkeypatch.delenv("ATLAN_TASK_QUEUE", raising=False)
        monkeypatch.delenv("ATLAN_APPLICATION_NAME", raising=False)
        monkeypatch.delenv("ATLAN_DEPLOYMENT_NAME", raising=False)
        assert resolve_pool_queue("heavy") is None

    def test_app_name_without_deployment_drops_the_prefix(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """App name alone derives the bare ``{app}`` base, per derive_task_queue."""
        from application_sdk.app.registry import resolve_pool_queue

        monkeypatch.delenv("ATLAN_POOL_HEAVY_QUEUE", raising=False)
        monkeypatch.delenv("ATLAN_TASK_QUEUE", raising=False)
        monkeypatch.delenv("ATLAN_DEPLOYMENT_NAME", raising=False)
        monkeypatch.setenv("ATLAN_APPLICATION_NAME", "automation-engine")
        assert resolve_pool_queue("heavy") == "automation-engine-heavy"

    def test_dispatch_path_routes_to_the_chart_queue(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """End-to-end through the real wrapper, not just the resolver.

        Calls _create_task_activity_wrapper so closure capture and kwarg
        threading are covered too — the resolver being right is not the same as
        the dispatched activity carrying the right queue.
        """
        from unittest.mock import AsyncMock, MagicMock, patch

        from application_sdk.execution._temporal.app_workflow import (
            _create_task_activity_wrapper,
        )

        self._chart_env(monkeypatch)

        with patch(
            "application_sdk.execution._temporal.app_workflow.execute_activity_with_eviction_retry",
            new_callable=AsyncMock,
        ) as mock_exec:
            mock_exec.return_value = MagicMock()
            wrapper = _create_task_activity_wrapper(
                app_name="automation-engine",
                task_name="analyse-heavy",
                timeout_seconds=600,
                retry_max_attempts=3,
                retry_max_interval_seconds=30,
                output_type=SimpleOutput,
                context_data={"run_id": "r1", "correlation_id": "c1"},
                pool="heavy",
            )
            import asyncio

            asyncio.run(wrapper(MagicMock()))

        assert (
            mock_exec.call_args.kwargs["task_queue"]
            == "atlan-automation-engine-default-heavy"
        )


def test_no_runtime_message_tells_authors_to_define_a_dataclass() -> None:
    """Input and Output are pydantic models; no declaration error may say dataclass.

    Scans ``application_sdk/app`` and the workflow decorator checks in
    ``execution/_temporal/app_workflow.py``, the places that raise these errors.
    """
    import application_sdk

    root = Path(application_sdk.__file__).parent
    files = [
        *sorted((root / "app").rglob("*.py")),
        root / "execution" / "_temporal" / "app_workflow.py",
    ]
    pattern = re.compile(r"Define a (dedicated )?dataclass|Input dataclass\.")
    offenders = [
        f"{path.relative_to(root)}:{lineno}"
        for path in files
        for lineno, line in enumerate(path.read_text().splitlines(), 1)
        if pattern.search(line)
    ]
    assert offenders == []
