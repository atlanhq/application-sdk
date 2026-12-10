"""Full-DAG e2e base for runs an event starts (openlineage, anomalo, auth, …).

An event-driven entrypoint is never submitted: Automation Engine starts a run of
it when a matching event arrives on the topic its contract's ``events {}`` block
names. :class:`BaseE2ETest` and :class:`SystemAppE2ETest` both publish a seed DAG
and submit it, which runs the entrypoint's code but skips everything the
contract declares about *when* it runs: the topic, the filter rules, the
streaming or batch dispatch, the ack paths. A wrong filter is invisible to a
submitted run.

:class:`EventStartedE2ETest` does the upstream action instead and adopts the run
it causes:

1. It resolves the trigger workflow Local Marketplace reconciled from the app's
   manifest on install. Nothing is seeded or published, so the DAG that runs is
   the tenant's own, with every node on the queue the manifest names.
2. :meth:`EventStartedE2ETest.send_event` does the real action: a post to the
   tenant's events gateway, a change in Atlas, or a run on a source that emits
   the event.
3. It finds the run AE created under that workflow since the send, with
   :meth:`~application_sdk.testing.harness.automation_engine.AEClient.find_run_created_since`,
   then polls it, reads Atlas and grades it exactly as the base class does a
   submitted run. A run AE listed before the send, or created before it, is
   never adopted: the slug is the tenant's, so an earlier run is not this one.

Nothing is submitted, so the run's own ``connection_qualified_name`` is minted
locally and sent nowhere, and teardown reclaims no connection under it. A suite
whose event lands on a connection seeds that connection with
:meth:`BaseE2ETest.seed_connection` or :meth:`BaseE2ETest.seed_assets`, which is
what teardown follows.

What a suite declares:

* ``connector_short_name``: the app's name, as Local Marketplace knows it.
* ``trigger_entrypoint``: the entrypoint whose trigger the event fires. The two
  together name the trigger workflow; see
  :meth:`EventStartedE2ETest.trigger_workflow_slug`.
* :meth:`~EventStartedE2ETest.send_event`: the upstream action.
* ``required_dag_nodes``: the nodes of the entrypoint's own DAG that must
  succeed. The default names a connector's ``extract`` / ``publish``.

What it cannot do:

* **Object-store expectations.** ``sdk:store-assert`` is a node the harness
  appends to a DAG it publishes. This path publishes nothing, so a suite that
  needs store claims runs a second, submitted suite for them. A suite that
  declares them anyway fails before the event is sent, with
  :class:`~application_sdk.testing.e2e._errors.EventStoreExpectationsUnsupportedError`.
* **Tell two events' runs apart on a shared topic.** The trigger workflow is the
  tenant's, not this run's, so "a run under this slug since the send" is this
  suite's run only when nothing else fires the trigger meanwhile. On a dedicated
  topic under the tenant lease that holds. On ``ATLAS_ENTITIES`` or a CDC topic
  it does not: the suite's own seed writes, or anyone else's change, fire the
  same trigger. There the proof that the *suite's* event was handled is its
  effect on a run-scoped object, read through an API. A suite says so with
  ``adopted_run_is_own = False`` and asserts the effect in
  :meth:`EventStartedE2ETest.assert_event_effect`, waiting on it with
  :func:`~application_sdk.testing.harness.waiting.poll_until`. The adopted
  run's DAG verdict is then logged, not asserted: a run another event started
  can fail, or stall, without saying anything about this suite's event.
* **See a run a streaming trigger starts directly.** AE starts those runs
  without the record its run listing (``GET /automation/api/v1/runs``) reads,
  so :meth:`~application_sdk.testing.harness.automation_engine.AEClient.find_run_created_since`
  never finds one. With ``adopted_run_is_own = False`` that is logged and not
  fatal: no run is adopted or graded, and :meth:`EventStartedE2ETest.assert_event_effect`
  decides on its own budget. With ``adopted_run_is_own = True`` it is
  :class:`~application_sdk.testing.e2e._errors.EventRunNotStartedError`, as
  for any trigger that starts no run.

The run is never terminated in teardown, for the same reason: it may be carrying
events that are not this suite's.

Tenant pool: this class does not pick one. On its own it runs on the connector
pool, like :class:`BaseE2ETest`; a system app inherits
:class:`~application_sdk.testing.e2e.system_app.SystemAppE2ETest` as well, after
this class, and runs on the system pool::

    class TestEventSync(EventStartedE2ETest, SystemAppE2ETest):
        connector_short_name = "example"
        trigger_entrypoint = "event-sync"
        required_dag_nodes = ("extract",)

        async def send_event(self) -> None:
            await self.post_event("example", {"id": self.run_id})
"""

