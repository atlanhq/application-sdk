"""``AEWorkflowClient.submit_workflow``: credential conflicts, cold starts, idempotency and reconciliation.

Covers rotating a conflicting credential name, detecting and waiting out an app
pod that is not ready yet, treating an already-active run as the submitted one,
and reconciling an ambiguous submit against the runs created since it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import httpx
import pytest

from application_sdk.testing.e2e._errors import (
    AppNotReadyError,
    AtlanAEWorkflowAlreadyActiveError,
    AtlanApiHttpError,
    AtlanApiTimeoutError,
    RequestDelivery,
)
from application_sdk.testing.harness._poll import fake_clock
from application_sdk.testing.harness.automation_engine import (
    RunLookup,
)
from application_sdk.testing.harness.automation_engine._response import AEResponse
from application_sdk.testing.harness.automation_engine.client import (
    _RECONCILE_CLOCK_SKEW_SECONDS,
    WorkflowSlugScan,
)
from application_sdk.testing.harness.automation_engine.retry import RunSnapshot
from application_sdk.testing.harness.automation_engine.retry import (
    is_already_active_run as _is_already_active_run,
)
from application_sdk.testing.harness.automation_engine.retry import (
    is_app_not_ready as _is_app_not_ready,
)
from application_sdk.testing.harness.automation_engine.retry import (
    is_credential_name_conflict as _is_credential_name_conflict,
)
from application_sdk.testing.harness.automation_engine.retry import (
    newest_run_since as _newest_run_since,
)
from application_sdk.testing.harness.automation_engine.retry import (
    parse_run_timestamp as _parse_run_timestamp,
)
from application_sdk.testing.harness.automation_engine.retry import (
    rotate_submit_credential_name as _rotate_submit_credential_name,
)
from application_sdk.testing.harness.bridge import run_sync
from tests.unit.testing.e2e._client_support import (
    _SLEEP,
    _drive,
    _make_client,
    _patch_transport,
)


class TestCredentialConflictHelpers:
    """The credential-name conflict detector + name rotator (submit idempotency)."""

    def test_conflict_detected_in_dict_and_str_body(self):
        dup = {
            "code": 1002,
            "message": "ERROR #23505 duplicate key value violates unique "
            'constraint "credentials_name_key"',
        }
        assert _is_credential_name_conflict(400, dup) is True
        assert _is_credential_name_conflict(409, "…credentials_name_key…") is True

    def test_not_a_conflict(self):
        assert _is_credential_name_conflict(500, {"err": "overloaded"}) is False
        assert _is_credential_name_conflict(200, {"ok": True}) is False  # <400
        assert _is_credential_name_conflict(400, {"message": "other"}) is False

    def test_rotate_appends_and_increments_retry_suffix(self):
        payload = {
            "payload": [{"type": "credential", "body": {"name": "default-pg-42-1"}}]
        }
        _rotate_submit_credential_name(payload)
        assert payload["payload"][0]["body"]["name"] == "default-pg-42-1-retry1"
        _rotate_submit_credential_name(payload)
        assert payload["payload"][0]["body"]["name"] == "default-pg-42-1-retry2"

    def test_rotate_is_noop_without_credential(self):
        # public-source submit — no `payload` credential block
        p = {"metadata": {"name": "x"}, "spec": {}}
        _rotate_submit_credential_name(p)
        assert p == {"metadata": {"name": "x"}, "spec": {}}
        _rotate_submit_credential_name(None)  # must not raise


class TestSubmitWorkflowCredentialRetry:
    """submit_workflow recovers from AE's non-idempotent credential create."""

    @staticmethod
    def _payload_with_cred() -> dict:
        return {
            "metadata": {"name": "atlan-postgres-1234"},
            "spec": {
                "templates": [{"dag": {"tasks": [{"arguments": {"parameters": []}}]}}]
            },
            "payload": [
                {
                    "parameter": "credentialGuid",
                    "type": "credential",
                    "body": {"name": "default-postgres-1234-1", "authType": "basic"},
                }
            ],
        }

    def test_credentials_name_key_400_is_retried_with_rotated_name(self):
        """400 credentials_name_key on attempt 1 → rotate name → succeed on retry."""
        client = _make_client()
        dup = AEResponse(
            400,
            {
                "code": 1002,
                "message": "duplicate key value violates "
                'unique constraint "credentials_name_key"',
            },
        )
        ok = AEResponse(200, {"data": {"run_id": "run-xyz"}})
        payload = self._payload_with_cred()
        with (
            patch.object(client._ae, "_request", side_effect=[dup, ok]),
            patch(_SLEEP),
        ):
            run_id = client.submit_workflow(payload, retries=4, retry_sleep_seconds=0)
        assert run_id == "run-xyz"
        # the credential name was rotated before the successful retry
        assert payload["payload"][0]["body"]["name"] == "default-postgres-1234-1-retry1"

    def test_5xx_then_success_also_rotates_credential(self):
        """A transient 5xx (which AE may have committed) rotates before retry."""
        client = _make_client()
        payload = self._payload_with_cred()
        with (
            patch.object(
                client._ae,
                "_request",
                side_effect=[
                    AEResponse(503, {"err": "overloaded"}),
                    AEResponse(200, {"run_id": "r2"}),
                ],
            ),
            patch(_SLEEP),
        ):
            run_id = client.submit_workflow(payload, retries=4, retry_sleep_seconds=0)
        assert run_id == "r2"
        assert payload["payload"][0]["body"]["name"] == "default-postgres-1234-1-retry1"

    def test_persistent_conflict_eventually_raises(self):
        """All attempts conflict → still fails loudly (no silent pass)."""
        client = _make_client()
        dup = AEResponse(400, {"message": 'unique constraint "credentials_name_key"'})
        with (
            patch.object(client._ae, "_request", side_effect=[dup, dup]),
            patch(_SLEEP),
        ):
            with pytest.raises(AtlanApiHttpError):
                client.submit_workflow(
                    self._payload_with_cred(), retries=1, retry_sleep_seconds=0
                )


