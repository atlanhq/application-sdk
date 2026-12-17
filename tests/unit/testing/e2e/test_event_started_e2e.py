"""Unit tests for EventStartedE2ETest (FND-5375)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import httpx
import msgspec
import pytest

from application_sdk.testing.e2e import (
    EventStartedE2ETest,
    StorePresent,
    SystemAppE2ETest,
    TenantPool,
)
from application_sdk.testing.e2e._errors import (
    DAGProgressStalledError,
    EventGatewayRejectedError,
    EventRunNotStartedError,
    EventSendFloorUnknownError,
    EventStoreExpectationsUnsupportedError,
    EventTriggerNotInstalledError,
    HarnessMethodNotImplementedError,
    MissingHarnessClassAttrError,
    TenantPoolMismatchError,
)
from application_sdk.testing.e2e.base import FullDAGOutcome
from application_sdk.testing.e2e.event_started import (
    _LM_RECONCILER_DESCRIPTION,
    _trigger_workflow_slug,
)
from application_sdk.testing.e2e.tenant_pool import TENANT_POOL_ENV
from application_sdk.testing.harness.automation_engine import (
    AEClient,
    DAGRunResult,
    WorkflowSlugScan,
)
from application_sdk.testing.harness.automation_engine._response import AEResponse
from application_sdk.testing.harness.automation_engine.retry import (
    RunLookup,
    RunSnapshot,
)
from application_sdk.testing.harness.automation_engine.wire import PublishedVersion
from application_sdk.testing.harness.bridge import run_sync
from tests.unit.testing._ae_fakes import FakeAE, failed, stalled, succeeded

_SLUG = "example-event-sync"


class _FakeAE(FakeAE):
    """FakeAE whose ``slug_resolves`` answer a test can script."""

    def __init__(self, *args: Any, resolves: bool | None = True, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._resolves = resolves

    async def slug_resolves(self, slug: str) -> bool | None:
        self._record("slug_resolves", locals())
        return self._resolves


class _EventSuite(EventStartedE2ETest):
    connector_short_name = "example"
    trigger_entrypoint = "event-sync"
    connection_admin_roles = ("admin-role-guid",)
    event_run_timeout_seconds = 120
    event_run_poll_seconds = 5

    def __init__(self) -> None:
        self.sent_at: list[datetime] = []

    async def send_event(self) -> None:
        self.sent_at.append(datetime.now(UTC))


class _SystemEventSuite(_EventSuite, SystemAppE2ETest):
    pass


@pytest.fixture
def tenant_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setenv("ATLAN_BASE_URL", "https://test.example.invalid")
    monkeypatch.setenv("ATLAN_API_KEY", "test-token")
    monkeypatch.setenv("GITHUB_RUN_ID", "9999999")
    monkeypatch.delenv(TENANT_POOL_ENV, raising=False)
    return monkeypatch


# ---------------------------------------------------------------------------
# trigger_workflow_slug mirrors Local Marketplace's workflow_slug
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("app", "entrypoint", "expected"),
    [
        pytest.param("openlineage", "generic-lineage", "openlineage-generic-lineage"),
        pytest.param("atlan-auth", "event-sync", "atlan-auth-event-sync"),
        pytest.param("My App", "check_run_sync", "my-app-check-run-sync"),
        pytest.param("app.", ".entry", "app-entry", id="dots-collapse-to-one-hyphen"),
        pytest.param("a@b", "c!", "ab-c", id="other-characters-are-dropped"),
        pytest.param("x" * 70, "y", "x" * 63, id="truncated-to-63"),
        pytest.param("x" * 62, "y", "x" * 62, id="no-trailing-hyphen-after-truncation"),
    ],
)
def test_slug_matches_the_local_marketplace_rule(
    app: str, entrypoint: str, expected: str
) -> None:
    assert _trigger_workflow_slug(app, entrypoint) == expected


def test_a_pinned_slug_wins_over_the_derived_one() -> None:
    class _Pinned(_EventSuite):
        ae_workflow_slug = "pinned-slug"

    assert _Pinned().trigger_workflow_slug() == "pinned-slug"
    assert _Pinned().trigger_workflow_slug("event-sync") == "pinned-slug"
    assert _EventSuite().trigger_workflow_slug() == _SLUG


def test_another_entrypoints_slug_is_derived_whatever_the_pin() -> None:
    class _Pinned(_EventSuite):
        ae_workflow_slug = "pinned-slug"

    assert _Pinned().trigger_workflow_slug("reconcile") == "example-reconcile"


def test_the_slug_rule_is_not_public_surface() -> None:
    import application_sdk.testing.e2e as e2e
    import application_sdk.testing.e2e.event_started as event_started

    assert "trigger_workflow_slug" not in e2e.__all__
    assert event_started.__all__ == ["EventStartedE2ETest"]


# ---------------------------------------------------------------------------
# Setup: required attributes and tenant pool
# ---------------------------------------------------------------------------


def test_runs_on_the_connector_pool_without_argo_names(
    tenant_env: pytest.MonkeyPatch,
) -> None:
    harness = _EventSuite()
    harness.setup_method()
    assert type(harness)._tenant_pool is TenantPool.CONNECTOR


def test_requires_the_trigger_entrypoint(tenant_env: pytest.MonkeyPatch) -> None:
    class _NoEntrypoint(EventStartedE2ETest):
        connector_short_name = "example"

    with pytest.raises(MissingHarnessClassAttrError) as exc:
        _NoEntrypoint().setup_method()
    assert exc.value.field == "trigger_entrypoint"


def test_is_refused_on_the_system_pool_by_itself(
    tenant_env: pytest.MonkeyPatch,
) -> None:
    tenant_env.setenv(TENANT_POOL_ENV, "system")
    with pytest.raises(TenantPoolMismatchError):
        _EventSuite().setup_method()


def test_a_system_app_suite_runs_on_the_system_pool(
    tenant_env: pytest.MonkeyPatch,
) -> None:
    tenant_env.setenv(TENANT_POOL_ENV, "system")
    harness = _SystemEventSuite()
    harness.setup_method()
    assert type(harness)._tenant_pool is TenantPool.SYSTEM


# ---------------------------------------------------------------------------
# Bootstrap: resolve the tenant's trigger workflow, publish nothing
# ---------------------------------------------------------------------------


async def test_bootstrap_resolves_the_slug_and_writes_nothing() -> None:
    harness = _EventSuite()
    fake = _FakeAE(published=PublishedVersion(version=3, dag={}))
    harness._ae = fake  # type: ignore[assignment]

    assert await harness._bootstrap_workflow() == _SLUG
    assert fake.methods == ["slug_resolves", "get_published_version"]
    assert fake.args("slug_resolves", "slug") == [_SLUG]


async def test_bootstrap_fails_before_sending_when_the_workflow_is_absent() -> None:
    harness = _EventSuite()
    fake = _FakeAE(resolves=False)
    harness._ae = fake  # type: ignore[assignment]

    with pytest.raises(EventTriggerNotInstalledError, match=_SLUG):
        await harness._bootstrap_workflow()
    assert harness.sent_at == []


async def test_bootstrap_carries_on_when_the_slug_read_is_inconclusive() -> None:
    harness = _EventSuite()
    harness._ae = _FakeAE(resolves=None)  # type: ignore[assignment]

    assert await harness._bootstrap_workflow() == _SLUG


async def test_a_missing_trigger_names_near_matching_lm_workflows() -> None:
    harness = _EventSuite()
    fake = _FakeAE(
        resolves=False,
        workflow_slugs=["example-event-sync-v2", "unrelated-app-nightly"],
    )
    harness._ae = fake  # type: ignore[assignment]

    with pytest.raises(EventTriggerNotInstalledError) as exc:
        await harness._bootstrap_workflow()
    assert "'example-event-sync-v2'" in exc.value.message
    assert "drifted" in exc.value.message
    assert "unrelated-app-nightly" not in exc.value.message
    assert fake.args("scan_workflow_slugs", "description") == [
        _LM_RECONCILER_DESCRIPTION
    ]


async def test_a_missing_trigger_with_no_near_match_reads_as_not_installed() -> None:
    harness = _EventSuite()
    harness._ae = _FakeAE(  # type: ignore[assignment]
        resolves=False, workflow_slugs=["unrelated-app-nightly"]
    )

    with pytest.raises(EventTriggerNotInstalledError) as exc:
        await harness._bootstrap_workflow()
    assert "None of the 1 workflow(s)" in exc.value.message
    assert "not installed" in exc.value.message


async def test_no_marked_workflow_does_not_read_as_not_installed() -> None:
    # Nothing carries the reconciler's marker: the marker may be what drifted,
    # so the message must not claim the app is missing.
    harness = _EventSuite()
    fake = _FakeAE(resolves=False, all_workflow_slugs=["unrelated-app-nightly"])
    harness._ae = fake  # type: ignore[assignment]

    with pytest.raises(EventTriggerNotInstalledError) as exc:
        await harness._bootstrap_workflow()
    assert "No AE workflow carries Local Marketplace's reconciler" in exc.value.message
    assert "None of the 1 workflow(s) on the tenant" in exc.value.message
    assert "not installed" not in exc.value.message
    assert fake.args("scan_workflow_slugs", "description") == [
        _LM_RECONCILER_DESCRIPTION,
        None,
    ]


async def test_no_marked_workflow_names_near_matches_among_all_workflows() -> None:
    harness = _EventSuite()
    harness._ae = _FakeAE(  # type: ignore[assignment]
        resolves=False,
        all_workflow_slugs=["example-event-sync-v2", "unrelated-app-nightly"],
    )

    with pytest.raises(EventTriggerNotInstalledError) as exc:
        await harness._bootstrap_workflow()
    assert "No AE workflow carries" in exc.value.message
    assert "'example-event-sync-v2'" in exc.value.message
    assert "unrelated-app-nightly" not in exc.value.message


async def test_no_marked_workflow_and_an_unreadable_full_list() -> None:
    harness = _EventSuite()
    fake = _FakeAE(resolves=False)
    fake._all_workflow_slugs = None
    harness._ae = fake  # type: ignore[assignment]

    with pytest.raises(EventTriggerNotInstalledError) as exc:
        await harness._bootstrap_workflow()
    assert "No AE workflow carries" in exc.value.message
    assert "full workflow list could not be read" in exc.value.message


async def test_a_missing_trigger_says_when_the_workflow_list_was_unreadable() -> None:
    harness = _EventSuite()
    fake = _FakeAE(resolves=False)
    fake._workflow_slugs = None
    harness._ae = fake  # type: ignore[assignment]

    with pytest.raises(EventTriggerNotInstalledError) as exc:
        await harness._bootstrap_workflow()
    assert "could not be read" in exc.value.message


async def test_a_partial_listing_still_names_the_near_matches_it_read() -> None:
    # A slug read before the listing stopped is on the tenant; only absence
    # needs the whole listing.
    harness = _EventSuite()
    harness._ae = _FakeAE(  # type: ignore[assignment]
        resolves=False,
        workflow_slugs=WorkflowSlugScan(
            slugs=("example-event-sync-v2",), complete=False
        ),
    )

    with pytest.raises(EventTriggerNotInstalledError) as exc:
        await harness._bootstrap_workflow()
    assert "'example-event-sync-v2'" in exc.value.message
    assert "drifted" in exc.value.message


async def test_a_partial_listing_without_a_near_match_does_not_read_as_not_installed() -> (
    None
):
    harness = _EventSuite()
    fake = _FakeAE(
        resolves=False,
        workflow_slugs=WorkflowSlugScan(
            slugs=tuple(f"other-{n}" for n in range(1000)), complete=False
        ),
    )
    harness._ae = fake  # type: ignore[assignment]

    with pytest.raises(EventTriggerNotInstalledError) as exc:
        await harness._bootstrap_workflow()
    assert "could not be read to its end" in exc.value.message
    assert "1000 read before it stopped" in exc.value.message
    assert "not installed" not in exc.value.message
    # A partial marked listing is not "no marked workflow": no full scan.
    assert fake.args("scan_workflow_slugs", "description") == [
        _LM_RECONCILER_DESCRIPTION
    ]


async def test_no_marked_workflow_and_a_partial_full_list() -> None:
    harness = _EventSuite()
    harness._ae = _FakeAE(  # type: ignore[assignment]
        resolves=False,
        all_workflow_slugs=WorkflowSlugScan(slugs=("unrelated",), complete=False),
    )

    with pytest.raises(EventTriggerNotInstalledError) as exc:
        await harness._bootstrap_workflow()
    assert "No AE workflow carries" in exc.value.message
    assert "full workflow list could not be read to its end" in exc.value.message
    assert "None of the" not in exc.value.message


async def test_store_expectations_fail_before_the_event_is_sent() -> None:
    class _WithStore(_SystemEventSuite):
        def store_expectations(self) -> list[StorePresent]:
            return [StorePresent(prefix="artifacts/apps/example/out")]

    harness = _WithStore()
    fake = _FakeAE()
    harness._ae = fake  # type: ignore[assignment]

    with pytest.raises(EventStoreExpectationsUnsupportedError):
        await harness._bootstrap_workflow()
    assert fake.methods == []
    assert harness.sent_at == []


async def test_a_system_app_suite_without_store_expectations_bootstraps() -> None:
    harness = _SystemEventSuite()
    harness._ae = _FakeAE()  # type: ignore[assignment]

    assert await harness._bootstrap_workflow() == _SLUG


# ---------------------------------------------------------------------------
# Submit: send the event, adopt the run
# ---------------------------------------------------------------------------


async def test_submit_sends_then_adopts_the_run_created_since() -> None:
    before = datetime.now(UTC)
    harness = _EventSuite()
    fake = _FakeAE(
        run_lookup=RunLookup(run_id="run-from-event", conclusive=True),
        snapshot=RunSnapshot(
            run_ids=frozenset({"run-before-the-send"}), server_time=datetime.now(UTC)
        ),
    )
    harness._ae = fake  # type: ignore[assignment]

    run_id = await harness._submit({"envelope": "unused"}, slug=_SLUG)

    assert run_id == "run-from-event"
    assert len(harness.sent_at) == 1
    # Nothing is submitted: the only AE calls are reads.
    assert fake.methods == ["snapshot_runs", "find_run_created_since"]
    (call,) = fake.calls_to("find_run_created_since")
    assert call["slug"] == _SLUG
    assert call["timeout_seconds"] == 120
    assert call["interval_seconds"] == 5
    # The slug is shared: no skew allowance, and what was listed before is out.
    assert call["clock_skew_seconds"] == 0
    assert call["exclude_run_ids"] == {"run-before-the-send"}
    # The floor is taken before the send, so a run the event starts at once is
    # never older than it.
    assert before <= call["since"] <= harness.sent_at[0]


async def test_the_send_floor_is_read_off_the_tenants_clock() -> None:
    # The runner's clock is an hour off; the floor follows the tenant's Date.
    tenant_now = datetime.now(UTC) - timedelta(hours=1)
    harness = _EventSuite()
    fake = _FakeAE(
        run_lookup=RunLookup(run_id="run-from-event", conclusive=True),
        snapshot=RunSnapshot(run_ids=frozenset(), server_time=tenant_now),
    )
    harness._ae = fake  # type: ignore[assignment]

    await harness._submit({}, slug=_SLUG)

    (call,) = fake.calls_to("find_run_created_since")
    assert tenant_now <= call["since"] <= tenant_now + timedelta(seconds=5)


@pytest.mark.parametrize(
    ("snapshot", "says"),
    [
        (None, "could not be read"),
        (RunSnapshot(run_ids=frozenset()), "carried no Date header"),
    ],
)
async def test_no_send_floor_fails_before_the_event_is_sent(
    snapshot: RunSnapshot | None, says: str
) -> None:
    # Never the runner's clock in its place: the event is not sent at all.
    harness = _EventSuite()
    fake = _FakeAE(
        run_lookup=RunLookup(run_id="run-from-event", conclusive=True),
        snapshot=snapshot,
    )
    harness._ae = fake  # type: ignore[assignment]

    with pytest.raises(EventSendFloorUnknownError, match=says):
        await harness._submit({}, slug=_SLUG)
    assert harness.sent_at == []
    assert "find_run_created_since" not in fake.methods


class _OneLook(_EventSuite):
    """One read of AE's run list, so a lookup through the real client ends at once."""

    event_run_timeout_seconds = 0


