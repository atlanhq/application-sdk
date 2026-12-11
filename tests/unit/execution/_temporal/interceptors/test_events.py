"""Unit tests for the event interceptor."""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any
from unittest import mock

import pytest

from application_sdk.contracts.events import (
    ApplicationEventNames,
    Event,
    EventTypes,
    WorkflowStates,
)

# These tests intentionally import private Temporal interceptors because they
# validate internal event publication behavior wired into the worker runtime.
from application_sdk.execution._temporal.interceptors import events as events_module
from application_sdk.execution._temporal.interceptors.events import (
    EventActivityInboundInterceptor,
    EventInterceptor,
    EventWorkflowInboundInterceptor,
    _enrich_event_metadata,
    _get_event_auth_headers,
    _get_event_token_service,
    _publish_event_via_binding,
    _send_lifecycle_event_to_segment,
    publish_event,
)


class TestEventInterceptor:
    """Tests for EventInterceptor (the Temporal Interceptor class)."""

    def test_intercept_activity_wraps_next(self) -> None:
        interceptor = EventInterceptor()
        mock_next = mock.MagicMock()
        result = interceptor.intercept_activity(mock_next)
        assert isinstance(result, EventActivityInboundInterceptor)

    def test_workflow_interceptor_class_returns_event_workflow_interceptor(
        self,
    ) -> None:
        interceptor = EventInterceptor()
        mock_input = mock.MagicMock()
        result = interceptor.workflow_interceptor_class(mock_input)
        assert result is EventWorkflowInboundInterceptor

    def test_activity_events_off_leaves_activities_unwrapped(self) -> None:
        """The worker's events-off value still stops activity start/end
        events; those are not workflow commands, so replay is unaffected."""
        mock_next = mock.MagicMock()
        interceptor = EventInterceptor(activity_events=False)
        assert interceptor.intercept_activity(mock_next) is mock_next
        # The workflow side stays, so the worker can replay a run that had
        # events on.
        assert (
            interceptor.workflow_interceptor_class(mock.MagicMock())
            is EventWorkflowInboundInterceptor
        )

    def test_workflow_interceptor_class_never_returns_none(self) -> None:
        interceptor = EventInterceptor()
        mock_input = mock.MagicMock()
        result = interceptor.workflow_interceptor_class(mock_input)
        assert result is not None


class TestEventActivityInboundInterceptor:
    """Tests for EventActivityInboundInterceptor."""

    async def test_execute_activity_calls_next(self) -> None:
        mock_next = mock.AsyncMock()
        mock_next.execute_activity = mock.AsyncMock(return_value="activity_result")
        interceptor = EventActivityInboundInterceptor(mock_next)
        mock_input = mock.MagicMock()

        with mock.patch(
            "application_sdk.execution._temporal.interceptors.events._publish_event_via_binding",
            new_callable=mock.AsyncMock,
        ):
            result = await interceptor.execute_activity(mock_input)

        assert result == "activity_result"
        mock_next.execute_activity.assert_called_once_with(mock_input)

    async def test_execute_activity_publishes_start_event(self) -> None:
        mock_next = mock.AsyncMock()
        mock_next.execute_activity = mock.AsyncMock(return_value="ok")
        interceptor = EventActivityInboundInterceptor(mock_next)
        mock_input = mock.MagicMock()

        with mock.patch(
            "application_sdk.execution._temporal.interceptors.events._publish_event_via_binding",
            new_callable=mock.AsyncMock,
        ) as mock_publish:
            await interceptor.execute_activity(mock_input)

        # Should be called at least twice (start + end)
        assert mock_publish.call_count >= 2

    async def test_execute_activity_publishes_end_event_on_success(self) -> None:
        mock_next = mock.AsyncMock()
        mock_next.execute_activity = mock.AsyncMock(return_value="result")
        interceptor = EventActivityInboundInterceptor(mock_next)
        mock_input = mock.MagicMock()

        published_events = []

        async def capture_event(event: Any) -> None:
            published_events.append(event)

        with mock.patch(
            "application_sdk.execution._temporal.interceptors.events._publish_event_via_binding",
            side_effect=capture_event,
        ):
            await interceptor.execute_activity(mock_input)

        # Should have start and end events
        assert len(published_events) == 2
        # End event has duration_ms
        end_event = published_events[1]
        assert "duration_ms" in end_event.data

    async def test_execute_activity_reraises_exception(self) -> None:
        mock_next = mock.AsyncMock()
        mock_next.execute_activity = mock.AsyncMock(
            side_effect=ValueError("activity failed")
        )
        interceptor = EventActivityInboundInterceptor(mock_next)
        mock_input = mock.MagicMock()

        with mock.patch(
            "application_sdk.execution._temporal.interceptors.events._publish_event_via_binding",
            new_callable=mock.AsyncMock,
        ):
            with pytest.raises(ValueError, match="activity failed"):
                await interceptor.execute_activity(mock_input)

    async def test_execute_activity_publishes_end_event_on_failure(self) -> None:
        mock_next = mock.AsyncMock()
        mock_next.execute_activity = mock.AsyncMock(side_effect=RuntimeError("failure"))
        interceptor = EventActivityInboundInterceptor(mock_next)
        mock_input = mock.MagicMock()

        with mock.patch(
            "application_sdk.execution._temporal.interceptors.events._publish_event_via_binding",
            new_callable=mock.AsyncMock,
        ) as mock_publish:
            with pytest.raises(RuntimeError):
                await interceptor.execute_activity(mock_input)

        # End event should still be published (finally block)
        assert mock_publish.call_count == 2


class TestPublishEventActivity:
    """Tests for the publish_event activity function."""

    async def test_publishes_event_to_event_store(self) -> None:
        event_data = {
            "event_type": "APPLICATION_EVENT",
            "event_name": "test_event",
            "data": {},
        }

        with mock.patch(
            "application_sdk.execution._temporal.interceptors.events._publish_event_via_binding",
            new_callable=mock.AsyncMock,
        ) as mock_publish:
            await publish_event(event_data)

        mock_publish.assert_called_once()

    async def test_reraises_on_eventstore_failure(self) -> None:
        event_data = {
            "event_type": "APPLICATION_EVENT",
            "event_name": "test_event",
            "data": {},
        }

        with mock.patch(
            "application_sdk.execution._temporal.interceptors.events._publish_event_via_binding",
            new_callable=mock.AsyncMock,
            side_effect=Exception("store down"),
        ):
            with pytest.raises(Exception, match="Failed to publish event") as exc_info:
                await publish_event(event_data)
            assert "store down" in str(exc_info.value.__cause__)


