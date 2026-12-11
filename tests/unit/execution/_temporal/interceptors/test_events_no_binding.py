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
