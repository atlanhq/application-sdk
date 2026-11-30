"""P2: Error handling and retry tests.

Verifies that NonRetryableError stops immediately — no task retry and no
workflow retry — retryable errors are retried correctly, and custom
RetryPolicy settings are honoured.

Requires a running Temporal dev server (see conftest.py).
"""

from datetime import timedelta
from typing import Annotated
from uuid import uuid4

import pytest
from pydantic import Field
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError

from application_sdk.app.base import App, NonRetryableError
from application_sdk.app.context import AppContext
from application_sdk.app.task import task
from application_sdk.contracts.base import Input, MaxItems, Output
from application_sdk.execution.retry import NO_RETRY, RetryPolicy

# Module-level counter dict — shared between the test and activity code.
# Activities run outside the workflow sandbox, so they see this same dict.
_attempt_counters: dict[str, int] = {}

# ---------------------------------------------------------------------------
# App/Input/Output classes at module level (see test_core_execution.py header).
# ---------------------------------------------------------------------------


class NRInput(Input):
    test_id: str = ""


class NROutput(Output):
    pass


class NonRetryableApp(App):
    @task
    async def do_work(self, input: NRInput) -> NROutput:
        _attempt_counters[input.test_id] = _attempt_counters.get(input.test_id, 0) + 1
        raise NonRetryableError("Deterministic failure — do not retry")

    async def run(self, input: NRInput) -> NROutput:
        return await self.do_work(input)


class RetryInput(Input):
    test_id: str = ""


class RetryOutput(Output):
    attempts: int = 0


class RetryApp(App):
    @task(retry_max_attempts=3, retry_max_interval_seconds=1)
    async def do_work(self, input: RetryInput) -> RetryOutput:
        _attempt_counters[input.test_id] = _attempt_counters.get(input.test_id, 0) + 1
        if _attempt_counters[input.test_id] < 3:
            raise ValueError("Not ready yet — will retry")
        return RetryOutput(attempts=_attempt_counters[input.test_id])

    async def run(self, input: RetryInput) -> RetryOutput:
        return await self.do_work(input)


class CustomRetryInput(Input):
    test_id: str = ""


class CustomRetryOutput(Output):
    attempts: int = 0


_custom_policy = RetryPolicy(
    max_attempts=2,
    initial_interval=timedelta(milliseconds=100),
    max_interval=timedelta(seconds=1),
)


class CustomRetryApp(App):
    @task(retry_policy=_custom_policy)
    async def do_work(self, input: CustomRetryInput) -> CustomRetryOutput:
        _attempt_counters[input.test_id] = _attempt_counters.get(input.test_id, 0) + 1
        if _attempt_counters[input.test_id] < 2:
            raise ValueError("First attempt fails")
        return CustomRetryOutput(attempts=_attempt_counters[input.test_id])

    async def run(self, input: CustomRetryInput) -> CustomRetryOutput:
        return await self.do_work(input)


class OversizedInput(Input):
    test_id: str = ""


class OversizedOutput(Output):
    # Declared bound, not enforced on validation: 3,000 rows of 1 KB stay under
    # it while the encoded result (~3 MB) is over Temporal's 2 MiB limit.
    rows: Annotated[list[str], MaxItems(10_000)] = Field(default_factory=list)


class OversizedResultApp(App):
    @task(retry_max_attempts=3, retry_max_interval_seconds=1)
    async def do_work(self, input: OversizedInput) -> OversizedOutput:
        _attempt_counters[input.test_id] = _attempt_counters.get(input.test_id, 0) + 1
        return OversizedOutput(rows=["x" * 1000] * 3000)

    async def run(self, input: OversizedInput) -> OversizedOutput:
        return await self.do_work(input)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
async def test_non_retryable_error_stops_immediately(
    run_worker, executor, reregister_app
):
    """P2.1: NonRetryableError ends the run after one attempt, even under a
    workflow-level RetryPolicy: the failure is non-retryable at the top level,
    so Temporal neither retries the task nor re-runs the workflow."""
    test_id = uuid4().hex
    _attempt_counters[test_id] = 0

    reregister_app(NonRetryableApp)
    async with run_worker():
        context = AppContext(app_name=NonRetryableApp._app_name, app_version="1.0.0")
        with pytest.raises(WorkflowFailureError) as exc_info:
            await executor.execute(
                NonRetryableApp,
                NRInput(test_id=test_id),
                context=context,
                retry_policy=RetryPolicy(max_attempts=5),
            )

    # "Deterministic failure" is in Temporal's cause chain, not the top-level
    # WorkflowFailureError message — walk the chain to verify.
    cause: BaseException | None = exc_info.value
    while cause is not None:
        if "Deterministic failure" in str(cause):
            break
        cause = getattr(cause, "cause", None) or cause.__cause__
    assert cause is not None, "Expected 'Deterministic failure' in exception chain"

    top = exc_info.value.cause
    assert isinstance(top, ApplicationError) and top.non_retryable, (
        f"workflow failure must be non-retryable at the top level, got {top!r}"
    )
    # One task run per workflow attempt (the task itself is never retried), so
    # this counts workflow attempts: 1, not the policy's max_attempts=5.
    assert _attempt_counters[test_id] == 1


@pytest.mark.integration
async def test_retryable_error_succeeds_on_third_attempt(
    run_worker, executor, reregister_app
):
    """P2.2: Task with retry_max_attempts=3 retries twice and succeeds on third."""
    test_id = uuid4().hex
    _attempt_counters[test_id] = 0

    reregister_app(RetryApp)
    async with run_worker():
        context = AppContext(app_name=RetryApp._app_name, app_version="1.0.0")
        result = await executor.execute(
            RetryApp,
            RetryInput(test_id=test_id),
            context=context,
            retry_policy=NO_RETRY,
        )
    assert result.attempts == 3


@pytest.mark.integration
async def test_custom_retry_policy_propagation(run_worker, executor, reregister_app):
    """P2.3: Custom RetryPolicy with max_attempts=2 retries once and succeeds."""
    test_id = uuid4().hex
    _attempt_counters[test_id] = 0

    reregister_app(CustomRetryApp)
    async with run_worker():
        context = AppContext(app_name=CustomRetryApp._app_name, app_version="1.0.0")
        result = await executor.execute(
            CustomRetryApp,
            CustomRetryInput(test_id=test_id),
            context=context,
            retry_policy=NO_RETRY,
        )
    assert result.attempts == 2


@pytest.mark.integration
async def test_oversized_task_result_fails_without_retry(
    run_worker, executor, reregister_app
):
    """A task result over Temporal's payload limit fails once, not per attempt.

    temporalio's worker refuses the upload with ``PayloadsTooLarge``, marked
    retryable; rerunning the task returns the same result, so the SDK makes the
    type non-retryable in every retry policy it builds.
    """
    test_id = uuid4().hex
    _attempt_counters[test_id] = 0

    reregister_app(OversizedResultApp)
    async with run_worker():
        context = AppContext(app_name=OversizedResultApp._app_name, app_version="1.0.0")
        with pytest.raises(WorkflowFailureError) as exc_info:
            await executor.execute(
                OversizedResultApp,
                OversizedInput(test_id=test_id),
                context=context,
                retry_policy=NO_RETRY,
            )

    cause: BaseException | None = exc_info.value
    while cause is not None:
        if isinstance(cause, ApplicationError) and cause.type == "PayloadsTooLarge":
            break
        cause = getattr(cause, "cause", None) or cause.__cause__
    assert cause is not None, "Expected PayloadsTooLarge in the failure chain"
    assert _attempt_counters[test_id] == 1
