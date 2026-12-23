"""Unit tests for the lifecycle Segment count the event interceptor sends."""

from __future__ import annotations

import contextlib
from typing import Any
from unittest import mock

import pytest

from application_sdk.contracts.events import (
    ApplicationEventNames,
    Event,
    EventTypes,
    WorkflowStates,
)

# Private interceptor internals: these tests pin when the Segment count is sent.
from application_sdk.execution._temporal.interceptors import events as events_module
from application_sdk.execution._temporal.interceptors.events import (
    _publish_event_via_binding,
    _send_lifecycle_event_to_segment,
)
from application_sdk.infrastructure.bindings import BindingUnavailableError
from tests.unit.execution._temporal.interceptors._events_support import (
    _NON_DELIVERY,
    _component,
    _http_client,
)


class TestSendLifecycleEventToSegment:
    """Tests for _send_lifecycle_event_to_segment."""

    def test_skips_non_lifecycle_events(self) -> None:
        event = Event(
            event_type=EventTypes.APPLICATION_EVENT.value,
            event_name="some_other_event",
            data={},
        )
        with mock.patch(
            "application_sdk.observability.metrics_adaptor.get_metrics"
        ) as get_metrics:
            _send_lifecycle_event_to_segment(event)
        get_metrics.assert_not_called()

    def test_emits_metric_for_lifecycle_event(self) -> None:
        event = Event(
            event_type=EventTypes.APPLICATION_EVENT.value,
            event_name=ApplicationEventNames.WORKFLOW_START.value,
            data={"foo": "bar", "drop": [1, 2]},
        )
        event.metadata.workflow_id = "wf-1"
        event.metadata.workflow_run_id = "run-1"
        event.metadata.workflow_type = "my-wf"
        event.metadata.workflow_state = WorkflowStates.RUNNING.value
        event.metadata.activity_id = "a-1"
        event.metadata.activity_type = "my-act"
        event.metadata.attempt = 3
        event.metadata.created_timestamp = 1700000000

        metrics = mock.MagicMock()
        with (
            mock.patch(
                "application_sdk.observability.metrics_adaptor.get_metrics",
                return_value=metrics,
            ),
            mock.patch(
                "application_sdk.constants.APP_TENANT_ID", "tenant-x", create=True
            ),
            mock.patch(
                "application_sdk.constants.ATLAN_BASE_URL",
                "https://atlan.example",
                create=True,
            ),
        ):
            _send_lifecycle_event_to_segment(event)

        metrics.segment_client.send_metric.assert_called_once()
        record = metrics.segment_client.send_metric.call_args[0][0]
        assert record.name == "workflow_started"
        assert record.value == 1.0
        # Scalar data values become string labels; lists are filtered out.
        assert record.labels["foo"] == "bar"
        assert "drop" not in record.labels
        assert record.labels["workflow_id"] == "wf-1"
        assert record.labels["attempt"] == "3"

    def test_swallows_metric_emit_failure(self) -> None:
        event = Event(
            event_type=EventTypes.APPLICATION_EVENT.value,
            event_name=ApplicationEventNames.WORKFLOW_END.value,
            data={},
        )
        with (
            mock.patch(
                "application_sdk.observability.metrics_adaptor.get_metrics",
                side_effect=RuntimeError("metrics unavailable"),
            ) as get_metrics,
            mock.patch.object(events_module, "logger") as logger,
        ):
            # Must not raise — best-effort side-channel.
            _send_lifecycle_event_to_segment(event)

        get_metrics.assert_called_once_with()
        logger.debug.assert_called_once_with(
            "Failed to send lifecycle event to Segment", exc_info=True
        )


