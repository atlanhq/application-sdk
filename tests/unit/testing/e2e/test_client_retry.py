"""``AEWorkflowClient`` request retries: backoff, ``Retry-After`` and delivery classification.

Covers the POST retry loop, parsing and honouring a tenant's ``Retry-After``
(in both the POST loop and the native-status poll), the retry gap, classifying
whether a failed request was delivered, and the request-level network retry.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import patch

import httpx
import pytest

from application_sdk.testing.e2e._errors import (
    AtlanApiHttpError,
    AtlanApiTimeoutError,
    RequestDelivery,
)
from application_sdk.testing.harness._poll import fake_clock
from application_sdk.testing.harness.automation_engine import (
    DAGRunStatus,
)
from application_sdk.testing.harness.automation_engine._response import AEResponse
from application_sdk.testing.harness.automation_engine.client import (
    _REQUEST_MAX_ATTEMPTS,
)
from application_sdk.testing.harness.automation_engine.retry import (
    MAX_RETRY_AFTER_SECONDS as _MAX_RETRY_AFTER_SECONDS,
)
from application_sdk.testing.harness.automation_engine.retry import (
    RETRY_AFTER_BUDGET_SECONDS as _RETRY_AFTER_BUDGET_SECONDS,
)
from application_sdk.testing.harness.automation_engine.retry import (
    classify_delivery as _classify_delivery,
)
from application_sdk.testing.harness.automation_engine.retry import (
    requested_retry_after as _requested_retry_after,
)
from application_sdk.testing.harness.automation_engine.retry import (
    retry_gap as _retry_gap,
)
from tests.unit.testing._ae_fakes import succeeded
from tests.unit.testing.e2e._client_support import (
    _RUN_ID,
    _SLEEP,
    _drive,
    _http_error,
    _make_client,
    _patch_transport,
)


class TestPostWithRetry:
    """_post_with_retry: locks in the timeout-is-retriable contract."""

    def test_timeout_then_success(self):
        """TimeoutError on attempt 1 → succeeds on attempt 2."""
        client = _make_client()
        with (
            patch.object(
                client._ae,
                "_request",
                side_effect=[TimeoutError("timed out"), AEResponse(200, {"ok": True})],
            ),
            patch(_SLEEP),
        ):
            response = _drive(
                client._ae._post_with_retry(
                    "/some/path",
                    total_attempts=2,
                    sleep_seconds=1,
                    retryable=lambda s, b: s >= 500,
                    op_name="test_op",
                )
            )
            status, body = response.status, response.body
        assert status == 200
        assert body == {"ok": True}

    def test_repeated_timeout_raises_atlan_timeout(self):
        """TimeoutError on every attempt → raises AtlanApiTimeoutError."""
        client = _make_client()
        with (
            patch.object(client._ae, "_request", side_effect=TimeoutError("timed out")),
            patch(_SLEEP),
            pytest.raises(AtlanApiTimeoutError),
        ):
            _drive(
                client._ae._post_with_retry(
                    "/some/path",
                    total_attempts=3,
                    sleep_seconds=1,
                    retryable=lambda s, b: s >= 500,
                    op_name="test_op",
                )
            )

    def test_5xx_then_success(self):
        """HTTP 503 on attempt 1 → succeeds on attempt 2."""
        client = _make_client()
        with (
            patch.object(
                client._ae,
                "_request",
                side_effect=[
                    AEResponse(503, {"err": "overloaded"}),
                    AEResponse(200, {"ok": True}),
                ],
            ),
            patch(_SLEEP),
        ):
            response = _drive(
                client._ae._post_with_retry(
                    "/some/path",
                    total_attempts=2,
                    sleep_seconds=1,
                    retryable=lambda s, b: s >= 500,
                    op_name="test_op",
                )
            )
            status, _ = response.status, response.body
        assert status == 200

    def test_non_retryable_4xx_returns_immediately_without_sleep(self):
        """HTTP 404 with retryable=False → returns on first attempt, no sleep."""
        client = _make_client()
        with (
            patch.object(
                client._ae, "_request", side_effect=[AEResponse(404, {"not": "found"})]
            ),
            patch(_SLEEP) as mock_sleep,
        ):
            response = _drive(
                client._ae._post_with_retry(
                    "/some/path",
                    total_attempts=5,
                    sleep_seconds=1,
                    retryable=lambda s, b: s >= 500,
                    op_name="test_op",
                )
            )
            status, _ = response.status, response.body
        assert status == 404
        mock_sleep.assert_not_called()

    def test_2xx_body_shape_retry(self):
        """2xx with wrong body shape retries; 2xx with correct shape returns.

        Exercises the ``b`` argument of the retryable predicate — the exact
        path introduced for publish_version.  A future refactor that drops
        ``b`` from the _post_with_retry call site would silently break
        publish_version; this test would catch it.
        """
        client = _make_client()
        pending = AEResponse(200, {"status": "pending"})
        success = AEResponse(200, {"status": "success"})
        with (
            patch.object(client._ae, "_request", side_effect=[pending, success]),
            patch(_SLEEP) as mock_sleep,
        ):
            response = _drive(
                client._ae._post_with_retry(
                    "/some/path",
                    total_attempts=3,
                    sleep_seconds=1,
                    retryable=lambda s, b: (
                        s >= 300
                        or not (isinstance(b, dict) and b.get("status") == "success")
                    ),
                    op_name="test_op",
                )
            )
            status, body = response.status, response.body
        assert status == 200
        assert isinstance(body, dict) and body.get("status") == "success"
        mock_sleep.assert_called_once()


# The exact body an overloaded tenant returned behind the 504s in the incident
# this behaviour was written for: five attempts 5s apart spent the whole retry
# budget ~20s into the 120s window the origin had asked for.
_OVERLOADED_504_BODY = {
    "retryable": True,
    "retry_after": 120,
    "what_you_should_do": "**Wait and retry.** Back off for at least 120 seconds.",
}


class TestRequestedRetryAfter:
    """_requested_retry_after: what counts as the origin asking us to wait."""

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            (_OVERLOADED_504_BODY, 120),
            ({"retryAfter": 30}, 30),
            ({"retry_after": "45"}, 45),
            # Fractional hints round up — 0.5s means "at least half a second",
            # so truncating to 0 would drop the hint entirely.
            ({"retry_after": 0.5}, 1),
            ({"retry_after": 1.2}, 2),
            # One level of envelope nesting, as AE's generic error shape uses.
            ({"data": {"retry_after": 60}}, 60),
            ({"error": {"retryAfter": 15}}, 15),
            ({"detail": {"retry_after": 7}}, 7),
        ],
    )
    def test_extracts_hint(self, body, expected):
        assert _requested_retry_after(body) == expected

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"retryable": True},
            {"retry_after": 0},
            {"retry_after": -5},
            {"retry_after": None},
            {"retry_after": "soon"},
            # bool is an int subclass — `retry_after: true` must not read as 1s.
            {"retry_after": True},
            # Nested more than one level deep: not a shape we've seen, and
            # guessing at arbitrary depth risks reading an unrelated field.
            {"data": {"error": {"retry_after": 60}}},
            "504 Gateway Timeout",
            None,
        ],
    )
    def test_no_usable_hint(self, body):
        assert _requested_retry_after(body) is None


class TestRetryGap:
    """_retry_gap: honour the origin's wait, bounded so it can't hang a leg."""

    def test_no_request_uses_the_fixed_gap(self):
        gap = _retry_gap(None, default_seconds=5, budget_left=300)
        assert gap.seconds == 5
        assert gap.requested is None
        assert gap.origin_note == ""

    def test_honours_the_requested_wait(self):
        gap = _retry_gap(120, default_seconds=5, budget_left=300)
        assert gap.seconds == 120
        assert gap.requested == 120

    def test_fixed_gap_is_a_floor_not_a_ceiling(self):
        """A request shorter than the loop's own gap doesn't shorten it."""
        gap = _retry_gap(1, default_seconds=10, budget_left=300)
        assert gap.seconds == 10
        assert gap.requested == 1
        # The wait is the floor, not a cap — the note must not say "capped".
        assert "floored" in gap.origin_note
        assert "capped" not in gap.origin_note

    def test_caps_a_pathological_request(self):
        gap = _retry_gap(86400, default_seconds=5, budget_left=100_000)
        assert gap.seconds == _MAX_RETRY_AFTER_SECONDS
        assert gap.requested == 86400
        assert "capped" in gap.origin_note

    def test_clamps_to_remaining_budget(self):
        gap = _retry_gap(120, default_seconds=5, budget_left=70)
        assert gap.seconds == 70

    @pytest.mark.parametrize("budget_left", [0, -30])
    def test_exhausted_budget_degrades_to_the_fixed_gap(self, budget_left):
        gap = _retry_gap(120, default_seconds=5, budget_left=budget_left)
        assert gap.seconds == 5


class TestPostWithRetryHonoursRetryAfter:
    """The regression this behaviour exists for: a 5xx that names its own window.

    Before, ``_post_with_retry`` slept its fixed gap regardless, so the whole
    attempt budget expired inside the window the origin had asked us to wait
    out — the retry could not succeed by construction.
    """

    def test_sleeps_for_the_window_the_origin_asked_for(self):
        client = _make_client()
        with (
            patch.object(
                client._ae,
                "_request",
                side_effect=[
                    AEResponse(504, _OVERLOADED_504_BODY),
                    AEResponse(200, {"ok": True}),
                ],
            ),
            patch(_SLEEP) as mock_sleep,
        ):
            response = _drive(
                client._ae._post_with_retry(
                    "/some/path",
                    total_attempts=2,
                    sleep_seconds=5,
                    retryable=lambda s, b: s >= 500,
                    op_name="test_op",
                )
            )
            status, _ = response.status, response.body
        assert status == 200
        mock_sleep.assert_called_once_with(120)

    def test_5xx_without_a_hint_still_uses_the_fixed_gap(self):
        client = _make_client()
        with (
            patch.object(
                client._ae,
                "_request",
                side_effect=[
                    AEResponse(503, {"err": "overloaded"}),
                    AEResponse(200, {"ok": True}),
                ],
            ),
            patch(_SLEEP) as mock_sleep,
        ):
            _drive(
                client._ae._post_with_retry(
                    "/some/path",
                    total_attempts=2,
                    sleep_seconds=5,
                    retryable=lambda s, b: s >= 500,
                    op_name="test_op",
                )
            )
        mock_sleep.assert_called_once_with(5)

    def test_honoured_waiting_is_capped_per_call(self):
        """A tenant asking for 120s on every attempt can't stall a leg forever.

        The first attempts honour the request; once the per-call honoured
        budget is spent the remaining attempts fall back to the fixed gap, so
        total honoured-above-the-gap waiting stays at
        ``_RETRY_AFTER_BUDGET_SECONDS``.
        """
        client = _make_client()
        attempts = 5
        fixed_gap = 5
        with (
            patch.object(
                client._ae,
                "_request",
                return_value=AEResponse(504, _OVERLOADED_504_BODY),
            ),
            patch(_SLEEP) as mock_sleep,
        ):
            response = _drive(
                client._ae._post_with_retry(
                    "/some/path",
                    total_attempts=attempts,
                    sleep_seconds=fixed_gap,
                    retryable=lambda s, b: s >= 500,
                    op_name="test_op",
                )
            )
            status, _ = response.status, response.body
        assert status == 504
        slept = [call.args[0] for call in mock_sleep.call_args_list]
        # One sleep per attempt except the last — the attempt count is
        # unchanged by honouring the hint; only the gaps are.
        assert len(slept) == attempts - 1
        assert max(slept) == _MAX_RETRY_AFTER_SECONDS
        honoured = sum(gap - fixed_gap for gap in slept)
        assert honoured <= _RETRY_AFTER_BUDGET_SECONDS
        # Two full 120s waits, a third clipped to what's left of the budget,
        # then back on the fixed gap for the rest.
        assert slept == [120, 120, 70, fixed_gap]

    def test_terminal_error_carries_the_requested_wait(self):
        """create_workflow's raise keeps the hint for the operator to see."""
        client = _make_client()
        with (
            patch.object(
                client._ae,
                "_request",
                return_value=AEResponse(504, _OVERLOADED_504_BODY),
            ),
            patch(_SLEEP),
            pytest.raises(AtlanApiHttpError) as excinfo,
        ):
            client.create_workflow("wf-name", retries=1, retry_sleep_seconds=1)
        assert excinfo.value.retry_after_seconds == 120


