"""Application SDK configuration constants.

This module provides **import-time** configuration — values read from environment
variables once at module import, before ``AppConfig`` is constructed. They are used
by code that initialises at import time (observability stack, OTEL exporters,
logging.basicConfig, Dapr component names).

**When to use constants.py vs AppConfig:**

* ``constants.py`` — for values consumed at **module level** (top of file, class
  body, default parameters). These run before ``main()`` or ``run_dev_combined()``
  and cannot wait for ``AppConfig``.
* ``AppConfig`` (in ``main.py``) — for values consumed at **runtime** inside
  functions and methods. ``AppConfig`` is the single authoritative config object
  passed through the call chain.

Both read from the **same environment variables with the same defaults** so they
stay in sync. The env var is the single source of truth — it is set once by
Helm/Docker/.env before the process starts and both readers see the same value.

**Why not move everything to AppConfig?**
The observability layer (``logger_adaptor``, ``traces_adaptor``, ``metrics_adaptor``)
calls ``logging.basicConfig(level=LOG_LEVEL)`` and creates ``MeterProvider`` /
``TracerProvider`` at **module import time** — before ``main()`` parses CLI args and
constructs ``AppConfig``. Moving these to AppConfig would require making the entire
observability stack lazy-initializing (defer setup until first use), which is a large
refactor with the following risks:

- **Lost early logs**: any log emitted before ``configure()`` is called would be
  silently dropped or go to a default handler with wrong level/format. This makes
  startup failures harder to diagnose — exactly when logs matter most.
- **Thread safety**: lazy init requires double-checked locking or ``threading.Once``
  to avoid races when multiple threads (Temporal worker, health server, handler)
  trigger first-use concurrently.
- **Import-order sensitivity**: if any module happens to log during import (common
  for dependency warnings, deprecation notices), the lazy guard must handle the
  "not yet configured" state gracefully without crashing or losing the message.
- **Test isolation**: every test that touches logging/metrics/traces would need to
  reset the lazy singleton, adding fragile teardown logic across ~100 test files.

Until the observability stack is refactored, constants.py provides the import-time
values it needs. The env var is the single source of truth for both readers.

**Adding new config:**
If the consumer runs at import time → add to ``constants.py``.
If the consumer runs at runtime → add to ``AppConfig`` only.
If both → add to both with the same env var and default, and document the link.

Example:
    >>> from application_sdk.constants import APPLICATION_NAME
    >>> print(f"Running application {APPLICATION_NAME}")
"""

import math
import os
from dataclasses import dataclass
from enum import Enum

import httpx
from dotenv import load_dotenv

from application_sdk import _deprecation
from application_sdk._env import (
    LOCAL_DEPLOYMENT_NAME,
    deployment_name,
    env_bool,
    env_choice,
    env_float,
    env_int,
    env_str,
    max_no_progress_seconds,
    warn_rejected,
)

__all__ = [
    "APP_BUILD_ID",
    "APP_DEPLOYMENT_NAME",
    "APP_ID",
    "APP_SDK_VERSION",
    "APP_TENANT_ID",
    "APP_TYPE",
    "APPLICATION_NAME",
    "APPLICATION_VERSION",
    "ARTIFACT_VALIDATION_MAX_ITEMS_PER_AXIS",
    "ARTIFACT_VALIDATION_MODE_ENV",
    "ASSET_VALIDATION_MAX_ITEMS_PER_AXIS",
    "ATLAN_BASE_URL",
    "AUTH_ENABLED",
    "AUTH_URL",
    "AWS_SESSION_NAME",
    "CLEANUP_BASE_PATHS",
    "COLUMN_BATCHES_SUBPATH",
    "COMMIT_SHA",
    "CONTRACT_GENERATED_DIR",
    "CURRENT_STATE_SUBPATH",
    "DAPR_MAX_GRPC_MESSAGE_LENGTH",
    "DEPLOYMENT_ARTIFACT_DUAL_WRITE_ENABLED",
    "DEPLOYMENT_ARTIFACT_DUAL_WRITE_REQUIRED",
    "DEPLOYMENT_NAME",
    "DEPLOYMENT_OBJECT_STORE_NAME",
    "DEPLOYMENT_SECRET_PATH",
    "DEPLOYMENT_SECRET_STORE_NAME",
    "derive_shutdown_budget",
    "DIRTY_RESTART_IDLE_MAX_SECONDS",
    "DOMAIN_NAME",
    "DUCKDB_COMMON_TEMP_FOLDER",
    "DUCKDB_DEFAULT_MEMORY_LIMIT",
    "DUCKDB_MAX_MEMORY_LIMIT_BYTES",
    "DUCKDB_MEMORY_LIMIT_FRACTION",
    "DUCKDB_MEMORY_LIMIT_OVERRIDE",
    "DUCKDB_MIN_MEMORY_LIMIT_BYTES",
    "ENABLE_ATLAN_UPLOAD",
    "ENABLE_LOG_DIAGNOSE",
    "ENABLE_MCP",
    "ENABLE_OBSERVABILITY_STORE_SINK",
    "ENABLE_OTLP_LOGS",
    "ENABLE_OTLP_TRACES",
    "ENABLE_OTLP_WORKFLOW_LOGS",
    "ENABLE_TRACES_CONSOLE",
    "ENABLE_WORKFLOW_REPLAY_LOGS",
    "EVENT_INGRESS_DIRECT_FALLBACK",
    "EVENT_STORE_NAME",
    "FILE_REF_CHUNK_CONCURRENCY",
    "FILE_REF_CHUNK_SIZE_BYTES",
    "FILE_REF_CHUNKED_THRESHOLD_BYTES",
    "INCREMENTAL_DEFAULT_STATE",
    "INCREMENTAL_DIFF_SUBPATH_TEMPLATE",
    "load_shutdown_budget",
    "load_worker_loop_stall_timeout_override",
    "LOCAL_ENVIRONMENT",
    "LOCAL_WORKFLOW_ID",
    "LOG_BATCH_SIZE",
    "LOG_CLOUDFLARE_504_SUMMARY_INTERVAL_SECONDS",
    "LOG_FILE_NAME",
    "LOG_FLUSH_INTERVAL_SECONDS",
    "LOG_LEVEL",
    "LOG_SOURCE_APP_LABEL",
    "MARKER_FILENAME",
    "MARKER_TIMESTAMP_FORMAT",
    "MAX_CONCURRENT_COLUMN_BATCHES",
    "MAX_CONCURRENT_STORAGE_TRANSFERS",
    "MCP_METADATA_KEY",
    "METRICS_BATCH_SIZE",
    "METRICS_FILE_NAME",
    "METRICS_FLUSH_INTERVAL_SECONDS",
    "OBSERVABILITY_DIR",
    "OBSERVABILITY_SHUTDOWN_TIMEOUT_SECONDS",
    "OOM_RESTART_CHECK",
    "OTEL_BATCH_DELAY_MS",
    "OTEL_BATCH_SIZE",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "OTEL_EXPORTER_TIMEOUT_SECONDS",
    "OTEL_QUEUE_SIZE",
    "OTEL_RESOURCE_ATTRIBUTES",
    "OTEL_WF_NODE_NAME",
    "OTEL_WORKFLOW_LOGS_ENDPOINT",
    "PERSISTENT_ARTIFACTS_S3_PREFIX_TEMPLATE",
    "PREFLIGHT_GATE_MODE_ENV",
    "PREFLIGHT_RESULTS_ENDPOINT",
    "PREFLIGHT_RESULTS_TIMEOUT_SECONDS",
    "PROMETHEUS_PUSHGATEWAY_DELETE_ON_SHUTDOWN",
    "PROMETHEUS_PUSHGATEWAY_HTTP_TIMEOUT_SECONDS",
    "PROMETHEUS_PUSHGATEWAY_INTERVAL_SECONDS",
    "PROMETHEUS_PUSHGATEWAY_SHUTDOWN_DELETE_DELAY_SECONDS",
    "PROMETHEUS_PUSHGATEWAY_SWEEP_STALE_ON_START",
    "PROMETHEUS_PUSHGATEWAY_SWEEP_STALENESS_SECONDS",
    "PROMETHEUS_PUSHGATEWAY_URL",
    "PROTECTED_STORAGE_PREFIXES",
    "PUBLISHED_AT",
    "RELEASE_CHANNEL",
    "RELEASE_ID",
    "SECRET_STORE_NAME",
    "SEGMENT_API_URL",
    "SEGMENT_BATCH_SIZE",
    "SEGMENT_BATCH_TIMEOUT_SECONDS",
    "SEGMENT_DEFAULT_USER_ID",
    "SEGMENT_WRITE_KEY",
    "SERVICE_NAME",
    "SERVICE_VERSION",
    "SHUTDOWN_DRAIN_DELAY_SECONDS",
    "SHUTDOWN_GRACE_SECONDS_ENV",
    "ShutdownBudget",
    "SIZING_BATCH_SIZE",
    "SIZING_FILE_NAME",
    "SIZING_FLUSH_INTERVAL_SECONDS",
    "SQL_CLIENT_CONNECT_TIMEOUT_SECONDS",
    "SSL_CERT_DIR",
    "STATE_STORE_NAME",
    "STATE_STORE_PATH_TEMPLATE",
    "STORAGE_LOCK_WAIT_PROGRESS_SECONDS",
    "STORAGE_PROGRESS_LOG_INTERVAL_SECONDS",
    "STORAGE_RESUME_DOWNLOADS",
    "STORAGE_TRANSFER_MEMORY_BUDGET_BYTES",
    "STORAGE_UPLOAD_MAX_CONCURRENCY",
    "STORAGE_UPLOAD_PART_SIZE_BYTES",
    "STORAGE_UPLOAD_PART_SIZE_OVERRIDDEN",
    "STORAGE_VERIFY_TRANSFERS",
    "STORAGE_WRITE_SIDECARS",
    "STORE_ASSERT_ENABLED",
    "TEMPORAL_CORE_METRICS_MAX_BYTES",
    "TEMPORAL_CORE_METRICS_PROXY_TIMEOUT_SECONDS",
    "TEMPORAL_PROMETHEUS_BIND_ADDRESS",
    "TEMPORARY_PATH",
    "TRACES_FILE_NAME",
    "TRACKED_FILE_REFS_KEY",
    "TRANSFORMED_SUBDIR",
    "UPSTREAM_OBJECT_STORE_NAME",
    "USE_SERVER_SIDE_CURSOR",
    "VALIDATE_ARTIFACTS",
    "VALIDATE_ASSETS_ON_UPLOAD",
    "VALIDATE_ASSETS_TIMEOUT_SECONDS",
    "WINDOWS_EXTENDED_PATH_PREFIX",
    "WORKER_EVICTION_MAX_RETRIES",
    "WORKER_LIVENESS_FATAL_RECOVERY_SECONDS",
    "WORKER_LIVENESS_MAX_IDLE_SECONDS",
    "WORKER_LIVENESS_MAX_IMPORT_WAIT_SECONDS",
    "WORKER_LIVENESS_MAX_ZERO_POLLER_READINGS",
    "WORKER_START_EVENT_VERSION",
    "WORKFLOW_AUTH_CLIENT_ID_KEY",
    "WORKFLOW_AUTH_CLIENT_SECRET_KEY",
    "WORKFLOW_OUTPUT_PATH_TEMPLATE",
]


load_dotenv(dotenv_path=".env")


def _user_warning(message: str) -> None:
    """Report a rejected value as a ``UserWarning`` (and log it).

    For the shutdown and loop-stall overrides, whose rejection has always been
    a ``UserWarning``: the value falls back to a derived bound, not a fault.
    """
    warn_rejected(message, UserWarning)


def _silently(message: str) -> None:
    """Drop a rejection that another reader of the same variable reports."""


# Static Constants
LOCAL_ENVIRONMENT = LOCAL_DEPLOYMENT_NAME
LOCAL_WORKFLOW_ID = "local-no-temporal"