# ---------------------------------------------------------------------------
# Additional coverage for auth-adjacent and lazy-import code paths.
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_event_token_service():
    """Null the module-global cache (and its negative entry) between tests."""
    events_module._event_token_service = None
    events_module._event_token_service_retry_at = 0.0
    yield
    events_module._event_token_service = None
    events_module._event_token_service_retry_at = 0.0


def _expire_retry_window() -> None:
    """End the cached negative result's window (0.0 = nothing cached)."""
    events_module._event_token_service_retry_at = 0.0


@contextlib.contextmanager
def _frozen_events_clock(now: float):
    """Freeze ``time.monotonic()`` as the events module sees it, and only there."""
    clock = mock.MagicMock(wraps=time)
    clock.monotonic.return_value = now
    with mock.patch.object(events_module, "time", clock):
        yield


class TestGetEventTokenService:
    """Tests for the _get_event_token_service singleton."""

    async def test_returns_none_when_auth_disabled(
        self, _reset_event_token_service
    ) -> None:
        with mock.patch.object(events_module, "AUTH_ENABLED", False, create=True):
            # Patch via the constants module — the function imports lazily.
            with mock.patch(
                "application_sdk.constants.AUTH_ENABLED", False, create=True
            ):
                result = await _get_event_token_service()
        assert result is None
        # Cache must remain empty when auth is disabled.
        assert events_module._event_token_service is None

    async def test_returns_none_when_credentials_missing(
        self, _reset_event_token_service
    ) -> None:
        with (
            mock.patch("application_sdk.constants.AUTH_ENABLED", True, create=True),
            mock.patch("application_sdk.constants.AUTH_URL", "", create=True),
            mock.patch("application_sdk.constants.DEPLOYMENT_NAME", "production"),
            mock.patch(
                "application_sdk.infrastructure.secrets._fetch_deployment_secret",
                new=mock.AsyncMock(return_value=""),
            ),
        ):
            result = await _get_event_token_service()
        assert result is None

    async def test_constructs_and_caches_when_configured(
        self, _reset_event_token_service
    ) -> None:
        fake_service = mock.MagicMock(name="OAuthTokenService")
        fake_service_cls = mock.MagicMock(return_value=fake_service)
        with (
            mock.patch("application_sdk.constants.AUTH_ENABLED", True, create=True),
            mock.patch(
                "application_sdk.constants.AUTH_URL",
                "https://example.com/token",
                create=True,
            ),
            mock.patch("application_sdk.constants.DEPLOYMENT_NAME", "production"),
            mock.patch(
                "application_sdk.infrastructure.secrets._fetch_deployment_secret",
                new=mock.AsyncMock(side_effect=["client-id", "secret"]),
            ),
            mock.patch(
                "application_sdk.credentials.oauth.OAuthTokenService", fake_service_cls
            ),
        ):
            first = await _get_event_token_service()
            second = await _get_event_token_service()
        assert first is fake_service
        assert second is fake_service
        # Constructed exactly once — singleton cache works.
        assert fake_service_cls.call_count == 1


def _oauth_error(error_cls: type[Exception], status: int | None) -> Exception:
    """An OAuthTokenError shaped like OAuthTokenService._exchange raises it.

    ``status`` is the token endpoint's HTTP status; ``None`` stands for a
    transport failure (connection refused, timeout).
    """
    import httpx

    request = httpx.Request("POST", "https://example.com/token")
    if status is None:
        cause: Exception = httpx.ConnectTimeout("timed out", request=request)
    else:
        cause = httpx.HTTPStatusError(
            "token endpoint error",
            request=request,
            response=httpx.Response(status, request=request),
        )
    try:
        raise error_cls("Token exchange failed") from cause
    except error_cls as exc:
        return exc


