"""``TemporalServiceReader.workflow_liveness``: real wire messages in, states out.

The descriptions are real ``DescribeWorkflowExecutionResponse`` messages run
through ``temporalio``'s own conversion, for the reason the rest of the Temporal
fakes give: a field name this code reads wrong must fail here, not agree with a
stub written the same way.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from temporalio.api.common.v1 import ActivityType
from temporalio.api.enums.v1 import (
    PendingActivityState,
    PendingWorkflowTaskState,
)
from temporalio.api.enums.v1 import WorkflowExecutionStatus as WireStatus
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.workflow.v1 import (
    PendingActivityInfo,
    PendingChildExecutionInfo,
    PendingWorkflowTaskInfo,
)

from application_sdk.testing.harness.temporal import (
    PendingTask,
    PendingTaskKind,
    PendingTaskState,
    TemporalReadFailedError,
    WorkflowLiveness,
)
from tests.unit.testing._temporal_fakes import (
    FakeTemporal,
    RPCStatusCode,
    reader_over,
    rpc_error,
    workflow_description,
)

_METASTORE = "atlan-publish-metastore"
_SCHEDULED_AT = datetime(2026, 1, 1, 7, 36, 43, tzinfo=UTC)


def _activity(
    state: PendingActivityState.ValueType,
    *,
    queue: str = _METASTORE,
    attempt: int = 1,
    started: bool = False,
) -> PendingActivityInfo:
    info = PendingActivityInfo(
        activity_id="1",
        activity_type=ActivityType(name="publish"),
        state=state,
        attempt=attempt,
    )
    info.activity_options.task_queue.CopyFrom(TaskQueue(name=queue))
    info.scheduled_time.FromDatetime(_SCHEDULED_AT)
    if started:
        info.last_started_time.FromDatetime(_SCHEDULED_AT)
    return info


_QUEUED = PendingActivityState.PENDING_ACTIVITY_STATE_SCHEDULED
_RUNNING = PendingActivityState.PENDING_ACTIVITY_STATE_STARTED


class TestPendingActivities:
    async def test_a_first_attempt_nobody_claimed_is_waiting_on_its_own_queue(
        self,
    ) -> None:
        """The activity's queue, not the workflow's: the cold pool is named."""
        fake = FakeTemporal(
            descriptions=[
                await workflow_description(
                    task_queue="atlan-publish-production",
                    history_length=70,
                    pending_activities=[_activity(_QUEUED)],
                )
            ]
        )

        reading = await reader_over(fake).workflow_liveness("run-1-publish")

        assert reading == WorkflowLiveness(
            workflow_id="wf-1",
            open=True,
            history_length=70,
            pending=(
                PendingTask(
                    kind=PendingTaskKind.ACTIVITY,
                    workflow_id="wf-1",
                    name="publish",
                    state=PendingTaskState.SCHEDULED,
                    attempt=1,
                    task_queue=_METASTORE,
                    scheduled_at=_SCHEDULED_AT,
                    ever_started=False,
                ),
            ),
            workflows_read=1,
        )
        assert reading.awaiting_worker
        assert reading.unclaimed_queues == (_METASTORE,)

    async def test_a_claimed_activity_is_not_waiting(self) -> None:
        fake = FakeTemporal(
            descriptions=[
                await workflow_description(
                    pending_activities=[_activity(_RUNNING, started=True)]
                )
            ]
        )

        reading = await reader_over(fake).workflow_liveness("wf-1")

        assert reading is not None
        assert not reading.awaiting_worker
        assert reading.unclaimed_queues == ()

    async def test_a_retry_in_backoff_is_not_waiting(self) -> None:
        """Attempt 2, ``SCHEDULED``, previously started: a worker failed it."""
        fake = FakeTemporal(
            descriptions=[
                await workflow_description(
                    pending_activities=[_activity(_QUEUED, attempt=2, started=True)]
                )
            ]
        )

        reading = await reader_over(fake).workflow_liveness("wf-1")

        assert reading is not None
        assert not reading.awaiting_worker

    async def test_an_unrecognised_state_never_counts_as_waiting(self) -> None:
        fake = FakeTemporal(
            descriptions=[
                await workflow_description(
                    pending_activities=[
                        _activity(
                            PendingActivityState.PENDING_ACTIVITY_STATE_CANCEL_REQUESTED
                        )
                    ]
                )
            ]
        )

        reading = await reader_over(fake).workflow_liveness("wf-1")

        assert reading is not None
        assert reading.pending[0].state is PendingTaskState.OTHER
        assert not reading.awaiting_worker


class TestPendingWorkflowTask:
    async def test_a_workflow_task_nobody_claimed_waits_on_the_workflow_queue(
        self,
    ) -> None:
        """A workflow whose own pool is starting: no activity has run yet."""
        task = PendingWorkflowTaskInfo(
            state=PendingWorkflowTaskState.PENDING_WORKFLOW_TASK_STATE_SCHEDULED,
            attempt=1,
        )
        fake = FakeTemporal(
            descriptions=[
                await workflow_description(
                    task_queue="atlan-publish-production",
                    workflow_type="PublishWorkflow",
                    pending_workflow_task=task,
                )
            ]
        )

        reading = await reader_over(fake).workflow_liveness("wf-1")

        assert reading is not None
        assert reading.awaiting_worker
        (pending,) = reading.pending
        assert pending.kind is PendingTaskKind.WORKFLOW_TASK
        assert pending.name == "PublishWorkflow"
        assert pending.task_queue == "atlan-publish-production"


class TestTree:
    async def test_pending_children_are_read_and_their_history_summed(self) -> None:
        fake = FakeTemporal(
            descriptions=[
                await workflow_description(
                    history_length=10,
                    pending_children=[PendingChildExecutionInfo(workflow_id="child-1")],
                ),
                await workflow_description(
                    workflow_id="child-1",
                    history_length=30,
                    pending_activities=[_activity(_QUEUED)],
                ),
            ]
        )

        reading = await reader_over(fake).workflow_liveness("wf-1")

        assert reading is not None
        assert reading.history_length == 40
        assert reading.workflows_read == 2
        assert reading.awaiting_worker
        described = [call[1][0] for call in fake.calls if call[0] == "describe"]
        assert described == ["wf-1", "child-1"]

    async def test_the_read_stops_at_max_workflows(self) -> None:
        looping = await workflow_description(
            pending_children=[PendingChildExecutionInfo(workflow_id="again")]
        )
        fake = FakeTemporal(descriptions=[looping])

        reading = await reader_over(fake).workflow_liveness("wf-1", max_workflows=3)

        assert reading is not None
        assert reading.workflows_read == 3

    async def test_a_closed_root_is_not_open(self) -> None:
        fake = FakeTemporal(
            descriptions=[
                await workflow_description(
                    status=WireStatus.WORKFLOW_EXECUTION_STATUS_COMPLETED
                )
            ]
        )

        reading = await reader_over(fake).workflow_liveness("wf-1")

        assert reading is not None
        assert not reading.open


class TestMissingAndFailing:
    async def test_a_missing_root_is_none(self) -> None:
        fake = FakeTemporal(descriptions=[rpc_error(RPCStatusCode.NOT_FOUND)])

        assert await reader_over(fake).workflow_liveness("run-1-qi") is None

    async def test_a_missing_child_is_skipped(self) -> None:
        fake = FakeTemporal(
            descriptions=[
                await workflow_description(
                    history_length=5,
                    pending_children=[PendingChildExecutionInfo(workflow_id="gone")],
                ),
                rpc_error(RPCStatusCode.NOT_FOUND),
            ]
        )

        reading = await reader_over(fake).workflow_liveness("wf-1")

        assert reading is not None
        assert reading.workflows_read == 1
        assert reading.history_length == 5

    async def test_a_denied_read_raises_rather_than_answering_empty(self) -> None:
        """An empty tree from a refused read would claim nothing is pending."""
        fake = FakeTemporal(descriptions=[rpc_error(RPCStatusCode.PERMISSION_DENIED)])

        with pytest.raises(TemporalReadFailedError):
            await reader_over(fake).workflow_liveness("wf-1")


class TestAwaitingWorker:
    def test_an_empty_tree_is_not_waiting(self) -> None:
        """Between tasks, or about to close: nothing is queued for a worker."""
        assert not WorkflowLiveness(workflow_id="wf", open=True).awaiting_worker

    def test_one_claimed_task_means_the_tree_is_being_worked_on(self) -> None:
        reading = WorkflowLiveness(
            workflow_id="wf",
            open=True,
            pending=(
                PendingTask(
                    kind=PendingTaskKind.ACTIVITY,
                    workflow_id="wf",
                    name="a",
                    state=PendingTaskState.SCHEDULED,
                    task_queue="q1",
                ),
                PendingTask(
                    kind=PendingTaskKind.ACTIVITY,
                    workflow_id="wf",
                    name="b",
                    state=PendingTaskState.STARTED,
                    task_queue="q2",
                    ever_started=True,
                ),
            ),
        )

        assert not reading.awaiting_worker
        assert reading.unclaimed_queues == ("q1",)


class TestTenantFrontendConnection:
    """The tenant route: OAuth token, IPv4-first target, hostname kept for TLS."""

    @staticmethod
    def _patch(
        monkeypatch: pytest.MonkeyPatch,
        *,
        connect_error: BaseException | None = None,
        proxy: object | None = None,
    ) -> dict[str, object]:
        from application_sdk.execution._temporal import auth, backend

        seen: dict[str, object] = {"shutdown": False}

        class _Manager:
            def __init__(self, config: object) -> None:
                seen["config"] = config

            async def acquire_initial_token(self) -> str:
                return "token"

            def start_background_refresh(self, client: object) -> None:
                seen["refreshing"] = client

            async def shutdown(self) -> None:
                seen["shutdown"] = True

        async def _prefer_v4(host: str) -> tuple[str, str | None]:
            return "203.0.113.7:443", host.rsplit(":", 1)[0]

        async def _create(host: str, namespace: str, **kwargs: object) -> object:
            seen["host"], seen["namespace"], seen["kwargs"] = host, namespace, kwargs
            if connect_error is not None:
                raise connect_error
            return object()

        monkeypatch.setattr(auth, "TemporalAuthManager", _Manager)
        monkeypatch.setattr(backend, "_prefer_v4_target", _prefer_v4)
        monkeypatch.setattr(backend, "create_temporal_client", _create)
        monkeypatch.setattr(
            backend, "_build_temporal_proxy_config", lambda *_a, **_k: proxy
        )
        return seen

    async def test_connects_to_the_ipv4_target_with_the_hostname_for_tls(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from application_sdk.testing.harness.temporal import tenant_frontend_connection

        seen = self._patch(monkeypatch)

        connection = await tenant_frontend_connection(
            address="acme-temporal.atlan.com:443",
            namespace="default",
            client_id="client",
            client_secret="secret",
            base_url="https://acme.atlan.com",
        )

        assert seen["host"] == "203.0.113.7:443"
        kwargs = seen["kwargs"]
        assert isinstance(kwargs, dict)
        assert kwargs["tls_domain"] == "acme-temporal.atlan.com"
        assert kwargs["tls_enabled"] is True
        assert kwargs["api_key"] == "token"
        assert kwargs["enable_prometheus"] is False
        assert connection.address == "acme-temporal.atlan.com:443"
        await connection.close()
        assert seen["shutdown"] is True

    async def test_behind_a_proxy_the_hostname_is_kept(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from application_sdk.testing.harness.temporal import tenant_frontend_connection

        seen = self._patch(monkeypatch, proxy=object())

        await tenant_frontend_connection(
            address="acme-temporal.atlan.com:443",
            namespace="default",
            client_id="client",
            client_secret="secret",
            base_url="https://acme.atlan.com",
        )

        assert seen["host"] == "acme-temporal.atlan.com:443"

    async def test_a_failed_connect_stops_the_token_refresh_and_is_typed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from application_sdk.testing.harness.temporal import (
            TemporalConnectFailedError,
            tenant_frontend_connection,
        )

        seen = self._patch(monkeypatch, connect_error=ConnectionError("refused"))

        with pytest.raises(TemporalConnectFailedError) as raised:
            await tenant_frontend_connection(
                address="acme-temporal.atlan.com:443",
                namespace="default",
                client_id="client",
                client_secret="secret",
                base_url="https://acme.atlan.com",
            )

        assert seen["shutdown"] is True
        assert "secret" not in str(raised.value)