# Application Constants
#: Name of the application, used for identification.
#:
#: The ``"default"`` fallback is for *identity* uses that need some segment to
#: exist — object-store prefixes like ``persistent-artifacts/apps/<name>/``,
#: log tagging. It must **never** feed Temporal task-queue derivation: a
#: manufactured name yields ``atlan-default-<deployment>``, which reads as a
#: legitimate queue, is polled by no worker, and hangs the run silently
#: (FND-195 / CONNECT-183). Queue naming goes through
#: :mod:`application_sdk.common.task_queue`, which reports an unset app name as
#: ``None`` instead of inventing one.
APPLICATION_NAME = env_str("ATLAN_APPLICATION_NAME", "default")
#: Name of the deployment, used to distinguish between different deployments of
#: the same application. Same caveat as :data:`APPLICATION_NAME`: the
#: ``LOCAL_ENVIRONMENT`` fallback is an identity default, and the worker treats an
#: unset deployment name as "drop the ``atlan-`` prefix entirely", so queue
#: derivation must read the raw env via :mod:`application_sdk.common.task_queue`.
DEPLOYMENT_NAME = deployment_name()
# REMOVED: APP_HOST, APP_PORT — use AppConfig.handler_host / handler_port
#: Tenant ID for multi-tenant applications
APP_TENANT_ID = env_str("ATLAN_TENANT_ID", "default")
# Domain Name of the tenant
DOMAIN_NAME = env_str("ATLAN_DOMAIN_NAME", "atlan.com")

# App Vitals / Release metadata.
#
# Two sources, baked first: ``app/atlan_build.json`` is written into the image
# by the reusable CI workflow and describes the image itself; the
# ``ATLAN_APPLICATION_VERSION`` / ``ATLAN_RELEASE_ID`` env vars are stamped by
# whoever deploys the image (Local Marketplace into the HelmRelease, the SDR
# orchestrator into the container). A single-app SDR customer sets neither and
# only bumps the tag when upgrading, so the baked file is the one identity that
# survives their upgrades — it wins whenever present.
# Env-var naming aligned with Anuj's LM-integration PR so they merge cleanly.
#
# The file is the *publish* path's half of the build identity FND-1684 already
# established for the e2e path as the ``ATLAN_BUILD_ID`` image ENV. Both answer
# "which build is this pod running?", so they are deliberately one contract with
# one reader (:func:`application_sdk.common.build_identity.build_identity`) rather
# than two: the file carries a ``build_id`` key holding the same immutable image
# tag the ENV carries, and the reader prefers the ENV so an e2e build stamped by
# ``.github/actions/build-app-image`` keeps reporting exactly what it reports
# today. What the file adds is that a *released* image — which that action never
# touches — can now answer the same question.


from application_sdk._build_info import (  # noqa: E402 — public here as before
    load_build_info,
)

_BUILD_INFO = load_build_info()


def _load_application_version(build_info: dict[str, str]) -> str:
    return build_info.get("app_version", "") or os.getenv(
        "ATLAN_APPLICATION_VERSION", ""
    )


def _load_commit_sha(build_info: dict[str, str]) -> str:
    return build_info.get("commit_sha", "") or os.getenv("ATLAN_COMMIT_SHA", "")


#: Version of the app release exactly as Global Marketplace stores it
#: (release tag for semver apps, sha7 for CD apps). Baked value first.
APPLICATION_VERSION = _load_application_version(_BUILD_INFO)
#: Git commit the image was built from. Baked only — no deployer stamps it.
COMMIT_SHA = _load_commit_sha(_BUILD_INFO)
#: Release UUID from Global Marketplace
RELEASE_ID = os.getenv("ATLAN_RELEASE_ID", "")
#: Release channel (all, beta, staging, specific)
RELEASE_CHANNEL = os.getenv("ATLAN_RELEASE_CHANNEL", "")
#: SDK version used to build this app image
APP_SDK_VERSION = os.getenv("ATLAN_SDK_VERSION", "")
#: App type from Global Marketplace (connector, system, etc.)
APP_TYPE = os.getenv("ATLAN_APP_TYPE", "")
#: Global Marketplace's own id for this app — the card's ``installation_id``. One
#: per app and stable across releases and tenants, unlike RELEASE_ID. Empty on a
#: deployment whose chart does not stamp it yet, which every reader must tolerate.
APP_ID = os.getenv("ATLAN_APP_ID", "")
#: Release publication timestamp from Global Marketplace (ISO 8601)
PUBLISHED_AT = os.getenv("ATLAN_PUBLISHED_AT", "")
# Preflight-results store (CONNECT-1142). The system-workflows app holds the only
# writer principal for the tenant's Iceberg namespace, so apps post a row there.
#: Where the gate posts its verdict — the whole URL, path included, and never
#: composed from parts here. The route belongs to the app that serves it, so the
#: SDK holding a base address and appending a path would hardcode another repo's
#: route layout and ship it stale the day that entrypoint's prefix changes.
#:
#: The default is the in-cluster address the platform's own resolution rule
#: produces for that app (``http://{app}.{app}-app.svc.cluster.local:8000``),
#: pinned rather than configured: the app cannot be renamed without moving the
#: Iceberg namespace its table lives in, so the name — and therefore the host —
#: cannot change. Overridable because the SDK also runs off-cluster, where it
#: must be pointable at a stub, or at nothing.
PREFLIGHT_RESULTS_ENDPOINT = env_str(
    "ATLAN_PREFLIGHT_RESULTS_ENDPOINT",
    "http://system-workflows.system-workflows-app.svc.cluster.local:8000"
    "/continuous-preflight/check-results",
)
#: Bound on that POST. Generous: the app opens a Polaris catalog, may create the
#: table and commits a Parquet file. Nothing waits on it.
PREFLIGHT_RESULTS_TIMEOUT_SECONDS = env_float(
    "ATLAN_PREFLIGHT_RESULTS_TIMEOUT_SECONDS", 30.0
)
#: The tenant automation engine's workflow-list route, read by
#: ``other_published_workflows``. The whole URL, path included, for the same
#: reason as ``PREFLIGHT_RESULTS_ENDPOINT``: the route belongs to the automation
#: engine, so the SDK must not compose it from a base address and a path of its
#: own. Overridable so the SDK can point at a stub off-cluster.
AE_WORKFLOWS_ENDPOINT = env_str(
    "ATLAN_AE_WORKFLOWS_ENDPOINT",
    "http://automation-engine.automation-engine-app.svc.cluster.local:8000"
    "/api/v1/workflows",
)
#: Bound on a SQL client's ``load()``: building the connection string (an STS
#: AssumeRole for IAM-role auth) plus the first connect. Also handed to drivers
#: with no connect timeout of their own, so a hung connect frees its thread.
SQL_CLIENT_CONNECT_TIMEOUT_SECONDS = env_float(
    "ATLAN_SQL_CLIENT_CONNECT_TIMEOUT_SECONDS", 60.0
)
# REMOVED: APP_DASHBOARD_HOST, APP_DASHBOARD_PORT, SQL_SERVER_MIN_VERSION,
# SQL_QUERIES_PATH — unused internally, v2-only external consumers.

# Output Path Constants
#: Output path format for workflows.
#:
#: Example: objectstore://bucket/artifacts/apps/{application_name}/workflows/{workflow_id}/{workflow_run_id}
WORKFLOW_OUTPUT_PATH_TEMPLATE = (
    "artifacts/apps/{application_name}/workflows/{workflow_id}/{run_id}"
)


def _run_prefix(app_name: str, workflow_id: str, run_id: str) -> str:
    """SDK-internal: the object-store prefix one workflow run's artifacts live under.

    ``WORKFLOW_OUTPUT_PATH_TEMPLATE`` filled in, e.g.
    ``artifacts/apps/my-app/workflows/wf-123/run-456``. The one place the
    run-prefix layout is composed, so uploads, persisted refs, cleanup and the
    skipped-records merge cannot drift apart. Private: the layout is the SDK's
    to change; apps compose run-scoped paths from ``input.workflow_id``.

    Args:
        app_name: The registered name of the App that owns the run.
        workflow_id: The run's workflow ID.
        run_id: The run's Temporal run ID.
    """
    return WORKFLOW_OUTPUT_PATH_TEMPLATE.format(
        application_name=app_name, workflow_id=workflow_id, run_id=run_id
    )


# Temporary Path (used to store intermediate files)
TEMPORARY_PATH = env_str("ATLAN_TEMPORARY_PATH", "./local/tmp/")

PREFLIGHT_GATE_MODE_ENV = "ATLAN_PREFLIGHT_GATE_MODE"
"""Removed lever, kept one release as an import shim.

The gate posture is read from ``App.preflight_gate_mode`` only. A deployment
that still sets this variable gets a startup warning from the removed-env-var
registry (``application_sdk.common.env_warnings``); nothing reads it."""

# Artifact-validation posture override (deploy-time ops lever). Read at worker
# build; only the literal "hard" enforces, any other set value falls back to
# soft. An empty or unset value is not an override - resolution falls through to
# the declared App.artifact_validation_mode attribute. See
# application_sdk.validation.interceptor.resolve_artifact_enforcement.
#
# Distinct from ATLAN_VALIDATE_ARTIFACTS, and deliberately so: that one is the
# kill switch deciding whether the check runs at all, this one decides whether a
# verdict blocks. Collapsing them would make "stop blocking" and "stop
# reporting" the same lever, and the outcome events are exactly what FND-694's
# graduation review reads.
ARTIFACT_VALIDATION_MODE_ENV = "ATLAN_ARTIFACT_VALIDATION_MODE"

# Directory where contract-toolkit generated files (configmaps, manifest, Python types) live.
# Convention: app/generated/ inside the repo (importable as app.generated).
# In Docker (WORKDIR=/app, app code at /app/app/) this resolves to /app/app/generated.
CONTRACT_GENERATED_DIR = env_str("ATLAN_CONTRACT_GENERATED_DIR", "app/generated")

# Cleanup Paths (custom paths for cleanup operations, supports multiple paths separated by comma)
# If empty, cleanup activities will default to workflow-specific paths at runtime
CLEANUP_BASE_PATHS = [
    path.strip()
    for path in os.getenv("ATLAN_CLEANUP_BASE_PATHS", "").split(",")
    if path.strip()
]

# Key used to store tracked FileReference objects in a run's _app_state slot
# (keyed by (workflow_id, run_id)) on the worker that ran the task
TRACKED_FILE_REFS_KEY = "_tracked_file_refs"

# Object-store prefixes that must never be deleted by cleanup_storage.
# These store cross-run persistent state (connection configs, incremental markers,
# each connection's published current state under argo-artifacts/<qn>/current-state)
# and platform-owned objects an app may read but never owns (the connection cache).
# The root of every SDK ``*_PREFIX_TEMPLATE`` outside the run tree (``artifacts/``)
# must be here; tests/unit/handler/test_object_routes_host.py fails when one is missing.
PROTECTED_STORAGE_PREFIXES = (
    "persistent-artifacts/",
    "connection-cache/",
    "argo-artifacts/",
)

# State Store Constants
#: Path template for state store files.
#:
#: Example: objectstore://bucket/persistent-artifacts/apps/{application_name}/{state_type}/{id}/config.json
STATE_STORE_PATH_TEMPLATE = (
    "persistent-artifacts/apps/{application_name}/{state_type}/{id}/config.json"
)

# Observability Constants
#: Directory for storing observability data
OBSERVABILITY_DIR = "artifacts/apps/{application_name}/{deployment_name}/observability"

# Temporal Prometheus Metrics
#: Bind address for the Temporal Runtime's Rust-core Prometheus endpoint.
#: Defaults to loopback (127.0.0.1) so the endpoint is not externally
#: reachable — combined-mode FastAPI ``/metrics`` proxies it in-process,
#: and the worker's ``TemporalCoreCollector`` scrapes it locally to feed
#: the Pushgateway push.
TEMPORAL_PROMETHEUS_BIND_ADDRESS = env_str(
    "ATLAN_TEMPORAL_PROMETHEUS_BIND_ADDRESS", "127.0.0.1:9464"
)
#: Per-request HTTP timeout for the in-process FastAPI ``/metrics`` proxy
#: that fetches Temporal Rust-core metrics from the loopback endpoint. Too
#: low and a GC pause / CPU throttle silently drops ~460 series per scrape;
#: too high and the outer Prometheus scrape (typical 10s budget) hits its
#: own timeout. Default 5s gives ~2.5× tail-latency headroom while staying
#: well inside vmagent's per-target budget.
TEMPORAL_CORE_METRICS_PROXY_TIMEOUT_SECONDS: float = env_float(
    "ATLAN_TEMPORAL_CORE_METRICS_PROXY_TIMEOUT_SECONDS", 5.0
)
#: Upper bound on the bytes read from the loopback metrics endpoint by every
#: reader of it: the worker's poller-gauge diagnostic, the combined-mode
#: FastAPI ``/metrics`` proxy and the worker's ``TemporalCoreCollector``
#: (Pushgateway). A high-cardinality or misbehaving exporter could otherwise
#: make each reader allocate an unbounded body on every interval, scrape or
#: push. Oversize is treated as unknown — the diagnostic reports ``None``
#: (never zero), the proxy serves ``/metrics`` without core series and counts
#: ``reason="oversize"``, the collector skips the cycle. ~1 MiB is far above a
#: healthy exposition (~460 series) and far below anything that could
#: pressure the process.
TEMPORAL_CORE_METRICS_MAX_BYTES: int = env_int(
    "ATLAN_TEMPORAL_CORE_METRICS_MAX_BYTES", 1024 * 1024
)

