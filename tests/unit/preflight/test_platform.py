"""Platform checks: the one storage downgrade rule and the never-raise base (FND-4116)."""

from __future__ import annotations

import pytest

from application_sdk.errors.leaves import (
    DependencyUnavailableError,
    PreconditionError,
)
from application_sdk.handler.contracts import (
    PreflightCheck,
    PreflightOutput,
    PreflightStatus,
)
from application_sdk.preflight.platform import (
    StoragePlatformCheck,
    downgrade_on_storage_failure,
)
from application_sdk.preflight.runner import RunBudget

_STORE = DependencyUnavailableError(
    message="store down", service="object_store"
).to_failure_details()


class TestDowngradeRule:
    @pytest.mark.parametrize("status", ["READY", "PARTIAL"])
    def test_a_proceeding_verdict_becomes_not_ready_on_the_store(
        self, status: str
    ) -> None:
        handler_error = PreconditionError(message="advisory").to_failure_details()
        result = PreflightOutput(
            status=PreflightStatus[status], message="ok", error=handler_error
        )
        assert downgrade_on_storage_failure(result, _STORE) is True
        assert result.status is PreflightStatus.NOT_READY
        # Pinned unconditionally: the store is why the verdict is NOT_READY.
        assert result.error == _STORE
        assert result.message == "ok"

    def test_a_message_is_pinned_only_when_given(self) -> None:
        result = PreflightOutput(status=PreflightStatus.READY, message="ok")
        downgrade_on_storage_failure(result, _STORE, message="store down")
        assert result.message == "store down"

    def test_a_not_ready_verdict_keeps_its_own_reason(self) -> None:
        own = PreconditionError(message="source down").to_failure_details()
        result = PreflightOutput(
            status=PreflightStatus.NOT_READY, message="source down", error=own
        )
        assert downgrade_on_storage_failure(result, _STORE, message="x") is False
        assert result.error == own
        assert result.message == "source down"


class _Raising(StoragePlatformCheck):
    def __init__(self) -> None:
        self.recorded: list[Exception] = []

    async def _append(self, result: PreflightOutput, budget: RunBudget) -> bool:
        raise RuntimeError("checker broke")

    def _could_not_check(self, result: PreflightOutput, exc: Exception) -> None:
        self.recorded.append(exc)
        result.checks.append(PreflightCheck(name="unverified", passed=False))


class TestStoragePlatformCheck:
    async def test_a_checker_that_raises_leaves_the_verdict_and_says_so(
        self,
    ) -> None:
        check = _Raising()
        result = PreflightOutput(status=PreflightStatus.READY)
        failed = await check.append(result, RunBudget(seconds=30, started=0.0))
        assert failed is False
        assert result.status is PreflightStatus.READY
        assert [c.name for c in result.checks] == ["unverified"]
        assert isinstance(check.recorded[0], RuntimeError)

    async def test_a_failing_record_is_not_a_raise(self) -> None:
        class _RecordRaises(_Raising):
            def _could_not_check(self, result, exc) -> None:
                raise RuntimeError("cannot record")

        result = PreflightOutput(status=PreflightStatus.READY)
        assert (
            await _RecordRaises().append(result, RunBudget(seconds=30, started=0.0))
            is False
        )

    def test_it_reserves_nothing_by_default(self) -> None:
        assert _Raising().reserve_seconds(100.0) == 0.0