class TestPollNativeStatusHonoursRetryAfter:
    """The same fixed-gap bug in the poll loop: a 120s hint must not burn the
    transient-failure streak inside the origin's own wait window."""

    def test_backs_off_for_the_requested_window(self):
        client = _make_client()
        err = AtlanApiHttpError(
            message="native-status failed: HTTP 504",
            target="GET /api/service/package-workflows/native-status HTTP 504",
            retry_after_seconds=120,
        )
        with (
            patch.object(
                client._ae, "get_native_status", side_effect=[err, succeeded("extract")]
            ),
            fake_clock() as clock,
        ):
            result = client.poll_native_status(
                _RUN_ID,
                interval_seconds=10,
                timeout_seconds=600,
                max_transient_failures=5,
            )
        assert result.status == DAGRunStatus.SUCCEEDED
        assert clock.slept == [120]

    def test_hintless_error_keeps_the_poll_cadence(self):
        client = _make_client()
        with (
            patch.object(
                client._ae,
                "get_native_status",
                side_effect=[_http_error(), succeeded("extract")],
            ),
            fake_clock() as clock,
        ):
            client.poll_native_status(
                _RUN_ID,
                interval_seconds=10,
                timeout_seconds=600,
                max_transient_failures=5,
            )
        assert clock.slept == [10]

    def test_long_backoff_counts_against_the_poll_timeout(self):
        """Honouring a long wait must not let the loop outlive timeout_seconds."""
        client = _make_client()
        err = AtlanApiHttpError(
            message="native-status failed: HTTP 504",
            target="GET /api/service/package-workflows/native-status HTTP 504",
            retry_after_seconds=120,
        )
        with (
            patch.object(client._ae, "get_native_status", side_effect=[err] * 10),
            fake_clock() as clock,
            pytest.raises(AtlanApiTimeoutError),
        ):
            client.poll_native_status(
                _RUN_ID,
                interval_seconds=10,
                timeout_seconds=200,
                max_transient_failures=5,
            )
        # Each honoured sleep is clamped to the remaining timeout budget:
        # 120s requested against a 200s deadline sleeps 120s, then only 80s,
        # so the loop exits exactly at the deadline rather than overshooting.
        assert clock.slept == [120, 80]

    def test_honoured_wait_is_clamped_to_the_remaining_timeout(self):
        """timeout_seconds < retry_after: the first sleep stops at the deadline."""
        client = _make_client()
        err = AtlanApiHttpError(
            message="native-status failed: HTTP 504",
            target="GET /api/service/package-workflows/native-status HTTP 504",
            retry_after_seconds=120,
        )
        with (
            patch.object(client._ae, "get_native_status", side_effect=[err] * 10),
            fake_clock() as clock,
            pytest.raises(AtlanApiTimeoutError),
        ):
            client.poll_native_status(
                _RUN_ID,
                interval_seconds=10,
                timeout_seconds=50,
                max_transient_failures=5,
            )
        # 50s remain and the origin asked for 120s: one clamped 50s sleep
        # reaches the deadline exactly; the loop never sleeps past it.
        assert clock.slept == [50]

    def test_honoured_backoff_is_budgeted_across_the_poll_loop(self):
        """A tenant repeating retry_after: 120 exhausts the shared budget, then
        the loop falls back to the poll cadence — same accounting as
        _post_with_retry."""
        client = _make_client()
        err = AtlanApiHttpError(
            message="native-status failed: HTTP 504",
            target="GET /api/service/package-workflows/native-status HTTP 504",
            retry_after_seconds=120,
        )
        with (
            patch.object(client._ae, "get_native_status", side_effect=[err] * 10),
            fake_clock() as clock,
            pytest.raises(AtlanApiHttpError),
        ):
            client.poll_native_status(
                _RUN_ID,
                interval_seconds=10,
                timeout_seconds=10000,
                max_transient_failures=5,
            )
        # 110s honoured per wait against the 300s budget: two full 120s waits
        # (110 + 110 honoured), a third clamped to the 80s of budget left
        # (the budget caps the whole wait, not just the above-floor part, so
        # 110 + 110 + 80 = 300), then the fixed 10s cadence once the budget
        # is spent — no unbounded 120s waits. The fifth error hits the
        # transient-failure cap and re-raises.
        assert clock.slept == [
            120,
            120,
            80,
            10,
        ]