def _runs(*rows: tuple[str, datetime]) -> AEResponse:
    return AEResponse(
        200,
        {"data": [{"guid": guid, "created_at": at.isoformat()} for guid, at in rows]},
        server_time=datetime.now(UTC),
    )


async def test_a_run_created_before_the_send_is_never_adopted() -> None:
    """Through the real AE client. Red on a floor with the 120s skew allowance."""
    harness = _OneLook()
    ae = AEClient("https://test.example.invalid", "test-token")
    harness._ae = ae  # type: ignore[assignment]
    earlier = _runs(("run-before-the-send", datetime.now(UTC) - timedelta(seconds=60)))

    # The snapshot read misses it, as an Elasticsearch lag would.
    with patch.object(ae, "_request", side_effect=[_runs(), earlier]):
        with pytest.raises(EventRunNotStartedError, match="did not start a run"):
            await harness._submit({}, slug=_SLUG)
    assert len(harness.sent_at) == 1


async def test_a_run_listed_before_the_send_is_never_adopted() -> None:
    """Through the real AE client: a tenant clock ahead of the runner's stamps an
    earlier run after the floor, and only the snapshot keeps it out."""
    harness = _OneLook()
    ae = AEClient("https://test.example.invalid", "test-token")
    harness._ae = ae  # type: ignore[assignment]
    ahead = _runs(("run-before-the-send", datetime.now(UTC) + timedelta(seconds=30)))

    with patch.object(ae, "_request", side_effect=[ahead, ahead]):
        with pytest.raises(EventRunNotStartedError, match="did not start a run"):
            await harness._submit({}, slug=_SLUG)