# Heracles echoes a refused dial to the tenant app pod back as an HTTP 500
# carrying the Go net error verbatim (FND-402).
_REFUSED_BODY = {
    "error": "dial tcp 10.0.0.5:8000: connect: connection refused",
}


class TestAppNotReadyDetection:
    """_is_app_not_ready: the tenant-app cold-start shape, and only that shape."""

    def test_refused_dial_detected_in_dict_and_str_body(self):
        assert _is_app_not_ready(500, _REFUSED_BODY) is True
        assert (
            _is_app_not_ready(
                502, "… dial tcp 10.0.0.5:8000: connect: Connection Refused"
            )
            is True
        )

    def test_bare_connection_refused_substring_is_not_app_not_ready(self):
        # The match requires the refused-dial-to-:8000 sequence, not the bare
        # substring: a genuine terminal 5xx whose body merely mentions a refused
        # connection (e.g. an upstream DB dial surfaced through Heracles) must
        # not be mis-named AppNotReadyError.
        assert _is_app_not_ready(500, "… connect: Connection Refused") is False
        assert (
            _is_app_not_ready(
                500, {"err": "upstream db dial: connection refused on :5432"}
            )
            is False
        )

    def test_other_submit_failures_are_not_app_not_ready(self):
        # A genuine AE 5xx, a 4xx, the already-active conflict, and any 2xx must
        # not read as a cold start — each has its own terminal handling.
        assert _is_app_not_ready(500, {"err": "internal error"}) is False
        assert _is_app_not_ready(400, {"message": "bad payload"}) is False
        assert _is_app_not_ready(500, _MASKED_409_BODY) is False
        assert _is_app_not_ready(200, {"run_id": "r"}) is False

    def test_4xx_carrying_the_markers_is_not_app_not_ready(self):
        # The status gate is 5xx-only, so a request-side rejection AE decided
        # without dialling the pod stays a terminal AtlanApiHttpError even when
        # its body happens to carry all three markers (e.g. an echoed-back
        # payload). Heracles reports the real refused dial as a 500.
        assert _is_app_not_ready(400, _REFUSED_BODY) is False
        assert _is_app_not_ready(404, _REFUSED_BODY) is False
        assert _is_app_not_ready(499, _REFUSED_BODY) is False
        assert _is_app_not_ready(500, _REFUSED_BODY) is True


class TestSubmitWorkflowAppColdStart:
    """A cold-starting tenant app pod: retried by the existing loop, then named."""

    def test_refused_dial_is_retried_by_the_existing_5xx_retry(self):
        """No second loop needed — a refused dial IS a retryable 5xx."""
        client = _make_client()
        refused = AEResponse(500, _REFUSED_BODY)
        with (
            patch.object(
                client._ae,
                "_request",
                side_effect=[
                    refused,
                    refused,
                    AEResponse(200, {"data": {"run_id": "run-warm"}}),
                ],
            ),
            patch(_SLEEP),
        ):
            run_id = client.submit_workflow(
                {"metadata": {"name": "wf"}}, retries=60, retry_sleep_seconds=0
            )
        assert run_id == "run-warm"

    def test_budget_exhausted_raises_app_not_ready_with_typed_fields(self):
        """Terminal cold start is named, not surfaced as an opaque 500."""
        client = _make_client()
        refused = AEResponse(500, _REFUSED_BODY)
        with (
            patch.object(client._ae, "_request", side_effect=[refused] * 3),
            patch(_SLEEP),
        ):
            with pytest.raises(AppNotReadyError) as excinfo:
                client.submit_workflow(
                    {"metadata": {"name": "wf"}}, retries=2, retry_sleep_seconds=0
                )
        err = excinfo.value
        # attempts/elapsed_seconds are queryable fields, not just prose — same
        # shape as DaprSidecarUnreachableError.
        assert err.attempts == 3
        assert err.elapsed_seconds is not None
        assert "never accepted connections on :8000" in err.message

    def test_genuine_5xx_still_raises_atlan_api_http_error(self):
        """The cold-start naming never swallows a real AE failure."""
        client = _make_client()
        with (
            patch.object(
                client._ae,
                "_request",
                side_effect=[AEResponse(500, {"err": "boom"})] * 2,
            ),
            patch(_SLEEP),
        ):
            with pytest.raises(AtlanApiHttpError):
                client.submit_workflow(
                    {"metadata": {"name": "wf"}}, retries=1, retry_sleep_seconds=0
                )