class TestSegmentCountsOnlyPublishedEvents:
    """A lifecycle event is counted in Segment once it is published, not per
    attempt: the ``publish_event`` activity retries up to 3 times, and a
    count sent before the publish counted failed attempts too, including
    events Atlan never received."""

    @pytest.fixture(autouse=True)
    def _fresh_state(self, monkeypatch, tmp_path):
        events_module._reset_direct_publish_state()
        monkeypatch.setenv("DAPR_COMPONENTS_PATH", str(tmp_path))
        monkeypatch.chdir(tmp_path)
        yield
        events_module._reset_direct_publish_state()

    def _event(self, data: dict[str, Any] | None = None) -> Event:
        event = Event(
            event_type=EventTypes.APPLICATION_EVENT.value,
            event_name=ApplicationEventNames.WORKFLOW_END.value,
            data=data or {},
        )
        return event

    def _error(self, message: str = _NON_DELIVERY) -> BindingUnavailableError:
        return BindingUnavailableError(
            message=message, binding_name="eventstore", operation="create"
        )

    @contextlib.contextmanager
    def _publishing(self, invoke_side_effect, *, fallback: bool, client=None):
        binding = mock.MagicMock()
        binding.invoke = mock.AsyncMock(side_effect=invoke_side_effect)
        infra = mock.MagicMock()
        infra.event_binding = binding
        metrics = mock.MagicMock()
        act_info = mock.MagicMock(
            activity_type="publish_event",
            activity_id="7",
            attempt=1,
            workflow_type="wf-type",
            workflow_id="wf-1",
            workflow_run_id="run-1",
        )
        with (
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=infra,
            ),
            mock.patch.object(
                events_module,
                "_get_event_auth_headers",
                new_callable=mock.AsyncMock,
                return_value={},
            ),
            mock.patch(
                "application_sdk.constants.EVENT_INGRESS_DIRECT_FALLBACK", fallback
            ),
            mock.patch("httpx.AsyncClient", return_value=client or _http_client()),
            mock.patch(
                "application_sdk.observability.metrics_adaptor.get_metrics",
                return_value=metrics,
            ),
            mock.patch(
                "application_sdk.constants.APP_TENANT_ID", "tenant-x", create=True
            ),
            mock.patch.object(
                events_module.workflow, "info", side_effect=RuntimeError("no ctx")
            ),
            mock.patch.object(events_module.activity, "info", return_value=act_info),
            mock.patch.object(events_module, "logger"),
        ):
            yield metrics.segment_client.send_metric

    async def test_three_failed_attempts_send_nothing_to_segment(self) -> None:
        with self._publishing(self._error(), fallback=False) as send_metric:
            for _ in range(3):
                with pytest.raises(BindingUnavailableError):
                    await _publish_event_via_binding(self._event())
        send_metric.assert_not_called()

    async def test_success_after_a_retry_sends_once(self) -> None:
        side_effect = [self._error(), None]
        with self._publishing(side_effect, fallback=False) as send_metric:
            with pytest.raises(BindingUnavailableError):
                await _publish_event_via_binding(self._event())
            assert await _publish_event_via_binding(self._event()) is True
        send_metric.assert_called_once()
        record = send_metric.call_args[0][0]
        assert record.name == "workflow_completed"
        assert record.labels["event_id"]

    async def test_direct_fallback_publish_counts_once(self, tmp_path) -> None:
        _component(tmp_path)
        with self._publishing(self._error(), fallback=True) as send_metric:
            assert await _publish_event_via_binding(self._event()) is True
        send_metric.assert_called_once()

    async def test_failed_direct_fallback_sends_nothing(self, tmp_path) -> None:
        _component(tmp_path)
        client = _http_client(post_side_effect=RuntimeError("ingress down"))
        with self._publishing(
            self._error(), fallback=True, client=client
        ) as send_metric:
            with pytest.raises(BindingUnavailableError):
                await _publish_event_via_binding(self._event())
        send_metric.assert_not_called()

    async def test_data_keys_cannot_override_reserved_labels(self) -> None:
        event = self._event(
            {
                "tenant_id": "other",
                "workflow_id": "spoof",
                "event_id": "x",
                "atlan_base_url": "https://spoof.example",
                "k": "v",
            }
        )
        with (
            self._publishing(None, fallback=False) as send_metric,
            # Unset, so the SDK sets no atlan_base_url label of its own: a data
            # key of that name must still not fill the gap.
            mock.patch("application_sdk.constants.ATLAN_BASE_URL", "", create=True),
        ):
            await _publish_event_via_binding(event)
        labels = send_metric.call_args[0][0].labels
        assert "atlan_base_url" not in labels
        assert labels["tenant_id"] == "tenant-x"
        assert labels["workflow_id"] == "wf-1"
        assert labels["event_id"] == event.metadata.event_id
        assert labels["k"] == "v"

    async def test_empty_event_id_is_replaced_in_payload_and_label(self) -> None:
        """An ``event_id=""`` is regenerated, so the published payload and the
        Segment count carry the same, non-empty id to dedupe on."""
        import msgspec

        sent: list[dict[str, Any]] = []

        async def _invoke(*, operation, data, metadata):
            sent.append(msgspec.json.decode(data))

        event = self._event()
        event.metadata.event_id = ""
        with self._publishing(_invoke, fallback=False) as send_metric:
            assert await _publish_event_via_binding(event) is True
        payload_id = sent[0]["metadata"]["event_id"]
        assert payload_id
        assert send_metric.call_args[0][0].labels["event_id"] == payload_id