class TestEventTokenServiceCaching:
    """FND-4279: one credential lookup per retry window, shared by callers."""

    @staticmethod
    @contextlib.contextmanager
    def _auth_patches(secret_mock: mock.AsyncMock, service_cls: mock.MagicMock):
        """Auth on, a deployed (non-local) process, *secret_mock* as the store."""
        with (
            mock.patch("application_sdk.constants.AUTH_ENABLED", True, create=True),
            mock.patch(
                "application_sdk.constants.AUTH_URL",
                "https://example.com/token",
                create=True,
            ),
            mock.patch("application_sdk.constants.DEPLOYMENT_NAME", "production"),
            mock.patch(
                "application_sdk.infrastructure.secrets._fetch_deployment_secret",
                new=secret_mock,
            ),
            mock.patch(
                "application_sdk.credentials.oauth.OAuthTokenService", service_cls
            ),
        ):
            yield

    async def test_missing_credentials_are_fetched_once_per_window(self) -> None:
        from application_sdk.infrastructure.secrets import SecretNotFoundError

        secrets = mock.AsyncMock(side_effect=SecretNotFoundError("missing"))
        service_cls = mock.MagicMock()
        with self._auth_patches(secrets, service_cls):
            with _frozen_events_clock(1000.0):
                for _ in range(5):
                    assert await _get_event_token_service() is None
            # One lookup = the client-id and client-secret reads.
            assert secrets.await_count == 2
            assert events_module._event_token_service_retry_at == (
                1000.0 + events_module._EVENT_TOKEN_SERVICE_RETRY_SECONDS
            )

            _expire_retry_window()
            assert await _get_event_token_service() is None
            assert secrets.await_count == 4
        service_cls.assert_not_called()

    async def test_concurrent_callers_share_one_lookup(self) -> None:
        release = asyncio.Event()

        async def slow_secret(key: str, **_: Any) -> str:
            await release.wait()
            return f"value-for-{key}"

        secrets = mock.AsyncMock(side_effect=slow_secret)
        fake_service = mock.MagicMock(name="OAuthTokenService")
        service_cls = mock.MagicMock(return_value=fake_service)
        with self._auth_patches(secrets, service_cls):
            callers = [
                asyncio.create_task(_get_event_token_service()) for _ in range(10)
            ]
            await asyncio.sleep(0)
            release.set()
            results = await asyncio.gather(*callers)

        assert all(r is fake_service for r in results)
        assert secrets.await_count == 2
        assert service_cls.call_count == 1

    async def test_store_failure_is_cached_for_the_short_window(self) -> None:
        """A store that did not answer (not ready at boot, throttled) is
        retried after the short outage window, not the 60 s miss window."""
        from application_sdk.infrastructure.secrets import SecretStoreUnavailableError

        secrets = mock.AsyncMock(side_effect=SecretStoreUnavailableError("k"))
        with self._auth_patches(secrets, mock.MagicMock()):
            with _frozen_events_clock(1000.0):
                with pytest.raises(SecretStoreUnavailableError):
                    await _get_event_token_service()
                assert await _get_event_token_service() is None
                assert await _get_event_auth_headers() == {}
            assert events_module._event_token_service_retry_at == (
                1000.0 + events_module._EVENT_TOKEN_SERVICE_OUTAGE_RETRY_SECONDS
            )
            assert (
                events_module._EVENT_TOKEN_SERVICE_OUTAGE_RETRY_SECONDS
                < events_module._EVENT_TOKEN_SERVICE_RETRY_SECONDS
            )
        assert secrets.await_count == 1

    async def test_rejected_exchange_rereads_credentials_after_the_window(
        self,
    ) -> None:
        from application_sdk.credentials.oauth import OAuthTokenError

        stale = mock.MagicMock(name="stale-service")
        stale.get_headers = mock.AsyncMock(
            side_effect=_oauth_error(OAuthTokenError, 401)
        )
        rotated = mock.MagicMock(name="rotated-service")
        rotated.get_headers = mock.AsyncMock(
            return_value={"authorization": "Bearer rotated"}
        )
        secrets = mock.AsyncMock(
            side_effect=["old-id", "old-secret", "new-id", "new-secret"]
        )
        service_cls = mock.MagicMock(side_effect=[stale, rotated])
        with self._auth_patches(secrets, service_cls):
            assert await _get_event_auth_headers() == {}
            # Inside the window: no exchange, no secret read.
            assert await _get_event_auth_headers() == {}
            assert stale.get_headers.await_count == 1
            assert secrets.await_count == 2

            _expire_retry_window()
            assert await _get_event_auth_headers() == {
                "authorization": "Bearer rotated"
            }
        assert secrets.await_count == 4
        assert service_cls.call_count == 2

    def test_lookups_on_separate_event_loops_each_get_a_lock(self) -> None:
        """A lock that has made a caller wait is bound to its loop; a second
        loop that also has to wait must not get that lock."""
        from application_sdk.infrastructure.secrets import SecretNotFoundError

        async def contended_lookup() -> None:
            events_module._event_token_service_retry_at = 0.0

            async def slow_missing(key: str) -> None:
                await asyncio.sleep(0.01)
                raise SecretNotFoundError(key)

            secrets = mock.AsyncMock(side_effect=slow_missing)
            with self._auth_patches(secrets, mock.MagicMock()):
                results = await asyncio.gather(
                    _get_event_token_service(), _get_event_token_service()
                )
            assert results == [None, None]
            assert secrets.await_count == 2  # one shared lookup

        asyncio.run(contended_lookup())
        asyncio.run(contended_lookup())

    @pytest.mark.parametrize(
        "status",
        [
            pytest.param(None, id="timeout"),
            pytest.param(503, id="503"),
            pytest.param(429, id="429"),
        ],
    )
    async def test_transient_exchange_failure_keeps_the_service(
        self, status: int | None
    ) -> None:
        """F-c287a7: an endpoint outage is not a credential rejection, so the
        cached service stays and the next publish retries the exchange."""
        from application_sdk.credentials.oauth import OAuthTokenError

        service = mock.MagicMock(name="service")
        service.get_headers = mock.AsyncMock(
            side_effect=[
                _oauth_error(OAuthTokenError, status),
                {"authorization": "Bearer recovered"},
            ]
        )
        secrets = mock.AsyncMock(side_effect=["id", "secret"])
        service_cls = mock.MagicMock(return_value=service)
        with self._auth_patches(secrets, service_cls):
            assert await _get_event_auth_headers() == {}
            assert await _get_event_auth_headers() == {
                "authorization": "Bearer recovered"
            }
        assert secrets.await_count == 2
        assert service_cls.call_count == 1

    @pytest.mark.parametrize(
        ("status", "rejected"),
        [(400, True), (401, True), (403, True), (408, False), (500, False)],
    )
    def test_credential_rejection_is_a_non_transient_4xx(
        self, status: int, rejected: bool
    ) -> None:
        from application_sdk.credentials.oauth import OAuthTokenError

        exc = _oauth_error(OAuthTokenError, status)
        assert events_module._is_credential_rejection(exc) is rejected

    def test_exchange_without_access_token_is_a_rejection(self) -> None:
        from application_sdk.credentials.oauth import OAuthTokenError

        exc = OAuthTokenError("OAuth exchange returned no access_token")
        assert events_module._is_credential_rejection(exc) is True


