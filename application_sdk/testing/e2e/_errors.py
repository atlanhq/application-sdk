"""Typed error leaves for the full-DAG end-to-end test harness.

Eleven of these have moved into the harness and are re-exported below. Ten went
with the AE half of ``client.py`` (child F on FND-224): nine to
:mod:`application_sdk.testing.harness.automation_engine._errors` because the AE
reader raises them, and ``MissingHarnessClassAttrError`` to
:mod:`application_sdk.testing.harness._errors` because ``cold_start_submit_kwargs``
does. ``UnknownConnectorTypeError`` went to
:mod:`application_sdk.testing.harness.atlas._errors` in child H, because
``create_connection`` is what raises it now. Same class objects and same ``code``
values, so every existing import and ``except`` clause here is unchanged; the
move is only about direction, since a harness module cannot raise a leaf that
lives in the package child H re-expresses over it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from application_sdk.errors.leaves import (
    DataIntegrityError,
    DependencyUnavailableError,
    InvalidInputError,
    NotFoundError,
    PreconditionError,
    UnimplementedError,
)
from application_sdk.testing.harness._errors import MissingHarnessClassAttrError
from application_sdk.testing.harness.atlas._errors import UnknownConnectorTypeError
from application_sdk.testing.harness.automation_engine._errors import (
    AppNotReadyError,
    AtlanAEWorkflowAlreadyActiveError,
    AtlanApiHttpError,
    AtlanApiResponseInvariantError,
    AtlanApiTimeoutError,
    AutomationEngineNotDispatchingError,
    DAGProgressStalledError,
    NoWorkerCapacityError,
    NoWorkerOnTaskQueueError,
    RequestDelivery,
)

__all__ = [
    "EventGatewayRejectedError",
    "EventRunNotStartedError",
    "EventSendFloorUnknownError",
    "EventStoreExpectationsUnsupportedError",
    "EventTriggerNotInstalledError",
    "AdminRoleNotResolvedError",
    "AmbiguousDAGRunError",
    "AgentSpecRequiredError",
    "AtlasReadIndeterminateError",
    "AppNotReadyError",
    "AtlanAEWorkflowAlreadyActiveError",
    "AtlanApiHttpError",
    "AtlanApiResponseInvariantError",
    "AtlanApiTimeoutError",
    "AutomationEngineNotDispatchingError",
    "DAGProgressStalledError",
    "DeployedManifestMismatchError",
    "EmptyRequiredDAGNodesError",
    "HarnessMethodNotImplementedError",
    "InvalidLineageEdgeDeclarationError",
    "ManifestDagMissingError",
    "ManifestFileNotFoundError",
    "MissingHarnessClassAttrError",
    "MissingHarnessEnvError",
    "NoWorkerCapacityError",
    "NoWorkerOnTaskQueueError",
    "OffTenantRequestError",
    "ProgressWatchdogUnreachableError",
    "RequestDelivery",
    "RouteBuildMismatchError",
    "RouteNotReadyError",
    "SeededConnectionNotSearchableError",
    "StoreAssertDisabledError",
    "StoreAssertQueueAmbiguousError",
    "StoreAssertUnreadableError",
    "TenantPoolMismatchError",
    "UnknownConnectorTypeError",
    "WorkerNotHealthyError",
]

# ---------------------------------------------------------------------------
# Harness setup / precondition errors (Family C)
# ---------------------------------------------------------------------------


@dataclass(kw_only=True)
class MissingHarnessEnvError(InvalidInputError):
    """Required environment variables for the full-DAG harness are absent."""

    code: ClassVar[str] = "INVALID_INPUT_HARNESS_ENV"
    field: str | None = "ATLAN_BASE_URL,ATLAN_API_KEY"


@dataclass(kw_only=True)
class ManifestFileNotFoundError(NotFoundError):
    """The workflow manifest JSON file does not exist at the expected path."""

    code: ClassVar[str] = "NOT_FOUND_MANIFEST"
    resource_type: str | None = "manifest"


@dataclass(kw_only=True)
class ManifestDagMissingError(DataIntegrityError):
    """The manifest file exists but contains no top-level ``dag`` object."""

    code: ClassVar[str] = "DATA_INTEGRITY_MANIFEST_DAG_MISSING"
    expectation: str | None = "dag object present"


@dataclass(kw_only=True)
class DeployedManifestMismatchError(DataIntegrityError):
    """The DAG AE published at submit is not the DAG the app under test declares.

    The version check upstream of this one asserts the right *image* is
    installed. This asserts the right *graph* ran, which is a different claim:
    at submit, Heracles re-fetches the manifest from the tenant-deployed pod and
    calls ``CreateVersion`` + ``PublishVersion`` on the harness's own slug,
    superseding the seed version. So the graph that executes is the pod's, and
    until this check nothing named the difference — a leg whose assertions all
    pass could have been exercising a graph the repo never built.

    Raised only on a positive finding: the read got through, AE's published
    version provably superseded the harness's seed, and the node identities
    still disagree. Every unanswerable outcome (an unreadable response, a
    version that never superseded, a connector with no manifest to compare)
    logs and continues — see
    :meth:`~application_sdk.testing.e2e.base.BaseE2ETest._assert_deployed_manifest_matches`.

    ``observed`` carries the rendered node-set / per-node diff
    (:meth:`~application_sdk.testing.e2e._manifest_identity.ManifestIdentityDiff.render`)
    so the failure names which nodes diverged rather than only that some did.
    """

    code: ClassVar[str] = "DATA_INTEGRITY_DEPLOYED_MANIFEST_MISMATCH"
    expectation: str | None = (
        "the published DAG's node identities match the local manifest's"
    )


@dataclass(kw_only=True)
class TenantPoolMismatchError(PreconditionError):
    """The suite is not written for the tenant pool this run was placed in.

    Raised from ``setup_method``, before anything touches the tenant. See
    :mod:`application_sdk.testing.e2e.tenant_pool`.
    """

    code: ClassVar[str] = "PRECONDITION_E2E_TENANT_POOL"


@dataclass(kw_only=True)
class AdminRoleNotResolvedError(PreconditionError):
    """The pyatlan role cache could not resolve the ``$admin`` role GUID."""

    code: ClassVar[str] = "PRECONDITION_ADMIN_ROLE_NOT_RESOLVED"
    expected_state: str | None = "role $admin present in role cache"


@dataclass(kw_only=True)
class AmbiguousDAGRunError(InvalidInputError):
    """A suite's ``dag_runs`` declaration cannot resolve to distinct runs.

    Either two runs resolve to the same label without being the same run — the
    label names the AE workflow each run seeds, so a collision would publish one
    run's DAG over the other's — or the suite pins ``ae_workflow_slug`` while
    declaring several runs, which cannot be honoured because a pinned slug is
    submitted against as-is and never seeded over.

    Static, so it is raised from ``setup_method`` rather than discovered as a
    confusing AE run list halfway through a leg.
    """

    code: ClassVar[str] = "INVALID_INPUT_AMBIGUOUS_DAG_RUN"


@dataclass(kw_only=True)
class EmptyRequiredDAGNodesError(InvalidInputError):
    """A run resolved with an empty ``required_dag_nodes``.

    The skip-tolerant DAG gate passes when every required node succeeded and no
    node hard-failed. With nothing required, the first half is vacuously true
    and Pending or Running nodes are tolerated, so a DAG that never started
    grades green. On a suite with ``expect_connection`` False nothing in Atlas
    is checked after that gate, so no other verdict catches it.

    Raised when the run is resolved, so it surfaces at setup rather than as a
    green run that proved nothing.
    """

    code: ClassVar[str] = "INVALID_INPUT_EMPTY_REQUIRED_DAG_NODES"
    field: str | None = "required_dag_nodes"


@dataclass(kw_only=True)
class InvalidLineageEdgeDeclarationError(InvalidInputError):
    """An ``expected_lineage_edges`` entry cannot be graded as written.

    Each key names a source and a target type as ``"Source -> Target"`` and each
    value is a floor of at least one. A key that does not parse, or a floor
    below one, would otherwise be graded against a type pair no process can
    carry — every run would fail, or (for a floor of zero) every run would pass,
    and neither says anything about the connector.

    Raised when the run is resolved, so a typo surfaces at setup rather than as
    a confusing lineage finding after a full DAG run.
    """

    code: ClassVar[str] = "INVALID_INPUT_LINEAGE_EDGE_DECLARATION"
    field: str | None = "expected_lineage_edges"


@dataclass(kw_only=True)
class ProgressWatchdogUnreachableError(InvalidInputError):
    """``dag_progress_stall_seconds`` is pinned at or above the poll ceiling.

    The watchdog fires when ``elapsed - last_progress_elapsed`` reaches the
    window, and ``poll_native_status`` returns as soon as ``elapsed`` reaches
    ``ae_poll_timeout_seconds``. A window that is not strictly smaller than the
    ceiling can therefore only ever close on a run that stalls at t=0 — for
    every real stall the poll loop exits first, so the suite burns its whole
    ceiling and reports the ceiling instead of the stall.

    Raised at ``setup_method`` rather than warned about: the configuration
    silently disables a fail-fast guard, and the only way to notice at runtime
    is to read both numbers and do the subtraction. Leave
    ``dag_progress_stall_seconds`` unset to derive a window from the ceiling, or
    set 0 to disable the watchdog deliberately.
    """

    code: ClassVar[str] = "INVALID_INPUT_PROGRESS_WATCHDOG_UNREACHABLE"
    field: str | None = "dag_progress_stall_seconds"
    constraint: str | None = "must be < ae_poll_timeout_seconds"


@dataclass(kw_only=True)
class AtlasReadIndeterminateError(DependencyUnavailableError):
    """An Atlas read the run is graded on could not be taken at all.

    Not an ``AssertionError``, and that is the whole point of the leaf. Before
    child H a failed Atlas search arrived at the assertion ladder as zeros, so an
    expired token or a 503 was reported as "the connector landed no assets" — a
    confident claim about the thing under test, made by a run that never read
    it. The harness readers answer
    :class:`~application_sdk.testing.harness.outcome.Indeterminate` for that
    case, and this is what
    :meth:`~application_sdk.testing.e2e.base.BaseE2ETest._assert_full_dag_outcome`
    raises when it sees one: pytest reports an *error* rather than a failure, so
    a red leg cannot be read as a connector regression.

    ``DEPENDENCY_UNAVAILABLE`` for the reason
    :class:`~application_sdk.testing.harness._errors.WaitIndeterminateError`
    carries it: the same call is expected to work once Atlas recovers, which is
    the category's own litmus test.

    Attributes:
        checks: Comma-separated names of the expectations that went ungraded.
    """

    code: ClassVar[str] = "DEPENDENCY_UNAVAILABLE_ATLAS_READ_INDETERMINATE"
    component: str | None = "e2e_harness_atlas"
    checks: str | None = None


@dataclass(kw_only=True)
class SeededConnectionNotSearchableError(PreconditionError):
    """A seeded Connection never became searchable within the poll window.

    :meth:`~application_sdk.testing.e2e.base.BaseE2ETest.seed_connection` saved
    the Connection but Atlas never returned it. Running the DAG anyway would
    exercise the entrypoint against a connection the platform cannot see, so
    this fails fast instead — a wedged seed is a harness precondition failure,
    not a connector defect, and conflating the two sends the investigation to
    the wrong team.
    """

    code: ClassVar[str] = "PRECONDITION_SEEDED_CONNECTION_NOT_SEARCHABLE"
    expected_state: str | None = "seeded connection searchable in Atlas"


@dataclass(kw_only=True)
class WorkerNotHealthyError(PreconditionError, AssertionError):
    """The app worker never served a 2xx from ``/server/health``.

    The no-source tier's whole verdict. When a connector has no extraction source
    in CI the full DAG cannot run, so
    :meth:`~application_sdk.testing.e2e.base.BaseE2ETest.assert_worker_up` proves
    the worker deployed instead — and an unhealthy worker must fail RED rather
    than be reported as the skip that a *healthy* one earns.

    ``PreconditionError`` for the reason
    :class:`SeededConnectionNotSearchableError` is one: the budget did not run
    out on work that was progressing, the state that had to exist before any work
    could begin never did. Retrying without changing that state is not expected
    to help.

    **Also an** :class:`AssertionError`, deliberately. That is not a hedge and it
    is not for pytest's benefit — pytest reds on any exception. It is because
    ``assert_worker_up``'s docstring has promised an ``AssertionError`` since the
    method existed, and out-of-repo connector suites are entitled to have written
    ``except AssertionError`` against it. Typing the leaf is worth doing; taking a
    documented ``except`` clause away from every connector in the fleet to do it
    is not, and the two are not in tension — this raise satisfies both.

    Attributes:
        url: The health endpoint that never answered 2xx.
        attempts: How many probes were made.
        elapsed_seconds: Wall-clock time the wait consumed.
        last_error: The last failure seen — an ``HTTP <code>`` or a transport
            error's own message. The single most useful field: a refused
            connection and a 503 point at different halves of a deployment.
    """

    code: ClassVar[str] = "PRECONDITION_WORKER_NOT_HEALTHY"
    expected_state: str | None = "app worker serving 2xx from /server/health"
    url: str | None = None
    attempts: int | None = None
    elapsed_seconds: float | None = None
    last_error: str | None = None


@dataclass(kw_only=True)
class AgentSpecRequiredError(InvalidInputError):
    """Agent mode requires an ``AgentSpec`` but none was provided."""

    code: ClassVar[str] = "INVALID_INPUT_AGENT_SPEC_REQUIRED"
    message: str = "Agent mode requires an AgentSpec"
    field: str | None = "agent_spec"
    constraint: str | None = "required_for_agent_mode"


@dataclass(kw_only=True)
class HarnessMethodNotImplementedError(UnimplementedError):
    """Abstract test harness method was not overridden by a connector subclass."""

    code: ClassVar[str] = "UNIMPLEMENTED_HARNESS_METHOD"
    message: str = "Test harness subclass did not implement required method"
    component: str | None = "e2e_harness"


@dataclass(kw_only=True)
class StoreAssertQueueAmbiguousError(InvalidInputError):
    """The harness cannot tell which task queue the store-assertion node goes on.

    The node must run on the app under test's own queue, so it is served by the
    same pod and store binding the app used. The default reads that queue off
    the seed DAG and gives up when the DAG names zero or several; the suite
    then overrides
    :meth:`~application_sdk.testing.e2e.system_app.SystemAppE2ETest.store_assert_task_queue`.
    """

    code: ClassVar[str] = "INVALID_INPUT_STORE_ASSERT_QUEUE_AMBIGUOUS"
    field: str | None = "store_assert_task_queue"


@dataclass(kw_only=True)
class StoreAssertUnreadableError(DependencyUnavailableError):
    """The store-assertion node's verdict could not be read back from AE.

    Not an ``AssertionError`` for the reason
    :class:`AtlasReadIndeterminateError` is not one: the run never saw a
    verdict, so it cannot make a claim about the app. It is not a pass either.
    """

    code: ClassVar[str] = "DEPENDENCY_UNAVAILABLE_STORE_ASSERT_UNREADABLE"
    component: str | None = "e2e_harness_store_assert"


@dataclass(kw_only=True)
class StoreAssertDisabledError(PreconditionError):
    """The app's deployment on this tenant has store assertions turned off.

    The node ran and read nothing, because ``ATLAN_STORE_ASSERT_ENABLED`` was
    not set on the app's pod. The SDK's e2e install sets it, per tenant,
    through ``deploy.env_overrides``; an app installed any other way does not
    get it. Like :class:`StoreAssertUnreadableError`, this says nothing about
    the app, and it is not a pass.
    """

    code: ClassVar[str] = "PRECONDITION_STORE_ASSERT_DISABLED"
    expected_state: str | None = "ATLAN_STORE_ASSERT_ENABLED=true on the app's pod"


@dataclass(kw_only=True)
class EventTriggerNotInstalledError(PreconditionError):
    """AE has no trigger workflow for the entrypoint an event-started suite names.

    Local Marketplace creates that workflow when it installs an app whose
    manifest declares triggers. Its absence means no event can start a run, so
    this is raised before the event is sent. It says nothing about the app's
    code.
    """

    code: ClassVar[str] = "PRECONDITION_EVENT_TRIGGER_NOT_INSTALLED"
    expected_state: str | None = "the app's trigger workflow exists in AE"
    component: str | None = "e2e_harness_event_started"


@dataclass(kw_only=True)
class EventGatewayRejectedError(DependencyUnavailableError):
    """The tenant's events gateway did not accept an event the suite posted.

    The event never reached its topic, so no run can follow from it. Not a
    verdict on the app.
    """

    code: ClassVar[str] = "DEPENDENCY_UNAVAILABLE_EVENT_GATEWAY_REJECTED"
    component: str | None = "e2e_harness_event_started"
    #: The gateway's HTTP status, or ``None`` when the request never got an answer.
    status_code: int | None = None


@dataclass(kw_only=True)
class EventRunNotStartedError(PreconditionError, AssertionError):
    """An event was sent and AE started no run for it inside the budget.

    Also an ``AssertionError``: when AE answered and listed no run, the trigger
    the contract declares did not fire on a real event, which is the thing an
    event-started suite exists to prove.
    """

    code: ClassVar[str] = "PRECONDITION_EVENT_RUN_NOT_STARTED"
    expected_state: str | None = "AE created a run of the trigger workflow"
    component: str | None = "e2e_harness_event_started"


@dataclass(kw_only=True)
class EventSendFloorUnknownError(PreconditionError):
    """The harness could not read AE's run listing, or its ``Date``, before the send.

    Both are needed to tell the event's run from one that already existed: the
    listed ids, and a time floor on the server's clock rather than the runner's.
    Raised before the event is sent. Not a verdict on the app.
    """

    code: ClassVar[str] = "PRECONDITION_EVENT_SEND_FLOOR_UNKNOWN"
    expected_state: str | None = (
        "AE's run listing answers 2xx with a Date response header"
    )
    component: str | None = "e2e_harness_event_started"


@dataclass(kw_only=True)
class EventStoreExpectationsUnsupportedError(InvalidInputError):
    """An event-started suite declares object-store expectations it cannot grade.

    ``sdk:store-assert`` is a node the harness appends to a DAG it publishes. An
    event-started run executes the tenant's own DAG, so that node never runs.
    Raised before the event is sent, rather than as a missing verdict after the
    run.
    """

    code: ClassVar[str] = "INVALID_INPUT_EVENT_STORE_EXPECTATIONS_UNSUPPORTED"
    field: str | None = "store_expectations"
    constraint: str | None = "empty_for_event_started_suites"


@dataclass(kw_only=True)
class RouteNotReadyError(PreconditionError):
    """A route suite's ``readiness_path`` never answered 2xx.

    Raised by :class:`~application_sdk.testing.e2e.route.RouteE2ETest` before
    its first test, after waiting ``readiness_timeout_seconds``. The app was
    installed and its build verified, but its route did not serve: a pod still
    reconciling, a scale-from-zero that never woke, or an ingress that does not
    route to the app.

    Attributes:
        url: The readiness URL that never answered 2xx.
        attempts: How many requests were made.
        elapsed_seconds: Wall-clock time the wait consumed.
        last_error: The last answer seen, an ``HTTP <code>`` or a transport
            error. A 404 and a refused connection point at different layers.
    """

    code: ClassVar[str] = "PRECONDITION_ROUTE_NOT_READY"
    expected_state: str | None = "app route answering 2xx through the tenant ingress"
    url: str | None = None
    attempts: int | None = None
    elapsed_seconds: float | None = None
    last_error: str | None = None


@dataclass(kw_only=True)
class RouteBuildMismatchError(RouteNotReadyError):
    """The build answering a route suite is not the one CI installed.

    Raised by :class:`~application_sdk.testing.e2e.route.RouteE2ETest` when CI
    named the installed build (``E2E_EXPECTED_BUILD_ID``) and either:

    * no response through the ingress showed that build within
      ``readiness_timeout_seconds`` (``served_build`` is the last other build
      seen, or ``None`` when no response carried the header at all), or
    * a later response carried a different build: another run replaced the
      install while the suite ran.

    A subclass of :class:`RouteNotReadyError` because the outcome is the same:
    the route is not serving the code under test, so the class stops.

    Attributes:
        expected_build: The build CI installed for this leg.
        served_build: The build the last response reported, or ``None`` when no
            response carried ``X-Atlan-Build-Id``.
    """

    code: ClassVar[str] = "PRECONDITION_ROUTE_BUILD_MISMATCH"
    expected_state: str | None = (
        "the build CI installed answering through the tenant ingress"
    )
    expected_build: str | None = None
    served_build: str | None = None


@dataclass(kw_only=True)
class OffTenantRequestError(InvalidInputError):
    """A route suite's authenticated client was asked to call another host.

    Raised by :class:`~application_sdk.testing.e2e.route.RouteE2ETest` before
    the request is sent, so the e2e API key never leaves the tenant. An absolute
    URL (or an absolute ``readiness_path``) on ``self.api`` names a different
    scheme, host or port than ``ATLAN_BASE_URL``; use ``self.anonymous`` or a
    client of the suite's own for anything off the tenant.

    Attributes:
        url: Scheme, host and port the request named (no path, no query).
        tenant_origin: Scheme, host and port of ``ATLAN_BASE_URL``.
    """

    code: ClassVar[str] = "INVALID_INPUT_OFF_TENANT_REQUEST"
    url: str | None = None
    tenant_origin: str | None = None
