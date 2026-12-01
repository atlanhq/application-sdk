"""``BaseE2ETest`` setup: source-availability tiers, mode warnings and run budgets.

Covers the ``E2E_SOURCE_AVAILABLE`` gate between full-DAG and worker-up runs,
the worker-up-only assertions, the direct-mode warnings for two-store wiring
and an armed stall guard, the stall guard's default, and the cold-start retry
budget handed to ``submit_workflow``.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from application_sdk.testing.e2e._errors import (
    MissingHarnessClassAttrError,
    MissingHarnessEnvError,
    WorkerNotHealthyError,
)
from application_sdk.testing.harness._poll import fake_clock
from tests.unit.testing._ae_fakes import FakeAE
from tests.unit.testing.e2e._base_e2e_support import (
    _AgentModeE2ETest,
    _ConcreteE2ETest,
    _stub_bootstrap,
)


class TestTwoStoreDirectModeWarning:
    """ADR-0014 two-store CI wiring only has an effect under RunMode.AGENT —
    see the comment in BaseE2ETest.setup_method(). These tests exercise the
    warning-vs-silent behavior without a real tenant (the $admin-role lookup
    network call fails against the fake URL and is caught + logged
    separately by setup_method(), so admin-role attrs are set here to keep
    each test isolated to the one warning under test).
    """

    def _bootstrap_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ATLAN_BASE_URL", "https://test.example.invalid")
        monkeypatch.setenv("ATLAN_API_KEY", "test-token")
        monkeypatch.setenv("GITHUB_RUN_ID", "9999999")

    def test_warns_when_two_store_enabled_and_mode_is_direct(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._bootstrap_env(monkeypatch)
        monkeypatch.setenv("TWO_STORE", "true")
        mock_logger = MagicMock()
        monkeypatch.setattr(
            "application_sdk.testing.e2e._base_tenant.logger", mock_logger
        )

        class _DirectModeTest(_ConcreteE2ETest):
            connection_admin_roles = ("test-admin-role-guid",)
            # Isolate this test to the two-store warning (disable the stall-guard
            # DIRECT warning, covered separately below).
            ae_stall_grace_seconds = 0

        _DirectModeTest().setup_method()

        assert mock_logger.warning.called
        message = mock_logger.warning.call_args[0][0]
        assert "RunMode.DIRECT" in message

    def test_no_warning_when_mode_is_agent(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._bootstrap_env(monkeypatch)
        monkeypatch.setenv("TWO_STORE", "true")
        mock_logger = MagicMock()
        monkeypatch.setattr(
            "application_sdk.testing.e2e._base_tenant.logger", mock_logger
        )

        _AgentModeE2ETest().setup_method()

        mock_logger.warning.assert_not_called()

    def test_no_warning_when_two_store_not_enabled(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._bootstrap_env(monkeypatch)
        monkeypatch.delenv("TWO_STORE", raising=False)
        mock_logger = MagicMock()
        monkeypatch.setattr(
            "application_sdk.testing.e2e._base_tenant.logger", mock_logger
        )

        class _DirectModeTest(_ConcreteE2ETest):
            connection_admin_roles = ("test-admin-role-guid",)
            # Disable the stall-guard DIRECT warning so this test isolates the
            # two-store path (covered separately below).
            ae_stall_grace_seconds = 0

        _DirectModeTest().setup_method()

        mock_logger.warning.assert_not_called()


# ---------------------------------------------------------------------------
# Source-availability tier — E2E_SOURCE_AVAILABLE gate
# ---------------------------------------------------------------------------


def _scripted_http(*responses: object) -> httpx.MockTransport:
    """A transport that answers with each item in turn, repeating the last.

    An item is either an ``int`` status or an exception to raise, so one script
    can mix "answered 503" with "refused the connection". The probe under test
    runs on a real :class:`httpx.AsyncClient` over this, rather than against a
    patched module global — the seam
    :func:`~application_sdk.testing.harness.preconditions.check_worker_health`
    offers, reached here through ``_worker_health_transport``.
    """
    script = list(responses)

    def _handle(request: httpx.Request) -> httpx.Response:
        item = script.pop(0) if len(script) > 1 else script[0]
        if isinstance(item, BaseException):
            raise item
        return httpx.Response(int(item), request=request)

    return httpx.MockTransport(_handle)


class _NoSourceTest(_ConcreteE2ETest):
    # Pre-set admin roles so the source-available path never makes the
    # $admin network lookup (irrelevant here and slow).
    connection_admin_roles = ("test-admin-role-guid",)


class TestSourceAvailabilityGate:
    """E2E_SOURCE_AVAILABLE flips the harness between full-DAG and worker-up."""

    def test_false_skips_tenant_wiring_and_needs_no_tenant_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The worker-up tier must NOT require ATLAN_BASE_URL/API_KEY — the whole
        # point is that no tenant/source is wired.
        monkeypatch.setenv("E2E_SOURCE_AVAILABLE", "false")
        monkeypatch.delenv("ATLAN_BASE_URL", raising=False)
        monkeypatch.delenv("ATLAN_API_KEY", raising=False)

        harness = _NoSourceTest()
        harness.setup_method()

        assert harness.source_available is False
        # AE client + connection identity are never built on this path. Asked
        # for one anyway, the harness says why rather than handing back a client
        # pointed at nothing.
        assert not hasattr(harness, "_ae")
        with pytest.raises(MissingHarnessEnvError):
            _ = harness.client
        assert not hasattr(harness, "connection_qualified_name")

    def test_true_builds_tenant_wiring(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("E2E_SOURCE_AVAILABLE", "true")
        monkeypatch.setenv("ATLAN_BASE_URL", "https://test.example.invalid")
        monkeypatch.setenv("ATLAN_API_KEY", "test-token")
        monkeypatch.setenv("GITHUB_RUN_ID", "9999999")

        harness = _NoSourceTest()
        harness.setup_method()

        assert harness.source_available is True
        assert hasattr(harness, "_ae")
        assert harness.connection_qualified_name.startswith("default/openapi/")

    def test_the_deprecated_client_is_built_only_when_it_is_asked_for(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """It warns on construction, so constructing it eagerly would warn every
        connector run about a symbol most of them never touch."""
        monkeypatch.setenv("ATLAN_BASE_URL", "https://test.example.invalid")
        monkeypatch.setenv("ATLAN_API_KEY", "test-token")

        harness = _NoSourceTest()
        harness.setup_method()

        assert harness._client is None
        with pytest.warns(DeprecationWarning):
            first = harness.client
        # Same instance thereafter, sharing the run's own AE pool rather than
        # opening a second one.
        assert harness.client is first
        assert first._ae is harness._ae

    def test_the_client_attribute_is_still_assignable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """It was a plain attribute for as long as it existed.

        A refactor whose premise is that the public surface does not move does
        not get to take assignment away from a suite that supplies its own
        double.
        """
        monkeypatch.setenv("ATLAN_BASE_URL", "https://test.example.invalid")
        monkeypatch.setenv("ATLAN_API_KEY", "test-token")

        harness = _NoSourceTest()
        harness.setup_method()
        stand_in = SimpleNamespace()
        harness.client = stand_in  # type: ignore[assignment]

        assert harness.client is stand_in

    def test_default_is_source_available(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("E2E_SOURCE_AVAILABLE", raising=False)
        monkeypatch.setenv("ATLAN_BASE_URL", "https://test.example.invalid")
        monkeypatch.setenv("ATLAN_API_KEY", "test-token")
        monkeypatch.setenv("GITHUB_RUN_ID", "9999999")

        harness = _NoSourceTest()
        harness.setup_method()

        assert harness.source_available is True

    def test_empty_env_falls_back_to_class_default(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A blank (empty / whitespace) E2E_SOURCE_AVAILABLE is UNSET, not False:
        # it must not silently degrade a source-having connector to worker-up.
        monkeypatch.setenv("E2E_SOURCE_AVAILABLE", "  ")
        monkeypatch.setenv("ATLAN_BASE_URL", "https://test.example.invalid")
        monkeypatch.setenv("ATLAN_API_KEY", "test-token")
        monkeypatch.setenv("GITHUB_RUN_ID", "9999999")

        harness = _NoSourceTest()
        harness.setup_method()

        assert harness.source_available is True

    def test_tenant_env_still_enforced_when_source_available(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Regression guard: the source-available path must keep requiring the
        # tenant env (the early-return must not weaken it for full-DAG runs).
        monkeypatch.delenv("E2E_SOURCE_AVAILABLE", raising=False)
        monkeypatch.delenv("ATLAN_BASE_URL", raising=False)
        monkeypatch.delenv("ATLAN_API_KEY", raising=False)

        with pytest.raises(MissingHarnessEnvError):
            _NoSourceTest().setup_method()


class TestWorkerUpTier:
    """Worker-up-only assertions when no source is provisioned."""

    @pytest.fixture(autouse=True)
    def _fake_clock(self):
        """Run the health-probe loop on a fake clock.

        ``assert_worker_up`` waits through ``poll_until`` ->
        ``until_deadline_async``, so every test below in which the worker never
        answers 2xx runs the budget out for real. The old settings — interval
        ``0``, timeout ``1`` — made that a one-second *spin* per test, four
        seconds across this class, and interval ``0`` left "polls once and gives
        up" indistinguishable from "polls to the deadline" (FND-962).

        The interval must stay above zero under the fake: its sleep advances the
        clock, so a zero gap would never reach the deadline.
        """
        with fake_clock():
            yield

    def _harness(self, *responses: object) -> _NoSourceTest:
        """A no-source harness whose health probe runs on a scripted transport."""
        transport = _scripted_http(*responses) if responses else None

        class _Scripted(_NoSourceTest):
            # Three attempts, one interval apart: enough that a loop which gave
            # up after the first probe would fail the attempt-count assertion
            # below. Free under the fake clock above.
            worker_health_poll_interval_seconds = 1
            worker_health_timeout_seconds = 3

            def _worker_health_transport(self) -> httpx.AsyncBaseTransport | None:
                return transport

        harness = _Scripted()
        harness.source_available = False
        return harness

    def test_test_method_runs_worker_up_only(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        harness = self._harness()
        calls = {"worker_up": 0, "full_dag": 0}
        monkeypatch.setattr(
            harness, "assert_worker_up", lambda: calls.__setitem__("worker_up", 1)
        )
        monkeypatch.setattr(
            harness, "run_full_dag", lambda: calls.__setitem__("full_dag", 1)
        )

        # The no-source tier asserts worker health, then raises pytest.skip so
        # a healthy worker reports SKIPPED (not a green full-DAG pass) — the
        # full DAG must never run in this tier.
        with pytest.raises(pytest.skip.Exception, match="worker-up smoke check"):
            harness.test_full_dag_runs_end_to_end()

        assert calls == {"worker_up": 1, "full_dag": 0}

    def test_test_method_fails_red_when_worker_unhealthy(self) -> None:
        # The no-source tier is a skip only when the worker is healthy. An
        # unhealthy worker must still fail RED (AssertionError), not be masked
        # by the pytest.skip — otherwise a worker that never deploys would show
        # SKIPPED instead of failing.
        harness = self._harness(httpx.ConnectError("connection refused"))
        with pytest.raises(AssertionError, match="did not become healthy"):
            harness.test_full_dag_runs_end_to_end()

    def test_assert_worker_up_passes_on_2xx(self) -> None:
        self._harness(200).assert_worker_up()  # must not raise

    def test_assert_worker_up_raises_when_never_healthy(self) -> None:
        harness = self._harness(httpx.ConnectError("connection refused"))
        with pytest.raises(AssertionError, match="did not become healthy"):
            harness.assert_worker_up()

    def test_the_worker_failure_is_typed_and_still_an_assertion_error(self) -> None:
        """Both halves of the FND-240 change, in one raise.

        The leaf is typed — ``last_error`` is a field a report can read rather
        than a fragment of a sentence, and a refused connection and a 503 point
        at different halves of a deployment. And it is still an
        ``AssertionError``, because this method's docstring promised one since it
        existed and out-of-repo connector suites are entitled to have written
        ``except AssertionError`` against it. Typing the leaf is worth doing;
        taking that clause away from the fleet to do it is not.
        """
        harness = self._harness(503)
        with pytest.raises(WorkerNotHealthyError) as excinfo:
            harness.assert_worker_up()

        error = excinfo.value
        assert isinstance(error, AssertionError)
        assert error.code == "PRECONDITION_WORKER_NOT_HEALTHY"
        assert error.url == harness.worker_health_url
        assert error.last_error == "HTTP 503"
        # It re-probed rather than giving up on the first 503: three attempts is
        # the whole budget at this interval.
        assert error.attempts == 3

    def test_a_refused_connection_and_a_5xx_are_told_apart(self) -> None:
        """The reason ``last_error`` is a field. "Nothing is listening" and "it is
        listening and unhappy" send an operator to different places."""
        harness = self._harness(httpx.ConnectError("connection refused"))
        with pytest.raises(WorkerNotHealthyError) as excinfo:
            harness.assert_worker_up()

        assert "connection refused" in (excinfo.value.last_error or "")


