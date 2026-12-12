"""Unit tests for ``tests/integration/_query_poll.query_until``.

The integration call sites only exercise the success path. These drive the
helper through its final attempt with a fake handle and a fake clock, so the
deadline failure and its diagnostic are covered without a Temporal server.
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from temporalio.client import WorkflowHandle, WorkflowQueryFailedError
from temporalio.service import RPCError, RPCStatusCode

from application_sdk.testing.harness._poll import fake_clock
from tests.integration._query_poll import query_until


class _FakeHandle:
    """Answers each ``query`` call from a scripted list; repeats the last item."""

    id = "wf-fake"

    def __init__(self, *answers: dict[str, Any] | BaseException) -> None:
        self._answers = list(answers)
        self.calls = 0

    async def query(self, name: str) -> dict[str, Any]:
        answer = self._answers[min(self.calls, len(self._answers) - 1)]
        self.calls += 1
        if isinstance(answer, BaseException):
            raise answer
        return answer


async def test_returns_first_result_the_predicate_accepts() -> None:
    handle = _FakeHandle(
        RPCError("not ready", RPCStatusCode.UNAVAILABLE, b""),
        {"state": "starting"},
        {"state": "running"},
    )
    with fake_clock():
        result = await query_until(
            cast("WorkflowHandle[Any, Any]", handle),
            "get_state",
            lambda s: s["state"] == "running",
            timeout_seconds=5.0,
        )
    assert result == {"state": "running"}
    assert handle.calls == 3


async def test_raises_with_last_result_when_predicate_never_accepts() -> None:
    handle = _FakeHandle({"state": "starting"})
    with fake_clock(), pytest.raises(AssertionError) as exc_info:
        await query_until(
            cast("WorkflowHandle[Any, Any]", handle),
            "get_state",
            lambda s: s["state"] == "running",
            timeout_seconds=1.0,
        )
    message = str(exc_info.value)
    assert "query 'get_state' not ready" in message
    assert "{'state': 'starting'}" in message
    # 0.1 s interval inside a 1.0 s budget: the loop probes, then stops.
    assert handle.calls >= 2


async def test_raises_with_last_error_when_query_keeps_failing() -> None:
    handle = _FakeHandle(WorkflowQueryFailedError("no workflow task yet"))
    with fake_clock(), pytest.raises(AssertionError) as exc_info:
        await query_until(
            cast("WorkflowHandle[Any, Any]", handle),
            "get_state",
            lambda s: True,
            timeout_seconds=1.0,
        )
    assert "no workflow task yet" in str(exc_info.value)


async def test_does_not_retry_unexpected_errors() -> None:
    handle = _FakeHandle(KeyError("boom"))
    with fake_clock(), pytest.raises(KeyError):
        await query_until(
            cast("WorkflowHandle[Any, Any]", handle),
            "get_state",
            lambda s: True,
            timeout_seconds=1.0,
        )
    assert handle.calls == 1