class TestEnrichEventMetadata:
    """Direct tests for _enrich_event_metadata."""

    def _make_event(self) -> Event:
        return Event(
            event_type=EventTypes.APPLICATION_EVENT.value,
            event_name=ApplicationEventNames.WORKFLOW_START.value,
            data={},
        )

    def test_sets_application_name_and_topic(self) -> None:
        with (
            mock.patch("application_sdk.constants.APPLICATION_NAME", "unit-test-app"),
            mock.patch.object(
                events_module.workflow, "info", side_effect=RuntimeError("no ctx")
            ),
            mock.patch.object(
                events_module.activity, "info", side_effect=RuntimeError("no ctx")
            ),
        ):
            event = self._make_event()
            enriched = _enrich_event_metadata(event)
        assert enriched.metadata.application_name == "unit-test-app"
        assert enriched.metadata.topic_name == event.get_topic_name()
        assert enriched.metadata.created_timestamp > 0

    def test_swallows_workflow_and_activity_info_errors(self) -> None:
        with (
            mock.patch.object(
                events_module.workflow, "info", side_effect=RuntimeError("boom")
            ),
            mock.patch.object(
                events_module.activity, "info", side_effect=RuntimeError("boom")
            ),
        ):
            enriched = _enrich_event_metadata(self._make_event())
        # No workflow/activity fields populated when context unavailable.
        assert enriched.metadata.workflow_id is None
        assert enriched.metadata.activity_id is None

    def test_populates_from_workflow_info(self) -> None:
        wf_info = mock.MagicMock(
            workflow_type="my-wf",
            workflow_id="wf-1",
            run_id="run-1",
        )
        with (
            mock.patch.object(events_module.workflow, "info", return_value=wf_info),
            mock.patch.object(
                events_module.activity, "info", side_effect=RuntimeError("no ctx")
            ),
        ):
            enriched = _enrich_event_metadata(self._make_event())
        assert enriched.metadata.workflow_type == "my-wf"
        assert enriched.metadata.workflow_id == "wf-1"
        assert enriched.metadata.workflow_run_id == "run-1"

    def test_populates_from_activity_info(self) -> None:
        act_info = mock.MagicMock(
            activity_type="my-act",
            activity_id="act-1",
            attempt=2,
            workflow_type="wf-type",
            workflow_id="wf-1",
            workflow_run_id="run-1",
        )
        with (
            mock.patch.object(
                events_module.workflow, "info", side_effect=RuntimeError("no ctx")
            ),
            mock.patch.object(events_module.activity, "info", return_value=act_info),
        ):
            enriched = _enrich_event_metadata(self._make_event())
        assert enriched.metadata.activity_type == "my-act"
        assert enriched.metadata.activity_id == "act-1"
        assert enriched.metadata.attempt == 2
        assert enriched.metadata.workflow_state == WorkflowStates.RUNNING.value

    def test_sdk_version_defaults_to_installed_version(self) -> None:
        """EventMetadata.sdk_version must always be populated with the running
        SDK version — independent of ATLAN_SDK_VERSION env injection."""
        from application_sdk.contracts.events import EventMetadata
        from application_sdk.version import __version__ as sdk_version

        # Default constructor — no enrichment needed for this field.
        assert EventMetadata().sdk_version == sdk_version
        # Constructed via the base Event default_factory path.
        event = self._make_event()
        assert event.metadata.sdk_version == sdk_version
        # Enrichment must not clobber it.
        with (
            mock.patch.object(
                events_module.workflow, "info", side_effect=RuntimeError("no ctx")
            ),
            mock.patch.object(
                events_module.activity, "info", side_effect=RuntimeError("no ctx")
            ),
        ):
            enriched = _enrich_event_metadata(event)
        assert enriched.metadata.sdk_version == sdk_version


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


class TestPublishEventViaBinding:
    """Tests for _publish_event_via_binding."""

    async def test_skips_when_no_infrastructure(self) -> None:
        with mock.patch(
            "application_sdk.infrastructure.context.get_infrastructure",
            return_value=None,
        ):
            event = Event(
                event_type=EventTypes.APPLICATION_EVENT.value,
                event_name=ApplicationEventNames.WORKFLOW_START.value,
                data={},
            )
            await _publish_event_via_binding(event)  # no exception, no-op

    async def test_publishes_with_auth_headers(
        self, _reset_event_token_service
    ) -> None:
        infra = mock.MagicMock()
        infra.event_binding = mock.MagicMock()
        infra.event_binding.invoke = mock.AsyncMock()

        token_service = mock.MagicMock()
        token_service.get_headers = mock.AsyncMock(
            return_value={"authorization": "Bearer token-xyz"}
        )

        event = Event(
            event_type=EventTypes.APPLICATION_EVENT.value,
            event_name=ApplicationEventNames.WORKFLOW_START.value,
            data={},
        )

        with (
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=infra,
            ),
            mock.patch.object(
                events_module,
                "_get_event_token_service",
                new=mock.AsyncMock(return_value=token_service),
            ),
            mock.patch.object(events_module, "_enrich_event_metadata", lambda e: e),
            mock.patch.object(
                events_module, "_send_lifecycle_event_to_segment", lambda e: None
            ),
        ):
            await _publish_event_via_binding(event)

        infra.event_binding.invoke.assert_awaited_once()
        kwargs = infra.event_binding.invoke.await_args.kwargs
        assert kwargs["operation"] == "create"
        assert kwargs["metadata"]["content-type"] == "application/json"
        assert kwargs["metadata"]["authorization"] == "Bearer token-xyz"

    async def test_publishes_when_token_service_returns_none(
        self, _reset_event_token_service
    ) -> None:
        infra = mock.MagicMock()
        infra.event_binding = mock.MagicMock()
        infra.event_binding.invoke = mock.AsyncMock()

        event = Event(
            event_type=EventTypes.APPLICATION_EVENT.value,
            event_name=ApplicationEventNames.WORKFLOW_START.value,
            data={},
        )

        with (
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=infra,
            ),
            mock.patch.object(
                events_module,
                "_get_event_token_service",
                new=mock.AsyncMock(return_value=None),
            ),
            mock.patch.object(events_module, "_enrich_event_metadata", lambda e: e),
            mock.patch.object(
                events_module, "_send_lifecycle_event_to_segment", lambda e: None
            ),
        ):
            await _publish_event_via_binding(event)

        kwargs = infra.event_binding.invoke.await_args.kwargs
        assert "authorization" not in kwargs["metadata"]

    async def test_swallows_token_service_failure(
        self, _reset_event_token_service
    ) -> None:
        """Failure to fetch auth headers must not block event publication."""
        infra = mock.MagicMock()
        infra.event_binding = mock.MagicMock()
        infra.event_binding.invoke = mock.AsyncMock()

        event = Event(
            event_type=EventTypes.APPLICATION_EVENT.value,
            event_name=ApplicationEventNames.WORKFLOW_START.value,
            data={},
        )

        with (
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=infra,
            ),
            mock.patch.object(
                events_module,
                "_get_event_token_service",
                new=mock.AsyncMock(side_effect=RuntimeError("auth down")),
            ),
            mock.patch.object(events_module, "_enrich_event_metadata", lambda e: e),
            mock.patch.object(
                events_module, "_send_lifecycle_event_to_segment", lambda e: None
            ),
        ):
            await _publish_event_via_binding(event)

        infra.event_binding.invoke.assert_awaited_once()