class TestStallGuardDirectModeWarning:
    """setup_method nudges toward the =0 opt-out when the stall guard is armed
    under RunMode.DIRECT, where a KEDA-idle pod can cold-start past the grace.
    """

    def _bootstrap_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ATLAN_BASE_URL", "https://test.example.invalid")
        monkeypatch.setenv("ATLAN_API_KEY", "test-token")
        monkeypatch.setenv("GITHUB_RUN_ID", "9999999")
        monkeypatch.delenv("TWO_STORE", raising=False)

    def _warn_messages(self, mock_logger: MagicMock) -> list[str]:
        return [c.args[0] for c in mock_logger.warning.call_args_list]

    def test_warns_when_direct_and_guard_armed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._bootstrap_env(monkeypatch)
        mock_logger = MagicMock()
        monkeypatch.setattr(
            "application_sdk.testing.e2e._base_tenant.logger", mock_logger
        )

        class _DirectGuarded(_ConcreteE2ETest):  # DIRECT + default grace 180
            connection_admin_roles = ("test-admin-role-guid",)

        _DirectGuarded().setup_method()

        assert any(
            "ae_stall_grace_seconds" in m for m in self._warn_messages(mock_logger)
        )

    def test_no_warning_when_guard_disabled(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._bootstrap_env(monkeypatch)
        mock_logger = MagicMock()
        monkeypatch.setattr(
            "application_sdk.testing.e2e._base_tenant.logger", mock_logger
        )

        class _DirectUnguarded(_ConcreteE2ETest):
            connection_admin_roles = ("test-admin-role-guid",)
            ae_stall_grace_seconds = 0

        _DirectUnguarded().setup_method()

        mock_logger.warning.assert_not_called()

    def test_no_warning_when_mode_is_agent(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._bootstrap_env(monkeypatch)
        mock_logger = MagicMock()
        monkeypatch.setattr(
            "application_sdk.testing.e2e._base_tenant.logger", mock_logger
        )

        # AGENT + default grace 180 → the stall guard is fine (dedicated worker).
        _AgentModeE2ETest().setup_method()

        assert not any(
            "ae_stall_grace_seconds" in m for m in self._warn_messages(mock_logger)
        )


class TestStallGuardDefault:
    """The stall guard is on by default (test-harness only), and a suite that
    runs against shared / autoscaled infra can disable it by setting 0.
    """

    def test_enabled_by_default(self) -> None:
        assert _ConcreteE2ETest.ae_stall_grace_seconds == 180

    def test_subclass_can_opt_out(self) -> None:
        class _OptedOut(_ConcreteE2ETest):
            ae_stall_grace_seconds = 0

        assert _OptedOut.ae_stall_grace_seconds == 0


# ---------------------------------------------------------------------------
# _submit_retry_kwargs — tenant-app cold-start budget (FND-402)
# ---------------------------------------------------------------------------


class TestSubmitRetryKwargs:
    """The cold-start budget handed to submit_workflow's existing retry loop."""

    def test_budget_is_expressed_as_retries_times_interval(self) -> None:
        """300s / 5s → 60 retries at 5s, so the loop spans the pod cold start."""
        harness = _ConcreteE2ETest()
        assert harness._submit_retry_kwargs() == {
            "retries": 60,
            "retry_sleep_seconds": 5,
        }

    def test_overridden_budget_is_honoured(self) -> None:
        """A connector may shrink the budget per-repo."""
        harness = _ConcreteE2ETest()
        harness.app_ready_timeout_seconds = 90
        harness.app_ready_poll_interval_seconds = 10
        assert harness._submit_retry_kwargs() == {
            "retries": 9,
            "retry_sleep_seconds": 10,
        }

    def test_zero_budget_defers_to_submit_workflow_defaults(self) -> None:
        """0 passes no overrides at all, rather than retries=0."""
        harness = _ConcreteE2ETest()
        harness.app_ready_timeout_seconds = 0
        assert harness._submit_retry_kwargs() == {}

    def test_zero_poll_interval_raises_a_typed_error(self) -> None:
        """A positive timeout with a 0 poll interval must not ZeroDivisionError."""
        harness = _ConcreteE2ETest()
        harness.app_ready_timeout_seconds = 300
        harness.app_ready_poll_interval_seconds = 0
        with pytest.raises(
            MissingHarnessClassAttrError, match="app_ready_poll_interval_seconds"
        ):
            harness._submit_retry_kwargs()

    def test_negative_poll_interval_raises_a_typed_error(self) -> None:
        """A negative poll interval is rejected the same way as 0."""
        harness = _ConcreteE2ETest()
        harness.app_ready_timeout_seconds = 300
        harness.app_ready_poll_interval_seconds = -5
        with pytest.raises(
            MissingHarnessClassAttrError, match="app_ready_poll_interval_seconds"
        ):
            harness._submit_retry_kwargs()

    def test_run_full_dag_passes_the_budget_to_submit(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The budget actually reaches the submit — not just computed and dropped."""
        harness = _ConcreteE2ETest()
        harness.connection_qualified_name = "default/test/1234567890"
        # Stop right after the submit — the polls beyond it are covered elsewhere.
        harness._ae = FakeAE(RuntimeError("stop after submit"))
        _stub_bootstrap(monkeypatch)
        with pytest.raises(RuntimeError, match="stop after submit"):
            harness.run_full_dag()
        kwargs = dict(harness._ae.calls_to("submit_workflow")[0])
        kwargs.pop("payload")
        # on_run_id is the teardown-tracking sink the submit always carries; the
        # budget is the rest.
        assert kwargs.pop("on_run_id") == harness._track_unsettled_run
        assert kwargs == {
            "slug": "slug",
            "retries": 60,
            "retry_sleep_seconds": 5,
        }
