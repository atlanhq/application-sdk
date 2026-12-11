# Architecture

The Application SDK builds durable, fault-tolerant applications on top of two underlying technologies:

- **[Temporal](https://docs.temporal.io/)** — durable workflow orchestration. Workflows survive failures and resume from the last checkpoint; the SDK hides all workflow/activity plumbing behind `App` and `@task`.
- **[Dapr](https://dapr.io/)** — portable infrastructure runtime. State, secrets, pub/sub, and bindings are accessed through Protocol-based interfaces; Dapr is an implementation detail, not a dependency of app code.

Neither technology is exposed directly to app developers. Everything surfaces through the abstractions described below.

---

## Mental Model: Apps and Tasks

Think of it like rock climbing with anchors.

- Your app's `run()` method is your **route** — which steps to take and in what order.
- `@task` methods are **anchors** you set along the way.

Each time a task completes, you've clipped in — progress is secured. If something fails (network timeout, pod restart, OOM), execution resumes from the last completed task, not from scratch.

**Completed tasks hold.** Once a task succeeds, it is never re-executed on retry. The framework remembers.

| Task duration | Assessment | Example |
|---------------|------------|---------|
| < 1 min | Too granular | Individual API calls |
| **1–5 min** | **Ideal** | Batch of API calls, a page of records |
| 5–10 min | Acceptable | Large batch, complex transformation |
| > 15 min | Risky | Add more anchors |

---

## Core Abstractions

### App — the route

An `App` is a unit of durable execution. It has a typed input, a typed output, and a `run()` method that defines the sequence of steps.

```python
from application_sdk.app import App, task
from application_sdk.contracts import Input, Output

class MyInput(Input):
    source_id: str

class MyOutput(Output):
    record_count: int

class MyConnector(App):

    @task
    async def extract(self, input: MyInput) -> MyOutput:
        # Side effects happen here: network calls, file I/O, database access
        records = await fetch_records(input.source_id)
        return MyOutput(record_count=len(records))

    async def run(self, input: MyInput) -> MyOutput:
        # run() is the plan — deterministic, no side effects
        return await self.extract(input)
```

Key properties:
- **Auto-registered** — `App.__init_subclass__` registers the class in `AppRegistry` automatically; no manual wiring.
- **Name derived from class** — `MyConnector` → `my-connector` (PascalCase → kebab-case).
- **Determinism required in `run()`** — use `self.now()` instead of `datetime.now()`, `self.uuid()` instead of `uuid.uuid4()`. Tasks can do anything; `run()` must be deterministic because Temporal may replay it.

### @task — the anchors

Tasks are where side effects happen. Each completed task is a durable checkpoint.

```python
@task(
    retry_max_attempts=3,           # Default 3 retries
    retry_max_interval_seconds=30,  # Max backoff between retries
)
async def my_task(self, input: TaskInput) -> TaskOutput:
    ...
```

`timeout_seconds` (the activity's `start_to_close` bound) defaults to a **24-hour
backstop** and is not a number to tune — a wedged-but-alive attempt is caught by the
stall watchdog in minutes instead. See [Progress and Stalls](../concepts/progress-and-stalls.md).

- `@task` validates the single-model contract (one `Input` model, one `Output` model) **at class definition time** — before any code runs.
- Tasks run outside the Temporal sandbox; they can import any library without passthrough concerns.
- Auto-heartbeating is built in. For unavoidable blocking (non-async) code, `self.task_context.run_in_thread(fn, *args)` offloads to a thread pool; see [ADR-0010](../adr/0010-async-first-blocking-code.md) for requirements and caveats.

### Typed Contracts — Input and Output

Every `run()` and `@task` boundary uses exactly one `Input` model and one `Output` model. The framework enforces this at class definition time.

```python
class ExtractInput(Input):
    connection_id: str
    max_records: int = 1000          # Default = safe for backwards compatibility

class ExtractOutput(Output):
    record_count: int
    checkpoint: str
```

**Evolution rules:** add new fields with defaults (backwards compatible); never remove fields or change types. See [ADR-0006](../adr/0006-schema-driven-contracts.md).

**Payload safety:** `Any`, `bytes`, and unbounded `list`/`dict` fields are rejected at class definition time — before they can cause a Temporal 2MB payload error in production. Use `Annotated[list[T], MaxItems(N)]` for bounded collections, or `FileReference` to store large data externally. See [ADR-0008](../adr/0008-payload-safe-bounded-types.md).

---

## Infrastructure Layer

All infrastructure is accessed through Protocol-based interfaces, not concrete implementations:

| Protocol | Methods | Production impl | Test impl |
|----------|---------|-----------------|-----------|
| `StateStore` | `save`, `load`, `delete`, `list_keys` | `DaprStateStore` | `MockStateStore` |
| `SecretStore` | `get`, `get_optional`, `get_bulk` | `DaprSecretStore` | `MockSecretStore`, `EnvironmentSecretStore` |
| `ObjectStore`¹ | `upload_file`, `download_file`, `put_json`, `delete`, `list_keys` | `obstore`-backed | `create_local_store(tmp_path)` (no mock class needed) |
| `Binding` | `invoke` | `DaprBinding` | `MockBinding` |
| `PubSub` | `publish` (`subscribe` deprecated, removal v4.0.0) | `DaprPubSub` | `MockPubSub` |
| `CapacityPool` (deprecated, removal v4.0.0) | `acquire`, `release`, `renew` | — (never wired) | `LocalCapacityPool` |

`InfrastructureContext` (a frozen dataclass) holds the four services that every handler and worker needs: `state_store`, `secret_store`, `storage` (ObjectStore), and `event_binding` (Binding). It is stored in a module-level singleton, set once at startup via `application_sdk.main`, and accessed anywhere via `get_infrastructure()`. A module-level variable is used rather than a `ContextVar` because uvicorn HTTP request handlers run in isolated `contextvars.Context` instances and would silently receive `None` if the value were stored in a `ContextVar`.

¹ `ObjectStore` is the `obstore` library type (not an SDK-defined Protocol). It is held by `InfrastructureContext.storage` and the SDK exposes it through module-level functions in `application_sdk.storage` — `upload_file`, `download_file`, `put_json`, `delete`, `exists`, `list_keys`, `delete_prefix` — rather than direct method calls on the store object. For tests, `create_local_store(tmp_path)` or `create_memory_store()` — no Dapr sidecar required.

`PubSub` and the deprecated `CapacityPool` are accessed directly from `application_sdk.infrastructure` — they are not fields on `InfrastructureContext`.

This means **unit tests never need a Dapr sidecar or Temporal server** — inject `MockStateStore`, `MockSecretStore`, etc. from `application_sdk.testing.mocks` and run pure Python. See [ADR-0005](../adr/0005-infrastructure-abstraction.md).

---

## Handler and Worker

Every app deployment consists of two components with different lifecycles:

```
Handler Deployment (always-on, min 1 replica)
├── FastAPI on :8000
├── /workflows/v1/auth, /workflows/v1/check, /workflows/v1/metadata, /health
└── Handles synchronous HTTP requests from the UI

Worker Deployment (scale 0→N via KEDA)
├── Temporal worker
├── Health endpoint on :8081
└── Executes workflows and activities from the task queue
```

Handlers are always-on because users expect immediate HTTP responses. Workers scale to zero when their task queue is empty — idle apps consume zero resources. See [ADR-0009](../adr/0009-separate-handler-worker-deployments.md) and [ADR-0001](../adr/0001-per-app-handlers.md).

### Handler

Implement `Handler` to provide typed pre-execution operations:

```python
from application_sdk.handler import Handler
from application_sdk.handler.contracts import (
    AuthInput, AuthOutput, AuthStatus,
    PreflightInput, PreflightOutput,
    MetadataInput, MetadataOutput,
)

class MyHandler(Handler):
    async def test_auth(self, input: AuthInput) -> AuthOutput:
        ...

    async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
        ...

    async def fetch_metadata(self, input: MetadataInput) -> MetadataOutput:
        ...
```

### Credential System

Credentials are resolved through a typed system — no more `dict["password"]` bugs:

```python
from application_sdk.credentials import basic_ref, BasicCredential

ref = basic_ref("my-db-creds")
cred: BasicCredential = await self.context.resolve_credential(ref)
# cred.username, cred.password — statically typed
```

Built-in types: `BasicCredential`, `ApiKeyCredential`, `BearerTokenCredential`, `OAuthClientCredential`, `CertificateCredential`, `AtlanApiToken`, `AtlanOAuthClient`, `RawCredential` (legacy fallback).

For Atlan clients specifically, mix in `AtlanClientMixin` and call `get_or_create_async_atlan_client(credential_ref)` — the client is cached per execution and reuses any client already created during `validate()`.

---

## Storage

Object storage bypasses the Dapr sidecar entirely, using the `obstore` library directly:

```python
from application_sdk.storage import upload_file, download_file

await upload_file("artifacts/output.json", local_path="/tmp/output.json")
await download_file("artifacts/output.json", local_path="/tmp/output.json")
```

Higher-level: `App` provides `self.upload()` and `self.download()` framework tasks for directory-level transfer with automatic `FileReference` tracking for cleanup. `self.upload()` routes to the Atlan-owned `atlan-objectstore` in SDR deployments (the hand-off to Atlan system apps like publish and lineage) and falls back to `objectstore` in local dev — the two-store split is handled automatically. See [ADR-0005](../adr/0005-infrastructure-abstraction.md) and [ADR-0014](../adr/0014-two-store-storage-architecture.md).

---

## Observability

Structured logs and OTel traces flow from every worker and handler pod to the cluster's central OTLP collector. Workers configure `OTEL_EXPORTER_OTLP_ENDPOINT` to the node IP (`$(K8S_NODE_IP):4317`) at deploy time.

`self.logger` is available in both `run()` and `@task` methods. It is automatically bound with `app_name`, `workflow_run_id`, and `correlation_id` on every entry (`run_id` is kept as a backwards-compat alias); in a `@task` it also carries the activity's workflow id, activity type and attempt. When apps call other apps, the correlation ID propagates automatically, linking distributed traces across services. See [ADR-0003](../adr/0003-per-app-observability.md) and [ADR-0011](../adr/0011-logging-level-guidelines.md).

Every error class names its failure with a `code` ClassVar (`DEPENDENCY_UNAVAILABLE_STORAGE`, `NOT_FOUND_CREDENTIAL`, …), read on the wire as `CATEGORY.CODE`. The older `AAF-{COMPONENT}-{ID}` codes survive only as the `str()` prefix of legacy-coded errors and are removed in v4.0.

---

## Deployment

Apps are deployed to Kubernetes via the platform's deployment tooling (GM). Both deployments use the same container image with a different `--mode` argument:

```bash
# Handler pod
python -m application_sdk.main --mode handler

# Worker pod
python -m application_sdk.main --mode worker

# Local development (both in one process)
python -m application_sdk.main --mode combined
```

Key chart features: KEDA `ScaledObject` (worker scales to zero on empty queue), `imagePullSecret` for GHCR, configurable resource limits, Temporal TLS and auth, Dapr component mounts.

---

## Module Structure

```
application_sdk/
├── _runtime/               # Dependency-neutral substrate — importable at module scope from ANY layer (ADR-0019)
│   ├── offload.py          # run_in_thread, submit_in_thread, run_fault_isolated, run_best_effort
│   └── progress.py         # ProgressTracker, current_progress_tracker, holding_progress
│
├── app/                    # Core: App ABC, @task, AppRegistry, TaskRegistry
│   ├── base.py             # App class, run() wrapper, determinism helpers
│   ├── client.py           # App client bootstrap helpers
│   ├── context.py          # AppContext, logging, infra/credential access
│   ├── entrypoint.py       # @entrypoint decorator
│   ├── registry.py         # AppRegistry, TaskRegistry singletons
│   └── task.py             # @task decorator, signature validation
│
├── contracts/              # Typed cross-boundary contracts
│   ├── base.py             # Input, Output, HeartbeatDetails base classes
│   ├── cleanup.py          # CleanupInput, CleanupOutput
│   ├── events.py           # Lifecycle event models
│   ├── storage.py          # UploadInput/Output, DownloadInput/Output, VerifyRefsInput/Output
│   └── types.py            # MaxItems, FileReference, GitReference, SerializableEnum, StorageTier
│
├── handler/                # HTTP handler framework
│   ├── base.py             # Handler ABC
│   ├── context.py          # HandlerContext
│   ├── contracts.py        # AuthInput/Output, PreflightInput/Output, etc.
│   ├── manifest.py         # Manifest generation helpers
│   └── service.py          # create_app_handler_service() FastAPI factory
│
├── execution/              # Temporal abstraction layer (not for direct use)
│   ├── decorators.py       # Execution-layer decorators
│   ├── errors.py           # Execution error types
│   ├── heartbeat.py        # HeartbeatController (Protocol + implementations), auto-heartbeat loop + stall watchdog; re-exports the _runtime/ offload primitives
│   ├── progress.py         # App-facing re-export of _runtime/progress.py + ProgressWatchdogMode
│   ├── retry.py            # RetryPolicy (framework wrapper)
│   ├── sandbox.py          # SandboxConfig with framework defaults
│   ├── settings.py         # Worker and activity settings
│   └── _temporal/          # Internal Temporal integration (never import directly)
│
├── infrastructure/         # Infrastructure protocols and implementations
│   ├── bindings.py         # Binding Protocol + implementations
│   ├── capacity.py         # CapacityPool Protocol + get_capacity_pool() (deprecated)
│   ├── context.py          # InfrastructureContext, get_infrastructure()
│   ├── credential_vault.py # Credential vault helpers
│   ├── pubsub.py           # PubSub Protocol + implementations
│   ├── secrets.py          # SecretStore Protocol + implementations
│   ├── state.py            # StateStore Protocol + implementations
│   ├── _dapr/              # Internal Dapr implementations
│   └── _redis/             # Internal Redis implementations
│
├── credentials/            # Typed credential system
│   ├── agent.py            # Agent credential helpers
│   ├── atlan.py            # AtlanApiToken, AtlanOAuthClient
│   ├── atlan_client.py     # AtlanClientMixin
│   ├── errors.py           # Credential error types
│   ├── git.py              # GitSshCredential, GitTokenCredential
│   ├── oauth.py            # OAuth token exchange helpers
│   ├── ref.py              # CredentialRef and helper constructors
│   ├── registry.py         # CredentialTypeRegistry for custom credential types
│   ├── resolver.py         # CredentialResolver
│   ├── spec.py             # Credential spec types
│   ├── types.py            # Credential types (BasicCredential, etc.)
│   └── utils.py            # parse_credentials_extra and credential helpers
│
├── clients/                # External-system client base classes and utilities
│   │                       # Note: azure/* and redis.py symbols are lazy-loaded via __getattr__;
│   │                       # require the [azure] or [distributed_lock] extras respectively.
│   ├── azure/              # Azure-specific auth and client helpers ([azure] extra)
│   ├── base.py             # BaseClient ABC
│   ├── models.py           # DatabaseConfig and shared client models
│   ├── redis.py            # RedisClient, RedisClientAsync (deprecated, removed in v4.0.0)
│   ├── sql.py              # BaseSQLClient (load, run_query, run_count_query)
│   └── ssl_utils.py        # Custom CA certificate loading for httpx
│
├── common/                 # Shared utilities (not SDK-specific)
│   ├── aws_utils.py        # AWS credential and session helpers
│   ├── concurrency.py      # get_actual_cpu_count(), run_in_thread
│   ├── error_codes.py      # Deprecated AtlanError tree and Atlan-{Comp}-{HTTP}-{ID} codes (removed in v4.0)
│   ├── exc_utils.py        # Exception handling utilities
│   ├── file_converter.py   # JSON <-> Parquet helpers (deprecated, removed in v4.0)
│   ├── file_ops.py         # File-system utilities
│   ├── models.py           # Shared Pydantic models
│   ├── path.py             # Path normalisation helpers
│   ├── sql_filters.py      # SQL escaping, identifier quoting, read_sql_files
│   ├── transforms.py       # Data transformation utilities
│   ├── types.py            # Shared type aliases
│   ├── utils.py            # Miscellaneous utilities
│   └── incremental/        # Incremental-extraction helpers (DuckDB, markers)
│
├── storage/                # obstore-backed object storage
│   ├── batch.py            # Batch transfer helpers
│   ├── binding.py          # Dapr YAML → obstore config parsing
│   ├── cloud.py            # Cloud provider storage helpers
│   ├── errors.py           # Storage error types
│   ├── factory.py          # create_local_store, create_memory_store, etc.
│   ├── file_ref_sync.py    # FileReference synchronisation helpers
│   ├── formats/            # Serialisation helpers (Parquet, JSON lines, etc.)
│   ├── ops.py              # upload_file, download_file, delete, exists
│   ├── _ops_errors.py      # ops: driver failure → typed StorageError leaf
│   ├── _ops_seam.py        # ops: gateway no-route retry + per-attempt storage event
│   ├── _ops_listing.py     # ops: listing, directory-marker filter, HEAD-miss confirm
│   ├── _ops_stream.py      # ops: multipart upload and staged download loops
│   ├── reference.py        # FileReference tracker
│   └── transfer.py         # High-level transfer orchestration
│
├── observability/          # Logging, tracing, and metrics adaptors
│   ├── _prometheus_enrichment.py  # EnrichedPrometheusMetricReader: inlines bounded resource attrs onto every series
│   ├── context.py          # Observability context carrier
│   ├── correlation.py      # Correlation ID propagation
│   ├── decorators/         # @observability_decorator
│   ├── logger_adaptor.py   # AtlanLoggerAdapter (loguru-backed)
│   ├── metrics.py          # User-facing OTel meter shim (create_counter / create_histogram / …)
│   ├── metrics_adaptor.py  # OTel MeterProvider setup
│   ├── models.py           # Observability data models
│   ├── observability.py    # Observability store sink
│   ├── pushgateway.py      # PushGatewayClient + TemporalCoreCollector (worker push path)
│   ├── resource_sampler.py # Resource-based sampling helpers
│   ├── segment_client.py   # Segment analytics client
│   ├── trace_context.py    # Deprecated (removed in v4.0.0); no caller
│   ├── traces_adaptor.py   # OTel TracerProvider setup (installed by run_main)
│   └── utils.py            # Shared observability utilities (METRIC_ENRICHMENT_KEYS, etc.)
│
├── server/                 # Internal FastAPI / health-check servers
│   ├── fastapi/            # FastAPI app factory helpers
│   ├── health.py           # /health and /ready endpoints
│   ├── mcp/                # MCP server integration
│   └── middleware/         # Logging and metrics middleware
│
├── templates/              # High-level connector templates
│   ├── sql_app.py          # SqlApp: the SQL metadata extraction template
│   ├── _sql_app_entity.py  # SqlApp mixin: extract_entity / transform_entity I/O
│   ├── _sql_app_prime.py   # SqlApp mixin: prime_sql_auth and its failure classifier
│   ├── _sql_app_finalize.py  # SqlApp mixin: finalize_extraction and declaration helpers
│   ├── base_metadata_extractor.py
│   ├── incremental_sql_metadata_extractor.py
│   ├── sql_metadata_extractor.py
│   └── sql_query_extractor.py
│
├── transformers/           # Asset transformation pipelines (internal)
│   ├── atlas/              # Atlas entity transformers
│   ├── common/             # Shared transformer utilities
│   └── query/              # Query log transformers
│
├── outputs/                # Output writer utilities
│   ├── collector.py        # Batch collector for output records
│   └── models.py           # Output model definitions
│
├── tools/                  # CLI and utility tools
│   └── provision_credentials.py  # Credential provisioning helper
│
├── docgen/                 # Contract documentation generation
│   ├── exporters/          # Doc export formats
│   ├── models/             # Doc data models
│   └── parsers/            # Contract schema parsers
│
├── testing/                # In-memory mocks and pytest fixtures
│   ├── e2e/                # Tenant e2e harness: BaseE2ETest (base.py) over private _base_*.py mixin layers
│   ├── fixtures.py         # pytest fixtures (clean_app_registry, etc.)
│   └── mocks.py            # MockStateStore, MockSecretStore, MockPubSub, MockBinding, etc.
│
├── discovery.py            # Auto-discovery helpers for apps and handlers
├── errors/                 # Categorical error hierarchy: AppError, FailureCategory, Audience, 15 leaf classes
│   │                       # _legacy_codes.py: deprecated AAF-{COMPONENT}-{ID} ErrorCode constants (removed in v4.0)
├── constants.py            # Import-time configuration (env vars, path templates)
├── version.py              # Package version (__version__)
├── _shutdown_policy.py     # Post-drain exit deadline + event-loop stall bound (used by main.py)
└── main.py                 # Unified CLI entry point (--mode worker|handler|combined)
```

`main.py` owns `AppConfig`, the three run modes, signal handling and the CLI. The pieces it runs are kept beside the layer they belong to: the Dapr infrastructure bootstrap in `infrastructure/_bootstrap.py`, the worker restart supervisor and poll-state observer in `execution/_temporal/supervisor.py`, the shutdown policy in `_shutdown_policy.py`, and `run_dev_combined` in `dev/_runner.py` (still imported as `application_sdk.main.run_dev_combined`).

Packages prefixed with `_` (e.g., `execution/_temporal/`, `infrastructure/_dapr/`) are private implementation details — never import from them directly. The public interface is everything without the underscore prefix.

---

## Design Decisions

The following Architecture Decision Records document the key choices made in the SDK's design:

| ADR | Decision |
|-----|----------|
| [ADR-0001](../adr/0001-per-app-handlers.md) | Per-app handler deployments (not an uber-handler). Superseded in part by ADR-0023 for hosted apps on the consolidated API host |
| [ADR-0002](../adr/0002-per-app-workers.md) | Per-app workers with dedicated task queues (not an uber-worker) |
| [ADR-0003](../adr/0003-per-app-observability.md) | Per-app observability with correlation-based tracing |
| [ADR-0004](../adr/0004-build-time-type-safety.md) | Build-time type safety with Pydantic models |
| [ADR-0005](../adr/0005-infrastructure-abstraction.md) | Complete abstraction of Temporal and Dapr behind Protocols |
| [ADR-0006](../adr/0006-schema-driven-contracts.md) | Single-model contracts with additive evolution rules |
| [ADR-0007](../adr/0007-apps-as-coordination-unit.md) | Apps coordinate via child workflows (not shared activities). Superseded: direct inter-app calls were removed, with no successor ADR |
| [ADR-0008](../adr/0008-payload-safe-bounded-types.md) | Import-time payload safety validation (prevents 2MB Temporal limit failures) |
| [ADR-0009](../adr/0009-separate-handler-worker-deployments.md) | Separate handler and worker Kubernetes deployments |
| [ADR-0010](../adr/0010-async-first-blocking-code.md) | Async-first design; `run_in_thread()` for blocking code |
| [ADR-0011](../adr/0011-logging-level-guidelines.md) | Structured logging level conventions |
| [ADR-0023](../adr/0023-consolidated-api-host.md) | One consolidated API host serves opted-in hosted apps' handler routes |