def _response(status: int, raw: bytes) -> httpx.Response:
    return httpx.Response(status_code=status, content=raw)


class TestClassifyDelivery:
    """Only a connect-phase failure proves the origin never saw the request."""

    @pytest.mark.parametrize(
        "exc",
        [
            httpx.ConnectTimeout("handshake never completed"),
            httpx.ConnectError("name resolution failed"),
            httpx.PoolTimeout("no connection acquired"),
        ],
    )
    def test_connect_phase_is_not_delivered(self, exc):
        assert _classify_delivery(exc) is RequestDelivery.NOT_DELIVERED

    @pytest.mark.parametrize(
        "exc",
        [
            httpx.ReadTimeout("the read operation timed out"),
            httpx.WriteTimeout("write timed out"),
            httpx.RemoteProtocolError("server disconnected"),
            httpx.ReadError("connection reset"),
            OSError("something else entirely"),
        ],
    )
    def test_everything_after_the_handshake_is_ambiguous(self, exc):
        assert _classify_delivery(exc) is RequestDelivery.AMBIGUOUS


class TestRequestNetworkRetry:
    """_request: transient network errors retry; sustained ones surface as
    AtlanApiTimeoutError (an AppError) so the poll loop tolerates them instead
    of crashing on a raw transport error mid-poll."""

    def test_retries_transient_then_succeeds(self):
        """A transport error on attempt 1 → succeeds on attempt 2."""
        client = _make_client()
        with (
            _patch_transport(
                httpx.ConnectError("dns blip"), _response(200, b'{"ok": true}')
            ),
            patch(_SLEEP),
        ):
            response = _drive(client._ae._request("GET", "/native-status"))
            status, body = response.status, response.body
        assert status == 200
        assert body == {"ok": True}

    def test_sustained_network_error_raises_atlan_timeout(self):
        """A transport error on every attempt → AtlanApiTimeoutError."""
        client = _make_client()
        with (
            _patch_transport(httpx.ConnectError("name resolution")) as mock_req,
            patch(_SLEEP),
            pytest.raises(AtlanApiTimeoutError),
        ):
            _drive(client._ae._request("GET", "/native-status"))
        assert mock_req.call_count == _REQUEST_MAX_ATTEMPTS

    def test_5xx_returns_immediately_without_retry(self):
        """A real 5xx HTTP response is returned, not retried as a network error."""
        client = _make_client()
        with (
            _patch_transport(_response(500, b'{"err": "boom"}')) as mock_req,
            patch(_SLEEP) as mock_sleep,
        ):
            response = _drive(client._ae._request("GET", "/native-status"))
            status, body = response.status, response.body
        assert status == 500
        assert body == {"err": "boom"}
        assert mock_req.call_count == 1
        mock_sleep.assert_not_called()

    def test_non_json_body_returns_raw_text(self):
        """A 2xx that isn't JSON degrades to text rather than crashing."""
        client = _make_client()
        with _patch_transport(_response(200, b"<html>gateway</html>")):
            response = _drive(client._ae._request("GET", "/native-status"))
            status, body = response.status, response.body
        assert status == 200
        assert body == "<html>gateway</html>"

    def test_the_date_header_is_the_tenants_clock(self):
        """``Date`` comes back as an aware UTC instant, whatever the body is."""
        client = _make_client()
        answer = httpx.Response(
            200,
            content=b"<html>gateway</html>",
            headers={"Date": "Fri, 04 Dec 2026 09:30:05 GMT"},
            request=httpx.Request("GET", "https://tenant.example.invalid/x"),
        )
        with _patch_transport(answer):
            response = _drive(client._ae._request("GET", "/native-status"))
        assert response.server_time == datetime(2026, 12, 4, 9, 30, 5, tzinfo=UTC)

    @pytest.mark.parametrize("date", [None, "", "not a date"])
    def test_a_missing_or_bad_date_header_is_none(self, date):
        client = _make_client()
        headers = {} if date is None else {"Date": date}
        answer = httpx.Response(
            200,
            content=b"{}",
            headers=headers,
            request=httpx.Request("GET", "https://tenant.example.invalid/x"),
        )
        with _patch_transport(answer):
            response = _drive(client._ae._request("GET", "/native-status"))
        assert response.server_time is None

    def test_error_carries_the_delivery_classification(self):
        """The raised error records whether the origin can have seen the
        request — _post_with_retry's re-POST decision reads this."""
        client = _make_client()
        with (
            _patch_transport(httpx.ReadTimeout("read timed out")),
            patch(_SLEEP),
            pytest.raises(AtlanApiTimeoutError) as excinfo,
        ):
            _drive(client._ae._request("GET", "/native-status"))
        assert excinfo.value.delivery is RequestDelivery.AMBIGUOUS

        with (
            _patch_transport(httpx.ConnectTimeout("handshake never completed")),
            patch(_SLEEP),
            pytest.raises(AtlanApiTimeoutError) as excinfo,
        ):
            _drive(client._ae._request("GET", "/native-status"))
        assert excinfo.value.delivery is RequestDelivery.NOT_DELIVERED