class TestEventWorkflowInboundInterceptor:
    """Tests for EventWorkflowInboundInterceptor.execute_workflow."""

    async def test_a_run_pinned_with_events_off_publishes_nothing(self) -> None:
        """The run's pinned flag decides, not the worker's: this interceptor
        is registered on every worker, so a run pinned off schedules no
        publish_event even though the interceptor is in the chain."""
        from application_sdk.execution._temporal.run_flags import _RUN_FLAGS, RunFlags

        next_iface = mock.AsyncMock()
        next_iface.execute_workflow = mock.AsyncMock(return_value="ok")
        interceptor = EventWorkflowInboundInterceptor(next_iface)
        execute_activity = mock.AsyncMock()
        token = _RUN_FLAGS.set(RunFlags(events=False, cleanup=True))
        try:
            with mock.patch.object(
                events_module.workflow, "execute_activity", new=execute_activity
            ):
                result = await interceptor.execute_workflow(mock.MagicMock())
        finally:
            _RUN_FLAGS.reset(token)

        assert result == "ok"
        execute_activity.assert_not_awaited()

    async def test_a_run_pinned_with_events_on_publishes_start_and_end(self) -> None:
        from application_sdk.execution._temporal.run_flags import _RUN_FLAGS, RunFlags

        next_iface = mock.AsyncMock()
        next_iface.execute_workflow = mock.AsyncMock(return_value="ok")
        interceptor = EventWorkflowInboundInterceptor(next_iface)
        execute_activity = mock.AsyncMock()
        token = _RUN_FLAGS.set(RunFlags(events=True, cleanup=False))
        try:
            with (
                mock.patch.object(events_module.workflow, "time", return_value=1.0),
                mock.patch.object(
                    events_module.workflow, "execute_activity", new=execute_activity
                ),
            ):
                await interceptor.execute_workflow(mock.MagicMock())
        finally:
            _RUN_FLAGS.reset(token)

        assert execute_activity.await_count == 2

    async def test_success_emits_start_and_end_events(self) -> None:
        next_iface = mock.AsyncMock()
        next_iface.execute_workflow = mock.AsyncMock(return_value="ok")
        interceptor = EventWorkflowInboundInterceptor(next_iface)

        # workflow.time must be deterministic so duration_ms is computable.
        times = iter([100.0, 110.0])
        execute_activity = mock.AsyncMock()

        with (
            mock.patch.object(
                events_module.workflow, "time", side_effect=lambda: next(times)
            ),
            mock.patch.object(
                events_module.workflow,
                "execute_activity",
                new=execute_activity,
            ),
        ):
            result = await interceptor.execute_workflow(mock.MagicMock())

        assert result == "ok"
        # Two execute_activity calls: workflow_start + workflow_end
        assert execute_activity.await_count == 2
        end_payload = execute_activity.await_args_list[1].args[1]
        assert end_payload["data"]["duration_ms"] == 10000.0
        assert (
            end_payload["metadata"]["workflow_state"] == WorkflowStates.COMPLETED.value
        )

    async def test_failure_emits_failed_end_event_and_reraises(self) -> None:
        next_iface = mock.AsyncMock()
        next_iface.execute_workflow = mock.AsyncMock(side_effect=ValueError("boom"))
        interceptor = EventWorkflowInboundInterceptor(next_iface)

        execute_activity = mock.AsyncMock()
        with (
            mock.patch.object(events_module.workflow, "time", return_value=1.0),
            mock.patch.object(
                events_module.workflow, "execute_activity", new=execute_activity
            ),
            pytest.raises(ValueError, match="boom"),
        ):
            await interceptor.execute_workflow(mock.MagicMock())

        # start + end emitted even on failure
        assert execute_activity.await_count == 2
        end_payload = execute_activity.await_args_list[1].args[1]
        assert end_payload["metadata"]["workflow_state"] == WorkflowStates.FAILED.value

    async def test_swallows_publish_failure_on_start(self) -> None:
        """A failure in workflow start-event publication must not abort the workflow."""
        next_iface = mock.AsyncMock()
        next_iface.execute_workflow = mock.AsyncMock(return_value="result")
        interceptor = EventWorkflowInboundInterceptor(next_iface)

        # First call (start emit) raises; second (end emit) succeeds.
        execute_activity = mock.AsyncMock(
            side_effect=[RuntimeError("start failed"), None]
        )
        with (
            mock.patch.object(events_module.workflow, "time", return_value=1.0),
            mock.patch.object(
                events_module.workflow, "execute_activity", new=execute_activity
            ),
        ):
            result = await interceptor.execute_workflow(mock.MagicMock())

        assert result == "result"
        assert execute_activity.await_count == 2

    async def test_swallows_publish_failure_on_end(self) -> None:
        next_iface = mock.AsyncMock()
        next_iface.execute_workflow = mock.AsyncMock(return_value="result")
        interceptor = EventWorkflowInboundInterceptor(next_iface)

        execute_activity = mock.AsyncMock(
            side_effect=[None, RuntimeError("end failed")]
        )
        with (
            mock.patch.object(events_module.workflow, "time", return_value=1.0),
            mock.patch.object(
                events_module.workflow, "execute_activity", new=execute_activity
            ),
        ):
            # End-event publish failure must be swallowed; result still propagates.
            result = await interceptor.execute_workflow(mock.MagicMock())
        assert result == "result"


# ---------------------------------------------------------------------------
# Direct-HTTPS fallback when the Dapr eventstore binding fails
# ---------------------------------------------------------------------------