async def test_the_events_own_run_is_adopted_through_the_real_client() -> None:
    harness = _OneLook()
    ae = AEClient("https://test.example.invalid", "test-token")
    harness._ae = ae  # type: ignore[assignment]
    now = datetime.now(UTC)
    listed_before = ("run-before-the-send", now + timedelta(seconds=30))
    after = _runs(("run-from-event", now + timedelta(seconds=40)), listed_before)

    with patch.object(ae, "_request", side_effect=[_runs(listed_before), after]):
        assert await harness._submit({}, slug=_SLUG) == "run-from-event"


async def test_a_runner_clock_ahead_of_the_tenant_still_finds_the_events_run() -> None:
    """Through the real AE client. Red with the runner's clock as the floor:
    the event's run is stamped by a tenant clock a minute behind the runner."""
    harness = _OneLook()
    ae = AEClient("https://test.example.invalid", "test-token")
    harness._ae = ae  # type: ignore[assignment]
    tenant_now = datetime.now(UTC) - timedelta(seconds=60)
    snapshot = AEResponse(200, {"data": []}, server_time=tenant_now)
    after = _runs(("run-from-event", tenant_now + timedelta(seconds=2)))

    with patch.object(ae, "_request", side_effect=[snapshot, after]):
        assert await harness._submit({}, slug=_SLUG) == "run-from-event"