from __future__ import annotations

import difflib
import re
import time
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, ClassVar

import httpx

from application_sdk.observability.logger_adaptor import get_logger
from application_sdk.testing.e2e._errors import (
    DAGProgressStalledError,
    EventGatewayRejectedError,
    EventRunNotStartedError,
    EventSendFloorUnknownError,
    EventStoreExpectationsUnsupportedError,
    EventTriggerNotInstalledError,
    HarnessMethodNotImplementedError,
)
from application_sdk.testing.e2e.base import BaseE2ETest, FullDAGOutcome, ResolvedDAG
from application_sdk.testing.harness.automation_engine import (
    DAGRunResult,
    DAGRunStatus,
    RunSnapshot,
)
from application_sdk.testing.harness.bridge import run_sync

logger = get_logger(__name__)

__all__ = ["EventStartedE2ETest"]

_SLUG_MAX_LENGTH = 63
_GATEWAY_TIMEOUT_SECONDS = 30.0

#: The ``description`` Local Marketplace stamps on every AE workflow its
#: schedule reconciler creates (``_CREATE_DESCRIPTION`` in its
#: ``schedule_reconciler``). Used only to name near-matches when a slug does not
#: resolve; see ``docs/standards/cross-repo-contracts.md``.
_LM_RECONCILER_DESCRIPTION = "Managed by LM ScheduleReconciler (DISTR-815)"
_NEAR_MATCH_LIMIT = 3
_NEAR_MATCH_CUTOFF = 0.6


def _trigger_workflow_slug(app_name: str, entrypoint: str) -> str:
    """The AE workflow slug Local Marketplace gives an app entrypoint's triggers.

    Local Marketplace reconciles ``triggers.schedules`` / ``triggers.events``
    from an entrypoint's manifest into one AE workflow, whose slug it derives
    from the app and entrypoint names (``workflow_slug`` in its
    ``schedule_reconciler``). This mirrors that derivation, including the
    RFC 1123 clean-up, so a suite can name the workflow without reading it back.
    The rule is a cross-repo contract; see
    ``docs/standards/cross-repo-contracts.md``. Private, because the rule is
    meant to move to one SDK-owned place that Local Marketplace calls too; a
    suite reaches it through :meth:`EventStartedE2ETest.trigger_workflow_slug`.

    Args:
        app_name: The app's name, as its catalog entry carries it.
        entrypoint: The entrypoint's name.

    Returns:
        The slug, for example ``openlineage-generic-lineage``.
    """
    name = f"{app_name}-{entrypoint}".lower().replace(" ", "-").replace("_", "-")
    name = re.sub(r"[^a-z0-9\-.]", "", name)
    name = re.sub(r"[-.]+", "-", name).strip("-.")
    if len(name) > _SLUG_MAX_LENGTH:
        name = name[:_SLUG_MAX_LENGTH].rstrip("-.")
    return name or "default"