from application_sdk.infrastructure.bindings import (  # noqa: E402 — test-section import
    BindingUnavailableError,
)

_NON_DELIVERY = 'Failed to invoke binding: 500 (dapr errorCode=ERR_INVOKE_OUTPUT_BINDING: Post "https://t/api/eventingress/": EOF)'
_AMBIGUOUS = "Failed to invoke binding: 500 (dapr errorCode=ERR_INVOKE_OUTPUT_BINDING: received status code 502)"


def _component(
    tmp_path,
    *,
    name="eventstore",
    type_="bindings.http",
    url="https://tenant.example/api/eventingress/",
):
    meta = (
        f"  - name: url\n    value: {url}\n"
        if url
        else "  - name: rootPath\n    value: /tmp/x\n"
    )
    (tmp_path / f"{name}.yaml").write_text(
        f"apiVersion: dapr.io/v1alpha1\nkind: Component\nmetadata:\n  name: {name}\n"
        f"spec:\n  type: {type_}\n  version: v1\n  metadata:\n{meta}"
    )
    return tmp_path


def _http_client(post_side_effect=None):
    client = mock.AsyncMock()
    client.__aenter__.return_value = client
    response = mock.MagicMock()
    response.raise_for_status = mock.MagicMock()
    client.post = mock.AsyncMock(return_value=response, side_effect=post_side_effect)
    return client