# Shutdown budget
#: Delay before initiating worker shutdown after receiving a termination signal.
#: This gives the event loop time to flush in-flight activity completions
#: (e.g. RespondActivityTaskFailed/Completed RPCs) that are already queued
#: but haven't been sent yet. Without this, a SIGTERM that arrives right
#: after an activity fails can preempt the _run_activity coroutine before
#: it reaches complete_activity_task(), leaving the SDK with a phantom
#: "in-use" task slot that blocks shutdown for the entire
#: graceful_shutdown_timeout.
SHUTDOWN_DRAIN_DELAY_SECONDS = env_int("ATLAN_SHUTDOWN_DRAIN_DELAY_SECONDS", 5)

#: Env var naming the pod's ``terminationGracePeriodSeconds``. The Downward API
#: cannot expose that field, so the chart sets this from the same value.
SHUTDOWN_GRACE_SECONDS_ENV = "ATLAN_SHUTDOWN_GRACE_SECONDS"

# Defaults used when no grace is declared — the bounds every deployment ran
# with before the budget existed. They are also the caps on a derived budget.
_DEFAULT_DRAIN_SECONDS = 3600
_DEFAULT_POST_DRAIN_SECONDS = 120
_DEFAULT_PUSHGATEWAY_HTTP_TIMEOUT_SECONDS = 10.0
_DEFAULT_PUSHGATEWAY_SHUTDOWN_DELETE_DELAY_SECONDS = 35.0
# Headroom kept back from the grace for what runs after the Python process
# exits: the entrypoint stops daprd for up to DAPR_STOP_TIMEOUT_SECONDS (30 s).
_SHUTDOWN_HEADROOM_CAP_SECONDS = 30
# The least the drain ever leaves for the steps after it, so the observability
# flush (10 s bound) still has a chance when the drain takes almost the whole
# grace.
_MIN_SHUTDOWN_TAIL_SECONDS = 10
# Read here as well as in ExecutionSettings because the tail after the drain is
# whatever the drain leaves; an explicit drain changes that remainder.
_DRAIN_ENV = "TEMPORAL_GRACEFUL_SHUTDOWN_TIMEOUT"


@dataclass(frozen=True)
class ShutdownBudget:
    """Every shutdown bound, derived from one grace period.

    A graceful stop runs, in order: the drain delay
    (:data:`SHUTDOWN_DRAIN_DELAY_SECONDS`), the Temporal drain
    (``drain_seconds``), then everything after the drain under one deadline
    (``post_drain_seconds``) — the Pushgateway final push, pre-DELETE hold and
    DELETE, closing infrastructure, the observability flush and interpreter exit
    hooks. ``headroom_seconds`` is left for daprd's stop after the process exits.
    ``loop_stall_limit_seconds`` is how long after the signal an event-loop
    stall may still end the process so that daprd keeps that headroom; the
    worker's stall bound must fit inside it.

    The drain comes first. In-flight activities are the only step whose loss is
    not best-effort, and daprd stays up for the whole drain (the entrypoint only
    stops it after Python exits), so activities keep Dapr access to the end.
    The steps after the drain take what is left.
    """

    grace_seconds: int
    drain_seconds: int
    post_drain_seconds: int
    headroom_seconds: int
    pushgateway_http_timeout_seconds: float
    pushgateway_shutdown_delete_delay_seconds: float

    # A property, not a field, so the constructor keeps the six fields callers
    # already pass.
    @property
    def loop_stall_limit_seconds(self) -> int:
        """How long after the signal a stall exit may land and still leave
        daprd its headroom before SIGKILL."""
        return self.grace_seconds - self.headroom_seconds


