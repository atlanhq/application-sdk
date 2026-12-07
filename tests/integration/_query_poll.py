"""Poll a Temporal query until it returns the expected state.

A query sent before the workflow's first task completes can fail, and how long
that first task takes depends on the machine. Reading a query once after a fixed
sleep therefore fails on a slow or loaded runner for a timing reason. Poll it
with a deadline instead.

Updates and signals do not need this: Temporal delivers them with a workflow
task, so they wait for the worker on their own.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from temporalio.client import WorkflowHandle, WorkflowQueryFailedError
from temporalio.service import RPCError

from application_sdk.testing.harness._poll import until_deadline_async

QUERY_DEADLINE_SECONDS = 30.0
_QUERY_INTERVAL_SECONDS = 0.1


async def query_until(
    handle: WorkflowHandle[Any, Any],
    query_name: str,
    ready: Callable[[dict[str, Any]], bool],
    *,
    timeout_seconds: float = QUERY_DEADLINE_SECONDS,
) -> dict[str, Any]:
    """Run ``query_name`` on ``handle`` until ``ready`` accepts the result.

    Args:
        handle: The running workflow to query.
        query_name: The query to run.
        ready: Returns ``True`` when the query result is the state the test
            waits for. Must not raise on an early (default-valued) result.
        timeout_seconds: Total budget for the poll.

    Returns:
        The first query result that ``ready`` accepted.

    Raises:
        AssertionError: The budget ran out first. The message holds the last
            result or the last query error.
    """
    last: dict[str, Any] | BaseException | None = None
    async for attempt in until_deadline_async(
        timeout_seconds,
        _QUERY_INTERVAL_SECONDS,
        label=f"query {query_name!r} on workflow {handle.id}",
    ):
        try:
            result: dict[str, Any] = await handle.query(query_name)
        except (RPCError, WorkflowQueryFailedError) as exc:
            last = exc
        else:
            if ready(result):
                return result
            last = result
        if attempt.is_last:
            raise AssertionError(
                f"query {query_name!r} not ready after {attempt.elapsed:.1f}s "
                f"({attempt.number} attempts); last: {last!r}"
            )
    raise AssertionError("until_deadline_async yielded no attempts")