# The exact body observed in prod: AE's 409 "already active" masked as a 500 by
# Heracles (the AE proxy; see application-sdk#2657 openapi e2e leg).
_MASKED_409_BODY = {
    "code": 500,
    "error": "Internal Server Error",
    "message": (
        "ae: SubmitWorkflow returned HTTP 409: "
        '{"code":"AE-WF-409-03","message":"A run for workflow '
        "'openapi-e2e-full-ci-1' is already active\"}"
    ),
    "requestId": "oobbCDVUvlvIix5Sh9koKRCQASOtqSbf",
}


class TestSubmitWorkflowIdempotency:
    """A submit is not idempotent: a blind retry after AE already accepted one
    spawns a duplicate run AE marks Skipped, which the harness then mistracks.
    submit_workflow must (a) never re-POST on a network timeout and (b) treat
    the 'already active' conflict — even masked as a 500 — as terminal."""

    def test_is_already_active_detects_masked_500(self):
        assert _is_already_active_run(500, _MASKED_409_BODY) is True

    def test_is_already_active_detects_bare_409(self):
        assert _is_already_active_run(409, {"code": "AE-WF-409-03"}) is True
        # matched by code even in free-form text, case-insensitively
        assert _is_already_active_run(409, "conflict: ae-wf-409-03") is True

    def test_is_already_active_ignores_plain_5xx_and_success(self):
        assert _is_already_active_run(500, {"error": "Internal Server Error"}) is False
        assert _is_already_active_run(503, {"err": "overloaded"}) is False
        # the generic "already active" phrase WITHOUT the AE-WF-409-03 code must
        # NOT match — a transient 5xx that happens to mention it stays retryable
        assert _is_already_active_run(503, "broker already active on node 2") is False
        # never match a 2xx body even if it carried the code
        assert _is_already_active_run(200, {"code": "AE-WF-409-03"}) is False

    def test_masked_409_raises_and_does_not_retry(self):
        """The masked-500 conflict must raise AtlanAEWorkflowAlreadyActiveError
        on the first response — not be retried as a transient 5xx."""
        client = _make_client()
        with (
            patch.object(
                client._ae, "_request", return_value=AEResponse(500, _MASKED_409_BODY)
            ) as mock_req,
            patch(_SLEEP) as mock_sleep,
            pytest.raises(AtlanAEWorkflowAlreadyActiveError),
        ):
            client.submit_workflow({"any": "payload"})
        assert mock_req.call_count == 1
        mock_sleep.assert_not_called()

    def test_bare_409_raises_and_does_not_retry(self):
        """An unmasked 409 carrying AE-WF-409-03 must also raise
        AtlanAEWorkflowAlreadyActiveError without retrying — submit's retryable
        predicate only covers 5xx, and this conflict is terminal regardless."""
        client = _make_client()
        bare_409 = AEResponse(
            409, {"code": "AE-WF-409-03", "message": "already active"}
        )
        with (
            patch.object(client._ae, "_request", return_value=bare_409) as mock_req,
            patch(_SLEEP) as mock_sleep,
            pytest.raises(AtlanAEWorkflowAlreadyActiveError),
        ):
            client.submit_workflow({"any": "payload"})
        assert mock_req.call_count == 1
        mock_sleep.assert_not_called()

    def test_ambiguous_network_timeout_is_not_reposted(self):
        """A read-timeout on submit is ambiguous (AE may have accepted it), so
        submit_workflow must surface it without re-POSTing — reporting the one
        attempt actually made, not total_attempts, and naming why it stopped."""
        client = _make_client()
        ambiguous = AtlanApiTimeoutError(
            message="read timed out",
            operation="/submit",
            delivery=RequestDelivery.AMBIGUOUS,
        )
        with (
            patch.object(client._ae, "_request", side_effect=ambiguous) as mock_req,
            patch(_SLEEP),
            pytest.raises(AtlanApiTimeoutError, match=r"after 1 attempt") as excinfo,
        ):
            client.submit_workflow({"any": "payload"})
        assert mock_req.call_count == 1
        assert "not re-issued" in str(excinfo.value)

    def test_unclassified_timeout_is_treated_as_ambiguous(self):
        """A bare TimeoutError carries no delivery classification, so the
        conservative default applies and submit still refuses to re-POST."""
        client = _make_client()
        with (
            patch.object(
                client._ae, "_request", side_effect=TimeoutError("read timed out")
            ) as mock_req,
            patch(_SLEEP),
            pytest.raises(AtlanApiTimeoutError, match=r"after 1 attempt"),
        ):
            client.submit_workflow({"any": "payload"})
        assert mock_req.call_count == 1

    def test_connect_failure_is_reposted_within_the_budget(self):
        """A connect-phase failure never reached AE, so submit re-POSTs it
        despite being non-idempotent — and recovers when the next one lands.
        This is the blackholed-CI-hairpin case that used to red a whole leg."""
        client = _make_client()
        never_sent = AtlanApiTimeoutError(
            message="handshake never completed",
            operation="/submit",
            delivery=RequestDelivery.NOT_DELIVERED,
        )
        with (
            patch.object(
                client._ae,
                "_request",
                side_effect=[never_sent, AEResponse(200, {"run_id": "r-2"})],
            ) as mock_req,
            patch(_SLEEP),
        ):
            assert client.submit_workflow({"any": "payload"}) == "r-2"
        assert mock_req.call_count == 2

    def test_sustained_connect_failure_exhausts_the_budget_then_raises(self):
        """Re-POSTing a never-delivered submit is bounded by the caller's
        attempt budget, not unbounded — and the raise reports the real count."""
        client = _make_client()
        never_sent = AtlanApiTimeoutError(
            message="handshake never completed",
            operation="/submit",
            delivery=RequestDelivery.NOT_DELIVERED,
        )
        with (
            patch.object(client._ae, "_request", side_effect=never_sent) as mock_req,
            patch(_SLEEP),
            pytest.raises(AtlanApiTimeoutError, match=r"after 3 attempt") as excinfo,
        ):
            client.submit_workflow({"any": "payload"}, retries=2)
        assert mock_req.call_count == 3
        # It exhausted the budget rather than declining to re-issue.
        assert "not re-issued" not in str(excinfo.value)

    def test_request_no_repost_on_timeout_when_disabled(self):
        """_request(retry_network_errors=False) issues exactly one POST on a
        transport error instead of the usual _REQUEST_MAX_ATTEMPTS — the
        re-POST decision belongs to _post_with_retry, not to a nested loop."""
        client = _make_client()
        with (
            _patch_transport(httpx.ReadTimeout("read timed out")) as mock_req,
            patch(_SLEEP),
            pytest.raises(AtlanApiTimeoutError),
        ):
            _drive(
                client._ae._request(
                    "POST", "/submit", body={}, retry_network_errors=False
                )
            )
        assert mock_req.call_count == 1

    def test_request_no_repost_even_when_never_delivered(self):
        """Same for a connect failure: _request still makes exactly one call.
        Re-POSTing it is safe, but doing so HERE would nest inside
        _post_with_retry's loop and blow the cold-start attempt budget."""
        client = _make_client()
        with (
            _patch_transport(httpx.ConnectTimeout("no handshake")) as mock_req,
            patch(_SLEEP),
            pytest.raises(AtlanApiTimeoutError) as excinfo,
        ):
            _drive(
                client._ae._request(
                    "POST", "/submit", body={}, retry_network_errors=False
                )
            )
        assert mock_req.call_count == 1
        assert excinfo.value.delivery is RequestDelivery.NOT_DELIVERED

    def test_genuine_5xx_still_retries_then_succeeds(self):
        """A real 5xx that is NOT the already-active conflict remains retryable,
        so a transient AE blip still recovers."""
        client = _make_client()
        with (
            patch.object(
                client._ae,
                "_request",
                side_effect=[
                    AEResponse(503, {"err": "overloaded"}),
                    AEResponse(200, {"run_id": "r-ok"}),
                ],
            ) as mock_req,
            patch(_SLEEP),
        ):
            run_id = client.submit_workflow({"any": "payload"})
        assert run_id == "r-ok"
        assert mock_req.call_count == 2

    def test_happy_path_returns_run_id(self):
        client = _make_client()
        with patch.object(
            client._ae, "_request", return_value=AEResponse(200, {"run_id": "r-1"})
        ):
            assert client.submit_workflow({"any": "payload"}) == "r-1"