async def test_submit_raises_an_assertion_when_ae_lists_no_run() -> None:
    harness = _EventSuite()
    harness._ae = _FakeAE(run_lookup=RunLookup(conclusive=True))  # type: ignore[assignment]

    with pytest.raises(EventRunNotStartedError, match="did not start a run") as exc:
        await harness._submit({}, slug=_SLUG)
    assert isinstance(exc.value, AssertionError)


async def test_submit_says_so_when_the_run_list_was_unreadable() -> None:
    harness = _EventSuite()
    harness._ae = _FakeAE(run_lookup=RunLookup(conclusive=False))  # type: ignore[assignment]

    with pytest.raises(EventRunNotStartedError, match="could not be read"):
        await harness._submit({}, slug=_SLUG)


async def test_send_event_must_be_overridden() -> None:
    class _NoSend(EventStartedE2ETest):
        connector_short_name = "example"
        trigger_entrypoint = "event-sync"

    harness = _NoSend()
    harness._ae = _FakeAE()  # type: ignore[assignment]
    with pytest.raises(HarnessMethodNotImplementedError):
        await harness._submit({}, slug=_SLUG)


async def test_a_system_app_suite_still_adopts_rather_than_submits() -> None:
    harness = _SystemEventSuite()
    fake = _FakeAE(run_lookup=RunLookup(run_id="run-from-event", conclusive=True))
    harness._ae = fake  # type: ignore[assignment]

    assert await harness._submit({}, slug=_SLUG) == "run-from-event"
    assert "submit_published_version" not in fake.methods


