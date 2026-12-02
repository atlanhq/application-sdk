"""``BaseE2ETest`` teardown: the harness-purge fallback and stopping unsettled runs.

Covers teardown falling back to the harness purge, and teardown terminating
the AE run the harness stopped watching, in the order the cleanup requires.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from application_sdk.testing.e2e._errors import (
    AtlanApiTimeoutError,
    RequestDelivery,
)
from application_sdk.testing.harness.automation_engine import (
    DAGNodeStatus,
    DAGRunResult,
    DAGRunStatus,
)
from tests.unit.testing._ae_fakes import FakeAE, node, run_result
from tests.unit.testing.e2e._base_e2e_support import (
    _ConcreteE2ETest,
    _stub_bootstrap,
    _timed_out_result,
)


@asynccontextmanager
async def _null_atlas_client() -> AsyncIterator[object]:
    """Stand-in for the Atlas client, for a test that patches what reads it."""
    yield object()


# ---------------------------------------------------------------------------
# teardown_method — the runner-side fallback (FND-779, FND-1724)
# ---------------------------------------------------------------------------


class TestTeardownFallsBackToTheHarnessPurge:
    """``teardown_method`` decides *what* to reclaim; the harness decides *how*.

    Since FND-1724 the "how" is the ``connection-delete`` app, and the
    ``pyatlan`` purge these tests drive is the degraded path — reached here
    because none of these harnesses has a usable AE client to submit a delete
    through. That is deliberate rather than incidental: it is the path a tenant
    without the app installed takes on every run, and the worker-up-only tier
    takes always, so it is worth pinning on its own. The app path and the
    hand-off between the two are pinned in
    ``tests/unit/testing/e2e/test_seed_assets_registry.py``.

    The purge mechanics that used to live on this class — batching under httpx's
    URL ceiling, reading the whole listing before deleting anything, the two
    independently guarded phases — are
    :mod:`application_sdk.testing.harness.teardown` since child H, and
    ``tests/unit/testing/harness/test_teardown.py`` is where they are pinned.
    What is left to check here is the wiring: the run's *own* qualified name
    reaches the purge, the AE pool is released, and nothing on this path can
    raise over a verdict that has already been decided.
    """

    _QN = "default/openapi/1787587123106596"

    def _harness(self, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, list[str]]:
        purged: list[str] = []

        async def _record(client: object, connection_qualified_name: str) -> object:
            purged.append(connection_qualified_name)
            return SimpleNamespace(purged=1, orphaned=(), errors=())

        harness = _ConcreteE2ETest()
        harness.connection_qualified_name = self._QN
        # A run that got as far as submitting its DAG, so the connection it
        # minted may exist — which is what teardown gates the reclaim on since
        # FND-1873.
        harness._submitted_connection_qns = [self._QN]
        monkeypatch.setattr(
            "application_sdk.testing.e2e._base_teardown.purge_connection", _record
        )
        monkeypatch.setattr(
            _ConcreteE2ETest, "_atlas_client", lambda self: _null_atlas_client()
        )
        return harness, purged

    def test_this_runs_own_connection_is_what_gets_purged(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        harness, purged = self._harness(monkeypatch)
        harness.teardown_method(method=None)
        assert purged == [self._QN]

    def test_a_run_with_no_connection_purges_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The worker-up tier never mints a connection; teardown must be a no-op."""
        harness, purged = self._harness(monkeypatch)
        del harness.connection_qualified_name
        harness.teardown_method(method=None)
        assert purged == []

    def test_an_unreachable_tenant_does_not_raise(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Teardown runs after the assertions have decided the verdict.

        Raising here would replace a real failure with a cleanup error, which is
        exactly the miscue the two-phase guard exists to avoid.
        """
        harness = _ConcreteE2ETest()
        harness.connection_qualified_name = self._QN
        harness._submitted_connection_qns = [self._QN]

        def _unreachable(self: object) -> Any:
            raise RuntimeError("no tenant configured")

        monkeypatch.setattr(_ConcreteE2ETest, "_atlas_client", _unreachable)
        harness.teardown_method(method=None)  # must not raise

    def test_the_ae_pool_is_released(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The AE client is opened per test in setup; teardown is what closes it.

        An unclosed pool survives to process exit, which a test process tolerates
        — but a suite is many tests, and the pool is bound to the loop that
        opened it.
        """
        harness, _ = self._harness(monkeypatch)
        closed: list[bool] = []

        async def _aclose() -> None:
            closed.append(True)

        harness._ae = SimpleNamespace(aclose=_aclose)
        harness.teardown_method(method=None)
        assert closed == [True]

    def test_a_pool_that_will_not_close_does_not_raise(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        harness, purged = self._harness(monkeypatch)

        async def _aclose() -> None:
            raise RuntimeError("transport already gone")

        harness._ae = SimpleNamespace(aclose=_aclose)
        harness.teardown_method(method=None)  # must not raise
        # ...and the purge still ran: closing is the second, independent phase.
        assert purged == [self._QN]

    def test_a_pool_close_that_hangs_is_bounded(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A stalled transport close times out instead of holding teardown."""
        from application_sdk.testing.e2e import _base_teardown

        monkeypatch.setattr(_base_teardown, "_AE_CLOSE_TIMEOUT_SECONDS", 0.05)
        harness, purged = self._harness(monkeypatch)

        async def _aclose() -> None:
            await asyncio.Event().wait()  # never set: a close that never returns

        harness._ae = SimpleNamespace(aclose=_aclose)
        harness.teardown_method(method=None)  # must return, and must not raise
        assert purged == [self._QN]


# ---------------------------------------------------------------------------
# Teardown stops the AE run the harness stopped watching
# ---------------------------------------------------------------------------


class _OrderedAE(FakeAE):
    """``FakeAE`` whose ``terminate_run`` also lands in a shared ``order``.

    ``order`` is shared with the teardown stubs so a test can assert the
    terminate happens *before* the connection delete. Appended before the
    recorded call, so a scripted terminate failure still shows the attempt.
    ``terminated`` holds only the terminates that returned: an attempt is in
    ``order`` and in ``calls``, but a failed one is not a terminated run.
    """

    def __init__(
        self, *polls: DAGRunResult | BaseException, order: list[str], **kwargs: Any
    ) -> None:
        super().__init__(*polls, **kwargs)
        self.order = order
        self.terminated: list[str] = []

    async def terminate_run(self, run_id: str) -> bool | None:
        self.order.append(f"terminate:{run_id}")
        stopped = await super().terminate_run(run_id)
        self.terminated.append(run_id)
        return stopped


class _AmbiguousSubmitAE(_OrderedAE):
    """Submit fires ``on_run_id`` (the run was created) and *then* raises.

    Models the ambiguous submit: AE accepted the run and started it, but the
    response was lost or the call timed out, so ``submit_workflow`` raises after
    the id is already known. The real client fires ``on_run_id`` from both the
    normal 2xx path and the reconcile-recovery path for exactly this reason —
    the id must be tracked for teardown even though the submit itself raised and
    the caller never got a return value to record.
    """

    def __init__(self, *, error: BaseException, order: list[str]) -> None:
        super().__init__(order=order)
        self._submit_error = error

    async def submit_workflow(self, payload: dict[str, Any], **kwargs: Any) -> str:
        await super().submit_workflow(payload, **kwargs)
        raise self._submit_error


def _stub_teardown_io(monkeypatch: pytest.MonkeyPatch, order: list[str]) -> None:
    """Replace the tenant-bound teardown steps with order-recording no-ops."""

    async def _delete_connections(self: object) -> None:
        order.append("delete_connections")

    async def _noop(self: object) -> None:
        return None

    monkeypatch.setattr(_ConcreteE2ETest, "_delete_connections", _delete_connections)
    monkeypatch.setattr(_ConcreteE2ETest, "_close_clients", _noop)


def _stub_post_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let a poll that *returns* reach the end of run_full_dag hermetically."""

    async def _noop(self: object, *args: object, **kwargs: object) -> None:
        return None

    async def _read_atlas(self: object, ae_result: DAGRunResult) -> DAGRunResult:
        return ae_result

    monkeypatch.setattr(_ConcreteE2ETest, "_assert_deployed_manifest_matches", _noop)
    monkeypatch.setattr(_ConcreteE2ETest, "_capture_stop_point_pollers", _noop)
    monkeypatch.setattr(_ConcreteE2ETest, "_read_atlas", _read_atlas)


class TestTeardownTerminatesUnsettledRuns:
    """A run the harness stopped watching must not outlive the CI job.

    The extract node of a CI e2e run is dispatched to a task queue served only
    by the worker the CI job itself started. When the harness stops watching a
    run that is still going — the progress watchdog, the poll ceiling, a
    no-worker verdict, or the child's own workflow-level retry after a failed
    first attempt — nothing stops it, the CI job exits, the worker goes with it,
    and the child sits on an unpolled queue until its workflow execution
    timeout (hours to days) closes it as "Timed out". Teardown is the one hook
    that runs on every outcome, so it is where the run is stopped.
    """

    def _harness(self, ae: FakeAE) -> _ConcreteE2ETest:
        harness = _ConcreteE2ETest()
        harness.connection_qualified_name = "default/test/1234567890"
        harness._ae = ae
        return harness

    def test_a_stalled_run_is_terminated_before_the_connection_delete(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        order: list[str] = []
        ae = _OrderedAE(RuntimeError("watchdog stop"), order=order)
        harness = self._harness(ae)
        _stub_bootstrap(monkeypatch)
        _stub_teardown_io(monkeypatch, order)

        with pytest.raises(RuntimeError, match="watchdog stop"):
            harness.run_full_dag()
        harness.teardown_method(None)

        assert ae.terminated == ["run-1"]
        # Stopped first: a still-running extract must not race the delete.
        assert order == ["terminate:run-1", "delete_connections"]

    def test_a_run_left_running_at_the_poll_ceiling_is_terminated(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        order: list[str] = []
        ceiling = _timed_out_result([node("extract", DAGNodeStatus.RUNNING)])
        ae = _OrderedAE(ceiling, order=order)
        harness = self._harness(ae)
        _stub_bootstrap(monkeypatch)
        _stub_post_poll(monkeypatch)
        _stub_teardown_io(monkeypatch, order)

        harness.run_full_dag()
        harness.teardown_method(None)

        assert ae.terminated == ["run-1"]

    def test_a_settled_run_is_left_alone(self, monkeypatch: pytest.MonkeyPatch) -> None:
        order: list[str] = []
        settled = run_result(
            DAGRunStatus.SUCCEEDED,
            node("extract", DAGNodeStatus.SUCCEEDED),
            run_id="run-1",
            workflow_slug="slug",
        )
        ae = _OrderedAE(settled, order=order)
        harness = self._harness(ae)
        _stub_bootstrap(monkeypatch)
        _stub_post_poll(monkeypatch)
        _stub_teardown_io(monkeypatch, order)

        harness.run_full_dag()
        harness.teardown_method(None)

        assert ae.terminated == []
        assert order == ["delete_connections"]

    def test_an_ambiguous_submit_that_started_a_run_is_terminated_at_teardown(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The orphan gap: a submit that starts a run and then raises/times out.

        AE submit is non-idempotent, so a lost response can still have started a
        run. The id is recorded via the ``on_run_id`` sink the instant it is
        known — from inside the submit, not from the caller's post-return append
        — so it is tracked for teardown even though ``run_full_dag`` raised
        before it could record anything itself.
        """
        order: list[str] = []
        ae = _AmbiguousSubmitAE(
            error=AtlanApiTimeoutError(
                message=(
                    "submit_workflow timed out after 1 attempt(s) [delivery=ambiguous]"
                ),
                operation="/submit",
                delivery=RequestDelivery.AMBIGUOUS,
            ),
            order=order,
        )
        harness = self._harness(ae)
        _stub_bootstrap(monkeypatch)
        _stub_teardown_io(monkeypatch, order)

        with pytest.raises(AtlanApiTimeoutError):
            harness.run_full_dag()
        harness.teardown_method(None)

        assert ae.terminated == ["run-1"]
        # Stopped first, before the delete — the orphan must not race it.
        assert order == ["terminate:run-1", "delete_connections"]

    def test_a_run_from_an_overridden_submit_without_the_sink_is_terminated(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A subclass ``_submit`` that never fires ``on_run_id`` still has its
        returned id tracked: run_full_dag records it on return as an idempotent
        fallback, so a stalled run from such a suite is not an orphan."""
        order: list[str] = []
        ae = _OrderedAE(RuntimeError("watchdog stop"), order=order)

        class _OwnSubmit(_ConcreteE2ETest):
            async def _submit(self, payload: dict[str, Any], *, slug: str) -> str:
                return "run-own"

        harness = _OwnSubmit()
        harness.connection_qualified_name = "default/test/1234567890"
        harness._ae = ae
        _stub_bootstrap(monkeypatch)
        _stub_teardown_io(monkeypatch, order)

        with pytest.raises(RuntimeError, match="watchdog stop"):
            harness.run_full_dag()
        harness.teardown_method(None)

        assert ae.terminated == ["run-own"]
        assert order == ["terminate:run-own", "delete_connections"]

    def test_a_run_that_never_submitted_terminates_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        order: list[str] = []
        ae = _OrderedAE(order=order)
        harness = self._harness(ae)
        _stub_teardown_io(monkeypatch, order)

        harness.teardown_method(None)

        assert ae.terminated == []

    def test_a_failed_terminate_never_masks_the_verdict_or_skips_the_delete(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        order: list[str] = []
        ae = _OrderedAE(
            RuntimeError("watchdog stop"),
            order=order,
            errors={"terminate_run": RuntimeError("AE unreachable")},
        )
        harness = self._harness(ae)
        _stub_bootstrap(monkeypatch)
        _stub_teardown_io(monkeypatch, order)

        with pytest.raises(RuntimeError, match="watchdog stop"):
            harness.run_full_dag()
        # Must not raise.
        harness.teardown_method(None)

        assert order == ["terminate:run-1", "delete_connections"]
        assert ae.terminated == []