class TestParseRunTimestamp:
    """created_at decides adopt-vs-resubmit, so an unrecognised shape must read
    as unknown rather than as a plausible-looking instant."""

    def test_iso_with_offset(self):
        parsed = _parse_run_timestamp("2026-08-20T13:58:39.123456+00:00")
        assert parsed == datetime(2026, 8, 20, 13, 58, 39, 123456, tzinfo=UTC)

    def test_iso_with_zulu_suffix(self):
        parsed = _parse_run_timestamp("2026-08-20T13:58:39Z")
        assert parsed == datetime(2026, 8, 20, 13, 58, 39, tzinfo=UTC)

    def test_naive_iso_is_read_as_utc(self):
        """Both AE backends stamp UTC; a naive value is not local time."""
        parsed = _parse_run_timestamp("2026-08-20T13:58:39")
        assert parsed == datetime(2026, 8, 20, 13, 58, 39, tzinfo=UTC)

    def test_epoch_milliseconds(self):
        """The Atlan-mode registry derives created_at from a metastore entity
        create time, which is epoch milliseconds."""
        assert _parse_run_timestamp(1787234319000) == datetime(
            2026, 8, 20, 13, 58, 39, tzinfo=UTC
        )

    def test_epoch_seconds(self):
        assert _parse_run_timestamp(1787234319) == datetime(
            2026, 8, 20, 13, 58, 39, tzinfo=UTC
        )

    @pytest.mark.parametrize(
        "raw", [None, "", "not-a-date", True, False, {"nested": 1}, []]
    )
    def test_unrecognised_shapes_are_unknown_not_guessed(self, raw):
        assert _parse_run_timestamp(raw) is None


