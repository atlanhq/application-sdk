"""TemporalExecutorBackend.start hands Temporal the caller's workflow retry policy.

Split from ``test_backend.py`` (at the module line limit). A start that drops
the policy runs the workflow under Temporal's default, so a caller's attempt
cap or non-retryable error list silently stops applying.
"""

from __future__ import annotations

from datetime import timedelta
from unittest import mock

from application_sdk.execution._temporal.backend import TemporalExecutorBackend
from application_sdk.execution.retry import RetryPolicy, _to_temporal_retry_policy


class _App:
    _app_name = "starter"
    _output_type = None
    _app_metadata = mock.MagicMock(entry_points={})


class _Input:
    workflow_id: str = ""
    correlation_id: str = ""


async def test_start_passes_the_callers_retry_policy() -> None:
    client = mock.MagicMock()
    client.start_workflow = mock.AsyncMock(return_value=mock.MagicMock(id="wf"))
    backend = TemporalExecutorBackend(client=client)
    policy = RetryPolicy(
        max_attempts=7,
        initial_interval=timedelta(seconds=3),
        max_interval=timedelta(seconds=30),
        backoff_coefficient=1.5,
        non_retryable_errors=("ValueError",),
    )

    await backend.start(
        _App,
        _Input(),
        context=mock.MagicMock(app_name="starter", correlation_id="c"),
        retry_policy=policy,
    )

    sent = client.start_workflow.await_args.kwargs["retry_policy"]
    assert sent == _to_temporal_retry_policy(policy)
    assert sent.maximum_attempts == 7
