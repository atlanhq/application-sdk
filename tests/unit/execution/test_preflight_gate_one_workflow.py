"""``App.one_workflow_per_connection``: the gate refuses a second published workflow.

The check blocks in every gate mode, and a failed look at the automation engine
blocks on the final attempt instead of failing open, because two workflows saving
one connection's state corrupt it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import timedelta
from typing import Any, ClassVar
from unittest import mock

import pytest

from application_sdk.app.base import App
from application_sdk.common.published_workflows import (
    OtherPublishedWorkflows,
    WorkflowListContractError,
    WorkflowListUnavailableError,
)
from application_sdk.errors.leaves import DependencyUnavailableError
from application_sdk.execution._temporal import preflight_gate as _gate_module
from application_sdk.execution._temporal.preflight_gate import (
    PREFLIGHT_FAILED_ERROR_TYPE,
    PREFLIGHT_NO_VERDICT_ERROR_TYPE,
    PreflightGateInput,
    PreflightGateMode,
    build_preflight_gate_activity,
)
from application_sdk.execution._temporal.worker import create_worker
from application_sdk.execution.errors import ApplicationError
from application_sdk.handler.base import DefaultHandler
from application_sdk.handler.contracts import PreflightOutput, PreflightStatus
from application_sdk.templates.contracts.sql_metadata import ExtractionInput
from application_sdk.testing.preflight import PreflightOutcomeCapture
from tests.unit.execution._worker_support import (
    _make_mock_client,
    _WorkerInput,
    _WorkerOutput,
)

_GATE = "application_sdk.execution._temporal.preflight_gate"
_QN = "default/example/1700000000"
_MAPPING = {"miner": "example-miner"}
_OWN = "example-miner-own"
_OTHER = "example-miner-other"


def _found(
    *slugs: str,
    exclude: str | None = _OWN,
    self_matched: bool = True,
    self_seen: bool | None = None,
    complete: bool = True,
) -> OtherPublishedWorkflows:
    """A real walk result: ``slugs`` are the matches other than ``exclude``.

    ``self_seen`` defaults to ``self_matched``: a workflow the walk matched is
    on the list.
    """
    matched = self_matched if exclude is not None else False
    return OtherPublishedWorkflows(
        slugs=slugs,
        exclude_slug=exclude,
        self_seen=(matched if self_seen is None else self_seen)
        if exclude is not None
        else False,
        self_matched=matched,
        complete=complete,
        pages_read=2,
        workflows_seen=20,
        passes=1 if not complete else 2,
    )


@pytest.fixture(params=[PreflightGateMode.HARD, PreflightGateMode.SOFT])
def mode(request: pytest.FixtureRequest) -> PreflightGateMode:
    return request.param


def _input(
    *, entrypoint: str = "miner", slug: str = _OWN, qn: str | None = _QN
) -> PreflightGateInput:
    connection = {"typeName": "Connection", "attributes": {"qualifiedName": qn}}
    fields: dict[str, Any] = {"connection": connection} if qn else {}
    gate_input = PreflightGateInput.from_extraction_input(
        ExtractionInput.model_validate(fields), entrypoint
    )
    return gate_input.model_copy(update={"workflow_slug": slug})


def _handler() -> DefaultHandler:
    handler = DefaultHandler()
    handler.preflight_check = mock.AsyncMock(  # type: ignore[method-assign]
        return_value=PreflightOutput(status=PreflightStatus.READY)
    )
    return handler


def _infra(*, single_store: bool = True) -> mock.MagicMock:
    infra = mock.MagicMock()
    infra.single_store = single_store
    return infra


def _run(
    walk: mock.AsyncMock,
    *,
    infra: mock.MagicMock | None = None,
    attempt: int | None = None,
):
    """Patch the walk, the infrastructure and (optionally) the attempt number."""
    resolver = mock.MagicMock()
    resolver.resolve_raw = mock.AsyncMock(return_value={})
    patches = [
        mock.patch(f"{_GATE}.other_published_workflows", walk),
        mock.patch(
            f"{_GATE}.get_infrastructure",
            return_value=infra if infra is not None else _infra(),
        ),
        mock.patch(f"{_GATE}.CredentialResolver", return_value=resolver),
    ]
    if attempt is not None:
        info = mock.MagicMock()
        info.attempt = attempt
        info.start_to_close_timeout = timedelta(seconds=10)
        patches.append(mock.patch(f"{_GATE}.activity.info", return_value=info))
    return _Stack(patches)


class _Stack:
    def __init__(self, patches: list[Any]) -> None:
        self._patches = patches

    def __enter__(self) -> None:
        for p in self._patches:
            p.start()

    def __exit__(self, *exc: object) -> None:
        for p in reversed(self._patches):
            p.stop()


def _gate(handler: DefaultHandler, mode: PreflightGateMode, mapping=_MAPPING):
    return build_preflight_gate_activity(
        handler,
        app_name="myapp",
        mode=mode,
        budget_seconds=5,
        attempts=2,
        one_workflow_per_connection=mapping,
    )


class TestAnotherWorkflowBlocks:
    async def test_blocks_in_every_mode_and_names_the_other_slug(
        self,
        mode: PreflightGateMode,
        capture_preflight_outcomes: PreflightOutcomeCapture,
    ) -> None:
        handler = _handler()
        walk = mock.AsyncMock(return_value=_found(_OTHER, complete=False))
        with _run(walk), pytest.raises(ApplicationError) as exc_info:
            await _gate(handler, mode)(_input())

        assert exc_info.value.type == PREFLIGHT_FAILED_ERROR_TYPE
        assert exc_info.value.non_retryable
        row = capture_preflight_outcomes.one
        assert row["outcome"] == "blocked"
        assert _OTHER in row["failure.message"]
        assert "Keep one and delete the others" in row["failure.message"]
        walk.assert_awaited_once_with(_QN, "example-miner", exclude_slug=_OWN)
        handler.preflight_check.assert_not_called()

    async def test_only_our_own_workflow_proceeds(
        self, mode: PreflightGateMode
    ) -> None:
        handler = _handler()
        with _run(mock.AsyncMock(return_value=_found())):
            result = await _gate(handler, mode)(_input())
        assert result.status is PreflightStatus.READY
        handler.preflight_check.assert_awaited_once()

    async def test_without_a_slug_one_match_blocks(self) -> None:
        handler = _handler()
        walk = mock.AsyncMock(return_value=_found(_OWN, exclude=None))
        with _run(walk), pytest.raises(ApplicationError) as exc_info:
            await _gate(handler, PreflightGateMode.SOFT)(_input(slug=""))

        assert exc_info.value.type == PREFLIGHT_FAILED_ERROR_TYPE
        assert _OWN in exc_info.value.message
        walk.assert_awaited_once_with(_QN, "example-miner", exclude_slug=None)
        handler.preflight_check.assert_not_called()

    async def test_without_a_slug_two_matches_block(self) -> None:
        walk = mock.AsyncMock(
            return_value=_found(_OWN, _OTHER, exclude=None, complete=False)
        )
        with _run(walk), pytest.raises(ApplicationError):
            await _gate(_handler(), PreflightGateMode.SOFT)(_input(slug=""))


class TestTheCheckIsSkipped:
    @pytest.mark.parametrize(
        ("mapping", "gate_input", "infra"),
        [
            ({}, _input(), None),
            (_MAPPING, _input(entrypoint="miner-qh"), None),
            (_MAPPING, _input(qn=None), None),
            (_MAPPING, _input(), _infra(single_store=False)),
        ],
        ids=["empty-mapping", "entrypoint-not-listed", "no-qualified-name", "sdr"],
    )
    async def test_the_engine_is_never_asked(
        self,
        mapping: dict[str, str],
        gate_input: PreflightGateInput,
        infra: mock.MagicMock | None,
        mode: PreflightGateMode,
    ) -> None:
        handler = _handler()
        walk = mock.AsyncMock(return_value=_found(_OTHER))
        with _run(walk, infra=infra):
            result = await _gate(handler, mode, mapping)(gate_input)
        assert result.status is PreflightStatus.READY
        walk.assert_not_called()
        handler.preflight_check.assert_awaited_once()

    async def test_default_argument_is_off(self) -> None:
        walk = mock.AsyncMock(return_value=_found(_OTHER))
        gate = build_preflight_gate_activity(
            _handler(), app_name="myapp", budget_seconds=5
        )
        with _run(walk):
            await gate(_input())
        walk.assert_not_called()


class TestAFailedLookDoesNotFailOpen:
    async def test_non_final_attempt_retries(self) -> None:
        walk = mock.AsyncMock(side_effect=DependencyUnavailableError(message="down"))
        handler = _handler()
        with _run(walk, attempt=1), pytest.raises(ApplicationError) as exc_info:
            await _gate(handler, PreflightGateMode.SOFT)(_input())
        assert exc_info.value.type != PREFLIGHT_FAILED_ERROR_TYPE
        assert exc_info.value.type != PREFLIGHT_NO_VERDICT_ERROR_TYPE
        assert not exc_info.value.non_retryable
        handler.preflight_check.assert_not_called()

    async def test_final_attempt_blocks_even_in_soft_mode(
        self, capture_preflight_outcomes: PreflightOutcomeCapture
    ) -> None:
        walk = mock.AsyncMock(side_effect=DependencyUnavailableError(message="down"))
        handler = _handler()
        with _run(walk, attempt=2), pytest.raises(ApplicationError) as exc_info:
            await _gate(handler, PreflightGateMode.SOFT)(_input())
        assert exc_info.value.type == PREFLIGHT_FAILED_ERROR_TYPE
        assert exc_info.value.non_retryable
        assert capture_preflight_outcomes.one["outcome"] == "blocked"
        handler.preflight_check.assert_not_called()

    async def test_a_walk_that_outlives_its_share_of_the_budget_is_a_failed_look(
        self,
    ) -> None:
        async def _hang(*_: Any, **__: Any) -> OtherPublishedWorkflows:
            await asyncio.sleep(60)
            return _found()

        # A 1s budget caps the walk at 0.5s; without the cap this sleeps a minute.
        gate = build_preflight_gate_activity(
            _handler(),
            app_name="myapp",
            mode=PreflightGateMode.SOFT,
            budget_seconds=1,
            attempts=2,
            one_workflow_per_connection=_MAPPING,
        )
        with (
            _run(mock.AsyncMock(side_effect=_hang), attempt=2),
            pytest.raises(ApplicationError) as exc_info,
        ):
            await gate(_input())
        assert exc_info.value.type == PREFLIGHT_FAILED_ERROR_TYPE


class TestTheWalkResultIsReadNotTruthTested:
    async def test_a_lone_match_without_a_slug_names_it(self) -> None:
        # A run with no slug blocks on one match, though has_overlap needs two.
        with _run(mock.AsyncMock(return_value=_found(_OWN, exclude=None))):
            with pytest.raises(ApplicationError) as exc_info:
                await _gate(_handler(), PreflightGateMode.SOFT)(_input(slug=""))
        assert f"({_OWN})" in exc_info.value.message

    async def test_no_match_without_a_slug_proceeds(self) -> None:
        # No self match to expect: a local or manual run's workflow is unpublished.
        handler = _handler()
        with _run(mock.AsyncMock(return_value=_found(exclude=None))):
            result = await _gate(handler, PreflightGateMode.SOFT)(_input(slug=""))
        assert result.status is PreflightStatus.READY
        handler.preflight_check.assert_awaited_once()


class TestAnUntrustworthyListBlocks:
    async def test_contract_error_blocks_on_the_first_attempt(
        self,
        mode: PreflightGateMode,
        capture_preflight_outcomes: PreflightOutcomeCapture,
    ) -> None:
        walk = mock.AsyncMock(
            side_effect=WorkflowListContractError(message="page 0 was refused")
        )
        handler = _handler()
        with _run(walk, attempt=1), pytest.raises(ApplicationError) as exc_info:
            await _gate(handler, mode)(_input())
        assert exc_info.value.type == PREFLIGHT_FAILED_ERROR_TYPE
        assert exc_info.value.non_retryable
        row = capture_preflight_outcomes.one
        assert row["outcome"] == "blocked"
        assert row["reason"] == WorkflowListContractError.code
        handler.preflight_check.assert_not_called()

    async def test_unavailable_list_retries_before_the_final_attempt(self) -> None:
        walk = mock.AsyncMock(side_effect=WorkflowListUnavailableError(message="5xx"))
        with _run(walk, attempt=1), pytest.raises(ApplicationError) as exc_info:
            await _gate(_handler(), PreflightGateMode.SOFT)(_input())
        assert exc_info.value.type != PREFLIGHT_FAILED_ERROR_TYPE
        assert not exc_info.value.non_retryable

    async def test_a_walk_that_misses_our_own_workflow_blocks(
        self,
        mode: PreflightGateMode,
        capture_preflight_outcomes: PreflightOutcomeCapture,
    ) -> None:
        # The engine dispatched this run, so its workflow is published; a
        # complete walk that did not match it cannot see this app's workflows.
        handler = _handler()
        walk = mock.AsyncMock(return_value=_found(self_matched=False, self_seen=True))
        with _run(walk), pytest.raises(ApplicationError) as exc_info:
            await _gate(handler, mode)(_input())
        assert exc_info.value.type == PREFLIGHT_FAILED_ERROR_TYPE
        assert _OWN in exc_info.value.message
        row = capture_preflight_outcomes.one
        assert row["reason"] == WorkflowListContractError.code
        handler.preflight_check.assert_not_called()

    async def test_a_run_whose_workflow_is_unpublished_proceeds(
        self, mode: PreflightGateMode
    ) -> None:
        # A test run of a draft: its workflow has no published version, so the
        # walk neither sees nor matches it, and that is no sign of drift.
        handler = _handler()
        walk = mock.AsyncMock(return_value=_found(self_matched=False, self_seen=False))
        with _run(walk):
            result = await _gate(handler, mode)(_input())
        assert result.status is PreflightStatus.READY
        handler.preflight_check.assert_awaited_once()

    async def test_a_run_whose_workflow_is_unpublished_still_blocks_on_another(
        self,
    ) -> None:
        walk = mock.AsyncMock(
            return_value=_found(_OTHER, self_matched=False, self_seen=False)
        )
        with _run(walk), pytest.raises(ApplicationError) as exc_info:
            await _gate(_handler(), PreflightGateMode.SOFT)(_input())
        assert exc_info.value.type == PREFLIGHT_FAILED_ERROR_TYPE
        assert _OTHER in exc_info.value.message

    async def test_a_partial_list_without_an_overlap_blocks(self) -> None:
        walk = mock.AsyncMock(return_value=_found(complete=False))
        with _run(walk), pytest.raises(ApplicationError) as exc_info:
            await _gate(_handler(), PreflightGateMode.SOFT)(_input())
        assert exc_info.value.type == PREFLIGHT_FAILED_ERROR_TYPE


class TestTheClassVarReachesTheGate:
    @staticmethod
    def _captured(monkeypatch) -> list[Any]:
        seen: list[Any] = []
        real = _gate_module.build_preflight_gate_activity

        def spy(*args, **kwargs):
            seen.append(kwargs["one_workflow_per_connection"])
            return real(*args, **kwargs)

        with (
            mock.patch.object(_gate_module, "build_preflight_gate_activity", spy),
            mock.patch("application_sdk.execution._temporal.worker.Worker"),
        ):
            create_worker(_make_mock_client())
        return seen

    def test_declared_mapping_reaches_the_gate(self, monkeypatch) -> None:
        class _MinerApp(App):
            one_workflow_per_connection: ClassVar[Mapping[str, str]] = {
                "miner": "example-miner"
            }

            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        assert self._captured(monkeypatch) == [{"miner": "example-miner"}]

    def test_default_is_empty(self, monkeypatch) -> None:
        class _PlainApp(App):
            async def run(self, input: _WorkerInput) -> _WorkerOutput:
                return _WorkerOutput()

        assert self._captured(monkeypatch) == [{}]