def _send_floor(
    slug: str, snapshot: RunSnapshot | None, answered_at: float
) -> tuple[datetime, frozenset[str]]:
    """The instant of the send, on the server's clock, and the runs before it.

    Args:
        slug: The trigger workflow, for the error message.
        snapshot: The pre-send run listing, carrying the response's ``Date``.
        answered_at: :func:`time.monotonic` when that listing came back.

    Returns:
        The snapshot's ``Date`` advanced by the runner-measured time since it
        came back, and the ids the snapshot listed. ``Date`` has whole-second
        resolution, so this floor can be up to a second early, which those ids
        cover.

    Raises:
        EventSendFloorUnknownError: The listing could not be read, or carried no
            ``Date``. The runner's clock is never used in its place: a runner
            clock that is off would hide the event's run or admit an earlier one.
    """
    if snapshot is None:
        raise EventSendFloorUnknownError(
            message=(
                f"AE's run listing for '{slug}' could not be read before the "
                "send, so the runs that already existed are unknown. The event "
                "was not sent."
            ),
            resource=slug,
        )
    if snapshot.server_time is None:
        raise EventSendFloorUnknownError(
            message=(
                f"AE's run listing for '{slug}' carried no Date header, so the "
                "send cannot be placed on the server's clock. The event was not "
                "sent."
            ),
            resource=slug,
        )
    floor = snapshot.server_time + timedelta(seconds=time.monotonic() - answered_at)
    return floor, snapshot.run_ids