class TestDirectHttpFallback:
    """When daprd cannot deliver an event and the error proves nothing reached
    Event Ingress, the SDK posts it there itself — same payload, headers and
    URL the binding used — and says so loudly. Motivated by a Go-1.27 daprd
    whose TLS handshake a customer firewall closed while every other client in
    the pod passed."""

    @pytest.fixture(autouse=True)
    def _fresh_state(self, monkeypatch, tmp_path):
        events_module._reset_direct_publish_state()
        monkeypatch.setenv("DAPR_COMPONENTS_PATH", str(tmp_path))
        monkeypatch.chdir(tmp_path)  # so ./components does not exist either
        yield
        events_module._reset_direct_publish_state()

    def _event(self):
        return Event(
            event_type=EventTypes.APPLICATION_EVENT,
            event_name=ApplicationEventNames.WORKER_START,
            data={"k": "v"},
        )

    def _infra(self, invoke_side_effect):
        binding = mock.MagicMock()
        binding.invoke = mock.AsyncMock(side_effect=invoke_side_effect)
        infra = mock.MagicMock()
        infra.event_binding = binding
        return infra

    def _patches(self, infra, client, token_service=None, enabled=True):
        return (
            mock.patch(
                "application_sdk.infrastructure.context.get_infrastructure",
                return_value=infra,
            ),
            mock.patch.object(
                events_module,
                "_get_event_token_service",
                mock.AsyncMock(return_value=token_service),
            ),
            mock.patch(
                "application_sdk.constants.EVENT_INGRESS_DIRECT_FALLBACK", enabled
            ),
            mock.patch("httpx.AsyncClient", return_value=client),
            mock.patch.object(events_module, "logger"),
        )

    async def test_binding_success_never_touches_http(self, tmp_path):
        _component(tmp_path)
        infra, client = self._infra(None), _http_client()
        p = self._patches(infra, client)
        with (
            p[0],
            p[1],
            p[2],
            mock.patch("httpx.AsyncClient", return_value=client) as http_client,
            p[4] as log,
        ):
            await _publish_event_via_binding(self._event())
        http_client.assert_not_called()
        log.info.assert_called_once()
        log.warning.assert_not_called()

    async def test_non_delivery_error_posts_same_payload_headers_url_and_timeout(
        self, tmp_path
    ):
        _component(tmp_path)
        infra = self._infra(
            BindingUnavailableError(
                message=_NON_DELIVERY, binding_name="eventstore", operation="create"
            )
        )
        client = _http_client()
        token_service = mock.MagicMock()
        token_service.get_headers = mock.AsyncMock(
            return_value={"Authorization": "Bearer t0k"}
        )
        p = self._patches(infra, client, token_service)
        ssl_ctx = object()  # the bearer token must ride a verified TLS session
        with (
            p[0],
            p[1],
            p[2],
            mock.patch("httpx.AsyncClient", return_value=client) as http_client,
            p[4] as log,
            mock.patch(
                "application_sdk.common.ssl_utils.get_ssl_context", lambda: ssl_ctx
            ),
        ):
            await _publish_event_via_binding(self._event())

        http_client.assert_called_once()
        assert http_client.call_args.kwargs["verify"] is ssl_ctx
        assert (
            http_client.call_args.kwargs["timeout"]
            == events_module._DIRECT_PUBLISH_TIMEOUT_SECONDS
        )
        (url,), kwargs = client.post.call_args
        assert url == "https://tenant.example/api/eventingress/"
        assert kwargs["content"] == infra.event_binding.invoke.call_args.kwargs["data"]
        assert (
            kwargs["headers"] == infra.event_binding.invoke.call_args.kwargs["metadata"]
        )
        assert kwargs["headers"]["Authorization"] == "Bearer t0k"
        warnings = [str(c.args[0]) for c in log.warning.call_args_list]
        assert any(w.startswith("FALLBACK ACTIVE") for w in warnings)
        assert any(
            w.startswith("Published event via direct HTTPS fallback") for w in warnings
        )
        # the success line must not carry a traceback
        success = next(
            c
            for c in log.warning.call_args_list
            if str(c.args[0]).startswith("Published event via direct")
        )
        assert "exc_info" not in success.kwargs
        log.info.assert_not_called()

    async def test_worker_start_budget_is_passed_through(self, tmp_path):
        _component(tmp_path)
        infra = self._infra(
            BindingUnavailableError(
                message=_NON_DELIVERY, binding_name="eventstore", operation="create"
            )
        )
        client = _http_client()
        p = self._patches(infra, client)
        with (
            p[0],
            p[1],
            p[2],
            mock.patch("httpx.AsyncClient", return_value=client) as http_client,
            p[4],
        ):
            await _publish_event_via_binding(
                self._event(),
                direct_publish_timeout=events_module.WORKER_START_DIRECT_PUBLISH_TIMEOUT_SECONDS,
            )
        assert http_client.call_args.kwargs["timeout"] == 20.0
        # the default must fit inside the 30 s publish_event activity budget
        assert events_module._DIRECT_PUBLISH_TIMEOUT_SECONDS < 30

    async def test_ambiguous_error_is_not_resent(self, tmp_path):
        """An upstream HTTP status means the far side answered; re-sending could
        double-deliver, so the fallback must not fire."""
        _component(tmp_path)
        infra = self._infra(
            BindingUnavailableError(
                message=_AMBIGUOUS, binding_name="eventstore", operation="create"
            )
        )
        client = _http_client()
        p = self._patches(infra, client)
        with (
            p[0],
            p[1],
            p[2],
            mock.patch("httpx.AsyncClient", return_value=client) as http_client,
            p[4] as log,
        ):
            with pytest.raises(BindingUnavailableError):
                await _publish_event_via_binding(self._event())
        http_client.assert_not_called()
        assert any(
            str(c.args[0]).startswith("FALLBACK SKIPPED")
            for c in log.warning.call_args_list
        )

    async def test_fallback_disabled_reraises(self, tmp_path):
        _component(tmp_path)
        infra = self._infra(
            BindingUnavailableError(
                message=_NON_DELIVERY, binding_name="eventstore", operation="create"
            )
        )
        client = _http_client()
        p = self._patches(infra, client, enabled=False)
        with (
            p[0],
            p[1],
            p[2],
            mock.patch("httpx.AsyncClient", return_value=client) as http_client,
            p[4],
        ):
            with pytest.raises(BindingUnavailableError):
                await _publish_event_via_binding(self._event())
        http_client.assert_not_called()

    async def test_fallback_failure_keeps_dapr_cause_and_suspends(self, tmp_path):
        _component(tmp_path)
        dapr_cause = RuntimeError("EOF from daprd")
        err = BindingUnavailableError(
            message=_NON_DELIVERY,
            binding_name="eventstore",
            operation="create",
            cause=dapr_cause,
        )
        err.__cause__ = dapr_cause
        infra = self._infra(err)
        client = _http_client(post_side_effect=ConnectionError("tunnel closed"))
        p = self._patches(infra, client)
        with (
            p[0],
            p[1],
            p[2],
            mock.patch("httpx.AsyncClient", return_value=client) as http_client,
            p[4] as log,
        ):
            with pytest.raises(BindingUnavailableError) as exc:
                await _publish_event_via_binding(self._event())
            # second event during the backoff: no HTTP attempt, logged as suspended
            with pytest.raises(BindingUnavailableError):
                await _publish_event_via_binding(self._event())
        assert exc.value.__cause__ is dapr_cause  # original Dapr cause preserved
        assert any("tunnel closed" in n for n in getattr(exc.value, "__notes__", []))
        assert http_client.call_count == 1  # breaker stopped the second attempt
        log.exception.assert_called_once()
        assert str(log.exception.call_args.args[0]).startswith("FALLBACK FAILED")
        assert any(
            str(c.args[0]).startswith("FALLBACK SUSPENDED")
            for c in log.info.call_args_list
        )

    async def test_non_http_component_means_no_fallback(self, tmp_path):
        """The SDK's local-dev eventstore is bindings.localstorage with no url:
        never guess a URL for it."""
        _component(tmp_path, type_="bindings.localstorage", url=None)
        infra = self._infra(
            BindingUnavailableError(
                message=_NON_DELIVERY, binding_name="eventstore", operation="create"
            )
        )
        client = _http_client()
        p = self._patches(infra, client)
        with (
            p[0],
            p[1],
            p[2],
            mock.patch("httpx.AsyncClient", return_value=client) as http_client,
            p[4] as log,
            mock.patch(
                "application_sdk.constants.ATLAN_BASE_URL", "https://should-not-be-used"
            ),
        ):
            with pytest.raises(BindingUnavailableError):
                await _publish_event_via_binding(self._event())
        http_client.assert_not_called()
        assert str(log.error.call_args.args[0]).startswith("FALLBACK UNAVAILABLE")

    def test_url_resolution_honours_event_store_name_and_ignores_bad_siblings(
        self, tmp_path
    ):
        (tmp_path / "aaa-broken.yaml").write_text("this: [is: not: yaml")  # sorts first
        _component(tmp_path, name="events", url="https://named/api/eventingress/")
        with mock.patch("application_sdk.constants.EVENT_STORE_NAME", "events"):
            assert (
                events_module._resolve_event_ingress_url()
                == "https://named/api/eventingress/"
            )

    @pytest.mark.parametrize(
        "sibling_yaml",
        [
            "apiVersion: dapr.io/v1alpha1\nkind: Component\nmetadata:\n",
            "apiVersion: dapr.io/v1alpha1\nkind: Component\nmetadata: []\n",
        ],
        ids=["null-metadata", "list-metadata"],
    )
    def test_url_resolution_skips_shapeless_metadata_siblings(
        self, tmp_path, sibling_yaml
    ):
        """A sibling that parses but has non-dict metadata must not abort the scan."""
        (tmp_path / "aaa-shapeless.yaml").write_text(sibling_yaml)
        _component(tmp_path)
        assert (
            events_module._resolve_event_ingress_url()
            == "https://tenant.example/api/eventingress/"
        )

    def test_url_resolution_has_no_base_url_guess(self, tmp_path):
        with mock.patch(
            "application_sdk.constants.ATLAN_BASE_URL", "https://tenant.example"
        ):
            assert events_module._resolve_event_ingress_url() is None

    def test_url_is_resolved_once_then_cached(self, tmp_path):
        _component(tmp_path)
        assert (
            events_module._resolve_event_ingress_url()
            == "https://tenant.example/api/eventingress/"
        )
        (tmp_path / "eventstore.yaml").unlink()
        assert (
            events_module._resolve_event_ingress_url()
            == "https://tenant.example/api/eventingress/"
        )

    @pytest.mark.parametrize(
        "text,expected",
        [
            (_NON_DELIVERY, True),
            (
                'Post "https://t/": dial tcp 1.2.3.4:443: connect: connection refused',
                True,
            ),
            ("tls: handshake failure", True),
            ("couldn't find output binding eventstore", True),
            (_AMBIGUOUS, False),
            ("received status code 401", False),
            (
                "context deadline exceeded (Client.Timeout exceeded while awaiting headers)",
                False,
            ),
        ],
    )
    def test_non_delivery_classifier(self, text, expected):
        assert (
            events_module._proves_non_delivery(BindingUnavailableError(message=text))
            is expected
        )


