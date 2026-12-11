"""Unit tests for publishing a lifecycle event when there is no event binding.

The event store is opt-in, so a missing binding is usually by design: the first
skip logs one WARNING per process and later skips log nothing. Split from
``test_events.py`` to keep that module under the test-module line limit.
"""

from __future__ import annotations

from unittest import mock

import pytest

from application_sdk.contracts.events import (
    ApplicationEventNames,
    Event,
    EventTypes,
)

# These tests intentionally import a private Temporal interceptor helper: they
# validate internal event publication behaviour wired into the worker runtime.
from application_sdk.execution._temporal.interceptors import events as events_module
from application_sdk.execution._temporal.interceptors.events import (
    _publish_event_via_binding,
    publish_event,
)


class TestPublishEventWithoutBinding:
    """_publish_event_via_binding when no event binding was built."""

    async def test_skips_when_no_event_binding(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Event store off: skipped, one WARNING per process, no Segment send."""
        monkeypatch.setattr(events_module, "_no_event_binding_warned", False)
        infra = mock.MagicMock(event_binding=None)
        with (
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=infra,
            ),
            mock.patch.object(events_module, "logger") as mock_log,
            mock.patch.object(
                events_module, "_send_lifecycle_event_to_segment"
            ) as mock_segment,
        ):
            for _ in range(5):
                await _publish_event_via_binding(
                    Event(
                        event_type=EventTypes.APPLICATION_EVENT.value,
                        event_name=ApplicationEventNames.ACTIVITY_START.value,
                        data={},
                    )
                )

        assert mock_log.warning.call_count == 1
        assert "no event binding" in mock_log.warning.call_args.args[0]
        mock_segment.assert_not_called()

    async def test_no_infrastructure_does_not_warn(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """No infrastructure at all (not started) stays silent."""
        monkeypatch.setattr(events_module, "_no_event_binding_warned", False)
        with (
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=None,
            ),
            mock.patch.object(events_module, "logger") as mock_log,
        ):
            await _publish_event_via_binding(
                Event(
                    event_type=EventTypes.APPLICATION_EVENT.value,
                    event_name=ApplicationEventNames.WORKFLOW_START.value,
                    data={},
                )
            )

        mock_log.warning.assert_not_called()

    async def test_publish_event_activity_does_not_log_success_on_skip(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A skipped workflow event is not logged as published, every time."""
        monkeypatch.setattr(events_module, "_no_event_binding_warned", True)
        infra = mock.MagicMock(event_binding=None)
        with (
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=infra,
            ),
            mock.patch.object(events_module, "logger") as mock_log,
        ):
            await publish_event(
                {
                    "event_type": EventTypes.APPLICATION_EVENT.value,
                    "event_name": ApplicationEventNames.WORKFLOW_START.value,
                    "data": {},
                }
            )

        mock_log.info.assert_not_called()
        mock_log.warning.assert_not_called()

    async def test_publish_reports_whether_it_published(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """True after a binding publish, False after a skip."""
        monkeypatch.setattr(events_module, "_no_event_binding_warned", True)
        monkeypatch.setattr(
            events_module, "_get_event_auth_headers", mock.AsyncMock(return_value={})
        )
        event = Event(
            event_type=EventTypes.APPLICATION_EVENT.value,
            event_name=ApplicationEventNames.WORKFLOW_END.value,
            data={},
        )
        bound = mock.MagicMock()
        bound.event_binding.invoke = mock.AsyncMock()
        with (
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                side_effect=[bound, mock.MagicMock(event_binding=None)],
            ),
            mock.patch.object(events_module, "_send_lifecycle_event_to_segment"),
        ):
            assert await _publish_event_via_binding(event) is True
            assert await _publish_event_via_binding(event) is False