def test_the_adopted_run_is_not_tracked_for_teardown() -> None:
    harness = _EventSuite()
    harness._unsettled_run_ids = []
    harness._track_unsettled_run("run-from-event")
    assert harness._unsettled_run_ids == []


# ---------------------------------------------------------------------------
# post_event
# ---------------------------------------------------------------------------


def _gateway_suite(handler: Any) -> _EventSuite:
    class _Suite(_EventSuite):
        def _event_gateway_transport(self) -> httpx.AsyncBaseTransport | None:
            return httpx.MockTransport(handler)

    return _Suite()


async def test_post_event_sends_json_with_the_run_api_key(
    tenant_env: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    await _gateway_suite(handler).post_event("/example/api/v1/x", {"id": "e-1"})

    (request,) = seen
    assert str(request.url) == "https://test.example.invalid/events/example/api/v1/x"
    assert request.headers["authorization"] == "Bearer test-token"
    assert msgspec.json.decode(request.content) == {"id": "e-1"}


async def test_post_event_headers_override_the_default_authorization(
    tenant_env: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(202)

    await _gateway_suite(handler).post_event(
        "example", {}, headers={"Authorization": "Token other"}
    )
    assert seen[0].headers["authorization"] == "Token other"


async def test_post_event_raises_on_a_rejected_event(
    tenant_env: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(EventGatewayRejectedError, match="HTTP 401") as exc:
        await _gateway_suite(lambda _: httpx.Response(401)).post_event("example", {})
    assert exc.value.status_code == 401


async def test_post_event_raises_when_the_gateway_is_unreachable(
    tenant_env: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(EventGatewayRejectedError, match="did not reach") as exc:
        await _gateway_suite(handler).post_event("example", {})
    assert exc.value.status_code is None


# ---------------------------------------------------------------------------
# Grading: adopted_run_is_own and assert_event_effect
# ---------------------------------------------------------------------------


class _EffectSuite(_EventSuite):
    """Records each effect check, and fails it when told to."""

    required_dag_nodes = ("extract",)

    def __init__(self, effect_error: BaseException | None = None) -> None:
        super().__init__()
        self.effect_checks = 0
        self._effect_error = effect_error

    async def assert_event_effect(self) -> None:
        self.effect_checks += 1
        if self._effect_error is not None:
            raise self._effect_error


class _SharedTopicSuite(_EffectSuite):
    adopted_run_is_own = False


def _outcome(ae_result: DAGRunResult) -> FullDAGOutcome:
    return FullDAGOutcome(
        ae_result=ae_result, connection_qualified_name="", connection_in_atlas=False
    )


def _grade(harness: _EffectSuite, ae_result: DAGRunResult) -> None:
    harness.assert_dag_outcome(harness._dag, _outcome(ae_result))


def test_an_own_run_is_graded_then_the_effect_is_checked() -> None:
    harness = _EffectSuite()
    _grade(harness, succeeded("extract"))
    assert harness.effect_checks == 1


def test_an_own_run_that_failed_fails_before_the_effect() -> None:
    harness = _EffectSuite()
    with pytest.raises(AssertionError, match="Full-DAG e2e failed"):
        _grade(harness, failed("extract"))
    assert harness.effect_checks == 0


def test_the_default_effect_check_does_nothing() -> None:
    harness = _EventSuite()
    harness.required_dag_nodes = ("extract",)
    _grade(harness, succeeded("extract"))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "ae_result",
    [
        pytest.param(failed("extract"), id="failed"),
        pytest.param(stalled("extract"), id="still-running"),
    ],
)
def test_a_shared_topic_run_that_did_not_succeed_is_not_the_verdict(
    ae_result: DAGRunResult,
) -> None:
    harness = _SharedTopicSuite()
    assert harness._core_dag_ok(ae_result) is True
    _grade(harness, ae_result)
    assert harness.effect_checks == 1


def test_a_shared_topic_suite_fails_on_a_missing_effect() -> None:
    harness = _SharedTopicSuite(effect_error=AssertionError("group not in Redis"))
    with pytest.raises(AssertionError, match="group not in Redis"):
        _grade(harness, succeeded("extract"))


def test_a_shared_topic_run_still_passes_the_gate_when_it_succeeded() -> None:
    assert _SharedTopicSuite()._core_dag_ok(succeeded("extract")) is True
    assert _SharedTopicSuite()._core_dag_ok(failed("extract")) is True
    assert _EffectSuite()._core_dag_ok(failed("extract")) is False


async def test_a_shared_topic_suite_must_assert_an_effect() -> None:
    class _NoEffect(_EventSuite):
        adopted_run_is_own = False

    harness = _NoEffect()
    fake = _FakeAE()
    harness._ae = fake  # type: ignore[assignment]

    with pytest.raises(HarnessMethodNotImplementedError, match="assert_event_effect"):
        await harness._bootstrap_workflow()
    # Refused before anything is read or sent.
    assert fake.methods == []
    assert harness.sent_at == []


async def test_a_shared_topic_suite_with_an_effect_bootstraps() -> None:
    harness = _SharedTopicSuite()
    harness._ae = _FakeAE()  # type: ignore[assignment]
    assert await harness._bootstrap_workflow() == _SLUG


def _stall() -> DAGProgressStalledError:
    return DAGProgressStalledError(
        message="No DAG node changed state for 600s for run run-1",
        result=stalled("extract", run_id="run-1", workflow_slug=_SLUG),
    )


async def test_a_stalled_shared_topic_run_is_returned_not_raised() -> None:
    harness = _SharedTopicSuite()
    harness._ae = _FakeAE(_stall())  # type: ignore[assignment]

    result = await harness._poll_dag("run-1")
    assert result.run_id == "run-1"
    assert result.progress_stalled is True


async def test_a_stalled_own_run_still_raises() -> None:
    harness = _EffectSuite()
    harness._ae = _FakeAE(_stall())  # type: ignore[assignment]

    with pytest.raises(DAGProgressStalledError):
        await harness._poll_dag("run-1")


def test_a_submitted_suites_own_assertion_still_runs() -> None:
    """The sq-enricher shape: an event suite layered over a submitted one."""

    class _Submitted(SystemAppE2ETest):
        connector_short_name = "example"
        required_dag_nodes = ("extract",)

        def assert_dag_outcome(self, dag: Any, outcome: FullDAGOutcome) -> None:
            super().assert_dag_outcome(dag, outcome)
            raise AssertionError("the submitted suite's own claim")

    class _Layered(_EffectSuite, _Submitted):
        pass

    harness = _Layered()
    with pytest.raises(AssertionError, match="submitted suite's own claim"):
        _grade(harness, succeeded("extract"))
    assert harness.effect_checks == 0


# ---------------------------------------------------------------------------
# The event path's run: no listed run, and no connection to reclaim
# ---------------------------------------------------------------------------

_NO_RUN_LISTED = RunLookup(conclusive=True)


async def test_an_unlisted_run_is_not_fatal_on_a_shared_topic() -> None:
    harness = _SharedTopicSuite()
    harness._ae = _FakeAE(run_lookup=_NO_RUN_LISTED)  # type: ignore[assignment]

    assert await harness._submit({}, slug=_SLUG) == ""
    assert len(harness.sent_at) == 1


async def test_an_unreadable_run_list_is_not_fatal_on_a_shared_topic() -> None:
    harness = _SharedTopicSuite()
    harness._ae = _FakeAE(run_lookup=RunLookup(conclusive=False))  # type: ignore[assignment]

    assert await harness._submit({}, slug=_SLUG) == ""


async def test_an_unlisted_run_still_fails_an_own_run_suite() -> None:
    harness = _EffectSuite()
    harness._ae = _FakeAE(run_lookup=_NO_RUN_LISTED)  # type: ignore[assignment]

    with pytest.raises(EventRunNotStartedError, match="did not start a run"):
        await harness._submit({}, slug=_SLUG)


def _ran(harness: _EffectSuite, fake: _FakeAE) -> FullDAGOutcome:
    harness._ae = fake  # type: ignore[assignment]
    harness.connection_qualified_name = "default/example/1"
    return harness.run_full_dag()


def test_with_no_run_listed_nothing_is_polled_and_the_effect_decides() -> None:
    harness = _SharedTopicSuite()
    fake = _FakeAE(run_lookup=_NO_RUN_LISTED)

    outcome = _ran(harness, fake)

    assert fake.methods == [
        "slug_resolves",
        "get_published_version",
        "snapshot_runs",
        "find_run_created_since",
    ]
    assert outcome.ae_result.run_id == ""
    assert outcome.ae_result.nodes == []
    harness.assert_dag_outcome(harness._dag, outcome)
    assert harness.effect_checks == 1


def test_with_no_run_listed_a_missing_effect_fails() -> None:
    harness = _SharedTopicSuite(effect_error=AssertionError("group not in Redis"))
    outcome = _ran(harness, _FakeAE(run_lookup=_NO_RUN_LISTED))

    with pytest.raises(AssertionError, match="group not in Redis"):
        harness.assert_dag_outcome(harness._dag, outcome)


def test_a_listed_run_is_polled_and_graded() -> None:
    harness = _EffectSuite()
    fake = _FakeAE(
        succeeded("extract", run_id="run-from-event", workflow_slug=_SLUG),
        run_lookup=RunLookup(run_id="run-from-event", conclusive=True),
    )

    outcome = _ran(harness, fake)

    (poll,) = fake.calls_to("poll_native_status")
    assert poll["run_id"] == "run-from-event"
    # Nothing was submitted, so whether a submitted run is listed is not asked.
    assert "probe_run_is_listed" not in fake.methods
    assert outcome.ae_result.run_id == "run-from-event"
    harness.assert_dag_outcome(harness._dag, outcome)
    assert harness.effect_checks == 1


def test_teardown_reclaims_no_connection_the_run_never_created() -> None:
    harness = _EffectSuite()
    _ran(
        harness,
        _FakeAE(
            succeeded("extract", run_id="run-from-event"),
            run_lookup=RunLookup(run_id="run-from-event", conclusive=True),
        ),
    )
    deleted: list[str] = []

    async def _delete(qualified_name: str, *, ordinal: int) -> None:
        deleted.append(qualified_name)

    harness._delete_connection_via_app = _delete  # type: ignore[method-assign]

    assert harness._own_connection_may_exist() is False
    run_sync(harness._delete_connections())
    assert deleted == []


async def test_teardown_still_reclaims_a_connection_the_suite_seeded() -> None:
    harness = _EffectSuite()
    harness.connection_qualified_name = "default/example/1"
    harness._connection_create_attempted = True
    deleted: list[str] = []

    async def _delete(qualified_name: str, *, ordinal: int) -> None:
        deleted.append(qualified_name)

    async def _purge(qualified_name: str) -> None:
        pass

    harness._delete_connection_via_app = _delete  # type: ignore[method-assign]
    harness._purge_connection_from_runner = _purge  # type: ignore[method-assign]

    await harness._delete_connections()
    assert deleted == ["default/example/1"]