class TestNewestRunSince:
    """Picking our run out of AE's BulkResponse[WorkflowRun]."""

    _FLOOR = datetime(2026, 8, 20, 13, 0, 0, tzinfo=UTC)

    def test_returns_the_first_run_at_or_after_the_floor(self):
        body = {
            "data": [
                {"guid": "newer", "created_at": "2026-08-20T14:00:00Z"},
                {"guid": "older", "created_at": "2026-08-20T12:00:00Z"},
            ]
        }
        assert _newest_run_since(body, self._FLOOR) == "newer"

    def test_ignores_runs_created_before_the_floor(self):
        body = {"data": [{"guid": "older", "created_at": "2026-08-20T12:00:00Z"}]}
        assert _newest_run_since(body, self._FLOOR) is None

    def test_an_excluded_run_is_skipped_for_the_next_one(self):
        body = {
            "data": [
                {"guid": "listed-before", "created_at": "2026-08-20T14:00:00Z"},
                {"guid": "ours", "created_at": "2026-08-20T13:30:00Z"},
            ]
        }
        assert _newest_run_since(body, self._FLOOR, exclude={"listed-before"}) == "ours"

    def test_floor_is_inclusive(self):
        body = {"data": [{"guid": "exact", "created_at": "2026-08-20T13:00:00Z"}]}
        assert _newest_run_since(body, self._FLOOR) == "exact"

    def test_skips_rows_whose_timestamp_cannot_be_parsed(self):
        """An unparseable row must not be adopted on optimism — the harness
        would then poll a run it never submitted."""
        body = {
            "data": [
                {"guid": "unparseable", "created_at": "???"},
                {"guid": "good", "created_at": "2026-08-20T14:00:00Z"},
            ]
        }
        assert _newest_run_since(body, self._FLOOR) == "good"

    def test_accepts_run_id_as_well_as_guid(self):
        body = {"data": [{"run_id": "r-1", "created_at": "2026-08-20T14:00:00Z"}]}
        assert _newest_run_since(body, self._FLOOR) == "r-1"

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"data": None},
            {"data": []},
            {"data": "not a list"},
            {"data": [None, 7, "x"]},
            {"data": [{"created_at": "2026-08-20T14:00:00Z"}]},  # no id
            {"data": [{"guid": "", "created_at": "2026-08-20T14:00:00Z"}]},
        ],
    )
    def test_malformed_bodies_yield_nothing(self, body):
        assert _newest_run_since(body, self._FLOOR) is None