def derive_shutdown_budget(
    grace_seconds: int,
    drain_delay_seconds: float = SHUTDOWN_DRAIN_DELAY_SECONDS,
    preferred_drain_seconds: int = _DEFAULT_DRAIN_SECONDS,
) -> ShutdownBudget:
    """Split a pod grace period into the bounds each shutdown step gets, drain first.

    The tail after the drain would ideally get a post-drain deadline of a
    quarter of the grace and daprd headroom of a tenth, capped at 120 s and
    30 s. It never takes that from a drain of up to ``preferred_drain_seconds``
    (the explicit or default drain): it then gets only what the grace leaves
    beyond that drain, and never less than 10 s. The drain gets the rest. Inside
    the tail, daprd gets up to a quarter (capped at 30 s) and the post-drain
    deadline the remainder (capped at 120 s). The Pushgateway gets at most half
    of the post-drain deadline: per-call HTTP timeout ≤ 1/8 of it (two calls),
    the pre-DELETE hold the rest of that half.

    So a 12 h grace keeps the 120/10/35 s defaults and drains for ~12 h; a
    3660 s grace keeps the full 3600 s drain and squeezes the 55 s left over; a
    30 s grace drains for 15 s.

    Raises:
        ValueError: The grace is shorter than the drain delay plus a 1 s
            post-drain deadline, so no split can fit inside it.
    """
    grace = max(0, grace_seconds)
    delay = math.ceil(drain_delay_seconds)
    # The drain delay and a 1 s post-drain deadline are fixed costs: below
    # their sum no split fits the grace, and a drain of 0 would still leave
    # SIGKILL landing before the worker reached Temporal's shutdown.
    minimum = delay + 1
    if grace < minimum:
        raise ValueError(
            f"grace of {grace}s cannot fit the {drain_delay_seconds}s drain delay "
            f"and a 1s post-drain deadline; it must be at least {minimum}s"
        )
    ideal_tail = min(_DEFAULT_POST_DRAIN_SECONDS, grace // 4) + min(
        _SHUTDOWN_HEADROOM_CAP_SECONDS, grace // 10
    )
    beyond_preferred_drain = grace - delay - max(0, preferred_drain_seconds)
    tail = min(
        ideal_tail,
        max(min(ideal_tail, _MIN_SHUTDOWN_TAIL_SECONDS), beyond_preferred_drain),
    )
    # Never 0: a non-positive post-drain timeout disables the deadline.
    tail = min(max(1, tail), grace - delay)
    headroom = min(_SHUTDOWN_HEADROOM_CAP_SECONDS, tail // 4)
    post_drain = max(1, min(_DEFAULT_POST_DRAIN_SECONDS, tail - headroom))
    drain = max(0, grace - delay - post_drain - headroom)
    http_timeout = min(_DEFAULT_PUSHGATEWAY_HTTP_TIMEOUT_SECONDS, post_drain / 8)
    delete_delay = max(
        0.0,
        min(
            _DEFAULT_PUSHGATEWAY_SHUTDOWN_DELETE_DELAY_SECONDS,
            post_drain / 2 - 2 * http_timeout,
        ),
    )
    return ShutdownBudget(
        grace_seconds=grace,
        drain_seconds=drain,
        post_drain_seconds=post_drain,
        headroom_seconds=headroom,
        pushgateway_http_timeout_seconds=http_timeout,
        pushgateway_shutdown_delete_delay_seconds=delete_delay,
    )


def _preferred_drain_seconds() -> int:
    """The explicit drain if one is set and parses, else the 3600 s default.

    A value that does not parse falls back to the default here silently;
    ``load_execution_settings`` reads the same variable and reports it.
    """
    return env_int(_DRAIN_ENV, _DEFAULT_DRAIN_SECONDS, report=_silently)


def load_shutdown_budget() -> ShutdownBudget | None:
    """Read ``ATLAN_SHUTDOWN_GRACE_SECONDS`` and derive the budget from it.

    ``None`` when unset or not a positive integer: every bound then keeps its
    fixed default, so a deployment that declares nothing behaves as before.
    Read on each call so settings loaders and tests see the current env.
    """
    grace = env_int(SHUTDOWN_GRACE_SECONDS_ENV, None, report=_user_warning)
    if grace is None or grace <= 0:
        return None
    try:
        return derive_shutdown_budget(
            grace, preferred_drain_seconds=_preferred_drain_seconds()
        )
    except ValueError as exc:
        warn_rejected(
            f"{SHUTDOWN_GRACE_SECONDS_ENV}={grace}: {exc}. Shutdown bounds keep "
            "their fixed defaults; raise the grace or lower "
            "ATLAN_SHUTDOWN_DRAIN_DELAY_SECONDS",
            UserWarning,
        )
        return None


_SHUTDOWN_BUDGET = load_shutdown_budget()

# Prometheus Pushgateway (worker-only deployments)
#: Pushgateway URL workers push to. Empty disables push (combined-mode
#: server+worker deployments leave this unset; ``/metrics`` covers
#: everything via in-process proxy).
PROMETHEUS_PUSHGATEWAY_URL = os.getenv("ATLAN_PROMETHEUS_PUSHGATEWAY_URL", "")
#: Periodic push interval (seconds). A final push always happens on shutdown.
PROMETHEUS_PUSHGATEWAY_INTERVAL_SECONDS = env_float(
    "ATLAN_PROMETHEUS_PUSHGATEWAY_INTERVAL_SECONDS", 30.0
)
#: When True (default), call ``delete_from_gateway`` on graceful worker
#: shutdown so stopped pods don't leave sticky data in the Pushgateway.
#: Pushgateway has no built-in TTL, so without this every pod ever scraped
#: leaks its series until manually deleted. Opt out only if you specifically
#: need the last interval of metrics to persist after a graceful exit.
PROMETHEUS_PUSHGATEWAY_DELETE_ON_SHUTDOWN = env_bool(
    "ATLAN_PROMETHEUS_PUSHGATEWAY_DELETE_ON_SHUTDOWN", True
)
#: When True (default), sweep stale ``{job=mine, instance=other}`` groups on
#: worker startup before the first push. Covers OOM / eviction / SIGKILL
#: leaks that DELETE_ON_SHUTDOWN can't catch — the next worker tidies up
#: after its predecessor. Strictly job-scoped (never touches other apps'
#: groups) and threshold-gated (never reaps live siblings).
PROMETHEUS_PUSHGATEWAY_SWEEP_STALE_ON_START = env_bool(
    "ATLAN_PROMETHEUS_PUSHGATEWAY_SWEEP_STALE_ON_START", True
)
#: Staleness threshold for the startup sweep. Groups whose last push is more
#: recent than this are left alone — protects live siblings during Temporal
#: Worker Deployments overlap (old pod draining + new pod ramping). Default
#: 300s = 10× the default push interval, comfortably above any normal blip.
PROMETHEUS_PUSHGATEWAY_SWEEP_STALENESS_SECONDS = env_float(
    "ATLAN_PROMETHEUS_PUSHGATEWAY_SWEEP_STALENESS_SECONDS", 300.0
)
#: Per-request HTTP timeout for every Pushgateway call (push, DELETE,
#: sweep GET, sweep per-group DELETE). The prometheus_client default of 30s
#: is too generous: the final push and DELETE_ON_SHUTDOWN run back to back
#: under the post-drain deadline, which they share with the rest of shutdown.
#: Default 10s; when ``ATLAN_SHUTDOWN_GRACE_SECONDS`` is set and this is not,
#: derived from the grace (see :class:`ShutdownBudget`).
PROMETHEUS_PUSHGATEWAY_HTTP_TIMEOUT_SECONDS = env_float(
    "ATLAN_PROMETHEUS_PUSHGATEWAY_HTTP_TIMEOUT_SECONDS",
    _SHUTDOWN_BUDGET.pushgateway_http_timeout_seconds
    if _SHUTDOWN_BUDGET is not None
    else _DEFAULT_PUSHGATEWAY_HTTP_TIMEOUT_SECONDS,
)
#: Sleep interval between the final push and the DELETE_ON_SHUTDOWN call
#: so Prometheus has at least one scrape opportunity to read the final
#: batch before we wipe the group. Without this delay, the DELETE happens
#: milliseconds after the push and the last push window of metrics — in
#: particular, the activity-failure increments that often trigger the
#: scale-down — never reaches Prometheus. Default 35s = one full 30s
#: scrape interval (the cluster default for the Pushgateway scrape, see
#: vmagent's rendered config) plus a 5s jitter buffer. It runs under the
#: post-drain deadline, so when ``ATLAN_SHUTDOWN_GRACE_SECONDS`` is set and
#: this is not, it is derived from the grace and shrinks with a short one
#: (see :class:`ShutdownBudget`). Set to 0 to disable.
PROMETHEUS_PUSHGATEWAY_SHUTDOWN_DELETE_DELAY_SECONDS = env_float(
    "ATLAN_PROMETHEUS_PUSHGATEWAY_SHUTDOWN_DELETE_DELAY_SECONDS",
    _SHUTDOWN_BUDGET.pushgateway_shutdown_delete_delay_seconds
    if _SHUTDOWN_BUDGET is not None
    else _DEFAULT_PUSHGATEWAY_SHUTDOWN_DELETE_DELAY_SECONDS,
)

# REMOVED: ENABLE_TEMPORAL_ACTIVITY_FAILURE_LOGGING, WORKFLOW_UI_HOST,
# WORKFLOW_UI_PORT, WORKFLOW_MAX_TIMEOUT_HOURS, WORKFLOW_HOST, WORKFLOW_PORT,
# WORKFLOW_NAMESPACE — unused or moved to AppConfig.
# REMOVED: MAX_CONCURRENT_ACTIVITIES — unused, see ExecutionSettings.max_concurrent_activities

#: Maximum concurrent object-store transfers (uploads / downloads)
MAX_CONCURRENT_STORAGE_TRANSFERS = env_int(
    "ATLAN_MAX_CONCURRENT_STORAGE_TRANSFERS", 4, minimum=1
)

# FileReference chunked-download configuration
#: File size threshold above which downloads use parallel range GETs (default 32 MiB)
FILE_REF_CHUNKED_THRESHOLD_BYTES = env_int(
    "ATLAN_FILE_REF_CHUNKED_THRESHOLD_BYTES", 32 * 1024 * 1024
)
#: Size of each range-GET chunk in a chunked download (default 16 MiB)
FILE_REF_CHUNK_SIZE_BYTES = env_int(
    "ATLAN_FILE_REF_CHUNK_SIZE_BYTES", 16 * 1024 * 1024, minimum=1
)
#: Maximum concurrent range-GET chunks per file (default 4)
FILE_REF_CHUNK_CONCURRENCY = env_int("ATLAN_FILE_REF_CHUNK_CONCURRENCY", 4, minimum=1)

#: Interval (seconds) between in-progress heartbeat logs during a long upload or
#: download. A GB-class transfer at slow egress can run for minutes; without a
#: heartbeat the only signals are start + finish, so a hung transfer is
#: indistinguishable from a slow one. 0 disables heartbeats. (BLDX-1513)
STORAGE_PROGRESS_LOG_INTERVAL_SECONDS = env_float(
    "ATLAN_STORAGE_PROGRESS_LOG_INTERVAL_SECONDS", 30.0
)


#: Interval (seconds) between progress marks while an activity waits on a
#: per-destination storage lock (materialise dedupe, chunked-transfer
#: exclusion). Must stay under the stall watchdog's no-progress budget, or a
#: waiter queued behind another activity's multi-GB download is killed as
#: stalled — so the value is capped at a quarter of the budget the operator
#: configured via ``ATLAN_MAX_NO_PROGRESS_SECONDS`` (a per-``@task``
#: ``max_no_progress_seconds`` below that cap is the operator's explicit
#: exception and is not defended here). Floored at 1s so a zero cannot turn
#: the wait into a busy spin. (CONNECT-1126)
def _load_storage_lock_wait_progress_seconds() -> float:
    return max(
        1.0,
        min(
            env_float("ATLAN_STORAGE_LOCK_WAIT_PROGRESS_SECONDS", 30.0),
            max_no_progress_seconds() / 4.0,
        ),
    )


STORAGE_LOCK_WAIT_PROGRESS_SECONDS = _load_storage_lock_wait_progress_seconds()

#: Multipart part size for uploads (default 8 MiB). Raise this per deployment
#: when the destination makes *part count* expensive rather than part size.
#: An S3 proxy fronting GCS is the motivating case (DISTR-899): GCS has no
#: multipart upload on the JSON API its client libraries speak, so the proxy
#: emulates one with ``compose``, which accepts at most 32 sources. Completing
#: an upload therefore costs one sequential round trip per part, inside a
#: single HTTP request that sends no response bytes while it runs. A 4.77 GiB
#: object at 8 MiB parts is 611 parts and 65-98s of silence — long enough for
#: a 60s gateway idle timeout to cut the connection, after which the client
#: retries and the second completion races the first.
#: Larger parts shorten that window roughly linearly: the same object at
#: 32 MiB is 153 parts and ~19s. Note this is *not* free — see
#: ``STORAGE_UPLOAD_MAX_CONCURRENCY``, since peak memory is the product of the
#: two, not this value alone.
STORAGE_UPLOAD_PART_SIZE_BYTES = env_int(
    "ATLAN_STORAGE_UPLOAD_PART_SIZE_BYTES", 8 * 1024 * 1024
)

#: True when a deployment has explicitly set the part size, in which case it
#: overrides any ``chunk_size`` passed by calling code. The size that keeps a
#: completion inside the destination's idle timeout depends on where the
#: deployment writes, which the operator knows and an app — which cannot know
#: the tenant it will land on — does not. Presence is what matters here, not
#: value: a deployment that sets the default explicitly still means it.
STORAGE_UPLOAD_PART_SIZE_OVERRIDDEN = (
    "ATLAN_STORAGE_UPLOAD_PART_SIZE_BYTES" in os.environ
)

#: Number of parts uploaded concurrently (default 12, obstore's own default).
#: Peak upload memory is roughly ``STORAGE_UPLOAD_PART_SIZE_BYTES`` times this,
#: so a deployment that raises the part size to 64 MiB and leaves this at 12
#: budgets ~768 MiB of buffer. Lower it alongside a larger part size to hold
#: peak memory steady.
STORAGE_UPLOAD_MAX_CONCURRENCY = env_int("ATLAN_STORAGE_UPLOAD_MAX_CONCURRENCY", 12)

#: Bytes of transfer buffers the SDK's file transfers in the process may hold
#: at once: the range GETs, streaming downloads and multipart uploads behind
#: ``download_file`` / ``upload_file`` / the prefix operations / FileReference
#: hand-offs all reserve from it (FND-4082). Whole-object byte reads and
#: writes — ``CloudStore`` among them — do not. The per-call concurrency limits above multiply
#: with each other; this is the one bound on their product. ``0`` (default)
#: takes a quarter of the container memory limit, never under 128 MiB, and
#: 1 GiB when no limit is known.
STORAGE_TRANSFER_MEMORY_BUDGET_BYTES = env_int(
    "ATLAN_STORAGE_TRANSFER_MEMORY_BUDGET_BYTES", 0
)

#: Kill-switch for resumable chunked downloads (BLDX-1523). When enabled
#: (default), an interrupted chunked download leaves its partial file plus a
#: ``.transfer-state`` sidecar on disk, and a retry fetches only the missing
#: ranges — valid only while the remote object's etag is unchanged. Set to
#: "false" to restore delete-partial-on-failure behaviour fleet-wide.
STORAGE_RESUME_DOWNLOADS = env_bool("ATLAN_STORAGE_RESUME_DOWNLOADS", True)

#: Kill-switch for transfer integrity validation (FND-306). When enabled
#: (default), every upload and download performed by the SDK transfer
#: primitives validates the bytes it moved:
#:
#: * upload — the local file did not shrink while it was being read, and the
#:   object the store reports afterwards is the size we sent;
#: * download — the bytes written to disk match the size the store declared,
#:   and (when a ``{key}.sha256`` sidecar exists) hash to the digest the
#:   producer recorded.
#:
#: Set to "false" to skip the checks fleet-wide — the escape hatch for a
#: backend whose HEAD-after-write is not read-your-writes consistent.
STORAGE_VERIFY_TRANSFERS = env_bool("ATLAN_STORAGE_VERIFY_TRANSFERS", True)

#: Kill-switch for ``{key}.sha256`` sidecar emission (FND-306). When enabled
#: (default), :func:`~application_sdk.storage.ops.upload_file` writes a digest
#: sidecar next to every object it uploads with ``compute_hash=True``, which is
#: what lets a *downstream* app detect an artifact its producer truncated. Set
#: to "false" for a deployment whose object-store consumers cannot tolerate the
#: extra keys (e.g. a reader that globs a prefix without filtering sidecars).
#: Sidecar *verification* is independent: a download still verifies whatever
#: sidecars it finds.
#: The API host's file upload route honours the same variable: it cannot import
#: this module, so it reads it through ``_env`` by the name
#: ``application_sdk._storage_classify.WRITE_SIDECARS_ENV`` holds.
STORAGE_WRITE_SIDECARS = env_bool("ATLAN_STORAGE_WRITE_SIDECARS", True)


#: Opt-in for the e2e ``sdk:store-assert`` node (FND-3571). The workflow is
#: registered on every worker so worker start-up is identical everywhere; with
#: this unset the node reads nothing and reports itself disabled. Only e2e
#: installs set it, per tenant, through ``deploy.env_overrides``.
def _load_store_assert_enabled() -> bool:
    return env_bool("ATLAN_STORE_ASSERT_ENABLED")


STORE_ASSERT_ENABLED = _load_store_assert_enabled()

#: Build ID for worker versioning (injected by TWD controller via Kubernetes Downward API).
#: When set, workers identify themselves with this build ID so the Temporal server can
#: route tasks to the correct version during versioned deployments.
APP_BUILD_ID = os.getenv("ATLAN_APP_BUILD_ID") or os.getenv("TEMPORAL_BUILD_ID", "")

#: Worker Deployment name (injected by TWD controller).
#: Format: "<namespace>/<twd-name>". When set together with APP_BUILD_ID,
#: workers register as a Worker Deployment version instead of using legacy Build ID versioning.
APP_DEPLOYMENT_NAME = os.getenv("ATLAN_APP_DEPLOYMENT_NAME") or os.getenv(
    "TEMPORAL_DEPLOYMENT_NAME", ""
)


#: Name of the deployment secrets in the secret store
DEPLOYMENT_SECRET_PATH = env_str(
    "ATLAN_DEPLOYMENT_SECRET_PATH", "ATLAN_DEPLOYMENT_SECRETS"
)


def _read_auth_enabled() -> bool:
    """Whether ``ATLAN_AUTH_ENABLED`` switches auth on: the one reader of it.

    Both :data:`AUTH_ENABLED` (event auth) and ``AppConfig.auth_enabled``
    (Temporal client auth) come from here, so one value can never switch one on
    and leave the other off.
    """
    return env_bool("ATLAN_AUTH_ENABLED")


#: Used by events interceptor at import time (before AppConfig exists).
#: AppConfig.auth_enabled is the runtime equivalent — this constant remains
#: because the interceptor reads it at module level. Both read through
#: :func:`_read_auth_enabled`.
AUTH_ENABLED = _read_auth_enabled()
#: OAuth2 authentication URL for workflow services
AUTH_URL = os.getenv("ATLAN_AUTH_URL")
# REMOVED: WORKFLOW_TLS_ENABLED — v2-only consumers, v3 is a breaking release.

# Deployment Secret Store Key Names
#: Key name for OAuth2 client ID in deployment secrets (can be overridden via ATLAN_AUTH_CLIENT_ID_KEY)
WORKFLOW_AUTH_CLIENT_ID_KEY = env_str(
    "ATLAN_AUTH_CLIENT_ID_KEY", "ATLAN_AUTH_CLIENT_ID"
)
#: Key name for OAuth2 client secret in deployment secrets (can be overridden via ATLAN_AUTH_CLIENT_SECRET_KEY)
WORKFLOW_AUTH_CLIENT_SECRET_KEY = env_str(
    "ATLAN_AUTH_CLIENT_SECRET_KEY", "ATLAN_AUTH_CLIENT_SECRET"
)

# REMOVED: HEARTBEAT_TIMEOUT, START_TO_CLOSE_TIMEOUT, GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS
# The env-var fallbacks for heartbeat and start-to-close timeouts are now read in
# application_sdk/app/task.py (_DEFAULT_HEARTBEAT_TIMEOUT_SECONDS,
# _DEFAULT_TIMEOUT_SECONDS) and used as the defaults for TaskMetadata fields and
# the @task decorator. Per-task overrides still take precedence.
#   ATLAN_HEARTBEAT_TIMEOUT_SECONDS → default heartbeat_timeout_seconds for @task
#   ATLAN_START_TO_CLOSE_TIMEOUT_SECONDS → default timeout_seconds for @task
#   ATLAN_SCHEDULE_TO_CLOSE_TIMEOUT_SECONDS → default schedule_to_close_seconds for
#     @task: the ceiling on a task's total time across every retry. Unset leaves
#     the retry product unbounded (ADR-0018 → Bounding total time).
# The stall watchdog's two fleet-wide settings are read in
# application_sdk/execution/progress.py, because the activity worker running the
# watchdog is the side that has to resolve them:
#   ATLAN_PROGRESS_WATCHDOG → PROGRESS_WATCHDOG_MODE (off/warn/enforce, default warn;
#     'off' is the kill-switch and beats a per-task declaration)
#   ATLAN_MAX_NO_PROGRESS_SECONDS → MAX_NO_PROGRESS_SECONDS (default 900)
# The run-length SLA that alerts on an over-long run — the duration signal that
# replaces the duration kill — is read in application_sdk/execution/run_length.py:
#   ATLAN_RUN_LENGTH_SLA_SECONDS → RUN_LENGTH_SLA_SECONDS (default 86400, 0 disables)
# ExecutionSettings owns the graceful shutdown timeout:
#   - ExecutionSettings.graceful_shutdown_timeout_seconds (TEMPORAL_GRACEFUL_SHUTDOWN_TIMEOUT)
#     — derived from ATLAN_SHUTDOWN_GRACE_SECONDS when that is set; see
#     ShutdownBudget above.


#: Maximum re-dispatches per activity caused by worker pod eviction (SIGTERM
#: during activity execution: KEDA scale-down, VPA eviction, spot reclaim,
#: node drain, rolling deploy). These re-dispatches do not consume the
#: activity's Temporal RetryPolicy ``max_attempts`` budget, so this cap bounds
#: the worst case (e.g. a flaky liveness probe masquerading as eviction).
#: Validated to a non-negative integer; malformed values fall back to 3.
def _load_worker_eviction_max_retries() -> int:
    return max(0, env_int("ATLAN_WORKER_EVICTION_MAX_RETRIES", 3))


WORKER_EVICTION_MAX_RETRIES = _load_worker_eviction_max_retries()


#: Optional liveness window (seconds) for the worker ``/live`` probe. When set
#: to a positive value, ``check_live()`` reports unhealthy if no worker activity
#: (activity execution or heartbeat) has been recorded within this window, so a
#: k8s livenessProbe recycles a pod whose poll loop has silently stalled.
#:
#: Default ``0`` (disabled): the probe then fails only when the worker run loop
#: has terminated unexpectedly — a signal that never false-positives. Enable the
#: window ONLY for continuously-busy queues: on a legitimately idle queue no
#: activity is recorded and a positive window would kill a healthy worker.
#: Malformed or non-finite values (e.g. ``"abc"``, ``"inf"``, ``"nan"``) fall
#: back to 0.
def _load_non_negative_finite_float(name: str, default: float) -> float:
    """Read a non-negative, finite float env var, falling back to ``default``.

    Malformed and non-finite values warn and fall back to ``default``; negative
    values clamp to ``0``. Non-finite values are rejected because an ``inf``
    bound is set but can never trip (``x > inf`` is always False), and ``nan``
    comparisons are always False too — both are silently useless.
    """
    return max(0.0, env_float(name, default))


def _load_worker_liveness_max_idle_seconds() -> float:
    return _load_non_negative_finite_float(
        "ATLAN_WORKER_LIVENESS_MAX_IDLE_SECONDS", 0.0
    )


WORKER_LIVENESS_MAX_IDLE_SECONDS = _load_worker_liveness_max_idle_seconds()


#: Explicit event-loop stall bound for a shutting-down worker, replacing the
#: one derived from its tasks' heartbeat timeouts and the shutdown budget (see
#: ``_loop_stall_bound`` in ``_shutdown_policy.py``). ``0`` turns the stall watchdog off,
#: which is what a local debugging session wants: a breakpoint during shutdown
#: would otherwise end the process. Unset, malformed, negative or non-finite
#: values mean no override.
def load_worker_loop_stall_timeout_override() -> float | None:
    return env_float(
        "ATLAN_WORKER_LOOP_STALL_TIMEOUT_SECONDS",
        None,
        minimum=0.0,
        report=_user_warning,
    )


#: Consecutive definitive zero-poller readings after which the worker ``/live``
#: probe fails (FND-4641). sdk-core's ``temporal_num_pollers`` gauge reads zero
#: only when no poll loop is running; a legitimately idle worker still reads
#: its configured poller count, so unlike the idle window this does not
#: false-positive on a quiet queue. ``unknown`` readings (gauge unreadable)
#: never count. Readings come from the poll-state observer, so the wall-clock
#: time to trip is this count times ``ATLAN_WORKER_POLL_DIAGNOSTIC_INTERVAL_SECONDS``
#: (default 5 x 60s, about 5 minutes). ``0`` disables this check.
def _load_worker_liveness_max_zero_poller_readings() -> int:
    # A reading count is a whole number. Parse it as one: a float parse would
    # let ``0.5`` truncate to ``0`` and silently disable this default-on check,
    # so any non-integer warns and keeps the default instead.
    return max(0, env_int("ATLAN_WORKER_LIVENESS_MAX_ZERO_POLLER_READINGS", 5))


WORKER_LIVENESS_MAX_ZERO_POLLER_READINGS = (
    _load_worker_liveness_max_zero_poller_readings()
)

#: Seconds the worker ``/live`` probe tolerates a fatal poll error with no sign
#: of recovery before it fails (FND-4641). Recovery means a later ``polling``
#: reading of sdk-core's poller gauge, which the in-process restart supervisor
#: produces once it rebuilds a worker that polls again. When the gauge cannot be
#: read (exporter or observer disabled) no recovery can be seen, so a fatal
#: always fails ``/live`` after this bound and the pod restarts. ``0`` disables
#: this check.
WORKER_LIVENESS_FATAL_RECOVERY_SECONDS = _load_non_negative_finite_float(
    "ATLAN_WORKER_LIVENESS_FATAL_RECOVERY_SECONDS", 600.0
)

#: Seconds one thread may wait on the same module import lock before the worker
#: ``/live`` probe fails (FND-5531). Temporal's deadlock interrupt (TMPRL1101)
#: can land inside ``importlib`` and leave a module's import lock unable to wake
#: its next waiter, which then waits forever while holding the lock of the
#: module it was importing. Every later import of that module hangs, while the
#: poll loop keeps polling. A healthy import never waits this long. ``0``
#: disables this check.
WORKER_LIVENESS_MAX_IMPORT_WAIT_SECONDS = _load_non_negative_finite_float(
    "ATLAN_WORKER_LIVENESS_MAX_IMPORT_WAIT_SECONDS", 300.0
)


#: How long a worker whose pod already restarted waits before it starts polling.
#: The mechanism is in ``application_sdk.common.restart_marker``.
#:
#: This sizes the wait, it does not enable it: the marker's volume does that, so
#: with no volume mounted the value is never read. ``0`` is the kill switch for a
#: deployment that mounts the volume and wants the old behaviour.
#:
#: Sized to the eviction it is waiting on: the pod lane evicts at settleDelay
#: (90s) and the replacement is admitted a few seconds later, so 150s covers
#: that with margin and little more. Under-waiting is worse than not waiting,
#: because the worker resumes on the limit that already failed moments before it
#: would have been rescued; over-waiting only costs wall-clock on a pod that was
#: going to be replaced anyway. An unparsable value (an unset Helm value renders
#: as "") falls back rather than failing every worker.
def _load_dirty_restart_max_wait_seconds() -> int:
    return max(0, env_int("ATLAN_DIRTY_RESTART_IDLE_MAX_SECONDS", 150))


DIRTY_RESTART_IDLE_MAX_SECONDS = _load_dirty_restart_max_wait_seconds()


#: Whether a restarted worker asks what the restart earns before it polls again.
#:
#: ``api`` sends one GET to ``ATLAN_RESTART_ADVICE_URL`` naming this pod. The
#: activity rerouter answers it: ``wait: true`` means an eviction is scheduled
#: for this pod, so the worker holds off polling until it is replaced. ``none``,
#: the default, never asks and resumes immediately.
#:
#: Nothing here talks to the apiserver, so neither setting needs anything
#: granted to the worker. Every way of not getting a clear yes resumes polling
#: too: no URL, no pod identity, a timeout, a refusal, or a body that will not
#: parse - none of those establish that a replacement is coming, and holding a
#: worker back is only worth its retry budget while one is.
def _load_oom_restart_check() -> str:
    return env_choice("ATLAN_OOM_RESTART_CHECK", ("api", "none"), default="none")


OOM_RESTART_CHECK = _load_oom_restart_check()


# SQL Client Constants
#: Whether to use server-side cursors for SQL operations.
#: Enabled by default; set ATLAN_SQL_USE_SERVER_SIDE_CURSOR to a false word
#: (e.g. "false") to opt out.
def _load_use_server_side_cursor() -> bool:
    # An explicitly empty value is the one exception to "empty is the default":
    # it disabled server-side cursors before this flag had a working opt-out,
    # so deployments that set it to "" to opt out must stay opted out.
    if os.environ.get("ATLAN_SQL_USE_SERVER_SIDE_CURSOR") == "":
        return False
    return env_bool("ATLAN_SQL_USE_SERVER_SIDE_CURSOR", True)


USE_SERVER_SIDE_CURSOR = _load_use_server_side_cursor()

# DAPR Constants
#: Name of the state store component in DAPR
STATE_STORE_NAME = env_str("STATE_STORE_NAME", "statestore")
#: Name of the secret store component in DAPR
SECRET_STORE_NAME = env_str("SECRET_STORE_NAME", "secretstore")
#: Name of the deployment object store component in DAPR
DEPLOYMENT_OBJECT_STORE_NAME = env_str("DEPLOYMENT_OBJECT_STORE_NAME", "objectstore")
#: Name of the upstream object store component in DAPR.
#: Three wirings reach this value:
#:
#: * **SDR** — a distinct component (default ``atlan-objectstore``) pointing at
#:   Atlan's bucket; ``upstream_storage`` is a second store and ``App.upload``
#:   hands artifacts off to it.
#: * **In-cluster** — the deployment charts set this *and*
#:   ``DEPLOYMENT_OBJECT_STORE_NAME`` to the app's single object-store
#:   component.  Same name means one store: startup *aliases* ``upstream_storage``
#:   to the deployment store rather than building a second store object over the
#:   same bucket.
#: * **Absent** — local dev / CI ship only the deployment binding; the optional
#:   factory returns ``None`` and routing falls back to ``storage``.
#:
#: Comparing this name with ``DEPLOYMENT_OBJECT_STORE_NAME`` is startup's private
#: decision about *what to build* — see ``_create_infrastructure``.  Code asking
#: "is this deployment one store or two?" reads ``context.single_store``, which
#: compares the handles that were actually built.
UPSTREAM_OBJECT_STORE_NAME = env_str("UPSTREAM_OBJECT_STORE_NAME", "atlan-objectstore")
#: Name of the pubsub component in DAPR
EVENT_STORE_NAME = env_str("EVENT_STORE_NAME", "eventstore")
#: Version of worker start events used in the application
WORKER_START_EVENT_VERSION = "v1"

# HTTP Connection Pool Configuration (BLDX-1153).
# Prevents CLOSE_WAIT zombie socket accumulation and infinite blocking.
# keepalive_expiry=30s < nginx keepalive_timeout=75s → client retires idle
# connections before nginx sends FIN that httpcore can't detect.
# pool timeout=30s → threads raise PoolTimeout instead of blocking forever.
_HTTP_POOL_LIMITS = httpx.Limits(
    max_connections=50,
    max_keepalive_connections=10,
    keepalive_expiry=30.0,
)
_HTTP_POOL_TIMEOUT_SECONDS = 30.0
# BaseClient's default transport retries a failed connection setup this many
# times (httpcore backoff: 0s, 0.5s, 1s) before the request fails.
_HTTP_CONNECT_RETRIES = 3

#: Whether to enable Atlan storage upload
ENABLE_ATLAN_UPLOAD = env_bool("ENABLE_ATLAN_UPLOAD")

#: When the Dapr ``eventstore`` output binding fails, publish lifecycle events
#: (``worker_start``, ``token_refresh``, workflow/activity start/end) to Event
#: Ingress directly over HTTPS from this process instead of giving up. On by
#: default. The Dapr sidecar is the only process in an SDR pod whose outbound
#: TLS handshake is made by a Go client; a customer middlebox that rejects that
#: handshake (seen in production with a Go 1.27-built daprd behind a Palo Alto
#: firewall) otherwise leaves the agent permanently unregistered while every
#: other client in the same pod reaches Atlan fine. The fallback reuses the
#: same payload, the same bearer token and the URL of the ``bindings.http``
#: component daprd loaded (no guessing), fires only for errors that prove the
#: event got no response (so nothing is double-delivered), backs off for 60 s
#: after a failed attempt, and logs loudly that it is in effect. Set to
#: ``false`` to disable.
EVENT_INGRESS_DIRECT_FALLBACK = env_bool("ATLAN_EVENT_INGRESS_DIRECT_FALLBACK", True)

# Dual-write — BLDX-1464: when both stores are configured (SDR), App.upload writes
# to the deployment (customer) store first, then to upstream (Atlan), at the same
# run-scoped key.  See ADR-0014 §"App.upload() — dual-write when both stores are
# configured (BLDX-1464)" for the full rationale.
#
# ATLAN_DEPLOYMENT_ARTIFACT_DUAL_WRITE accepts three values:
#   disabled    — upstream only; pre-BLDX-1464 behaviour.
#   best_effort — dual-write; deployment failure logs WARNING and run succeeds.
#   required    — dual-write; deployment failure logs ERROR, upstream still runs,
#                 then the run fails (customer copy missing is surfaced).
_DEPLOYMENT_ARTIFACT_DUAL_WRITE: str = env_choice(
    "ATLAN_DEPLOYMENT_ARTIFACT_DUAL_WRITE",
    ("disabled", "best_effort", "required"),
    default="best_effort",
)
#: True when dual-write is active (best_effort or required).
DEPLOYMENT_ARTIFACT_DUAL_WRITE_ENABLED: bool = (
    _DEPLOYMENT_ARTIFACT_DUAL_WRITE != "disabled"
)
#: True only when dual-write is required (a failed deployment write fails the run).
DEPLOYMENT_ARTIFACT_DUAL_WRITE_REQUIRED: bool = (
    _DEPLOYMENT_ARTIFACT_DUAL_WRITE == "required"
)
if DEPLOYMENT_ARTIFACT_DUAL_WRITE_ENABLED:
    import logging as _logging  # stdlib: constants.py cannot import from observability

    _logging.getLogger(__name__).info(
        "BLDX-1464 dual-write active (ATLAN_DEPLOYMENT_ARTIFACT_DUAL_WRITE=%s): "
        "App.upload writes to both deployment and upstream stores per run.",
        _DEPLOYMENT_ARTIFACT_DUAL_WRITE,
    )
#: BLDX-1555 defense-in-depth: when True, ``App.upload()`` validates transformed
#: asset NDJSON against the pyatlan_v9 ``.validate()`` backbone before handing it
#: across the SDR→Atlan boundary. Warn-only — invalid/orphaned assets are logged,
#: never block the upload.
#:
#: Defaulted ON (CNCT-85). The scan runs the pyatlan/msgspec decode in an isolated
#: child process (``run_best_effort`` over ``run_fault_isolated``), so a native
#: fault in any C extension on that path is contained to the child and surfaces
#: as a swallowed best-effort skip, never killing the worker. The fault that
#: motivated it (msgspec 0.20.0's concurrent-decode segfault) is fixed in the
#: locked msgspec 0.21.1; isolation stays because it contains the whole class,
#: not that one bug (ADR-0017). Its children exit once the pool is idle for
#: ``ATLAN_FAULT_ISOLATION_IDLE_SECONDS`` (FND-4278), so the scan holds memory
#: only while it runs. Set to "false" to disable per-deployment.
VALIDATE_ASSETS_ON_UPLOAD: bool = env_bool("ATLAN_VALIDATE_ASSETS_ON_UPLOAD", True)
#: Upper bound in seconds for one upload's asset-validation scan. The scan runs
#: in an isolated child process; past this bound the child is killed and the
#: upload proceeds with a warning — warn-only validation must not be able to
#: stall a handoff any more than it may crash one.
VALIDATE_ASSETS_TIMEOUT_SECONDS: float = env_float(
    "ATLAN_VALIDATE_ASSETS_TIMEOUT_SECONDS", 600.0
)
#: ADR-0020 step 7: when True, the activity interceptor validates every
#: ``FileReference`` artifact against its declared artifact schema on both sides
#: of a task — at ingest (after materialise) and at hand-off (before persist).
#: Warn-only: an outcome event is emitted for every artifact, including the
#: negative outcomes, and nothing is ever blocked or raised.
#:
#: Defaulted ON. This is a deployment-level kill switch, not a posture knob —
#: whether a verdict blocks is the app's artifact-validation posture (FND-692),
#: and turning this off stops the outcome events too, which is exactly why it is
#: a switch an operator flips deliberately rather than a per-app default.
VALIDATE_ARTIFACTS: bool = env_bool("ATLAN_VALIDATE_ARTIFACTS", True)
#: The single "rows per axis" cap for every validation drill-down surface —
#: one number, so the human-readable ``format_report(max_items=...)`` listing and
#: the structured matrix telemetry can never drift apart.
#:
#: Bounding is two-tier and deliberately asymmetric: the **scan** is unbounded
#: (every record is examined, so the event's scalar counts always reflect the full
#: batch) and only the two *output* surfaces are capped, so a pathological batch
#: cannot produce an unbounded WARNING body or ``LogAttributes`` value.
ARTIFACT_VALIDATION_MAX_ITEMS_PER_AXIS: int = 25

#: The transformed-asset validator's cap. An alias rather than its own literal:
#: asset validation is one format x source cell of the artifact wrapper
#: (ADR-0020), and two independently-editable 25s is exactly the drift the single
#: shared cap exists to prevent. The name survives because it is the pinned
#: identifier the shipped asset surface imports.
ASSET_VALIDATION_MAX_ITEMS_PER_AXIS: int = ARTIFACT_VALIDATION_MAX_ITEMS_PER_AXIS

# Dapr Client Configuration
#: Maximum gRPC message length in bytes for Dapr client.
#:
#: Default: 100MB
DAPR_MAX_GRPC_MESSAGE_LENGTH = env_int("DAPR_MAX_GRPC_MESSAGE_LENGTH", 104857600)

#: Name of the deployment secret store component in DAPR
DEPLOYMENT_SECRET_STORE_NAME = env_str(
    "DEPLOYMENT_SECRET_STORE_NAME", "deployment-secret-store"
)

# Logger Constants
#: Level names the SDK logger gates on. Both the stdlib root logger and the
#: loguru sinks are indexed by the resolved name, so it must be one of these.
_LOG_LEVEL_NAMES: frozenset[str] = frozenset(
    {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
)
#: Other spellings of the same levels. ``warn`` is daprd's (and Go logrus's)
#: spelling, and charts or sidecars that set the generic ``LOG_LEVEL`` use it.
_LOG_LEVEL_ALIASES: dict[str, str] = {"WARN": "WARNING", "FATAL": "CRITICAL"}
_LOG_LEVEL_FALLBACK = "INFO"


def _resolve_log_level(*, warn: bool = True) -> str:
    """The SDK logger's level name, from ``ATLAN_LOG_LEVEL`` then ``LOG_LEVEL``.

    Case-insensitive, with ``WARN`` read as ``WARNING`` and ``FATAL`` as
    ``CRITICAL``. Any other value is not a level: it warns (when *warn*) and
    resolves to ``INFO`` rather than raising, because this runs while the SDK is
    importing, before any startup-error handling exists, and a pod that cannot
    import crash-loops on a traceback that names neither variable.

    ``constants`` warns once, at import. Other readers that re-resolve the same
    variables (the Dapr log forwarder, ``AppConfig``) pass ``warn=False``.
    """
    key = "ATLAN_LOG_LEVEL" if env_str("ATLAN_LOG_LEVEL", "") else "LOG_LEVEL"
    raw = env_str(key, _LOG_LEVEL_FALLBACK)
    name = _LOG_LEVEL_ALIASES.get(raw.upper(), raw.upper())
    if name in _LOG_LEVEL_NAMES:
        return name
    if warn:
        warn_rejected(
            f"{key}={raw!r} is not a log level (one of "
            f"{sorted(_LOG_LEVEL_NAMES | _LOG_LEVEL_ALIASES.keys())}); "
            f"using {_LOG_LEVEL_FALLBACK!r}"
        )
    return _LOG_LEVEL_FALLBACK


#: Log level for the application (DEBUG, INFO, WARNING, ERROR, CRITICAL), from
#: ``ATLAN_LOG_LEVEL``, falling back to ``LOG_LEVEL``. ``WARN`` reads as
#: ``WARNING`` and ``FATAL`` as ``CRITICAL``; an unknown value warns and
#: resolves to ``INFO``, so the value is always a key of both the stdlib level
#: mapping and ``SEVERITY_MAPPING``.
#: Used by logger_adaptor.py at module level (logging.basicConfig runs at
#: import time, before AppConfig exists). AppConfig.log_level is Uvicorn's
#: level and does not drive the SDK logger.
LOG_LEVEL: str = _resolve_log_level()
#: Service name for OpenTelemetry.
#: Used at import time by the OTel resource (unless OTEL_RESOURCE_ATTRIBUTES
#: sets service.name), tracer, meter and OTLP logger. AppConfig.service_name
#: reports the resolved name (observability.utils.resolve_service_name);
#: nothing after import can change it.
SERVICE_NAME: str = env_str("OTEL_SERVICE_NAME", "atlan-application-sdk")


from application_sdk.version import __version__  # noqa: E402


def _load_service_version() -> str:
    return os.getenv("OTEL_SERVICE_VERSION", "") or __version__


#: Service version for OpenTelemetry
SERVICE_VERSION: str = _load_service_version()
#: Additional resource attributes for OpenTelemetry
OTEL_RESOURCE_ATTRIBUTES: str = os.getenv("OTEL_RESOURCE_ATTRIBUTES", "")
#: Endpoint for the OpenTelemetry collector
OTEL_EXPORTER_OTLP_ENDPOINT: str = env_str(
    "OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4317"
)
#: Whether to enable OpenTelemetry log export
ENABLE_OTLP_LOGS: bool = env_bool("ENABLE_OTLP_LOGS")
#: Whether console tracebacks annotate each frame with the *values* of the names
#: on its source line (loguru's ``diagnose``). Default is False, unlike loguru's
#: own default of True: those values reach the console verbatim, so a local
#: holding a token or a credential dict renders its contents onto a live
#: worker's stderr. Frames themselves are always kept — ``backtrace`` is
#: untouched — so only the value annotation is gated.
#:
#: A console line carrying an exception goes through ``redact_secrets``, which
#: masks URL userinfo/query/fragment and known ``key=value`` names in the
#: annotated values too. It does not mask a repr such as ``{'password': 'x'}``,
#: so turning this on still exposes credentials held in locals.
#:
#: Deliberately its own variable rather than a function of ``LOG_LEVEL``: raising
#: a tenant's log verbosity to DEBUG must not silently re-enable value rendering.
#: Set to True for local debugging, where the annotation is genuinely useful.
ENABLE_LOG_DIAGNOSE: bool = env_bool("ATLAN_LOG_DIAGNOSE")
#: Whether to emit SDK logger output during Temporal workflow replay.
#: Default is False, matching Temporal's native ``workflow.logger`` behaviour.
#: Set to True to re-enable replay logs for debugging (e.g. when using the
#: ``temporalio.worker.Replayer`` to inspect history locally).
ENABLE_WORKFLOW_REPLAY_LOGS: bool = env_bool("ENABLE_WORKFLOW_REPLAY_LOGS")
#: Provenance label stamped as the ``source`` attribute on log lines emitted
#: by non-SDK, non-dependency code in this process. Defaults to the
#: application's own name (e.g. ``mysql``) so a reader immediately sees WHICH
#: app emitted the line; services built on the SDK that are not connectors
#: override it — e.g. the Automation Engine deploys with
#: ``ATLAN_LOG_SOURCE=ae`` so its orchestration lines are attributable in the
#: unified per-run log view. SDK / dependency lines are classified
#: automatically and ignore this label.
LOG_SOURCE_APP_LABEL: str = os.getenv("ATLAN_LOG_SOURCE") or APPLICATION_NAME
#: Whether to enable a secondary OpenTelemetry log exporter for workflow-log
#: archival (e.g. S3 sink). When true, logs are emitted to both the primary
#: OTEL_EXPORTER_OTLP_ENDPOINT and OTEL_WORKFLOW_LOGS_ENDPOINT.
ENABLE_OTLP_WORKFLOW_LOGS: bool = env_bool("ENABLE_OTLP_WORKFLOW_LOGS")
#: Endpoint for the secondary archival OTel collector
OTEL_WORKFLOW_LOGS_ENDPOINT: str = os.getenv("OTEL_WORKFLOW_LOGS_ENDPOINT", "")

# OTEL Constants
#: Node name for workflow telemetry
OTEL_WF_NODE_NAME = os.getenv("OTEL_WF_NODE_NAME", "")
#: Timeout for OpenTelemetry exporters in seconds
OTEL_EXPORTER_TIMEOUT_SECONDS = env_int("OTEL_EXPORTER_TIMEOUT_SECONDS", 30)
#: Delay between batch exports in milliseconds
OTEL_BATCH_DELAY_MS = env_int("OTEL_BATCH_DELAY_MS", 5000)
#: Maximum size of export batches
OTEL_BATCH_SIZE = env_int("OTEL_BATCH_SIZE", 512)
#: Maximum size of the export queue
OTEL_QUEUE_SIZE = env_int("OTEL_QUEUE_SIZE", 2048)

# AWS Constants
#: AWS Session Name
AWS_SESSION_NAME = env_str("AWS_SESSION_NAME", "temp-session")

# Log batching configuration
# A flush writes and uploads one gzip object per hour partition its records
# span (almost always one). The batch size is a ceiling for
# bursts, sized so the flush interval, not the record count, decides at normal
# volume: 2000 records per 10 s is 200 lines per second before the size trigger
# fires. At the old default of 100, a chatty pod made one tiny (~1 KiB) upload
# per second per signal.
LOG_BATCH_SIZE = env_int("ATLAN_LOG_BATCH_SIZE", 2000)
LOG_FLUSH_INTERVAL_SECONDS = env_int("ATLAN_LOG_FLUSH_INTERVAL_SECONDS", 10)
#: Minimum seconds between repeated INFO summaries for the Cloudflare 504
#: long-poll suppression filter (TFKB ERROR-NET-001).  Increase for very
#: chatty multi-worker deployments; decrease to see summaries more frequently.
LOG_CLOUDFLARE_504_SUMMARY_INTERVAL_SECONDS = env_float(
    "ATLAN_LOG_CLOUDFLARE_504_SUMMARY_INTERVAL_SECONDS", 60.0
)

# REMOVED: ATLAN_LOG_RETENTION_DAYS / ATLAN_LOG_CLEANUP_ENABLED and the METRICS_
# and SIZING_ pairs — the retention sweep they configured never deleted from the
# object store. Use a bucket lifecycle rule. Deprecated aliases: _DEPRECATED_CONSTANTS.

# Log Location configuration
# NOTE: Despite the ".parquet" default value, LOG_FILE_NAME is used purely as a
# signal-type discriminator in AtlanObservability._get_signal_type() to route records
# to the correct observability sub-path (logs / metrics / traces).  The actual output
# format is gzip-compressed NDJSON (.json.gz) — not parquet.  Do not change the
# default value; doing so would silently reroute log records to the "other" sub-path.
LOG_FILE_NAME = env_str("ATLAN_LOG_FILE_NAME", "log.parquet")
# REMOVED: ENABLE_HIVE_PARTITIONING — unused.

# Metrics batching / sink configuration
# Same reasoning as LOG_BATCH_SIZE: let the interval decide at normal volume.
METRICS_BATCH_SIZE = env_int("ATLAN_METRICS_BATCH_SIZE", 2000)
METRICS_FLUSH_INTERVAL_SECONDS = env_int("ATLAN_METRICS_FLUSH_INTERVAL_SECONDS", 10)
# Same signal-discriminator convention as LOG_FILE_NAME above — not a real file name.
METRICS_FILE_NAME = env_str("ATLAN_METRICS_FILE_NAME", "metrics.parquet")

# --- Activity sizing telemetry ------------------------------------------------
# One record per execution, batched larger and flushed slower than metrics: this
# is offline evidence for fitting envelopes, not something watched live.
SIZING_BATCH_SIZE = env_int("ATLAN_SIZING_BATCH_SIZE", 500)
SIZING_FLUSH_INTERVAL_SECONDS = env_int("ATLAN_SIZING_FLUSH_INTERVAL_SECONDS", 60)
SIZING_FILE_NAME = env_str("ATLAN_SIZING_FILE_NAME", "sizing.parquet")
#: Signal discriminator for the traces adapter. No traces file is written:
#: the adapter emits spans over OTLP and keeps its object-store sink off.
TRACES_FILE_NAME = env_str("ATLAN_TRACES_FILE_NAME", "traces.parquet")

#: Upper bound, in seconds, on stopping the shared observability background
#: loop at process exit: the final flush of every periodic sink (logs,
#: metrics, traces, sizing) and the Segment worker's last batch, together.
#: See ``application_sdk.observability.background_loop``.
OBSERVABILITY_SHUTDOWN_TIMEOUT_SECONDS = env_float(
    "ATLAN_OBSERVABILITY_SHUTDOWN_TIMEOUT_SECONDS", 10.0
)

# Segment Configuration
#: Segment API URL for sending events. Defaults to https://api.segment.io/v1/batch
SEGMENT_API_URL = env_str("ATLAN_SEGMENT_API_URL", "https://api.segment.io/v1/batch")
#: Segment write key for authentication. If set, Segment metrics are automatically enabled.
SEGMENT_WRITE_KEY = os.getenv("ATLAN_SEGMENT_WRITE_KEY", "")
#: Default user ID for Segment events
SEGMENT_DEFAULT_USER_ID = "atlan.automation"
#: Maximum batch size for Segment events
SEGMENT_BATCH_SIZE = env_int("ATLAN_SEGMENT_BATCH_SIZE", 100)
#: Maximum time to wait before sending a batch (in seconds)
SEGMENT_BATCH_TIMEOUT_SECONDS = env_float("ATLAN_SEGMENT_BATCH_TIMEOUT_SECONDS", 10.0)

# Traces Configuration
#: Whether to register Temporal's OTel TracingInterceptor and emit spans.
#: Production does not yet support traces; default is False.
#: The single read of ``ATLAN_ENABLE_OTLP_TRACES``: ``run_main``, the
#: ``TraceInterceptor`` and the traces adapter all consult this constant.
ENABLE_OTLP_TRACES = env_bool("ATLAN_ENABLE_OTLP_TRACES")
#: Development only: also print every span to stdout via OTel's
#: ``ConsoleSpanExporter``. Has no effect unless ``ENABLE_OTLP_TRACES`` is on.
#: Default False — in a deployed pod it would serialise every span onto the
#: log stream.
ENABLE_TRACES_CONSOLE = env_bool("ATLAN_ENABLE_TRACES_CONSOLE")


def _read_enable_tri_state(name: str) -> tuple[str | None, bool | None]:
    """Return ``(raw, parsed)`` for an ``ATLAN_ENABLE_*`` env var.

    ``raw`` is the literal env value (or ``None`` if unset).
    ``parsed`` is ``None`` if unset, else the value read by :func:`env_bool`
    (so ``1`` / ``yes`` enable, and an unrecognised word warns and reads as
    ``False``).
    """
    raw = os.getenv(name)
    if raw is None:
        return None, None
    return raw, env_bool(name, False)


# Store Sink Configuration (defaults to enabled)
ENABLE_OBSERVABILITY_STORE_SINK: bool = env_bool(
    "ATLAN_ENABLE_OBSERVABILITY_STORE_SINK",
    env_bool("ATLAN_ENABLE_OBSERVABILITY_DAPR_SINK", True),
)
# REMOVED: ATLAN_API_TOKEN_GUID, ATLAN_API_KEY, ATLAN_CLIENT_ID, ATLAN_CLIENT_SECRET — unused.
# ATLAN_BASE_URL is still used by events interceptor (deferred import).
ATLAN_BASE_URL = os.getenv("ATLAN_BASE_URL")
# Lock / Redis configuration — deprecated, removed in v4.0.0 (FND-4888).
# Nothing in v3 consumes the lock metadata: ``create_worker`` registers neither
# the lock interceptor nor the lock activities. The ``REDIS_*`` /
# ``IS_LOCKING_DISABLED`` values still configure the deprecated ``RedisClient`` /
# ``RedisClientAsync``, which keep working until v4.0.0. The public names are
# served by ``__getattr__`` at the bottom of this module, with a warning.
_LOCK_METADATA_KEY = "__lock_metadata__"
_REDIS_HOST = os.getenv("REDIS_HOST", "")
_REDIS_PORT = os.getenv("REDIS_PORT", "")
_REDIS_PASSWORD = os.getenv("REDIS_PASSWORD")
_REDIS_SENTINEL_SERVICE_NAME = env_str("REDIS_SENTINEL_SERVICE_NAME", "mymaster")
_REDIS_SENTINEL_HOSTS = os.getenv("REDIS_SENTINEL_HOSTS", "")
#: The Redis client's connect guard: ``true`` (the default) leaves it unconnected.
_IS_LOCKING_DISABLED = env_bool("IS_LOCKING_DISABLED", True)
_LOCK_RETRY_INTERVAL_SECONDS = env_int("LOCK_RETRY_INTERVAL_SECONDS", 60)

# MCP Configuration
#: Flag to indicate if MCP should be enabled or not. Turning this to true will setup an MCP server along
#: with the application.
ENABLE_MCP = env_bool("ENABLE_MCP")
MCP_METADATA_KEY = "__atlan_application_sdk_mcp_metadata"

#: Windows extended-length path prefix
WINDOWS_EXTENDED_PATH_PREFIX = "\\\\?\\"

# SSL Configuration
#: Custom SSL certificate directory path.
#: When set, the SDK's httpx clients will use certificates from this directory.
SSL_CERT_DIR = os.getenv("SSL_CERT_DIR", "")


class _ApplicationMode(str, Enum):
    """v2 execution mode, kept only to serve the deprecated ``ApplicationMode``.

    - LOCAL: worker and server in one process (v3 ``combined``).
    - WORKER: worker only (v3 ``worker``).
    - SERVER: server only (v3 ``handler``).
    """

    LOCAL = "LOCAL"
    WORKER = "WORKER"
    SERVER = "SERVER"


#: ``APPLICATION_MODE`` value (upper-cased) -> v3 run mode. Accepts the v2
#: names and the v3 names, because the docs present ``APPLICATION_MODE`` as the
#: fallback for ``ATLAN_APP_MODE``. ``main.AppConfig`` resolves the legacy
#: variable through :func:`_legacy_app_mode`; nothing else reads it.
_LEGACY_APP_MODES: dict[str, str] = {
    "LOCAL": "combined",
    "WORKER": "worker",
    "SERVER": "handler",
    "COMBINED": "combined",
    "HANDLER": "handler",
}

_V3_TO_LEGACY_APP_MODE: dict[str, _ApplicationMode] = {
    "combined": _ApplicationMode.LOCAL,
    "worker": _ApplicationMode.WORKER,
    "handler": _ApplicationMode.SERVER,
}


def _legacy_app_mode(raw: str) -> str | None:
    """Map an ``APPLICATION_MODE`` value to a v3 run mode.

    Case and surrounding whitespace are ignored. Returns ``None`` for an empty
    or unrecognised value, so the caller decides what an unknown value means.
    """
    return _LEGACY_APP_MODES.get(raw.strip().upper())


def _read_application_mode() -> _ApplicationMode:
    """The deprecated ``APPLICATION_MODE`` constant's value, read on access.

    An unrecognised value falls back to ``LOCAL`` rather than raising: the
    constant has no reader in the SDK, and it used to stop the SDK importing
    for any value outside ``LOCAL``/``WORKER``/``SERVER``.
    """
    mode = _legacy_app_mode(os.getenv("APPLICATION_MODE", ""))
    return _V3_TO_LEGACY_APP_MODE[mode] if mode else _ApplicationMode.LOCAL


# =============================================================================
# Incremental Extraction Constants
# =============================================================================

#: Prefix for storing marker timestamp and current state of a connection in ObjectStore
#: Example: persistent-artifacts/apps/oracle/connection/1764230875
PERSISTENT_ARTIFACTS_S3_PREFIX_TEMPLATE = (
    "persistent-artifacts/apps/{application_name}/connection/{connection_id}"
)

#: Maximum number of column extraction batch activities to execute in parallel
#: Controls concurrency during incremental column extraction.
#: Not read by IncrementalSqlMetadataExtractor, whose run() fans out its own
#: module-level MAX_CONCURRENT_COLUMN_BATCHES (10).
MAX_CONCURRENT_COLUMN_BATCHES = 3

#: Subpath template for per-run incremental diff (under connection prefix)
#: Full path: {PERSISTENT_ARTIFACTS_S3_PREFIX_TEMPLATE}/{INCREMENTAL_DIFF_SUBPATH_TEMPLATE}
#: Example: persistent-artifacts/apps/oracle/connection/123456/runs/abc-def-ghi/incremental-diff
INCREMENTAL_DIFF_SUBPATH_TEMPLATE = "runs/{run_id}/incremental-diff"

#: Subpath of a connection's committed current-state snapshot (under connection prefix)
#: Example: persistent-artifacts/apps/oracle/connection/123456/current-state
CURRENT_STATE_SUBPATH = "current-state"

#: Filename of a connection's incremental marker (under connection prefix)
#: Example: persistent-artifacts/apps/oracle/connection/123456/marker.txt
MARKER_FILENAME = "marker.txt"

#: Subdirectory of a run's output path holding its transformed entity JSON
#: Example: ./local/tmp/artifacts/.../{run_id}/transformed/table/chunk-0.json
TRANSFORMED_SUBDIR = "transformed"

#: Subpath of a run's output path holding its column-extraction batch files
#: Example: ./local/tmp/artifacts/.../{run_id}/batches/column-table-ids/batch-0.json
COLUMN_BATCHES_SUBPATH = "batches/column-table-ids"

#: Format for marker timestamp in incremental extraction
#: Example: 2025-12-08T10:00:00Z
MARKER_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

#: Default incremental state for first run (when incremental_state field doesn't exist)
#: Required by coalesce function in DuckDB. Equal to
#: ``application_sdk.common.incremental.models.TableState.NO_CHANGE``.
INCREMENTAL_DEFAULT_STATE = "NO CHANGE"

#: Base folder for DuckDB temp files (each connection gets a unique UUID subfolder)
DUCKDB_COMMON_TEMP_FOLDER = "/tmp/incremental_duckdb"

#: Upper bound on DuckDB's memory limit. A connection opened without an
#: explicit ``memory_limit`` gets this when the container has no memory limit;
#: otherwise it gets the smaller of this and a share of the container's free
#: memory (see ``duckdb_utils.default_duckdb_memory_limit``).
DUCKDB_DEFAULT_MEMORY_LIMIT = "2GB"

#: ``DUCKDB_DEFAULT_MEMORY_LIMIT`` in bytes (DuckDB's ``GB`` is 1000^3).
DUCKDB_MAX_MEMORY_LIMIT_BYTES = 2 * 1000**3

#: Share of the container's free memory (limit minus current usage) that the
#: DuckDB connections opened without an explicit ``memory_limit`` may use
#: between them. The rest is a reserve for the worker's own growth and for
#: DuckDB's allocations outside its buffer manager, so a scan spills to
#: ``temp_directory`` rather than pushing the container toward an OOM kill.
DUCKDB_MEMORY_LIMIT_FRACTION = 0.5

#: Lower bound, in bytes, on a container-derived DuckDB memory limit.
DUCKDB_MIN_MEMORY_LIMIT_BYTES = 256 * 1024 * 1024

#: Operator override for the default DuckDB memory limit (any DuckDB size
#: string, e.g. ``1GB``). Empty means derive it from the container limit.
DUCKDB_MEMORY_LIMIT_OVERRIDE = os.getenv("ATLAN_DUCKDB_MEMORY_LIMIT", "").strip()

SSL_CERT_DIR = os.getenv("SSL_CERT_DIR", "")
"""Custom SSL/TLS certificate directory for corporate/private CAs.

If set and points to a directory, all .pem/.crt/.cer/.ca-bundle files
in that directory are trusted in addition to system CAs.
"""

# Third-party analytics are disabled via ENV vars in the Dockerfile (DO_NOT_TRACK,
# SCARF_NO_ANALYTICS). They must NOT be set here at
# module level — os.environ assignments call os.putenv(), which Temporal's
# workflow sandbox flags as non-deterministic, causing worker eviction loops.
# See: https://github.com/atlanhq/application-sdk/pull/1129


#: name -> (replacement, why), or a self-contained notice string. For a tuple,
#: the shared sentence and the removal version come from the factory below.
#: Served lazily so reading ``APPLICATION_MODE`` can no longer fail the import
#: of this module (FND-4890). The ``*_RETENTION_DAYS`` / ``*_CLEANUP_ENABLED``
#: six configured an observability retention sweep that never deleted anything
#: from the object store; nothing in the SDK reads them any more, so each
#: returns its former default (FND-4889). The lock / Redis notices (FND-4888)
#: are strings: the lock constants have no replacement, and the Redis ones
#: point at their environment variable rather than the private ``_<name>`` value.
_DEPRECATED_CONSTANTS: dict[str, tuple[str, str] | str] = {
    "APPLICATION_MODE": (
        "the ATLAN_APP_MODE env var (application_sdk.main.AppConfig.mode)",
        "the SDK no longer reads this constant; the run mode is resolved at startup",
    ),
    "ApplicationMode": (
        "the v3 run modes 'worker', 'handler' and 'combined' (application_sdk.main.AppConfig.mode)",
        "the v2 mode enum has no reader in the SDK",
    ),
    "DAPR_BINDING_OPERATION_CREATE": (
        'the literal "create"',
        "the SDK never read this constant",
    ),
    "LOG_RETENTION_DAYS": (
        "an object-store bucket lifecycle rule",
        "the SDK retention sweep never deleted exported log files",
    ),
    "LOG_CLEANUP_ENABLED": (
        "an object-store bucket lifecycle rule",
        "the SDK retention sweep never deleted exported log files",
    ),
    "METRICS_RETENTION_DAYS": (
        "an object-store bucket lifecycle rule",
        "the SDK retention sweep never deleted exported metric files",
    ),
    "METRICS_CLEANUP_ENABLED": (
        "an object-store bucket lifecycle rule",
        "the SDK retention sweep never deleted exported metric files",
    ),
    "SIZING_RETENTION_DAYS": (
        "an object-store bucket lifecycle rule",
        "the SDK retention sweep never deleted exported sizing files",
    ),
    "SIZING_CLEANUP_ENABLED": (
        "an object-store bucket lifecycle rule",
        "the SDK retention sweep never deleted exported sizing files",
    ),
    "LOCK_METADATA_KEY": (
        "LOCK_METADATA_KEY is deprecated and has no effect: needs_lock does "
        "nothing in v3 because create_worker registers no lock interceptor. "
        "Remove the import; it will be removed in v4.0.0."
    ),
    "LOCK_RETRY_INTERVAL_SECONDS": (
        "LOCK_RETRY_INTERVAL_SECONDS is deprecated and has no effect: the lock "
        "interceptor that reads it is never registered by create_worker. "
        "Remove the import; it will be removed in v4.0.0."
    ),
    "IS_LOCKING_DISABLED": (
        "IS_LOCKING_DISABLED is deprecated: it only guards the deprecated "
        "RedisClient / RedisClientAsync connection. Read the IS_LOCKING_DISABLED "
        "environment variable instead; it will be removed in v4.0.0."
    ),
    "REDIS_HOST": (
        "REDIS_HOST is deprecated: it only configures the deprecated RedisClient. "
        "Read the REDIS_HOST environment variable instead; it will be removed "
        "in v4.0.0."
    ),
    "REDIS_PORT": (
        "REDIS_PORT is deprecated: it only configures the deprecated RedisClient. "
        "Read the REDIS_PORT environment variable instead; it will be removed "
        "in v4.0.0."
    ),
    "REDIS_PASSWORD": (
        "REDIS_PASSWORD is deprecated: it only configures the deprecated "
        "RedisClient. Read the REDIS_PASSWORD environment variable instead; it "
        "will be removed in v4.0.0."
    ),
    "REDIS_SENTINEL_SERVICE_NAME": (
        "REDIS_SENTINEL_SERVICE_NAME is deprecated: it only configures the "
        "deprecated RedisClient. Read the REDIS_SENTINEL_SERVICE_NAME environment "
        "variable instead; it will be removed in v4.0.0."
    ),
    "REDIS_SENTINEL_HOSTS": (
        "REDIS_SENTINEL_HOSTS is deprecated: it only configures the deprecated "
        "RedisClient. Read the REDIS_SENTINEL_HOSTS environment variable "
        "instead; it will be removed in v4.0.0."
    ),
}

#: Former defaults of the removed retention-sweep constants. Also read by the
#: ``__getattr__`` aliases in the observability adaptor modules that re-exported them.
_DEPRECATED_CONSTANT_VALUES: dict[str, object] = {
    "LOG_RETENTION_DAYS": 30,
    "LOG_CLEANUP_ENABLED": False,
    "METRICS_RETENTION_DAYS": 30,
    "METRICS_CLEANUP_ENABLED": False,
    "SIZING_RETENTION_DAYS": 90,
    "SIZING_CLEANUP_ENABLED": False,
}

#: Deprecated constants whose value is the private ``_<name>`` in this module.
_PRIVATE_BACKED_CONSTANTS = frozenset(
    {
        "LOCK_METADATA_KEY",
        "LOCK_RETRY_INTERVAL_SECONDS",
        "IS_LOCKING_DISABLED",
        "REDIS_HOST",
        "REDIS_PORT",
        "REDIS_PASSWORD",
        "REDIS_SENTINEL_SERVICE_NAME",
        "REDIS_SENTINEL_HOSTS",
    }
)


def _deprecated_constant_value(name: str) -> object:
    if name == "APPLICATION_MODE":
        return _read_application_mode()
    if name == "ApplicationMode":
        return _ApplicationMode
    if name == "DAPR_BINDING_OPERATION_CREATE":
        return "create"
    if name in _PRIVATE_BACKED_CONSTANTS:
        return globals()[f"_{name}"]
    if name in _DEPRECATED_CONSTANT_VALUES:
        return _DEPRECATED_CONSTANT_VALUES[name]
    raise AssertionError(name)


__getattr__ = _deprecation.deprecated_module_getattr(
    __name__,
    _DEPRECATED_CONSTANTS,
    remove_in="4.0.0",
    resolve=_deprecated_constant_value,
)