class EventStartedE2ETest(BaseE2ETest):
    """Pytest base for a suite whose run a real event starts."""

    _required_class_attrs: ClassVar[tuple[str, ...]] = (
        "connector_short_name",
        "trigger_entrypoint",
    )

    #: The entrypoint whose event trigger :meth:`send_event` fires.
    trigger_entrypoint: ClassVar[str] = ""

    #: How long AE has to create the run once the event is sent. The default
    #: covers the batch path, where AE starts a run at most once every ten
    #: minutes; a streaming trigger answers in seconds.
    event_run_timeout_seconds: ClassVar[int] = 900
    event_run_poll_seconds: ClassVar[int] = 15

    #: Whether the adopted run is provably this suite's. True on a dedicated
    #: topic under the tenant lease: the run is graded like a submitted one. On
    #: a shared topic set it False: the run may be one another event started, so
    #: its DAG verdict is logged rather than asserted, and
    #: :meth:`assert_event_effect`, which such a suite must override, is the
    #: verdict.
    adopted_run_is_own: ClassVar[bool] = True

    # Nothing is seeded on this path, so there is no seed to compare the
    # deployed manifest against; see _assert_deployed_manifest_matches below.
    assert_deployed_manifest: ClassVar[bool] = False
    # An event-driven entrypoint acts on assets it is told about. A suite whose
    # DAG does land a Connection (or lineage) says so.
    expect_connection: ClassVar[bool] = False
    expect_lineage: ClassVar[bool] = False
    # The no-worker watchdog watches the CI worker's queue, which no node of the
    # tenant's own DAG is dispatched to.
    ae_stall_grace_seconds: ClassVar[int] = 0

    # ------------------------------------------------------------------
    # What a suite overrides
    # ------------------------------------------------------------------

    async def send_event(self) -> None:
        """Do the upstream action that makes the tenant emit the event.

        Called once per run, after :meth:`BaseE2ETest.seed_prerequisites` and
        after the trigger workflow has been found. It should return once the
        action is accepted, not once its effect is visible: the harness does the
        waiting.

        Raises:
            HarnessMethodNotImplementedError: The suite did not override it.
        """
        raise HarnessMethodNotImplementedError(
            message=f"{type(self).__name__} must override send_event()",
        )

    async def assert_event_effect(self) -> None:
        """Assert the effect this suite's event had on its own, run-scoped object.

        Called by :meth:`assert_dag_outcome` after the run is graded. Read the
        effect through an API and wait for it with
        :func:`~application_sdk.testing.harness.waiting.poll_until`: when the
        adopted run is not provably this suite's, the event may be carried by a
        later run, so the run settling does not mean the effect is visible.

        Required when ``adopted_run_is_own`` is False, since nothing else then
        grades the event. The default does nothing.

        Raises:
            AssertionError: The effect did not appear.
        """

    def trigger_workflow_slug(self, entrypoint: str | None = None) -> str:
        """The AE workflow an entrypoint's triggered runs appear under.

        Args:
            entrypoint: Another entrypoint of the same app, for a suite that
                also watches its runs. Omitted, it is ``trigger_entrypoint``.

        Returns:
            For ``trigger_entrypoint``: ``ae_workflow_slug`` when the suite pins
            one, else the slug Local Marketplace derives for
            ``connector_short_name`` and the entrypoint. For another
            entrypoint: always the derived slug.
        """
        if entrypoint is None or entrypoint == self.trigger_entrypoint:
            return self.ae_workflow_slug or _trigger_workflow_slug(
                self.connector_short_name, self.trigger_entrypoint
            )
        return _trigger_workflow_slug(self.connector_short_name, entrypoint)

    # ------------------------------------------------------------------
    # Events gateway
    # ------------------------------------------------------------------

    def _event_gateway_transport(self) -> httpx.AsyncBaseTransport | None:
        """Transport for :meth:`post_event`. ``None`` is httpx's default."""
        return None

    async def post_event(
        self,
        path: str,
        body: Mapping[str, object] | Sequence[object],
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        """POST *body* as JSON to the tenant's events gateway.

        Args:
            path: The route below ``/events/``, for example
                ``openlineage/airflow/api/v1/lineage``.
            body: The event, as the upstream system would send it.
            headers: Extra request headers, for a route that authenticates with
                something other than the run's API key. They win over the
                default ``Authorization`` header.

        Raises:
            EventGatewayRejectedError: The gateway did not accept the event.
        """
        auth = self._read_tenant_auth()
        url = f"{auth.base_url}/events/{path.lstrip('/')}"
        request_headers = {"Authorization": f"Bearer {auth.api_key}", **(headers or {})}
        try:
            async with httpx.AsyncClient(
                timeout=_GATEWAY_TIMEOUT_SECONDS,
                transport=self._event_gateway_transport(),
            ) as client:
                response = await client.post(url, json=body, headers=request_headers)
        except httpx.HTTPError as exc:
            raise EventGatewayRejectedError(
                message=(
                    f"POST /events/{path.lstrip('/')} did not reach the tenant's "
                    f"events gateway: {type(exc).__name__}: {exc}"
                ),
            ) from exc
        if response.status_code >= 300:
            raise EventGatewayRejectedError(
                message=(
                    f"POST /events/{path.lstrip('/')} answered HTTP "
                    f"{response.status_code}, so the event was not accepted and "
                    "no run can follow from it. Not a verdict on the app."
                ),
                status_code=response.status_code,
            )

    # ------------------------------------------------------------------
    # The run: resolve the trigger, send the event, adopt the run
    # ------------------------------------------------------------------

    async def _run_full_dag_async(self) -> FullDAGOutcome:
        """Resolve the trigger, send the event, poll the run it started, read Atlas.

        The base sequence less what only a submit needs: no payload, no
        connection recorded for teardown (nothing sent could create the run's
        own one), no deployed-manifest check, and no probe of whether a
        Heracles-submitted run is listed.

        Returns:
            The outcome. When no run was adopted (see :meth:`_submit`), its
            ``ae_result`` has an empty ``run_id``, no nodes and status
            ``Pending``: nothing about a run was observed.
        """
        slug = await self._bootstrap_workflow()
        run_id = await self._submit({}, slug=slug)
        if run_id:
            ae_result = await self._poll_dag(run_id)
        else:
            ae_result = DAGRunResult(
                run_id="", workflow_slug=slug, status=DAGRunStatus.PENDING, nodes=[]
            )
        return await self._read_atlas(ae_result)

    async def _bootstrap_workflow(self) -> str:
        """Resolve the tenant's trigger workflow; seed and publish nothing.

        Returns:
            The trigger workflow's slug.

        Raises:
            HarnessMethodNotImplementedError: ``adopted_run_is_own`` is False and
                the suite does not override :meth:`assert_event_effect`, so
                nothing would grade its event. Raised before the event is sent.
            EventStoreExpectationsUnsupportedError: The suite declares
                object-store expectations, which no node of the tenant's DAG
                grades. Raised before the event is sent.
            EventTriggerNotInstalledError: AE has no workflow under the slug, so
                no event can start a run of it.
        """
        if (
            not self.adopted_run_is_own
            and type(self).assert_event_effect
            is EventStartedE2ETest.assert_event_effect
        ):
            raise HarnessMethodNotImplementedError(
                message=(
                    f"{type(self).__name__} sets adopted_run_is_own = False, so "
                    "the adopted run is not graded, and must override "
                    "assert_event_effect() to grade its event instead"
                ),
            )
        # Defined by SystemAppE2ETest, which an event-started system app also
        # inherits. Its node is appended to a DAG the harness publishes, and
        # this path publishes none.
        store_expectations = getattr(self, "store_expectations", None)
        if store_expectations is not None and list(store_expectations()):
            raise EventStoreExpectationsUnsupportedError(
                message=(
                    f"{type(self).__name__} declares store expectations, but an "
                    "event-started run executes the tenant's own DAG, which has "
                    "no sdk:store-assert node to grade them. Move them to a "
                    "submitted SystemAppE2ETest suite."
                ),
            )
        slug = self.trigger_workflow_slug()
        resolves = await self._ae.slug_resolves(slug)
        if resolves is False:
            raise EventTriggerNotInstalledError(
                message=(
                    f"AE has no workflow '{slug}', the one Local Marketplace "
                    f"creates for the triggers of {self.connector_short_name}'s "
                    f"'{self.trigger_entrypoint}' entrypoint. "
                    f"{await self._near_match_hint(slug)} "
                    "No event can start a run until it exists."
                ),
                resource=slug,
            )
        if resolves is None:
            logger.warning(
                "Could not confirm AE workflow %s exists; sending the event "
                "anyway and letting the run lookup decide",
                slug,
            )
        published = await self._ae.get_published_version(slug)
        if published is not None and published.dag:
            # Diagnostics only: lets a stuck node name the queue it waits on.
            self._capture_node_dispatch(published.dag)
        return slug

    async def _near_match_hint(self, slug: str) -> str:
        """Tell "the slug rule drifted" apart from "the app is not installed".

        Lists the workflows Local Marketplace's reconciler created on the
        tenant and names those whose slug is close to *slug*. When no workflow
        carries the reconciler's marker, the marker itself may be what drifted,
        so it searches every workflow instead and says that it could not tell
        whether the app is installed.
        """
        managed = await self._ae.scan_workflow_slugs(
            description=_LM_RECONCILER_DESCRIPTION
        )
        # A near-match read from a partial listing is still on the tenant, so
        # it is named either way. Only absence needs the whole listing.
        near = difflib.get_close_matches(
            slug, managed.slugs, n=_NEAR_MATCH_LIMIT, cutoff=_NEAR_MATCH_CUTOFF
        )
        if near:
            return (
                f"Local Marketplace manages near-matching workflow(s) "
                f"{', '.join(repr(n) for n in near)}. If one is this "
                "entrypoint's, Local Marketplace's slug rule has drifted from "
                "the SDK's copy (docs/standards/cross-repo-contracts.md); pin "
                "ae_workflow_slug until the SDK catches up."
            )
        if not managed.complete:
            return (
                "AE's workflow list could not be read to its end, so whether "
                "Local Marketplace created this trigger under another slug is "
                f"unknown ({len(managed.slugs)} read before it stopped, none close to it)."
            )
        if not managed.slugs:
            return await self._unmarked_near_match_hint(slug)
        return (
            f"None of the {len(managed.slugs)} workflow(s) Local Marketplace "
            "manages on this tenant is close to it, so either the app is not "
            "installed, or its install did not reconcile triggers (the "
            "entrypoint must be listed in atlan.yaml and its manifest must "
            "carry triggers.events)."
        )

    async def _unmarked_near_match_hint(self, slug: str) -> str:
        """The hint when no AE workflow carries Local Marketplace's marker.

        Either Local Marketplace changed the description it stamps, or it has
        reconciled no triggers on this tenant. Neither says whether the app is
        installed, so the hint does not claim it, and it names near-matches
        among all of AE's workflows instead.
        """
        marker_missing = (
            "No AE workflow carries Local Marketplace's reconciler description "
            f"{_LM_RECONCILER_DESCRIPTION!r}: either Local Marketplace changed "
            "it (docs/standards/cross-repo-contracts.md), or it has reconciled "
            "no triggers on this tenant. Whether the app is installed cannot be "
            "told from that."
        )
        every = await self._ae.scan_workflow_slugs()
        near = difflib.get_close_matches(
            slug, every.slugs, n=_NEAR_MATCH_LIMIT, cutoff=_NEAR_MATCH_CUTOFF
        )
        if near:
            return (
                f"{marker_missing} Near-matching workflow(s) on the tenant: "
                f"{', '.join(repr(n) for n in near)}. If one is this "
                "entrypoint's, pin ae_workflow_slug until the SDK catches up."
            )
        if not every.complete:
            return (
                f"{marker_missing} AE's full workflow list could not be read to "
                f"its end ({len(every.slugs)} read before it stopped, none close to it)."
            )
        return (
            f"{marker_missing} None of the {len(every.slugs)} workflow(s) on the "
            "tenant is close to it either."
        )

    async def _submit(self, payload: dict[str, Any], *, slug: str) -> str:
        """Send the event, then adopt the run AE starts for it.

        Keeps :meth:`BaseE2ETest._submit`'s signature; nothing is submitted on
        this path, so *payload* is unused.

        The slug is the tenant's, not this run's, so an earlier run of it must
        never be taken for the event's. Two guards, since neither holds alone:
        the runs AE lists just before the send are excluded by id, and the time
        floor is the send itself, with none of the clock-skew allowance a
        per-leg slug gets.

        The floor is read off the server's clock, not the runner's: the
        snapshot's ``Date`` header, plus the time the runner measured between
        that answer and the send. On the tenant path that header arrives through
        Cloudflare (uncached), so it is the server side's clock, NTP-kept like
        the one that stamps a run's ``created_at``. A runner clock that is off
        cannot hide the event's run. A listing that cannot be read, or carries
        no ``Date``, fails before the send.

        Returns:
            The id of the newest run under *slug* created since the send and not
            listed before it. Empty when AE lists none and ``adopted_run_is_own``
            is False: a streaming trigger's direct-start runs are never listed,
            so the effect decides.

        Raises:
            EventSendFloorUnknownError: The pre-send listing, or its ``Date``,
                could not be read. Raised before the event is sent.
            EventRunNotStartedError: No such run appeared in the budget, and
                ``adopted_run_is_own`` is True.
        """
        del payload
        snapshot = await self._ae.snapshot_runs(slug)
        answered_at = time.monotonic()
        since, listed_before = _send_floor(slug, snapshot, answered_at)
        logger.info(
            "Sending the event for %s; then waiting up to %ds for a run of %s",
            type(self).__name__,
            self.event_run_timeout_seconds,
            slug,
        )
        await self.send_event()
        lookup = await self._ae.find_run_created_since(
            slug,
            since,
            timeout_seconds=self.event_run_timeout_seconds,
            interval_seconds=self.event_run_poll_seconds,
            clock_skew_seconds=0,
            exclude_run_ids=listed_before,
        )
        if lookup.run_id is not None:
            return lookup.run_id
        if not self.adopted_run_is_own:
            logger.warning(
                "AE %s no run of %s created since %s within %ds. A streaming "
                "trigger's direct-start runs are not in AE's run listing, so "
                "this is not a verdict: no run is adopted or graded, and "
                "%s.assert_event_effect decides",
                "lists" if lookup.conclusive else "could not be asked for",
                slug,
                since.isoformat(),
                self.event_run_timeout_seconds,
                type(self).__name__,
            )
            return ""
        if lookup.conclusive:
            detail = (
                f"AE answered and lists no run of '{slug}' created since "
                f"{since.isoformat()}. The event was sent but did not start a "
                "run: check that the trigger is ACTIVE, that the event matches "
                "the contract's filter rules, and that whatever writes the "
                "topic (the events gateway, Atlas, CDC) is running on this "
                "tenant."
            )
        else:
            detail = (
                f"AE's run list for '{slug}' could not be read, so whether the "
                "event started a run is unknown. Not a verdict on the app."
            )
        raise EventRunNotStartedError(
            message=(
                f"No run followed the event within "
                f"{self.event_run_timeout_seconds}s. {detail}"
            ),
            resource=slug,
        )

    def _track_unsettled_run(self, run_id: str) -> None:
        """No-op: the run belongs to the tenant's trigger workflow.

        It may be carrying events other than this suite's, so teardown must not
        terminate it. The poll ceiling still bounds how long the suite waits.
        """
        del run_id

    async def _assert_deployed_manifest_matches(self, slug: str) -> None:
        """No-op: the executed DAG is the one the tenant already published."""
        logger.info(
            "Deployed-manifest check not applicable for %s: the run under %s "
            "executes the tenant's own published DAG",
            type(self).__name__,
            slug,
        )

    # ------------------------------------------------------------------
    # Grading: the adopted run, then the event's effect
    # ------------------------------------------------------------------

    async def _poll_dag(self, run_id: str) -> DAGRunResult:
        """Poll the adopted run; a stall is not a verdict when the run may not be ours.

        Returns:
            The run's final, or last-observed, snapshot.

        Raises:
            DAGProgressStalledError: The run stalled and ``adopted_run_is_own``
                is True.
        """
        try:
            return await super()._poll_dag(run_id)
        except DAGProgressStalledError as stalled:
            if self.adopted_run_is_own or stalled.result is None:
                raise
            logger.warning(
                "Adopted run %s stalled, but it may be a run another event "
                "started (adopted_run_is_own=False), so it is not graded; "
                "%s.assert_event_effect is the verdict",
                run_id,
                type(self).__name__,
                exc_info=True,
            )
            return stalled.result

    def _core_dag_ok(self, ae_result: DAGRunResult) -> bool:
        """The DAG gate, which applies only to a run that is provably this suite's.

        With ``adopted_run_is_own`` False, a run that did not succeed is logged
        and let through: the rest of the ladder and :meth:`assert_event_effect`
        still run, and they grade what this suite's event did.
        """
        ok = super()._core_dag_ok(ae_result)
        if ok or self.adopted_run_is_own:
            return ok
        if not ae_result.run_id:
            # Logged by _submit already; nothing was adopted, so nothing to grade.
            return True
        logger.warning(
            "Adopted run %s under %s did not succeed, but it may be a run "
            "another event started (adopted_run_is_own=False), so it is not "
            "graded; %s.assert_event_effect is the verdict. %s\n%s",
            ae_result.run_id,
            ae_result.workflow_slug,
            type(self).__name__,
            self._dag_outcome_headline(ae_result),
            self._describe_dag_nodes(ae_result),
        )
        return True

    def assert_dag_outcome(self, dag: ResolvedDAG, outcome: FullDAGOutcome) -> None:
        """Grade the adopted run with the base ladder, then the event's effect.

        Args:
            dag: The run being graded.
            outcome: What the run produced.

        Raises:
            AssertionError: The ladder or :meth:`assert_event_effect` failed.
        """
        super().assert_dag_outcome(dag, outcome)
        run_sync(self.assert_event_effect())