class TestFindRunCreatedSince:
    """The reconcile read: found / proven-absent / never-answered."""

    _SINCE = datetime(2026, 8, 20, 13, 58, 45, tzinfo=UTC)

    def test_found_run_is_conclusive(self):
        client = _make_client()
        body = {"data": [{"guid": "r-real", "created_at": "2026-08-20T13:58:46Z"}]}
        with patch.object(client._ae, "_request", return_value=AEResponse(200, body)):
            lookup = client.find_run_created_since("slug-x", self._SINCE)
        assert lookup == RunLookup(run_id="r-real", conclusive=True)

    def test_queries_ae_under_the_slug(self):
        client = _make_client()
        with patch.object(
            client._ae, "_request", return_value=AEResponse(200, {"data": []})
        ) as mock_req:
            client.find_run_created_since(
                "slug/with space", self._SINCE, timeout_seconds=0
            )
        _, path = mock_req.call_args[0]
        assert path.startswith("/automation/api/v1/runs?")
        assert "workflow_slug=slug%2Fwith%20space" in path
        # Widened so AE's own default filters cannot hide our run.
        assert "include_test_runs=true" in path
        assert "include_system=true" in path

    def test_empty_answer_is_proof_of_absence(self):
        client = _make_client()
        with patch.object(
            client._ae, "_request", return_value=AEResponse(200, {"data": []})
        ):
            lookup = client.find_run_created_since(
                "slug-x", self._SINCE, timeout_seconds=0
            )
        assert lookup == RunLookup(run_id=None, conclusive=True)

    def test_unanswered_read_proves_nothing(self):
        """If the fault that killed the submit also kills every reconcile read,
        the answer must stay unknown — never 'absent', which would authorise
        the duplicate submit this whole mechanism exists to prevent."""
        client = _make_client()
        with patch.object(
            client._ae,
            "_request",
            side_effect=AtlanApiTimeoutError(message="blackholed"),
        ):
            lookup = client.find_run_created_since(
                "slug-x", self._SINCE, timeout_seconds=0
            )
        assert lookup == RunLookup(run_id=None, conclusive=False)

    def test_non_2xx_read_proves_nothing(self):
        client = _make_client()
        with patch.object(
            client._ae, "_request", return_value=AEResponse(503, {"err": "down"})
        ):
            lookup = client.find_run_created_since(
                "slug-x", self._SINCE, timeout_seconds=0
            )
        assert lookup.conclusive is False

    def test_polls_until_the_run_becomes_searchable(self):
        """AE serves this list from Elasticsearch, so a run committed just
        before the connection died can take a moment to appear. One empty
        answer is not the end of the search.

        Under ``fake_clock`` rather than ``patch(_SLEEP)``: this loop is a
        *deadline* loop, so it sleeps through ``_poll``'s swappable default and
        never touches ``sleep_async``. Patching the retry seam here left the two
        ``interval_seconds`` gaps running on the real clock — twenty seconds of
        the unit suite spent proving nothing the fake does not prove. See
        FND-962.
        """
        client = _make_client()
        late = {"data": [{"guid": "r-late", "created_at": "2026-08-20T13:58:46Z"}]}
        with (
            patch.object(
                client._ae,
                "_request",
                side_effect=[
                    AEResponse(200, {"data": []}),
                    AEResponse(200, {"data": []}),
                    AEResponse(200, late),
                ],
            ) as mock_req,
            fake_clock() as clock,
        ):
            lookup = client.find_run_created_since(
                "slug-x", self._SINCE, timeout_seconds=60, interval_seconds=10
            )
        assert lookup.run_id == "r-late"
        assert mock_req.call_count == 3
        # The cadence itself, which the inert patch could not see: two full
        # intervals between the three reads.
        assert clock.slept == [10, 10]

    def test_clock_skew_window_admits_a_slightly_earlier_run(self):
        """The runner's clock and the tenant's are compared directly, so a run
        AE stamped just before our own 'now' is still ours."""
        client = _make_client()
        skewed = self._SINCE - timedelta(seconds=_RECONCILE_CLOCK_SKEW_SECONDS // 2)
        body = {"data": [{"guid": "r-skewed", "created_at": skewed.isoformat()}]}
        with patch.object(client._ae, "_request", return_value=AEResponse(200, body)):
            lookup = client.find_run_created_since("slug-x", self._SINCE)
        assert lookup.run_id == "r-skewed"

    def test_run_older_than_the_skew_window_is_not_adopted(self):
        client = _make_client()
        stale = self._SINCE - timedelta(seconds=_RECONCILE_CLOCK_SKEW_SECONDS + 60)
        body = {"data": [{"guid": "r-stale", "created_at": stale.isoformat()}]}
        with patch.object(client._ae, "_request", return_value=AEResponse(200, body)):
            lookup = client.find_run_created_since(
                "slug-x", self._SINCE, timeout_seconds=0
            )
        assert lookup == RunLookup(run_id=None, conclusive=True)

    def test_zero_skew_rejects_a_run_created_before_since(self):
        """A shared slug's caller passes 0: a run from before its action is not its own."""
        client = _make_client()
        earlier = self._SINCE - timedelta(seconds=1)
        body = {"data": [{"guid": "r-earlier", "created_at": earlier.isoformat()}]}
        with patch.object(client._ae, "_request", return_value=AEResponse(200, body)):
            lookup = run_sync(
                client._ae.find_run_created_since(
                    "slug-x", self._SINCE, timeout_seconds=0, clock_skew_seconds=0
                )
            )
        assert lookup == RunLookup(run_id=None, conclusive=True)

    def test_an_excluded_run_is_never_adopted(self):
        client = _make_client()
        later = self._SINCE + timedelta(seconds=30)
        body = {"data": [{"guid": "r-listed", "created_at": later.isoformat()}]}
        with patch.object(client._ae, "_request", return_value=AEResponse(200, body)):
            lookup = run_sync(
                client._ae.find_run_created_since(
                    "slug-x",
                    self._SINCE,
                    timeout_seconds=0,
                    exclude_run_ids={"r-listed"},
                )
            )
        assert lookup == RunLookup(run_id=None, conclusive=True)


class TestSnapshotRuns:
    """The snapshot an event-started suite takes before its send."""

    def test_answers_the_listed_ids_and_the_tenants_clock(self):
        client = _make_client()
        body = {"data": [{"guid": "r-1"}, {"run_id": "r-0"}, {"guid": ""}, 7]}
        at = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
        response = AEResponse(200, body, server_time=at)
        with patch.object(client._ae, "_request", return_value=response) as mock_req:
            snapshot = run_sync(client._ae.snapshot_runs("slug x"))
        assert snapshot == RunSnapshot(
            run_ids=frozenset({"r-1", "r-0"}), server_time=at
        )
        _, path = mock_req.call_args[0]
        assert path.startswith("/automation/api/v1/runs?workflow_slug=slug%20x")

    def test_a_failed_read_answers_none(self):
        client = _make_client()
        with patch.object(
            client._ae,
            "_request",
            side_effect=AtlanApiTimeoutError(message="blackholed"),
        ):
            assert run_sync(client._ae.snapshot_runs("slug-x")) is None

    def test_a_non_2xx_read_answers_none(self):
        client = _make_client()
        with patch.object(
            client._ae, "_request", return_value=AEResponse(503, {"err": "down"})
        ):
            assert run_sync(client._ae.snapshot_runs("slug-x")) is None


class TestScanWorkflowSlugs:
    """The failure-path scan that names a drifted trigger slug."""

    _MARKER = "Managed by the reconciler"

    def test_pages_and_keeps_only_matching_descriptions(self):
        client = _make_client()
        pages = [
            AEResponse(
                200,
                {
                    "data": [
                        {"slug": "app-a", "description": self._MARKER},
                        {"slug": "connector-x", "description": "something else"},
                    ],
                    "pagination_info": {"has_more": True},
                },
            ),
            AEResponse(
                200,
                {
                    "data": [{"slug": "app-b", "description": self._MARKER}],
                    "pagination_info": {"has_more": False},
                },
            ),
        ]
        with patch.object(client._ae, "_request", side_effect=pages) as mock_req:
            scan = run_sync(client._ae.scan_workflow_slugs(description=self._MARKER))
        assert scan.slugs == ("app-a", "app-b")
        assert scan.complete is True
        paths = [call.args[1] for call in mock_req.call_args_list]
        assert paths[0].startswith("/automation/api/v1/workflows?page=0")
        assert paths[1].startswith("/automation/api/v1/workflows?page=1")
        # System-sourced workflows, which the reconciler creates, are hidden without it.
        assert all("include_system=true" in path for path in paths)

    def test_no_description_lists_every_workflow(self):
        client = _make_client()
        page = AEResponse(
            200,
            {
                "data": [
                    {"slug": "app-a", "description": self._MARKER},
                    {"slug": "connector-x", "description": "something else"},
                    {"slug": "no-description"},
                ],
                "pagination_info": {"has_more": False},
            },
        )
        with patch.object(client._ae, "_request", return_value=page):
            scan = run_sync(client._ae.scan_workflow_slugs())
        assert scan.slugs == ("app-a", "connector-x", "no-description")

    def test_stops_at_max_pages(self):
        client = _make_client()
        page = AEResponse(
            200, {"data": [{"slug": "a"}], "pagination_info": {"has_more": True}}
        )
        with patch.object(client._ae, "_request", return_value=page) as mock_req:
            scan = run_sync(
                client._ae.scan_workflow_slugs(description="x", max_pages=2)
            )
        assert mock_req.call_count == 2
        assert scan.complete is False

    def test_a_failed_page_answers_incomplete(self):
        client = _make_client()
        with patch.object(client._ae, "_request", return_value=AEResponse(500, {})):
            scan = run_sync(client._ae.scan_workflow_slugs(description="x"))
        assert scan == WorkflowSlugScan(slugs=(), complete=False)


class TestProbeRunIsListed:
    """The success-path probe that settles _RESUBMIT_WHEN_AE_REPORTS_NO_RUN.

    Its whole value is that a wrong answer is worse than no answer, so
    'listed', 'answered but absent' and 'never answered' stay three outcomes.
    """

    def test_listed_run_returns_true(self):
        body = {"data": [{"guid": "r-1"}, {"guid": "r-0"}]}
        client = _make_client()
        with patch.object(client._ae, "_request", return_value=AEResponse(200, body)):
            assert client.probe_run_is_listed("slug-x", "r-1") is True

    def test_answered_without_the_run_returns_false(self):
        client = _make_client()
        with patch.object(
            client._ae, "_request", return_value=AEResponse(200, {"data": []})
        ):
            assert client.probe_run_is_listed("slug-x", "r-1") is False

    def test_unanswered_read_returns_none_not_false(self):
        """A read that never got through settles nothing — reporting it as
        'absent' would be recorded as evidence for flipping the gate."""
        client = _make_client()
        with patch.object(
            client._ae,
            "_request",
            side_effect=AtlanApiTimeoutError(message="blackholed"),
        ):
            assert client.probe_run_is_listed("slug-x", "r-1") is None

    def test_non_2xx_returns_none(self):
        client = _make_client()
        with patch.object(
            client._ae, "_request", return_value=AEResponse(503, {"err": "down"})
        ):
            assert client.probe_run_is_listed("slug-x", "r-1") is None

    def test_never_raises_into_the_leg(self):
        """Outcome-neutral: a broken probe must not fail a passing e2e run."""
        client = _make_client()
        with patch.object(
            client._ae, "_request", return_value=AEResponse(200, {"data": "junk"})
        ):
            assert client.probe_run_is_listed("slug-x", "r-1") is False


class TestSubmitReconciliation:
    """submit_workflow resolves an ambiguous timeout by asking AE what happened
    rather than guessing from the transport error."""

    @staticmethod
    def _ambiguous() -> AtlanApiTimeoutError:
        return AtlanApiTimeoutError(
            message="read timed out",
            operation="/submit",
            delivery=RequestDelivery.AMBIGUOUS,
        )

    def test_adopts_the_run_ae_already_created(self):
        """The submit landed and only the response was lost: the DAG is really
        running, so return its id instead of failing the leg."""
        client = _make_client()
        with (
            patch.object(client._ae, "_request", side_effect=self._ambiguous()),
            patch.object(
                client._ae,
                "find_run_created_since",
                return_value=RunLookup(run_id="r-adopted", conclusive=True),
            ) as mock_find,
            patch(_SLEEP),
        ):
            assert client.submit_workflow({"any": "p"}, slug="slug-x") == "r-adopted"
        assert mock_find.call_args[0][0] == "slug-x"

    def test_does_not_resubmit_after_adopting(self):
        client = _make_client()
        with (
            patch.object(
                client._ae, "_request", side_effect=self._ambiguous()
            ) as mock_req,
            patch.object(
                client._ae,
                "find_run_created_since",
                return_value=RunLookup(run_id="r-adopted", conclusive=True),
            ),
            patch(_SLEEP),
        ):
            client.submit_workflow({"any": "p"}, slug="slug-x", retries=4)
        assert mock_req.call_count == 1

    def test_resubmits_when_ae_proves_nothing_landed(self):
        """Enabled form of the absence half. Gated off by default until a live
        leg confirms Heracles-submitted runs show up in AE's listing, so the
        gate is patched on here rather than the test asserting today's default."""
        client = _make_client()
        with (
            patch.object(
                client._ae,
                "_request",
                side_effect=[self._ambiguous(), AEResponse(200, {"run_id": "r-2"})],
            ) as mock_req,
            patch.object(
                client._ae,
                "find_run_created_since",
                return_value=RunLookup(run_id=None, conclusive=True),
            ),
            patch(
                "application_sdk.testing.harness.automation_engine.client."
                "_RESUBMIT_WHEN_AE_REPORTS_NO_RUN",
                True,
            ),
            patch(_SLEEP),
        ):
            assert client.submit_workflow({"any": "p"}, slug="slug-x") == "r-2"
        assert mock_req.call_count == 2

    def test_absence_does_not_resubmit_while_the_gate_is_off(self):
        """Default posture: an unrecovered ambiguous submit fails exactly as it
        did before reconciliation existed. Adopting is the only enabled half."""
        client = _make_client()
        with (
            patch.object(
                client._ae, "_request", side_effect=self._ambiguous()
            ) as mock_req,
            patch.object(
                client._ae,
                "find_run_created_since",
                return_value=RunLookup(run_id=None, conclusive=True),
            ),
            patch(_SLEEP),
            pytest.raises(AtlanApiTimeoutError, match=r"after 1 attempt"),
        ):
            client.submit_workflow({"any": "p"}, slug="slug-x")
        assert mock_req.call_count == 1

    def test_inconclusive_reconcile_still_fails_fast(self):
        """Unknown is not absent. With no proof either way the old never-repost
        behaviour stands, rather than risking a duplicate run."""
        client = _make_client()
        with (
            patch.object(
                client._ae, "_request", side_effect=self._ambiguous()
            ) as mock_req,
            patch.object(
                client._ae,
                "find_run_created_since",
                return_value=RunLookup(run_id=None, conclusive=False),
            ),
            patch(_SLEEP),
            pytest.raises(AtlanApiTimeoutError, match=r"after 1 attempt") as excinfo,
        ):
            client.submit_workflow({"any": "p"}, slug="slug-x")
        assert mock_req.call_count == 1
        assert "not re-issued" in str(excinfo.value)

    def test_no_slug_means_no_reconcile(self):
        """A caller that cannot name the slug keeps the pre-existing fail-fast
        contract — the guard degrades, it does not guess."""
        client = _make_client()
        with (
            patch.object(
                client._ae, "_request", side_effect=self._ambiguous()
            ) as mock_req,
            patch.object(client._ae, "find_run_created_since") as mock_find,
            patch(_SLEEP),
            pytest.raises(AtlanApiTimeoutError),
        ):
            client.submit_workflow({"any": "p"})
        assert mock_req.call_count == 1
        mock_find.assert_not_called()

    def test_the_recovery_path_reports_the_adopted_id_to_on_run_id(self):
        """The submit-timeout recovery path records the recovered id the instant
        it reads it — the hook fires from inside recovery, not only once the
        submit returns, so a caller tracking runs for teardown has the id even if
        a later step raised. A submit that started a run must never be an
        untracked orphan."""
        client = _make_client()
        seen: list[str] = []
        with (
            patch.object(client._ae, "_request", side_effect=self._ambiguous()),
            patch.object(
                client._ae,
                "find_run_created_since",
                return_value=RunLookup(run_id="r-adopted", conclusive=True),
            ),
            patch(_SLEEP),
        ):
            got = client.submit_workflow(
                {"any": "p"}, slug="slug-x", on_run_id=seen.append
            )
        assert got == "r-adopted"
        # Fires from the recovery path, and the adopted run comes back through
        # the normal 2xx return which fires it again — hence the documented
        # idempotency requirement. What matters is the id is reported at all.
        assert set(seen) == {"r-adopted"}

    def test_a_normal_submit_reports_its_id_to_on_run_id(self):
        """The same sink fires on the ordinary 2xx path, so tracking never hinges
        on the caller's post-return bookkeeping."""
        client = _make_client()
        seen: list[str] = []
        with patch.object(
            client._ae, "_request", return_value=AEResponse(200, {"run_id": "r-ok"})
        ):
            got = client.submit_workflow(
                {"any": "p"}, slug="slug-x", on_run_id=seen.append
            )
        assert got == "r-ok"
        assert seen == ["r-ok"]

    def test_connect_failure_skips_the_reconcile_read(self):
        """A never-delivered request needs no proof: re-POST straight away
        instead of spending the reconcile window on a settled question."""
        client = _make_client()
        never_sent = AtlanApiTimeoutError(
            message="handshake never completed",
            operation="/submit",
            delivery=RequestDelivery.NOT_DELIVERED,
        )
        with (
            patch.object(
                client._ae,
                "_request",
                side_effect=[never_sent, AEResponse(200, {"run_id": "r-3"})],
            ),
            patch.object(client._ae, "find_run_created_since") as mock_find,
            patch(_SLEEP),
        ):
            assert client.submit_workflow({"any": "p"}, slug="slug-x") == "r-3"
        mock_find.assert_not_called()