class TestPublishEventIsAtLeastOnce:
    """FND-4280: lifecycle events are at-least-once. A failure that may have
    delivered the event is still retried by the ``publish_event`` activity's
    retry policy, because a missing ``workflow_end`` costs consumers more than
    a duplicate they can dedupe on ``metadata.event_id``."""

    @pytest.mark.parametrize(
        "text", [_AMBIGUOUS, _NON_DELIVERY], ids=["ambiguous", "non-delivery"]
    )
    async def test_binding_failure_stays_retryable(self, text) -> None:
        from application_sdk.execution._temporal._activity_errors import (
            EventPublishError,
        )

        err = BindingUnavailableError(
            message=text, binding_name="eventstore", operation="create"
        )
        with mock.patch.object(
            events_module,
            "_publish_event_via_binding",
            mock.AsyncMock(side_effect=err),
        ):
            with pytest.raises(EventPublishError) as exc:
                await publish_event(
                    {
                        "event_type": EventTypes.APPLICATION_EVENT.value,
                        "event_name": ApplicationEventNames.WORKFLOW_END.value,
                        "data": {},
                    }
                )
        assert exc.value.effective_retryable is True
        assert exc.value.__cause__ is err


class TestEventId:
    """``metadata.event_id`` lets consumers dedupe: one id per logical event."""

    @staticmethod
    def _enrich(event_name: str, *, attempt: int = 1, activity_id: str = "7"):
        act_info = mock.MagicMock(
            activity_type="publish_event",
            activity_id=activity_id,
            attempt=attempt,
            workflow_type="wf-type",
            workflow_id="wf-1",
            workflow_run_id="run-1",
        )
        with (
            mock.patch.object(
                events_module.workflow, "info", side_effect=RuntimeError("no ctx")
            ),
            mock.patch.object(events_module.activity, "info", return_value=act_info),
        ):
            return _enrich_event_metadata(
                Event(event_type="application_events", event_name=event_name, data={})
            ).metadata.event_id

    def test_workflow_event_id_is_stable_across_attempts(self) -> None:
        start = ApplicationEventNames.WORKFLOW_START.value
        assert self._enrich(start, attempt=1) == self._enrich(start, attempt=3)
        assert self._enrich(start) != self._enrich(
            ApplicationEventNames.WORKFLOW_END.value
        )

    def test_activity_event_id_differs_per_attempt(self) -> None:
        start = ApplicationEventNames.ACTIVITY_START.value
        assert self._enrich(start, attempt=1) != self._enrich(start, attempt=2)
        assert self._enrich(start, activity_id="1") != self._enrich(
            start, activity_id="2"
        )
        assert self._enrich(start) == self._enrich(start)

    def test_outside_a_workflow_each_event_gets_a_fresh_id(self) -> None:
        with (
            mock.patch.object(
                events_module.workflow, "info", side_effect=RuntimeError("no ctx")
            ),
            mock.patch.object(
                events_module.activity, "info", side_effect=RuntimeError("no ctx")
            ),
        ):
            ids = {
                _enrich_event_metadata(
                    Event(
                        event_type="application_events",
                        event_name="worker_start",
                        data={},
                    )
                ).metadata.event_id
                for _ in range(2)
            }
        assert len(ids) == 2
        assert all(ids)

    def test_preset_event_id_is_kept(self) -> None:
        from application_sdk.contracts.events import EventMetadata

        event = Event(
            event_type="application_events",
            event_name="worker_start",
            data={},
            metadata=EventMetadata(event_id="given"),
        )
        with (
            mock.patch.object(
                events_module.workflow, "info", side_effect=RuntimeError("no ctx")
            ),
            mock.patch.object(
                events_module.activity, "info", side_effect=RuntimeError("no ctx")
            ),
        ):
            assert _enrich_event_metadata(event).metadata.event_id == "given"

    async def test_pre_event_id_payload_gets_one_id_across_retries(self) -> None:
        """A ``publish_event`` input recorded before ``event_id`` existed.

        Workflow histories written by an older SDK carry ``metadata`` without
        an ``event_id`` key. A retry of that activity on this SDK must still
        reconstruct the event and send one stable id on every attempt.
        """
        import json

        import orjson

        from application_sdk.contracts.events import EventMetadata
        from application_sdk.infrastructure.context import InfrastructureContext

        old_metadata = json.loads(json.dumps(EventMetadata().model_dump(mode="json")))
        old_metadata.pop("event_id")
        old_payload = {
            "event_type": EventTypes.APPLICATION_EVENT.value,
            "event_name": ApplicationEventNames.WORKFLOW_START.value,
            "data": {},
            "metadata": old_metadata,
        }

        sent: list[dict] = []

        async def _invoke(*, operation, data, metadata):
            sent.append(orjson.loads(data))

        binding = mock.MagicMock()
        binding.invoke = mock.AsyncMock(side_effect=_invoke)
        infra = InfrastructureContext(event_binding=binding)

        for attempt in (1, 2):
            act_info = mock.MagicMock(
                activity_type="publish_event",
                activity_id="7",
                attempt=attempt,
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
                mock.patch.object(events_module, "_send_lifecycle_event_to_segment"),
                mock.patch.object(
                    events_module.workflow, "info", side_effect=RuntimeError("no ctx")
                ),
                mock.patch.object(
                    events_module.activity, "info", return_value=act_info
                ),
            ):
                await publish_event(dict(old_payload))

        assert len(sent) == 2
        ids = {p["metadata"]["event_id"] for p in sent}
        assert len(ids) == 1
        assert ids != {None}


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
