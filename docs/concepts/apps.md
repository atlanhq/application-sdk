# Apps

The `App` class is the central abstraction in v3. It replaces v2's split between `WorkflowInterface` (orchestration) and `ActivitiesInterface` (work). In v3, you write one class: orchestration lives in `run()`, side-effects get `@task`, and the framework handles everything else.

## Defining an App

```python
from application_sdk.app import App, task
from application_sdk.contracts import Input, Output

class ExtractionInput(Input):
    connection_id: str

class ExtractionOutput(Output):
    rows_extracted: int

class MyConnector(App):
    @task(timeout_seconds=3600, auto_heartbeat_seconds=10)
    async def fetch_data(self, input: ExtractionInput) -> ExtractionOutput:
        # Side-effect: calls an external system
        return ExtractionOutput(rows_extracted=42)

    async def run(self, input: ExtractionInput) -> ExtractionOutput:
        return await self.fetch_data(input)
```

**Key points:**

- `run()` is the orchestration entry point. It defines what tasks execute and in what order.
- `@task` methods contain external side-effects (I/O, API calls, database queries).
- Calling `await self.fetch_data(input)` inside `run()` routes through Temporal activities automatically -- no `execute_activity_method` needed.
- `App.__init_subclass__` applies Temporal decorators under the hood. You never import from `temporalio`.

### Configuration settings are checked at class definition

The configuration settings in the table below are checked when the class is defined, and a bad value warns (a `DeprecationWarning` plus a logged WARNING naming the class, attribute and value). The readers still coerce it as before, so a run is never aborted by a typo, but the typo is no longer silent. In v4.0.0 each warning becomes an `EntryPointDeclarationError`.

| Setting | Accepted |
|---|---|
| `preflight_posture` | a `Posture`. Its `gate_timeout_seconds` is an `int` 5-300, `gate_max_attempts` 1-3, `warmup_ceiling_seconds` at least 30, `warmup_probe_timeout_seconds` 1 up to the ceiling, and `verify_storage` a `bool`. `Posture` itself refuses a mode that is not a `PreflightGateMode`. Declared alongside a deprecated `preflight_*` setting with a different value, that setting is ignored and reported. |
| `artifact_validation_mode` | `"hard"` or `"soft"` (or `PreflightGateMode`). Anything else resolves to soft. |
| `preflight_gate_mode` (deprecated) | `"hard"` or `"soft"` (or `PreflightGateMode`). Anything else resolves to soft. |
| `preflight_gate_timeout_seconds` (deprecated) | `int`, 5-300 |
| `preflight_gate_max_attempts` (deprecated) | `int`, 1-3 |
| `preflight_warmup_ceiling_seconds` (deprecated) | `int`, at least 30 |
| `preflight_warmup_probe_timeout_seconds` (deprecated) | `int`, 1 up to the ceiling |
| `preflight_verify_storage` (deprecated) | `bool` (`"no"` is truthy) |
| `name` | `str` of letters, digits, `.`, `_`, `-` |
| `version`, `description` | `str` |
| `tags` | `dict[str, str]` or `None` |
| `passthrough_modules` | a set of module names, never a bare `str` (`"pandas"` would read as five letters) |

Other settings, such as `asset_validation_rules` and `preflight_warmup_mode`, are not checked. Only a class's own declarations are checked, so an inherited bad value is reported once, at the class that wrote it. A concrete `SqlApp` subclass also warns when `sql_client_class` is unset or not a `BaseSQLClient` subclass, unless it overrides client construction.

### Multiple Entry Points

If your connector needs more than one independently-triggerable workflow (e.g. metadata extraction *and* query mining), decorate each entry method with `@entrypoint` instead of overriding `run()`:

```python
from application_sdk.app import App, entrypoint, task

class SnowflakeApp(App):
    @entrypoint
    async def extract_metadata(self, input: ExtractionInput) -> ExtractionOutput:
        return await self.fetch_tables(input)

    @entrypoint
    async def mine_queries(self, input: MiningInput) -> MiningOutput:
        ...
```

Each `@entrypoint` method becomes its own Temporal workflow (`{app-name}:{entry-point-name}`). All entry points share the same `@task` methods, handler, and `AppContext`. Trigger a specific entry point via `POST /workflows/v1/start?entrypoint=<name>`.

`run()` and `@entrypoint` methods can also **coexist** in the same class — useful when migrating an existing `run()`-only app incrementally. `run()` is always the default entry point in that case.

See [Entry Points — Default entrypoint resolution](entry-points.md#default-entrypoint-resolution) for the full resolution rules.

Every entry point's contracts are a **public boundary**: a `FileReference` on one must declare its shape. See [Declaring artifact schemas](#declaring-artifact-schemas).

### Dynamic manifest (compute_manifest)

A static `manifest.json` is enough for most apps. An app that must **compute** its manifest per submission (placeholder fill-in, SQL generation, full DAG rewrite) overrides [`Handler.compute_manifest`](handlers.md#manifestinput-and-compute_manifest). The worker and the consolidated API host both call it; a multi-entry-point app branches on `input.entrypoint`.

> **Deprecated: the `core.py` hook.** The per-entry-point `app/<segment>/core.py` `compute_manifest` hook below is deprecated and will be removed in v4.0.0. It runs only on the worker, so an app that has one serves a different manifest depending on which host answers. For each entry point with a generated setup form, the worker's handler service logs a WARNING and emits a `DeprecationWarning` for its hook at startup, and the API host logs a WARNING that it never runs it. Move the body into `Handler.compute_manifest` and branch on `input.entrypoint`.

Migrating keeps the existing function: rename it so it is no longer discovered as a hook, and call it from the app's handler. `input.entrypoint` is the same entry point the hook was looked up for, so the worker serves the same manifest:

```python
# app/my_app.py, next to the App class, so the SDK discovers MyAppHandler
from typing import Any

from application_sdk.handler import DefaultHandler
from application_sdk.handler.contracts import ManifestInput

from app.asset_export_advanced.core import build_manifest as aea_manifest

_MANIFEST_BUILDERS = {"asset-export-advanced": aea_manifest}


class MyAppHandler(DefaultHandler):
    async def compute_manifest(self, input: ManifestInput) -> dict[str, Any] | None:
        build = _MANIFEST_BUILDERS.get(input.entrypoint)
        return None if build is None else await build(input.manifest, input.fe_inputs)
```

Returning `None` serves the generated manifest. To serve the app from the consolidated API host as well, the handler's imports must also pass `gen_app_api.py check`.

The deprecated hook is a module-level function in the entry point's package:

```python
# app/asset_export_advanced/core.py
async def compute_manifest(manifest: dict, fe_inputs: dict) -> dict:
    # `manifest` is the static manifest (already token-substituted);
    # `fe_inputs` is the decoded frontend form. Return the manifest to serve.
    ...
    return manifest
```

When the app defines it, a manifest request hands the static manifest plus the decoded `fe_inputs` to the hook and serves its return value; apps without the hook get the static manifest unchanged. Two transports carry `fe_inputs`, and the hook cannot tell them apart:

```
POST /workflows/v1/manifest          {"entrypoint": "<name>", "fe_inputs": {...}}   # preferred
GET  /workflows/v1/manifest?entrypoint=<name>&fe_inputs=<url-encoded-json>          # size-capped
```

The `core.py` hook runs on the worker only: the consolidated API host serves the handler, not `core.py`, and `gen_app_api.py check` refuses an app that has one. An app served by the host computes the manifest in its handler instead, with [`Handler.compute_manifest`](handlers.md#manifestinput-and-compute_manifest), which both the worker and the host call (a `core.py` hook for the same entry point wins on the worker).

The hook must be **`async def`** and return a `dict` — a sync `def` is not discovered and the route serves the static manifest unchanged (the worker names it in a startup WARNING when the entry point has a generated setup form). If the hook does CPU/IO-bound work (SQL generation, full DAG rewrite) it owns offloading that off the event loop via the SDK's `run_in_thread()` (never the shared default executor — see conformance rule P031). Exceptions are logged internally and surface as a generic `500` (no internals leaked). See [Entry Points — Per-entry-point handler and core modules](entry-points.md#per-entry-point-handler-and-core-modules) for the module-naming convention.

> **Use `POST` when you send `fe_inputs`.** On `GET`, `fe_inputs` rides in the query string and is bounded by the request line. The SDK rejects a decoded `fe_inputs` larger than **8 KB** with `413 Payload Too Large`, *before* the hook runs, so oversize surfaces as a clear error instead of an opaque truncation. That cap is not conservative padding: past **~64 KB of request line** the URL is silently mangled by the HTTP parser — the app receives a fragment and answers `200` on a corrupt value — which is strictly worse than a rejection. A near-"select-all" asset-export-advanced submission decodes to ~11 KB and hit exactly this (CSA-539). `POST` puts the payload in the body, where neither limit applies. `GET` remains supported and uncapped for requests that send no `fe_inputs` at all — static manifest fetches, the app playground, and AE/marketplace registration probes.

## Orchestration in run()

The `run()` method is where you compose tasks. It supports sequential, parallel, and conditional patterns:

```python
import asyncio

class MyConnector(App):
    @task(timeout_seconds=1800)
    async def fetch_databases(self, input: FetchDbInput) -> FetchDbOutput: ...

    @task(timeout_seconds=1800)
    async def fetch_schemas(self, input: FetchSchemaInput) -> FetchSchemaOutput: ...

    @task(timeout_seconds=3600)
    async def transform_data(self, input: TransformInput) -> TransformOutput: ...

    async def run(self, input: ExtractionInput) -> ExtractionOutput:
        # Sequential
        db_out = await self.fetch_databases(
            FetchDbInput(connection_id=input.connection_id)
        )

        # Parallel (asyncio.gather works inside run)
        schema_out, transform_out = await asyncio.gather(
            self.fetch_schemas(FetchSchemaInput(databases=db_out.databases)),
            self.transform_data(TransformInput(data=db_out.data)),
        )

        return ExtractionOutput(
            rows_extracted=schema_out.count + transform_out.count
        )
```

## TaskRegistry Auto-Discovery

You never register tasks or apps manually. When Python imports your `App` subclass:

1. `App.__init_subclass__` scans the class for `@task` methods.
2. Each task is registered in the global `TaskRegistry`.
3. The `App` subclass itself is registered in `AppRegistry`.
4. At startup, `create_worker()` reads both registries and configures the Temporal worker.

Both registries key by name, so a name collision fails at class definition rather than letting one claimant silently replace the other:

- Two distinct `@task` functions with the same task name raise `TaskDeclarationError` naming both methods. That includes a task of yours named like an inherited framework task (`upload`, `download`, `upload_refs`, `verify_refs`, `cleanup_files`, `cleanup_storage`, `merge_skipped_records`, `merge_fetch_failures`). Overriding an inherited task under its own method name is fine.
- A second class that resolves to an already-registered app `name` and `version` raises `AppVersionAlreadyRegisteredError` naming both classes' module paths. Re-running the same class statement (a module reload, or one file imported as both `__main__` and its package name) re-registers it instead. Tasks are registered per app name, not per version, so a different class registering another version of the name raises `TaskDeclarationError` if it implements a task the first one also declares. A test subclass of your app inherits its `name`, so give it a `name` of its own.

## Templates

The SDK provides pre-built `App` subclasses for common patterns. Override only the tasks you need to customize.

### SqlApp

Extracts metadata (databases, schemas, tables and columns) from SQL sources. Set the client and the SQL templates, and write one `map_*` function per entity; the default `run()` extracts those four entities in parallel, transforms each through its mapper, and verifies the output before publish (reference: atlan-mysql-app):

```python
from application_sdk.templates import SqlApp

class MyExtractor(SqlApp):
    sql_client_class = MyClient

    fetch_database_sql = "SELECT ..."
    fetch_schema_sql = "SELECT ..."
    fetch_table_sql = "SELECT ..."
    fetch_column_sql = "SELECT ..."

    def map_database(self, record, connection_qn):
        from pyatlan_v9.model.assets import Database
        return Database.creator(
            name=record["database_name"],
            connection_qualified_name=connection_qn,
        )

    # map_schema / map_table / map_column likewise. All four are required for
    # the default run(): the base ones raise Map*UnimplementedError.
```

The default `run()` never calls the view and procedure tasks: setting `fetch_view_sql` or `fetch_procedure_sql` alone extracts nothing. A connector that needs them, whose fetches must run in sequence, or that adds another entity overrides `run()` and calls the `extract_*` / `transform_*` tasks itself, ending in `finalize_extraction`. Views go through `map_table` (a View is a Table specialisation); procedures through `map_procedure`. The `SqlApp` class docstring lists that override surface, and the [SQL application guide](../guides/sql-application-guide.md) shows the hand-off to publish in an SDR deployment.

### Deprecated SQL templates

`SqlMetadataExtractor`, `SqlQueryExtractor` and `IncrementalSqlMetadataExtractor` are deprecated (removal in v4.0.0):

- **`SqlMetadataExtractor`**: subclass `SqlApp` as above.
- **`IncrementalSqlMetadataExtractor`**: subclass `SqlApp` and override `run()`, writing the incremental phases (marker, fetch, diff, state write) as `@task` methods. See [Step 3 of the upgrade guide](../upgrade-guide-v3.md#step-3-upgrade-incremental-sql-extraction).
- **`SqlQueryExtractor`**: still the target for query-log connectors, because `SqlApp` has no query-log capability yet (FND-4313). See [Step 2 of the upgrade guide](../upgrade-guide-v3.md#step-2-upgrade-sql-query-extraction).

### BaseMetadataExtractor

Deprecated (removal in v4.0.0): subclass `App` for a non-SQL source, or `SqlApp` for a SQL source. It is `App` plus the deprecated `upload_to_atlan` task.

## Offloading Blocking Work (`run_in_thread` and auto-holds)

Connector code runs on Temporal's asyncio event loop, so a blocking call (a sync database driver, a filesystem read, a vendor SDK without async support) must not run on the loop itself.

**Use an async-native library first** (`httpx`, `asyncpg`, `aiomysql`, `aioboto3`), then the SDK's own async helpers (`self.context.storage`, `self.context.state`). An async call stops cleanly at its `await` when the task is cancelled. `run_in_thread` is the **last resort**, for a call with no async alternative, because a thread cannot be stopped from outside (see [ADR-0010](../adr/0010-async-first-blocking-code.md)).

When there is no alternative, offload the call with `run_in_thread` — reachable as `self.run_in_thread(...)`, `self.task_context.run_in_thread(...)`, or the module-level `application_sdk.execution.heartbeat.run_in_thread` — and give it its own driver-level timeout:

```python
# The connection was opened with a statement/socket timeout, so the call returns on its own.
rows = await self.run_in_thread(cursor.execute, sql)
```

Every offload is automatically wrapped in a **progress hold** (ADR-0018), so the stall watchdog never reads a legitimately long blocking call as a stall and false-kills it. There is nothing to do at the call site — a long blocking call behaves exactly as it did before the watchdog existed:

- `run_in_thread` holds are **unbounded**. The SDK does not invent a duration for somebody else's blocking call, so the watchdog is inactive for the call's whole duration and the activity's duration bound is the only thing still holding it.
- `run_fault_isolated` holds are **bounded by that call's own `timeout`** (the wall-clock kill it already enforces), and unbounded when `timeout=None`, matching its "wait forever" semantics.

To give a blocking call a real bound instead of the unbounded default, wrap the offload in `holding_progress(label, timeout=...)` — declaring how long you would let this one call run before you would rather it failed. A wedged call is then caught at `timeout` plus the no-progress budget rather than at the duration backstop:

```python
async with self.holding_progress("full table scan", timeout=7200):
    rows = await self.run_in_thread(cursor.execute, sql)
```

`timeout` is **not** a prediction of how long the call takes. Err generous: too generous only delays detection toward the backstop, while too tight kills a healthy run — and because stall kills retry, a too-tight allowance burns the same wasted work up to three times.

**Inside a `holding_progress` block the automatic holds stand down**, so the allowance you declared is what governs. The example above lapses at 7200s rather than inheriting an unbounded auto-hold that would outlive it — the SDK never adds a vouch that outlives the one you asked for. (An offload running concurrently in a task that never entered the block is still auto-held.)

**A cancel does not stop the thread.** When the awaiting coroutine is cancelled — by Temporal, or locally by `asyncio.timeout` or a failing `TaskGroup` sibling — it raises `CancelledError`, but Python cannot stop the thread doing the blocking work from outside: it runs on, holding its memory and CPU, while the worker starts its next activity. `is_cancelled()` reports a request to stop, not that anything stopped. The thread has to stop itself:

- **A long loop** (rows, files, partitions) checks `self.is_cancelled()` every few seconds and returns when it is `True`. Inside the offloaded thread it reports both the activity's cancel and its own call being abandoned, and only that call: a caller that catches its own timeout and carries on is not affected. Business code with no `self` calls `is_cancelled()` from `application_sdk.execution.heartbeat`.
- **A single long driver call** (one big `cursor.execute`) never reaches a check. Register the driver's cancel on the call's handle instead — `current_cancel_handle().set(cursor.cancel)` from inside the thread, or bind one with `CancelHandle.bind` — and `run_in_thread` fires it when the caller stops waiting. See [Tasks → Cancelling a blocking call at the driver](tasks.md#cancelling-a-blocking-call-at-the-driver).
- **Every blocking call** still needs a driver-level timeout, so a call nobody cancels cannot hang forever.

Temporal delivers a server-side cancel to the worker in a heartbeat response. A task declared with `heartbeat_timeout_seconds=None` never heartbeats, so it never receives a server-side cancel. `is_cancelled()` still turns `True` when its start-to-close timeout elapses (plus a small buffer): the Temporal worker runs its own local start-to-close timer and cancels the activity without a heartbeat. A local cancel (`asyncio.timeout`, `TaskGroup`) is unaffected.

For opaque *async* calls (the connector's own async client) there is no SDK-owned seam to auto-hold, so wrap those in `holding_progress` directly. Expect to need it: interleaved streaming reads (fetch a page, write a batch, repeat) are already covered by the SDK's own writer and transfer loops, but almost every connector makes at least one genuinely opaque single call — one large metadata query, one slow list/export that returns everything at once.

See [Progress and Stalls](progress-and-stalls.md) for the whole picture — what counts as
progress, how to size the allowance from your own data, and how to read the report the
watchdog produces for your app — and [ADR-0018](../adr/0018-progress-aware-heartbeat.md)
for the design.

## Lifecycle Hooks

### on_complete

Called after `run()` finishes, whether it succeeded or raised an exception:

```python
class MyConnector(App):
    async def run(self, input: ExtractionInput) -> ExtractionOutput: ...

    async def on_complete(self) -> None:
        await self.notify_downstream()
        await super().on_complete()  # preserves built-in file/storage cleanup
```

Whether the built-in cleanup runs is `APPLICATION_SDK_ENABLE_CLEANUP_INTERCEPTOR`, read once when the worker starts and pinned on each run at its first workflow task. A run keeps the value it started with wherever it continues or replays, so changing the variable on a rollout affects new runs only. The event interceptor's `APPLICATION_SDK_ENABLE_EVENT_INTERCEPTOR` is pinned the same way. Outside a workflow (a direct `on_complete()` call in a unit test), the variable is read at the call.

### Run Scratch Directory (`self.run_scratch_dir`)

`self.run_scratch_dir` is the run's local scratch directory, e.g.
`./local/tmp/artifacts/apps/my-app/workflows/wf-123/run-456`
(`{TEMPORARY_PATH}/artifacts/apps/{app}/workflows/{workflow_id}/{run_id}`). Use it
for files a run writes locally, instead of `tempfile.gettempdir()`:

- It is the **same string in `run()` and in every `@task` of the run**, so a path
  the workflow builds and passes to a task is the one the task writes to.
- `cleanup_files` **removes it** when the run ends (the default `on_complete`), so
  nothing is left on the worker's disk. The system temp dir is never cleaned.
  `cleanup_files` reaches only the worker it runs on, and does not run at all
  when the run is terminated or times out, so every worker that ran one of the
  run's tasks, even one whose attempts all failed, also removes its own copy
  within about a minute of the run closing. A worker that shuts down removes
  the copies of runs that have closed and keeps those of runs still open.
- It is **safe in workflow code**: it is computed from the run's identity with
  string-only `os.path` calls. `tempfile` is refused by the workflow sandbox.
- It sits under `TEMPORARY_PATH`, so a file under it maps to an object-store key
  like every other `./local/tmp/...` path.

```python
async def run(self, input: MyInput) -> MyOutput:
    output_dir = os.path.join(self.run_scratch_dir, "extract")  # string only
    return await self.extract(ExtractInput(output_dir=output_dir))

@task(timeout_seconds=600)
async def extract(self, input: ExtractInput) -> ExtractOutput:
    os.makedirs(input.output_dir, exist_ok=True)  # create it in the task
    # A fresh directory per attempt, still removed with the run:
    attempt_dir = tempfile.mkdtemp(prefix="extract-", dir=input.output_dir)
    ...
```

The directory is not created for you. Create it in a task; never in `run()`,
because workflow code must not touch the filesystem. Reading the property outside
`run()` or a task raises `AppContextError`. A workflow ID that would place the
directory outside `TEMPORARY_PATH` (`..` segments) raises `RunTempDirEscapeError`.

Conformance rule P067 flags `tempfile.gettempdir()`, and `tempfile.mkdtemp` /
`mkstemp` with no `dir=`, in app code.

### Built-in Cleanup Tasks

Two cleanup tasks and two transfer tasks are available on every `App`:

- `upload(UploadInput(...))` — pushes a local file or directory to object storage. Routes to the Atlan-owned `atlan-objectstore` (`infra.upstream_storage`) in SDR deployments and to the customer-owned `objectstore` (`infra.storage`) otherwise — see the three wirings below. This is the explicit hand-off step that downstream Atlan system apps (publish, lineage, quality) consume. See [file-reference.md](file-reference.md) and [ADR-0014](../adr/0014-two-store-storage-architecture.md).
- `download(DownloadInput(...))` — pulls a file or directory from object storage to a local path.

**Three store wirings, not two.** `UPSTREAM_OBJECT_STORE_NAME` reaches
`upload()` in three shapes, and the third is the common one in Atlan-hosted
deployments:

| Wiring | `upstream_storage` | What `upload()` does |
|---|---|---|
| **SDR** — a distinct `atlan-objectstore` component | a second, distinct store | hands artifacts across the boundary to Atlan's bucket |
| **In-cluster** — the charts point both store names at the app's one object-store component | *is* `infra.storage` (the same object) | one write, to that one bucket; no self-copy |
| **Absent** — local dev / CI ship only the deployment binding | `None` | falls back to `infra.storage` |

Ask `self.context.single_store` for the topology, never
`upstream_storage is None`: on the in-cluster wiring the upstream handle exists
*and* is the deployment store, so the `None` test reports two stores where there
is one. `single_store` is `True` for the second and third rows, and it compares
the handles startup actually built — so it cannot disagree with how `upload()`
routes. Setting `ENABLE_ATLAN_UPLOAD=true` on the in-cluster wiring asks for a
hand-off across a boundary that is not there; startup logs a `WARNING` and
continues, writing to the one store.

`single_store` is **activity-scoped**: only the activity-side context carries
store handles, so reading it from workflow code raises
`SingleStoreUnknownInWorkflowError` rather than answering `True` for every
deployment — including a two-store SDR one — from a context that holds no
stores. When workflow code needs to branch on the topology, return the verdict
from a `@task` on its Output contract and branch on that value; a replayed
workflow then sees what the original run recorded.

**`upload()` does not require the files on the calling pod.** When `local_path`
is absent — a cross-pod hand-off where the tasks that produced the tree ran on
other workers, or a caller that only has a `FileReference` — pass
`UploadInput(ref=...)` and the upload streams from the deployment store at
`ref.storage_path` instead of the local filesystem. Pass `storage_path` too to
pin the destination and the copy is key-preserving; leave it off and the
artifacts land under the canonical run prefix for the tier. A key-preserving
copy whose source and destination are the same object is recognised as already
satisfied (`reason="skipped:same_object"`) rather than moving bytes — but a
`ref` pointing at a key that was never written still fails loudly with
`StorageNotFoundError`. A partially-present local directory gets both — the
local files plus anything present only in the store — but only when the
destination is a *different* store (an SDR hand-off to the upstream store);
within a single store the local tree stays authoritative. See
[file-reference.md](file-reference.md) and
[ADR-0014](../adr/0014-two-store-storage-architecture.md).

Both transfer tasks validate the bytes they move. An upload confirms the local file did not shrink while it was read and that the store recorded what was sent, and records a `{key}.sha256` sidecar; a download confirms it wrote as many bytes as the store declared and, when a sidecar exists, that the content hashes to it. An artifact whose producer died mid-write therefore fails at the transfer boundary with a non-retryable `StorageIntegrityError` naming the file and both digests, rather than reaching a parser as an unattributable `Malformed JSON`. The checks live in the transfer primitives, so every path — these tasks, `FileReference` persist/materialize, prefix transfers, the writer chunk uploads — is covered by the same code. When `download_file` cannot write because the local volume is full (`ENOSPC` / `EDQUOT`), it raises `StorageDiskFullError`, which is both a `DiskFullError` and a `StorageError`; above the chunking threshold, `download_file_chunked` (and so `download_prefix`) still reports the same condition as a plain `StorageError`. See [storage.md](storage.md#transfer-integrity) and [Running out of disk](storage.md#running-out-of-disk).

**Writer output is staged, then published at `close()`.** A `Writer` (parquet, JSON) never writes into its output directory directly — it writes into a private staging tree (a sibling directory, not inside the output) and publishes into the output directory in one step when `close()` returns. Files produced by that writer are therefore absent from the output directory until `close()` completes; a writer that is cancelled or fails before `close()` publishes nothing. This is what stops a cancelled attempt's orphaned writer from colliding with, or being adopted into, a retry's output. The published filenames and object-store keys are unchanged — only the timing of when files appear in the output directory moves to `close()`. Note that publishing only *adds*: content already sitting in a reused output directory is left in place, and a deferred writer's `FileReference` walks the whole directory, so it adopts that content too.

- `cleanup_files()` — removes tracked `FileReference` local paths from task outputs, **then** convention-based temp directories (using `input.extra_paths` if provided, otherwise `ATLAN_CLEANUP_BASE_PATHS`, otherwise the default temp path).
- `cleanup_storage()` — removes object store artifacts by tier. Its tracked refs are the ones the worker it runs on tracked, plus `StorageCleanupInput.file_refs`: the stored refs the workflow read off every task's input and result, which the default `on_complete()` fills in. A ref a task on another worker (another replica, a `pool=` queue) wrote is therefore cleaned up too, and a durable ref from another worker still protects its key. The workflow passes at most 2000 refs, durable ones first; in a run with more, a `TRANSIENT` ref left out is deleted only when the cleanup runs on the worker that tracked it.
  - `StorageTier.TRANSIENT` refs are always removed, except a key that a `RETAINED` or `PERSISTENT` ref in the same run also points at (the same file key, its `.sha256` sidecar, or a key under a durable directory ref). The durable tier wins: that key is counted in `skipped_count` and a WARNING names the clash.
  - `StorageTier.PERSISTENT` refs are always left untouched.
  - `StorageTier.RETAINED` refs under the run-scoped prefix are removed **only** when `input.include_prefix_cleanup=True` is set (opt-in); otherwise they are left untouched.
  - Tracked refs tagged `store=UPSTREAM` are skipped: their bytes are in the upstream store, and cleanup deletes only from the deployment store. The opt-in run-prefix sweep does not consult refs: every deployment key under the run's own prefix is the run's, including the deployment copy `App.upload` dual-writes in a two-store deployment.
  - Keys under `persistent-artifacts/`, `connection-cache/` or `argo-artifacts/` (`PROTECTED_STORAGE_PREFIXES`) are never deleted, whatever the tier.

Both are called automatically by the default `on_complete()` implementation. Do not call them directly from `run()` — the cleanup contract is tied to workflow completion, not mid-run state.

### The deployment object store is required

`_create_infrastructure` builds the deployment store (binding `objectstore`, or
`DEPLOYMENT_OBJECT_STORE_NAME`) in every Dapr run mode. If the component is absent it
raises `DeploymentObjectStoreMissingError`, a `StorageBindingNotFoundError` subclass
with audience `APP_OWNER` whose message names the fix: set `deploy.dapr.objectstore`
to `true` in the app contract and redeploy. See
[Configuration](../configuration.md#the-deployment-object-store-is-required).

### SDR: Object-Store Access Preflight

When an app runs in **Self-Deployed Runtime (SDR) mode** (`ENABLE_ATLAN_UPLOAD=true`), the SDK
verifies read + write access to every configured object store at boot time, before the Temporal
worker accepts any connections. This catches misconfigurations that would otherwise cause every
workflow run to fail deep inside the task graph.

**When it runs:** `verify_object_store_access` is called once inside `_create_infrastructure`
immediately after the stores are constructed. It is a no-op in all other run modes.

**What it checks:**

| Store | Binding name | Required |
|---|---|---|
| Deployment store | `objectstore` | Always |
| Upstream Atlan store | `atlan-objectstore` | Always in SDR — hard-fail if absent |

A deployment whose two store names resolve to one component is probed **once**,
as the deployment store: the upstream handle is that same bucket, so a second
round-trip against it buys nothing. The hard-fail on a genuinely absent upstream
component is unchanged.

For each store a round-trip probe is executed: write a sentinel object → `HEAD` the object →
delete it. Delete is best-effort — a delete failure is logged at WARNING but does not fail the
probe. A missing upload permission, wrong credentials, or unreachable endpoint surfaces here
rather than mid-run. Each probe is bounded by `ATLAN_SDR_PREFLIGHT_TIMEOUT_SECS` (default: 30 s);
a blackholed endpoint times out instead of stalling the boot indefinitely.

**Failure mode:** any probe failure raises `ObjectStorePreflightError`, which propagates out of
`_create_infrastructure` and is caught by `main()` before the process exits non-zero. The error
message lists each failing store with a classified cause and a one-line remediation hint:

```
Object-store access check failed (1 store(s) with errors):
  * deployment store (binding: 'objectstore'): write failed [permission denied]
    Cause: 403 Forbidden ...
    Hint:  The credentials are valid but lack the required read/write/delete
           permissions on this bucket. Grant the IAM/ACL permissions needed
           for get, put, and delete operations.
```

**Error classification:**

| Classifier | Triggering signals | Meaning |
|---|---|---|
| `permission denied` | HTTP 403, `AccessDenied`, `Forbidden`, `not authorized` | Valid credentials, missing IAM/ACL permissions |
| `invalid credentials` | HTTP 401, `InvalidAccessKeyId`, `SignatureDoesNotMatch`, `unauthenticated` | Wrong/expired access key or secret |
| `connectivity / unknown` | Timeout, network error, bucket not found | Endpoint URL, bucket name, or network unreachable from this pod/host |

Interactive SDR preflight (`sdr:preflight_check`) maps those buckets onto existing taxonomy leaves so routing and retry match the cause, not a single retryable outage:

| Role + bucket | Leaf | Audience | Retryable |
|---|---|---|---|
| Either role, `permission denied` | `AppPermissionDeniedError` | USER | no |
| Either role, `invalid credentials` | `AuthError` | USER | no |
| Deployment store, `connectivity / unknown` | `SourceUnavailableError` | USER | yes |
| Upstream Atlan upload proxy, `connectivity / unknown` | `DependencyUnavailableError` | PLATFORM | yes |

Customer-facing `suggested_action` is kept on every leaf. A failed object-store probe downgrades a `READY` or `PARTIAL` verdict to `NOT_READY`, the same rule the preflight gate applies, and pins the aggregate `PreflightOutput.error` / `message` banner to that object-store row — not the first failed check overall, which can be a non-fatal secret-store row. A verdict the handler already returned `NOT_READY` keeps its own reason and banner.

**Timeout override:**

```bash
ATLAN_SDR_PREFLIGHT_TIMEOUT_SECS=60  # increase for slow networks
```

**Programmatic access:**

```python
from application_sdk.storage import verify_object_store_access, ObjectStorePreflightError
```

Both symbols are exported from `application_sdk.storage`. The function is normally called by
the SDK boot path — connectors do not need to call it manually.

### SDR: Binding Secret Resolution (`auth.secretStore` + `secretKeyRef`)

Dapr component YAMLs for the deployment and upstream object stores can carry credentials
either inline (``value:``) or via a ``secretKeyRef:`` that names a secret in the component's
``auth.secretStore``.  On the secure k8s SDR path the chart deliberately omits the matching
environment variables and resolves credentials only through the secret store.

At startup ``_create_infrastructure`` (in ``application_sdk.infrastructure._bootstrap``) reads each store's
``secretKeyRef`` entries via ``read_binding_secret_refs``, fetches the referenced secrets from
the Dapr sidecar (``_fetch_binding_secrets``), and hands them to the synchronous store
factories (``create_store_from_binding*``) as the ``secrets=`` keyword.  The same secrets are
also published to a process-wide registry (``set_fetched_binding_secrets``) so sync consumers
constructed later — ``DaprCredentialVault.__init__`` is the canonical case — resolve the
binding against the same values instead of falling back to env-only resolution and reaching
a different verdict.

Resolution order per field: the fetched secret map wins; environment variables are the
fallback (Docker Compose / ``secretstores.local.env`` shape); a ``secretKeyRef`` that neither
source holds marks the binding broken (``StorageBindingBrokenError``).

The ``secrets=`` parameter is keyword-only and optional, so existing call sites and the
public sync API are unchanged.  Secret values are never logged — the startup resolution log
emits ``endpoint_configured=<bool>`` rather than the resolved endpoint.

### SDK built-in workflow: `sdk:store-assert`

Every worker built by `create_worker` also registers `sdk:store-assert`; no
handler is needed. It exists for system-app e2e (see
`docs/standards/connector-ci-e2e.md`): the harness appends it as a DAG node on the
app's own task queue. There it checks claims of the form `prefix → ABSENT | PRESENT
| COUNT == n | RECORDS` against the worker's deployment object store, and returns a
verdict made of counts and booleans. `RECORDS` counts the rows in the parquet,
JSONL or Avro files under a prefix, optionally only rows meeting field conditions.

It is registered everywhere, so worker start-up is the same on every tenant, but
it is gated at run time. Unless the pod has `ATLAN_STORE_ASSERT_ENABLED=true`, the
node touches nothing and returns `enabled=False`. The SDK's e2e install sets that
variable for the one tenant it installs to, through `deploy.env_overrides`; a
customer tenant never has it. When enabled:

- It never writes or deletes. `ABSENT`, `PRESENT` and `COUNT` only LIST, plus one
  HEAD for `ABSENT`. `RECORDS` also reads the parquet, JSONL or Avro files under its
  prefix, one at a time: at most 1,000 files, 128 MiB per file and 512 MiB per
  check. It returns counts, never values.
- Parquet checks load pyarrow only when they run, so pyarrow stays an optional
  extra. On a worker without it, a parquet check fails with a clear message.
- Avro checks load fastavro the same way; the app installs it. On a worker
  without it, an Avro check fails with a clear message.
- Prefixes must sit strictly below `artifacts/apps/`, `persistent-artifacts/`,
  `connection-cache/` or `system_apps/`.
- One run checks at most 20 prefixes and scans at most 10,000 keys per prefix.

Its workflow type and activity name are reserved: an app that registers either
fails at worker startup.

### SDR: Interactive Activity Timeouts

The three interactive SDR operations (`sdr:test_auth`, `sdr:preflight_check`, `sdr:fetch_metadata`)
run as Temporal activities. Each is bounded by a `schedule_to_close` cap (ticks even when no worker
is polling, so a request to an offline worker fails instead of hanging) and a `start_to_close` cap
(bounds in-flight execution once a worker picks it up). The defaults are deliberately generous —
SDR handlers resolve credentials from a customer-side secret store and probe the customer's own
network — and each cap is env-tunable so a deployment fronting an especially slow store can raise it
without an SDK release. All follow the `ATLAN_` prefix convention (ADR-0009), matching
`ATLAN_SDR_PREFLIGHT_TIMEOUT_SECS`.

| Env var | Default (s) | Who sets it | Bounds |
|---|---|---|---|
| `ATLAN_SDR_AUTH_SCHEDULE_TO_CLOSE_SECONDS` | 60 | Deployment / operator | `test_auth` total wall-clock |
| `ATLAN_SDR_AUTH_START_TO_CLOSE_SECONDS` | 55 | Deployment / operator | `test_auth` in-flight run |
| `ATLAN_SDR_PREFLIGHT_SCHEDULE_TO_CLOSE_SECONDS` | 120 | Deployment / operator | `preflight_check` total wall-clock |
| `ATLAN_SDR_PREFLIGHT_START_TO_CLOSE_SECONDS` | 110 | Deployment / operator | `preflight_check` in-flight run |
| `ATLAN_SDR_METADATA_SCHEDULE_TO_CLOSE_SECONDS` | 150 | Deployment / operator | `fetch_metadata` total wall-clock |
| `ATLAN_SDR_METADATA_START_TO_CLOSE_SECONDS` | 140 | Deployment / operator | `fetch_metadata` in-flight run |

Invariant: `start_to_close < schedule_to_close` in each pair, so at least one retry attempt fits
inside the schedule cap. An inverted override is logged as a WARNING at worker start so the misconfig
is visible before the worker accepts work. These activities set **no** `heartbeat_timeout` — they run
a single handler call and never call `activity.heartbeat()`, so a heartbeat cap would hard-limit
runtime; `start_to_close` is the correct in-flight bound.

### Preflight Gate Posture

Distinct from the SDR object-store preflight above, a connector can run a `preflight_check`
handler at the start of every extraction workflow, before any of its own tasks. Enforcement is a **gate** property,
not a handler property: the handler always returns the honest verdict, and the gate decides what
to do with a `NOT_READY` verdict. The posture is the `gate_mode` of the app's declared
`preflight_posture` (see [Declaring the posture](#declaring-the-posture)):

- **soft** (default): never blocks — a `NOT_READY` verdict lets the run proceed and is emitted as
  `outcome="would_block"` (with `gate_mode="soft"` and the per-check `check_matrix`) on the gate
  outcome event. The verdict is always reported, so connector-pulse can rank apps by how often they
  *would* have blocked real runs — that list is the "checks are ready to enforce" queue.
- **hard**: blocks the run when the verdict is `NOT_READY` (raises `PreflightFailed`) and the
  failure it is attributed to is one the customer can act on — see the next section. This is the
  opt-in for apps whose checks are trusted to gate real runs.

```python
from application_sdk.handler.contracts import PreflightGateMode
from application_sdk.preflight.policy import Posture


class MyConnector(App):
    preflight_posture = Posture(gate_mode=PreflightGateMode.HARD)  # checks are trusted to block runs
```

#### Declaring the posture

Every per-app preflight setting is one field of a single `Posture`
(`application_sdk.preflight.policy`), declared as `preflight_posture`. Each field defaults to the
SDK default, so an app names only what it changes. The same value is what the gate's decision,
`gate_action()`, reads.

| `Posture` field | Default | Replaces the deprecated ClassVar |
|---|---|---|
| `gate_mode` | `PreflightGateMode.SOFT` | `preflight_gate_mode` |
| `warmup_mode` | `PreflightGateMode.SOFT` | `preflight_warmup_mode` |
| `gate_timeout_seconds` | `150` (clamped 5-300) | `preflight_gate_timeout_seconds` |
| `gate_max_attempts` | `2` (clamped 1-3) | `preflight_gate_max_attempts` |
| `warmup_ceiling_seconds` | `600` (floor 30, no cap) | `preflight_warmup_ceiling_seconds` |
| `warmup_probe_timeout_seconds` | `10` (floor 1, at most the ceiling) | `preflight_warmup_probe_timeout_seconds` |
| `verify_storage` | `False` | `preflight_verify_storage` |

The seven ClassVars still work until v4.0.0. A class that sets one gets a `DeprecationWarning`,
and its posture is the one it inherits with those fields replaced. A class that declares
`preflight_posture` gets the seven names set from it, so code that reads
`MyConnector.preflight_gate_mode` still sees the declared mode. Migrating is mechanical:

```python
# Before (deprecated)
class MyConnector(App):
    preflight_gate_mode = "hard"
    preflight_gate_timeout_seconds = 250
    preflight_gate_max_attempts = 1

# After
class MyConnector(App):
    preflight_posture = Posture(
        gate_mode=PreflightGateMode.HARD,
        gate_timeout_seconds=250,
        gate_max_attempts=1,
    )
```

Declare one form per class, not both: when both are declared, `preflight_posture` wins and a
deprecated setting with a different value is reported at class definition. A subclass that
declares nothing keeps its parent's posture.

`one_workflow_per_connection` is not part of the posture: it maps entrypoints to the automation
engine's app names, and it blocks in every posture, so the gate's decision never reads it (see
[One published workflow per connection](#one-published-workflow-per-connection)).

#### What hard mode covers

Hard mode applies to every outcome the gate can attribute to the **source**, not only a
`NOT_READY` verdict. Failures of the gate's own **plumbing** always fail open, in both postures —
a platform blip must not fail a healthy run. The gate stamps which of the two happened as
`gate_classification` on the outcome event, so the two are separable downstream.

Every outcome row the gate decided on also says what it did with the run: `gate_decision` is
`blocked` or `proceeded`, and `gate_decision_reason` names why (`soft_posture`,
`blocking_category`, `non_blocking_category`, `warmup_posture`, `gate_broken`, and so on). A
`NOT_READY` verdict reads the same whether the run stopped or went on, so read the decision rather
than the verdict. Only the worker gate writes these two keys: `/check` and the SDR test-connection
return the handler's verdict and decide no run.

Among source-attributed outcomes, hard mode blocks only on a failure the customer can act on: the
attributed `FailureDetails.category` (`details[0]`, the failure the row's `reason` names) must be
one of <!-- gate-policy:blocking -->`AUTH`, `PERMISSION`, `NOT_FOUND`, `INVALID_INPUT`, `PRECONDITION`, `RATE_LIMITED`, `SOURCE_UNAVAILABLE`<!-- /gate-policy --> (`policy.BLOCKING`). Anything else
is reported as `would_block` and the run proceeds, as in soft mode. Hard mode **never** blocks on
<!-- gate-policy:never-blocking -->`CANCELLED`, `TIMEOUT`, `DEPENDENCY_UNAVAILABLE`, `RESOURCE_EXHAUSTED`<!-- /gate-policy --> (`policy.NEVER_BLOCKING`): waiting
or the platform fixes those, not the customer. An
untyped `NOT_READY` verdict is attributed to `PRECONDITION`, so it still blocks.

<!-- gate-policy:retried -->`RATE_LIMITED`, `SOURCE_UNAVAILABLE`<!-- /gate-policy --> block only on the gate's
**final attempt** (`policy.RETRIED`), each under its own reason: an outage is for the source's operator to
fix, an exhausted rate limit for whoever is spending it. On an earlier attempt a hard gate raises
the retryable `PreflightNoVerdict` marker instead and emits no row, so a source that was
unreachable or rate-limited for a moment gets the next attempt
(`Posture.gate_max_attempts`, default 2) to answer `READY`. Soft mode never retries, because it
never blocks. A source that is **cold** rather than down (a paused warehouse, a queued cluster)
must not raise `SOURCE_UNAVAILABLE` for that: it reports `COLD`, `WARMING` or `QUEUED` from
`Handler.warmup`, which the gate polls and the warmup posture decides (see
[Waiting for a warmup](#waiting-for-a-warmup-opt-in)).

When a verdict has several failed checks and no aggregate `result.error`, `details[0]` is the most
decisive one: the first in a deterministic blocking category
(<!-- gate-policy:deterministic-blocking -->`AUTH`, `PERMISSION`, `NOT_FOUND`, `INVALID_INPUT`, `PRECONDITION`<!-- /gate-policy -->), else the first in
<!-- gate-policy:retried -->`RATE_LIMITED`, `SOURCE_UNAVAILABLE`<!-- /gate-policy -->, else the first typed error. So an unreachable or timed-out row listed
ahead of a failed login cannot let a run proceed on bad credentials. An aggregate `result.error` is
always the attributed failure. HTTP `/check` and SDR attribute the same failure.

The category policy is data, in `application_sdk.preflight.policy`: the sets above and
`policy.describe()`, which gives each category's behaviour in every posture. The table below is
generated from it (`uv run python -m application_sdk.preflight._policy_docs`), and a unit test
fails when it is stale. It covers an attributed failure, whether returned or raised; the outcome
table after it covers the gate's other exits.

Both tables are one decision: `policy.gate_action(verdict, posture, attempt)`, a pure function that
returns `BLOCK`, `PROCEED` or `DEFER` (the `PreflightNoVerdict` retry) and the row that decided
(`GateReason`). Its rows include the exits that never read a category: an unidentifiable connection
and a second published workflow block in every posture, the gate's own plumbing and the deprecated
fail-open raise always proceed, a warmup that is `UNAVAILABLE` or reaches its ceiling follows
`preflight_warmup_mode` alone, and a failed storage probe retries until the final attempt. It decides
only whether a started run goes on: the verdict still comes from the handler, and `/check` never
calls it.

<!-- gate-policy:table -->
| Category | soft | hard, earlier attempt | hard, final attempt | raised from `warmup` |
| -- | -- | -- | -- | -- |
| `AUTH` | report `would_block` | **block** | **block** | ends the wait |
| `PERMISSION` | report `would_block` | **block** | **block** | ends the wait |
| `NOT_FOUND` | report `would_block` | **block** | **block** | ends the wait |
| `INVALID_INPUT` | report `would_block` | **block** | **block** | polled again |
| `PRECONDITION` | report `would_block` | **block** | **block** | polled again |
| `RATE_LIMITED` | report `would_block` | retry (`PreflightNoVerdict`) | **block** | polled again |
| `SOURCE_UNAVAILABLE` | report `would_block` | retry (`PreflightNoVerdict`) | **block** | polled again |
| `CANCELLED` ¹ | report `would_block` | report `would_block` | report `would_block` | polled again |
| `TIMEOUT` | report `would_block` | report `would_block` | report `would_block` | polled again |
| `ALREADY_EXISTS` | report `would_block` | report `would_block` | report `would_block` | polled again |
| `DEPENDENCY_UNAVAILABLE` ¹ | report `would_block` | report `would_block` | report `would_block` | polled again |
| `RESOURCE_EXHAUSTED` ¹ | report `would_block` | report `would_block` | report `would_block` | polled again |
| `DATA_INTEGRITY` | report `would_block` | report `would_block` | report `would_block` | polled again |
| `INTERNAL` | report `would_block` | report `would_block` | report `would_block` | polled again |
| `UNIMPLEMENTED` | report `would_block` | report `would_block` | report `would_block` | polled again |

¹ In the pre-3.35 fail-open set: raised from `preflight_check`, it fails open with a deprecation warning (`deprecated_fail_open`) until 3.40.0, and never blocks after.
<!-- /gate-policy -->

| Gate outcome | `gate_classification` | soft | hard |
| -- | -- | -- | -- |
| Verdict `READY` (or the deprecated `PARTIAL`) | — | proceed | proceed |
| Verdict `NOT_READY` | — | report `would_block` | **block** on a blocking category (<!-- gate-policy:retried -->`RATE_LIMITED`, `SOURCE_UNAVAILABLE`<!-- /gate-policy -->: final attempt only, earlier attempts retry), else `would_block` |
| Probe overran the budget (`TIMEOUT`) | `source_unverifiable` | report `would_block` | report `would_block` |
| Handler raised any error outside the row below | `source_unverifiable` | report `would_block` | **block** on a blocking category (<!-- gate-policy:retried -->`RATE_LIMITED`, `SOURCE_UNAVAILABLE`<!-- /gate-policy -->: final attempt only, earlier attempts retry), else `would_block` (an untyped crash is `INTERNAL`) |
| Handler raised a typed leaf in the pre-3.35 fail-open set (<!-- gate-policy:deprecated-fail-open -->`CANCELLED`, `DEPENDENCY_UNAVAILABLE`, `RESOURCE_EXHAUSTED`<!-- /gate-policy -->; `RATE_LIMITED` left it in FND-3774), until <!-- gate-policy:removed-in -->3.40.0<!-- /gate-policy --> | `deprecated_fail_open` | fail open, deprecation warning | fail open, deprecation warning |
| Temporal killed a running attempt that left evidence in an earlier attempt | `source_unverifiable` | report `would_block` | **block** on the evidence's category, else `would_block` |
| Temporal killed a running attempt that left no evidence (`START_TO_CLOSE`, `HEARTBEAT`; `TIMEOUT`) | `frame_lost` | report `would_block` | report `would_block` |
| Credential provably absent (the secret store answers not-found, or the object store still has no credential config after its re-read ladder) | `source_unverifiable` | report `would_block` | **block** on the credential error's category, else `would_block` |
| Credential lookup failed for another reason | `gate_broken` | fail open | fail open |
| Secret-store outage in the gate's own resolution | `gate_broken` | fail open | fail open |
| No worker ever ran the attempt (`SCHEDULE_TO_START`) | `gate_broken` | fail open | fail open |
| The workflow cancelled the gate activity (`CancelledError`) | `gate_broken` | fail open | fail open |
| Gate skipped (replay, source-less app) | `not_run` | `skipped` | `skipped` |

The line is drawn by **who raised**, not by the error's category, with the one time-boxed
exception in the `deprecated_fail_open` row. Anything that escapes
`preflight_check` is the handler's statement about the source if typed, or an app fault if not,
and the mode applies to both — a handler cannot declare its source to be plumbing by raising a
`DependencyUnavailableError`. A verdict is reached on the attempt the fault happens on, except that
a hard gate gives <!-- gate-policy:retried -->`RATE_LIMITED`, `SOURCE_UNAVAILABLE`<!-- /gate-policy --> its
remaining attempts first.

One exception runs for a single release train. Before 3.35 the gate treated a raised leaf in the
`DEPENDENCY_UNAVAILABLE`, `RATE_LIMITED`, `RESOURCE_EXHAUSTED` or `CANCELLED` categories as its own
plumbing and failed open (`RATE_LIMITED` left this train in FND-3774 and now retries, then blocks), and every hard-mode app that predates this rule documents and tests that
idiom. Until <!-- gate-policy:removed-in -->3.40.0<!-- /gate-policy --> such a raise still proceeds in both modes, logs a WARNING line (and a
`DeprecationWarning`, which default filters hide in a worker) naming the app, the leaf and the
removal version, and stamps `deprecated_fail_open` on the row so the fleet can count which apps
still rely on it. The row and the log line are the observable signal. From <!-- gate-policy:removed-in -->3.40.0<!-- /gate-policy --> it is reported
as `source_unverifiable` like any other raise, and it still never blocks: the three remaining
categories are in the never-block set for good. Migrate by choosing, from the list below, the
signal that says what actually happened.

**How a handler signals a transient.** There is one answer, and it depends on what the source said:

- **The source answered with a definitive state** (bad credentials, a missing grant, an absent
  object): **return** `NOT_READY`, with the typed error on the failed mandatory check.
- **The source could not be asked this time, on a check the run needs** (it did not answer, it
  answered 429, the probe overran): **raise** a retryable `SourceUnavailableError`,
  `RateLimitedError` or `AppTimeoutError` leaf. This is not a verdict, so do not return one. The gate
  records the raise as an unverifiable source (`source_unverifiable`). A hard gate retries
  SOURCE_UNAVAILABLE and RATE_LIMITED and blocks only if they persist to its final attempt; it never
  blocks on TIMEOUT. Conformance rule F008 flags any other raise, and a transient returned as the
  only evidence of a `NOT_READY` verdict.
- **An advisory check fails**, a transient included: it stays a failed row, carrying its typed
  error, on a `READY` output. The run proceeds in both modes, the outcome row carries the check's
  code as `reason`, and the other checks survive.
- **The source's compute is cold, warming or queued:** report it from `Handler.warmup`, not from
  `preflight_check` (see [Waiting for a warmup](#waiting-for-a-warmup-opt-in)).

Two shapes are wrong for a transient on a check the run needs. A `READY` that carries it as a failed
row starts the run against a source nobody verified, which is the failure the final-attempt block
exists to stop. An *untyped* `NOT_READY` is attributed to `PRECONDITION`, so a hard gate blocks on
the first attempt and never retries the blip. `PARTIAL` is deprecated and the gate treats it exactly
like `READY`, so it adds nothing but a warning. Raising a `DEPENDENCY_UNAVAILABLE`,
`RESOURCE_EXHAUSTED` or `CANCELLED` leaf is the retired fail-open idiom above: those categories
never block, so a source that is down would not stop the run.

A running attempt that Temporal has to kill is one the gate's own cancel could not end — a probe
holding the event loop, an uncancellable thread — so the workflow applies the mode from the failure
chain: the previous attempt's typed evidence when it left any, else a `TIMEOUT` attributed to the
app owner, which hard mode reports rather than blocks. Only a gate that never ran at all fails
open.

Every error that leaves the gate activity carries one `FailureDetails` as `details[0]` and
`{"status": ..., "checks": [...]}` as `details[1]` (`status` is `not_ready` on every source-attributed
exit and `null` on a plumbing fail-open), whichever attempt and whichever exit produced it: the `PreflightFailed`
block, the `PreflightNoVerdict` retry marker a non-final attempt raises, and a plumbing failure
re-raised under its own class name as the wire `type`. A consumer reading the Temporal failure
therefore always finds category, code, audience and suggested action, and a later attempt that
Temporal kills still leaves the earlier attempt's typed evidence in the failure chain.

Two queryable events come out of the gate. The per-run **outcome** event carries `outcome`,
`gate_mode`, `gate_classification`, `gate_duration_ms`, `gate_timeout_seconds`, `gate_attempt` and
the per-check `check_matrix` on **every** row, including the `skipped` and `no_verdict` rows the
workflow emits itself. `gate_attempt` is the attempt that ran, read off the failure chain for the
workflow's rows, and `0` only when none did (`skipped`, or no worker ever started one). On a
proceeded row `reason` is the verdict status, or the error code of the first failed check when the
run proceeded past one — a `PARTIAL` that hides a throttled probe behind the word `partial` cannot be
ranked. On a `gate_broken` fail-open its `reason` names the *underlying* fault — the SDK unwraps Temporal's `ActivityError`/`ApplicationError`
to the real error type (e.g. `DaprSidecarUnreachableError`), not the wrapper — so a persistent
platform fault is separable from a transient blip on the dashboard, and `failure.message` carries
the plumbing failure's own line when the envelope it left at `details[0]` is readable. A deadline overrun carries no
error type to unwrap, so it reports which deadline fired instead: `Timeout:START_TO_CLOSE` (one
attempt outran its own budget — what a dependency wait wider than the gate's `start_to_close` looks
like), `Timeout:SCHEDULE_TO_CLOSE` (the retry window closed), or `Timeout:HEARTBEAT`. A boot-time **posture** event
(`Preflight gate posture`) is emitted once per gate-registered app — soft ones included — carrying
`app_name`, `gate_mode` and `gate_timeout_seconds`. The posture event is the denominator the outcome
events cannot supply: an app that never reaches a verdict emits no outcome row at all, so "which
apps believe they are gated" is only answerable from posture rows.

Any row with at least one failed check also carries `failure.message`, the human line for the
failure the row is attributed to — the same one `reason` is derived from, so the two always agree.
It is length-capped on the way out, and redacted twice over: `FailureDetails` scrubs `message` in its
own validator, and the emit site scrubs again on the way to the attribute. The raw
`PreflightOutput.message` / `PreflightCheck.message` an untyped verdict is built from never reach
that validator, which is why the gate redacts them where it renders them too. Alongside it, `failure.check` names the check that message
came from, matched on `(code, message)` rather than object identity: the workflow frame recovers its
evidence off the failure chain, so what it holds crossed the wire, and a handler may hand one error
to both the aggregate and a check, which coerce separately. Where several checks failed and none
matches, the name is **omitted** rather than guessed — a name that contradicts `reason` on its own
row is worse than no name. A `frame_lost` block has no checks at all and carries the message alone,
as does a `gate_broken` row whose plumbing failure left a readable envelope. When the handler's error
carries a `suggested_action`, the row also carries it as `failure.suggested_action`, kept separate
from the message so "what happened" and "what to do" stay separately queryable. All three are
conditional, like `failure.audience` and unlike the keys above: a clean `proceeded` row carries
none. Every row derives `reason`, `failure.audience` and the `failure.*` text from one object — the
block's primary failure, or the first failed check on a run that went ahead — so they describe one
cause. That is what makes `reason` on a row that went ahead with a failed check the **code of that
check**, on both surfaces, rather than the status: the status is already on the same row under
`outcome`, and repeating it under `reason` hides which check failed on exactly the runs a dashboard
needs to rank. With nothing failed there is no object to attribute to, and `reason` is the status.
The `BLOCKED` lifecycle line (below) reads the same `details[0]`, so `Body` and `failure.message` are
one sentence for every verdict shape; only the raised error's own message — the `exception.message`
on the adjacent record — lists every failed check's line when several failed. They exist because `reason` is a code and `check_matrix` deliberately holds no messages, so
without them the sentence explaining a block lived only on the adjacent `Completing activity as
failed` record under `exception.message` — one record away, under a key nobody searches. The same
two keys are on the interactive `Preflight check outcome` row, from the same helper, so the two
surfaces cannot drift.

That same sentence is also the `Body` of the interceptor's `… BLOCKED (preflight gate): <message>`
lifecycle record, so a plain substring search finds a block without knowing to `JSONExtract`
anything. Both read the block's `details[0]`, so the searchable text and the structured attribute
cannot say different things. One gap remains by design: a **soft**-mode gate does not raise, so a
`would_block` row has no lifecycle record to carry the sentence and is reachable through
`failure.message` only.

A `blocked` row from a verdict or an unidentifiable connection also carries the block error as its
own exception, so its `exception.message` is the raised message (`Preflight failed: …`), with no
stack frames. The run log panel opens a failed step at ERROR and shows a record's
`exception.message` next to its `Body`. The row's `Body` is the pinned event name, so this is how
the reason reaches that default view. A verdict `would_block` row stays INFO and carries no
exception. An unverifiable source carries the handler's own exception in both modes, because that
cause is the diagnostic. For any Temporal error, `exception.message` is the error's own message,
without the `<type>: ` tag that Temporal's `str()` puts in front of it.

`frame_lost` is its own value because the failure chain cannot separate a probe that stalled
the event loop past the gate's cancel from a worker that died under it. It is a `TIMEOUT`, so
hard mode reports it as `would_block` rather than blocking, and the classification keeps the two
causes separable in the dashboards.

**Upgrading an app that is already on hard mode:** hard mode used to block on every
source-attributed outcome whatever its category — a budget overrun, a lost frame, an unreachable
source, an untyped handler crash. Since v3.42.0 it blocks only on the customer-actionable
categories above; the rest are reported as `would_block` and the run proceeds. A handler that
wants a transient to stop a hard-gated run has to type it as one of those, and an app that relied
on a handler crash aborting the run should return a typed `NOT_READY` instead. The worker logs the
policy alongside the hard-mode line at boot.

**`SOURCE_UNAVAILABLE` blocks again (FND-3774).** v3.42.0 put `SOURCE_UNAVAILABLE` in the
never-block set, so a hard-gated run proceeded past a source that was down and failed later on
the same fault. It now blocks on the final attempt, and so does `RATE_LIMITED`, which used to fail
open as a deprecated raise. A hard-mode app that raises or returns
`SOURCE_UNAVAILABLE` to mean "the source is still warming up" must move that signal to
`Handler.warmup`, or the run blocks.

#### Sizing the check budget

The handler gets `Posture.gate_timeout_seconds` (default 150, clamped 5-300) to run all its
checks, and the SDK **enforces** it — the gate cancels `preflight_check` when it elapses.
`Posture.gate_max_attempts` (default 2, clamped 1-3) sets the retries for the gate's own
retryable plumbing, a store probe or a credential lookup; a handler fault is a verdict on the
attempt it happens, except that a hard gate defers a `SOURCE_UNAVAILABLE` or `RATE_LIMITED` fault
to its final attempt (see [Preflight Gate Posture](#preflight-gate-posture)). Both Temporal timeouts derive from the pair:

```python
class MyConnector(App):
    preflight_posture = Posture(
        gate_mode=PreflightGateMode.HARD,
        gate_timeout_seconds=250,  # this source's catalog probe is genuinely slow
        gate_max_attempts=1,  # a retry cannot rescue a slow check
    )
```

The budget bounds the **whole handler call**, not each check, and it is a **deadline, not a
reservation** — a handler returning in 3s holds its worker slot for 3s whatever the budget says.
A generous budget therefore costs nothing on a healthy run; it only changes the run that would
otherwise have been cut short.

#### Waiting for a warmup (opt-in)

Some checks cannot run until the source's compute is ready — a suspended warehouse resumed, a job
queue drained. An app marks those checks `tier=CheckTier.WARMUP` and overrides `Handler.warmup`
(see [Check tiers and warmup](handlers.md#check-tiers-and-warmup)). That is the whole opt-in: an
app that does not override `warmup` never enters this phase, because the default answers `READY`.
Three `Posture` fields tune it:

```python
class MyConnector(App):
    preflight_posture = Posture(
        warmup_ceiling_seconds=1800,  # default 600, floor 30s, no cap
        warmup_probe_timeout_seconds=10,  # default 10, floor 1s, at most the ceiling
        warmup_mode=PreflightGateMode.HARD,  # default SOFT
    )
```

The ceiling is how long the gate waits for `READY`, measured from gate start. The wait holds no
worker slot, so it can be far longer than `gate_timeout_seconds`, and the gate uses all
of it only while the source keeps reporting it is not ready. The probe timeout is how long one
`warmup` call may take on warm compute: it reaches the handler as
`WarmupInput.probe_timeout_seconds`, is enforced around every probe, and sizes each probe activity
(the probe timeout plus 10s of credential-resolution and scheduling headroom).
`warmup_mode` decides whether a warmup that never got ready blocks the run, independent
of `gate_mode` (below).

The gate runs it like this:

1. Before any check, the workflow dispatches one `{app}:preflight_warmup` activity: a single
   `warmup` probe with its own timeout, so the probe never spends the check budget. Every app gets
   this activity, including one that does not override `warmup`: for such an app the worker
   answers `READY` at once, without resolving credentials or calling the handler, so it costs no
   extra secret-store read. `READY` is followed by one dispatch of the check activity, `{app}:preflight`, with every
   tier; its row is the row the gate always wrote, with no `gate_tier` or warmup fields.
2. Otherwise the check activity runs only the `PREFLIGHT` tier, enforced like any verdict. Once
   that dispatch lets the run go on, the workflow keeps polling `{app}:preflight_warmup` — one
   probe per short activity, separated by durable timers, so the wait holds no worker slot. The
   wait between polls is 5s doubling to 30s, or the source's `next_poll_seconds` with a 5s floor,
   and never runs past the ceiling.
3. On `READY` within the ceiling it dispatches the check activity again with only the `WARMUP`
   tier. That verdict is enforced like any other, by category under `preflight_gate_mode`.

The check activity never calls `warmup`; the tiers it runs are decided by the workflow from the
probe activities.

A typed <!-- gate-policy:warmup-terminal -->`AUTH`, `PERMISSION`, `NOT_FOUND`<!-- /gate-policy --> raise from a probe ends
the wait at once. It is a verdict on
the source like any handler raise, so `preflight_gate_mode` gates it on its category. When the
first probe raises it, no check runs at all: the run writes that one row. Any other raise, or a
probe that overruns its timeout, reads as `WARMING` and is polled again.

Two outcomes are attributed to the source's compute, and `preflight_warmup_mode` alone decides
them: `SOFT` reports and lets the run proceed, `HARD` stops it, whatever `preflight_gate_mode` says.
`UNAVAILABLE` ends the wait as `SOURCE_UNAVAILABLE` — "The source reported its compute as
unavailable (SUSPENDED)" — with a row outcome of `would_block` or `blocked`. Reaching the ceiling
still pending, or a `READY` that arrives only after it, is `SOURCE_UNAVAILABLE_WARMUP_EXHAUSTED`
(`SourceWarmupExhaustedError`, category `SOURCE_UNAVAILABLE`, audience `USER`) — "Source wasn't
ready within 30 min; last reported: RESUMING", plus the last transient raise when there was one.
Its row outcome is `warmup_exhausted` under either posture, and its `suggested_action` points at the
source's size and queue, or at raising the ceiling. Both rows are `source_unverifiable`, and both
stamp `gate_mode` with the warmup posture rather than the gate's, so a reader can tell a stopped run
from a reported one without the app's config.

While it waits, the workflow sets its Temporal current details — the line the run's health view
shows — to `waiting for source warmup: <source_state, else the state>[, N queued], <elapsed>`, e.g.
`waiting for source warmup: RESUMING, 40s`, and clears it when the wait ends. The warmup reads as
the source getting ready, not as the connector failing. A warmup activity that itself fails — a
lost worker, a credential lookup the secret store refused — is the gate's own plumbing. When the
first probe activity fails this way, the gate falls back to one check dispatch with every tier, as
if the probe had answered `READY`, and that row carries `warmup_outcome = 'broken'` so the missing
probe stays visible. A later probe activity that fails ends the wait open, as `no_verdict` /
`gate_broken`.

The rows of a run that waited carry `gate_tier`: `preflight` on the first dispatch's row, `warmup`
on the row that ended the wait. One run therefore has up to two rows; dedupe on
`(workflow_run_id, gate_tier, gate_attempt)`. They also carry `warmup_outcome`: `warming` on the
`preflight` row (written while the warmup is still in flight, so a run that ends there reads as
warming, not as a missing verdict), or `unavailable` when the first probe already said so; and on
the `warmup` row whatever ended the wait — `ready`, `unavailable`, `failed` (a typed raise),
`exhausted` (the ceiling) or `broken` (a later probe activity failed). A run whose first probe
activity failed has one row with no `gate_tier` and `warmup_outcome = 'broken'`. Once the wait has
ended the row
adds `warmup_duration_ms` (gate start to that state, on the workflow clock) and
`warmup_transitions`, a JSON list of `{"state", "at_ms"}` objects for each state the probes
observed, oldest first, capped at 32. Each check in `check_matrix` carries `tier` only when it is
`warmup`. The storage probes (below) run once, on the first dispatch.

`{app}:preflight_warmup` is registered for every app, since whether an app has a warmup is its
handler's answer at run time, not a declaration. The name is reserved: a `@task` named
`preflight_warmup` fails worker boot, on every app.

`workflow.patched("preflight-gate-warmup")` guards this phase. PINNED workers drain a run on the
build that started it, but an app can opt into `AUTO_UPGRADE` (`TEMPORAL_DEFAULT_VERSIONING_BEHAVIOR`),
which migrates in-flight runs onto a new build, and a deployment with no `ATLAN_APP_BUILD_ID` is
unversioned. A run started before this phase recorded the check activity as its first gate command,
so on replay it takes the unpatched branch: one check dispatch with every tier and no probe, exactly
what it recorded. Every new run records the patch marker.

#### Verifying artifact storage (opt-in)

The handler certifies the *source*; nothing certifies the store the run will upload its
artifacts to — and a run that cannot upload is doomed however healthy the source is. Setting
`verify_storage=True` in the posture opts the app into probing every configured artifact store
inside the gate, in whatever budget the handler left: a plain write, a HEAD, and a
**multipart-forced** write. The multipart probe matters because uploads above the writer's part
size (8 MiB by default; `ATLAN_STORAGE_UPLOAD_PART_SIZE_BYTES`) go out as multipart, and a store
can accept plain PUTs while rejecting multipart initiation — GCS does exactly this for the whole
window of a bucket relocation, a condition a production RCA traced under multi-hour extractions
dying at their final upload. The probe is deliberately stricter than a small-artifact-only
workload's real writes; an app whose artifacts never exceed the part size should weigh that
before opting in. A mid-run relocation (starting after the gate passed) is covered separately:
both object-store write paths — `upload_file` and `_put`, so `put_json` and friends too —
classify the rejection as `DEPENDENCY_UNAVAILABLE_STORAGE_RELOCATION` with a platform-attributed
hint instead of a generic storage failure. The failure also carries the backend's own verdict as
evidence (`http_status`, `provider_code`, and a credential-free `target`); see
[Common — Wire envelope](common.md#wire-envelope).

```python
class MyConnector(App):
    preflight_posture = Posture(
        gate_mode=PreflightGateMode.HARD,
        verify_storage=True,  # a run that cannot upload should not extract
    )
```

!!! warning "Deployment prerequisite: abort-incomplete-multipart lifecycle rule"

    Every probed bucket must carry an abort-incomplete-multipart-upload lifecycle rule before
    you set this `True`. A probe cancelled between multipart initiate and complete — which the
    gate's own timeout does — leaves hidden partial parts the provider bills until they are
    aborted, and with this opt-in that happens once per run rather than once per worker boot.
    The SDK cannot clean them up: `obstore` owns the upload id inside `put_async` and exposes no
    abort call, so there is no handle to cancel against. The SDK neither checks this rule nor
    reports its absence — confirm it out of band.

A failed probe appends a typed, platform-attributed check (`objectStoreAccess:<store>`, with a
relocation rejection stamped `DEPENDENCY_UNAVAILABLE_STORAGE_RELOCATION`) and downgrades a
`READY` or `PARTIAL` verdict to `NOT_READY` — so `gate_mode` still decides whether it
blocks; soft mode reports it as `would_block`. SDR test-connection applies the same rule
(`application_sdk.preflight.platform.downgrade_on_storage_failure`). Each worker surface has
its own storage platform check: the gate registers its check with the preflight runner, while
SDR, which is not on the runner yet, calls its secret-store and storage checks directly after
the handler answers. The API host has none, since it has no app object store.

The storage floor is reserved out of the budget advertised to the handler
(`PreflightInput.timeout_seconds`), capped at half of it — the opt-in extra never squeezes out the
source check the gate exists for, so an app declaring a small `gate_timeout_seconds`
keeps a usable handler budget and simply gets the skip below. Every path that leaves storage
unmeasured — too little budget, no infrastructure context, a checker that failed — appends a
failed `objectStoreAccess:skipped` advisory row stamped `OBJECT_STORE_NOT_VERIFIED`, so
"never probed" is visible in the check matrix and distinguishable from a real rejection by its
code. Those rows never downgrade the verdict: nothing was measured, so nothing was disproved. The
probe is skipped silently only when the handler already returned `NOT_READY`, since the run is
blocked or reported on that verdict whatever storage would have said.

Note the deliberate taxonomy choice: gate *plumbing* failures fail open, but a storage failure
confirmed across the gate's retry attempts becomes the verdict. Whether it then blocks in hard mode
depends on its category. In-cluster, every probed store is Atlan-side, so the failure is
`DEPENDENCY_UNAVAILABLE` and is reported as `would_block`, never blocked. In SDR mode the store is
the customer's own bucket: a missing binding (`PRECONDITION`), a denied grant (`PERMISSION`) or
rejected credentials (`AUTH`) block, and so does a store still unreachable on the final attempt
(`SOURCE_UNAVAILABLE`).

`PreflightInput.timeout_seconds` carries what is *left* after credential resolution, so a handler
sizing probes to that field is sizing to the real deadline. Three rules follow:

- **An overrun is never a verdict.** It is classified `TIMEOUT`, which does not block even in hard
  mode, so a handler that overruns leaves the gate with no evidence about the source. The declared
  budget and the handler's actual cost must agree. Raise the budget for a demonstrably slow source rather than letting checks overrun.
- **Size from the p99 of successful runs**, read off the SDK-measured `gate_duration_ms` on the
  outcome event. Sizing to the worst observed run makes the timeout decorative; sizing to p95
  blocks 5% of runs. Per-check `duration_ms` inside `check_matrix` is handler-authored and is not
  a substitute — and a handler that never sets it publishes `-1.0`, the "not measured" sentinel,
  never a plausible elapsed time.
- **Pair a large budget with one attempt.** A retry only re-runs the gate's own plumbing, never
  the handler; at the 300s ceiling two attempts reserve a ~10 minute `schedule_to_close`.
- **Keep probes awaitable.** Cancellation lands at an `await`; blocking synchronous I/O on the
  event loop cannot be interrupted, so it escapes the budget and also stalls the worker's other
  activities. Run blocking drivers in a thread.

The posture is read from the app class alone. There is no deploy-time override: the worker
bakes it into the gate activity and the workflow reads the same class for its own rows, so the two
can never disagree about whether a run should have been blocked. A deprecated `preflight_gate_mode`
with any value other than the literal `hard` resolves to soft, so a typo never blocks a run by
accident; `Posture` refuses anything but a `PreflightGateMode`. The worker logs
an INFO line per hard app at boot. Start soft, then flip to `hard` once connector-pulse
`would_block` rows show the checks track real workflow failures. See the `adopt-preflight-gate`
skill for the full adoption flow.

#### One published workflow per connection

Two published workflows of the same app on one connection share that connection's saved state
and corrupt it when they save together. An app whose entrypoint keeps such state declares it:

```python
class MyMiner(App):
    one_workflow_per_connection = {"miner": "my-miner"}  # entrypoint -> automation-engine app name
```

For a listed entrypoint the gate asks the automation engine for the connection's other published
workflows of that app and blocks the run if there is one, naming it. Unlike the posture above this
blocks in **every** gate mode, and a failed look at the engine is retried and then
blocks on the final attempt rather than failing open: the check guards data, not source readiness.
It is skipped on a self-deployed runtime and for a run that names no connection. The setup
dialog's check is not covered, since `PreflightInput` carries neither a slug nor a connection name;
an app that wants a dialog row calls `other_published_workflows` from its handler.

### Skipping a Record on Purpose (`skip_record`)

When an app decides not to emit a record — for example, a qualifiedName input is blank and would
publish a broken identity — call `skip_record` from inside the `@task` loop instead of only
logging:

```python
from application_sdk.outputs import SkipReason, skip_record

@task
async def transform(self, input: TransformInput) -> TransformOutput:
    for row in rows:
        if not row.get("schema_name"):
            await skip_record(
                row,
                SkipReason.BLANK_IDENTITY,
                record_id=row["table_id"],
                entity_type="Table",
                detail="schema_name is blank",
            )
            continue
        ...
```

The SDK then does the rest:

- The record is kept as one NDJSON line, written off the event loop. Logs get only `record_id`,
  `entity_type` and `reason`, never the record.
- `skipped-records` and `skipped-records-<reason>` are added to the run metrics.
- After `run()` returns, the framework task `merge_skipped_records` merges every activity's records
  into `{run prefix}/skipped-records.ndjson` and adds the run artifact `skipped-records`.
- A `SUCCESS` result is marked `PARTIAL_SUCCESS`. `FAILURE` is never changed.

A run that skips nothing has no artifact, no skip metrics and keeps its status, so the artifact's
presence alone says there is something to review. `reason` must be a `SkipReason`; put specifics in
`detail`, which reaches the file only, cut to 2 KB of UTF-8 with a `…[truncated N bytes]` marker
when longer. The file and the per-record warnings are capped at
`MAX_SKIPPED_RECORDS` (10,000); the counts never are, and `skipped-records-truncated` /
`skipped-records-unpersisted` account for every skip not in the file. Storage failures fail open.

#### From a synchronous mapper (`RecordSkipped`)

A mapper is usually a plain `def` and cannot await `skip_record`. It raises a `RecordSkipped` leaf
instead — `BlankIdentity`, `MissingRequiredField`, `MalformedRecord` or `UnsupportedType`, one per
`SkipReason` — carrying the record and its ids, and the `@task` loop records it:

```python
from application_sdk.outputs import BlankIdentity, RecordSkipped, skip_record

def map_column(column: Row) -> Column:          # sync and pure
    if not column.name:
        raise BlankIdentity(column, record_id=column.id, entity_type="Column",
                            detail="column name is blank")
    return Column.creator(...)

@task
async def transform(self, input: TransformInput) -> TransformOutput:
    for column in columns:
        try:
            asset = map_column(column)
        except RecordSkipped as skip:
            await skip_record(skip.record, skip.reason, record_id=skip.record_id,
                              entity_type=skip.entity_type, detail=skip.detail)
            continue
        ...
```

Catch `RecordSkipped` only — never a creator's `ValueError`, which must still fail the task. Pass
`skip.record`, not the loop's own variable: a mapper may skip a nested record the loop never holds.
The record stays out of the exception's text, so tracebacks and logs never carry it. A
`RecordSkipped` that escapes the `@task` uncaught fails the activity as a non-retryable
`InternalError`.

This is not asset validation: [Asset-Validation Outcome](#asset-validation-outcome) reports assets
the app *did* emit that look wrong; `skip_record` records what the app *chose not to* emit. See
[ADR-0022](../adr/0022-skipped-record-capture.md).

### Recording Per-Item Fetch Failures (`record_fetch_failure`)

An app that fetches items in parallel — one request per report, page or dashboard — records each
*expected* per-item failure where it happens, inside the per-item coroutine:

```python
import asyncio

from application_sdk.outputs import FetchFailureReason, record_fetch_failure

async def fetch_report(report_id: str) -> Report | None:
    try:
        return await client.get_report(report_id)
    except ReportNotFound as exc:          # typed and expected: record it here
        record_fetch_failure(
            FetchFailureReason.NOT_FOUND,
            entity_type="Report",
            record_id=report_id,
            endpoint="/reports/{id}",
            http_status=404,
            detail=str(exc),
        )
        return None

@task
async def extract(self, input: ExtractInput) -> ExtractOutput:
    async with asyncio.TaskGroup() as tg:  # anything unexpected fails the task
        tasks = [tg.create_task(fetch_report(r)) for r in report_ids]
    reports = [t.result() for t in tasks if t.result() is not None]
    if report_ids and not reports:          # every item failed: an outage, not a partial run
        raise SourceUnavailableError(...)
    ...
```

Three rules make the pattern work:

- **Record at the item, not after the batch.** `gather(..., return_exceptions=True)` followed by an
  `isinstance(result, Exception)` loop has lost which item failed. Catch inside the per-item
  coroutine, where the id is in hand.
- **Catch only typed, expected failures.** Anything else propagates — use `TaskGroup`, or `gather`
  *without* `return_exceptions` — so the task fails and Temporal retries it.
- **Raise past a threshold.** The SDK applies none, because only the app knows its denominator. A
  run where every item failed is an outage and must fail, not end `PARTIAL_SUCCESS`.

`reason` is a closed `FetchFailureReason`: `SOURCE_UNAVAILABLE`, `NOT_FOUND`, `FORBIDDEN`,
`RATE_LIMITED`, `INVALID_REQUEST`. Put specifics in `detail`, and give `endpoint` as a template
(`/reports/{id}`), not a URL with ids or query strings; both reach the file only. `detail` is cut
to 2 KB of UTF-8 with a `…[truncated N bytes]` marker, so `detail=str(exc)` is safe even when the
error carries a whole response body.

When a failure leaves a whole part of the source unfetched (one database, one data model), pass
`scope=FetchFailureScope(prefix=..., types=None)` (from `application_sdk.outputs`). `prefix` is a
qualified-name prefix such as `default/snowflake/1700000000/DB1`; `types` optionally limits it to
some Atlan type names (`("Table", "View")`). The line gets `"scope": {"prefix", "types"}` (else
`"scope": null`), and the Publish App keeps cached assets whose qualified name is the prefix or
starts with `prefix + "/"` instead of deleting them, unless the reason is `NOT_FOUND`. Spaces are
allowed (`.../My DB`); an invalid prefix (empty, `*`, a control character, a `.` or `..` segment, a
trailing `/`, over 1024 characters) or more than 50 types raises `ValueError`. Scoped lines are never
lost to `MAX_SKIPPED_RECORDS`: they are kept once per (prefix, types, reason), up to
`MAX_SCOPED_FETCH_FAILURES` (1,000) distinct per task and per run.

`record_fetch_failure` is a plain function, not a coroutine. It is safe from the event loop, from
`gather`/`TaskGroup` child tasks, and from a sync function run through `run_in_thread`, which
copies the activity's context into the thread. (A thread started some other way does not see the
activity's sink.) A line holds ids only, so the activity's lines stay in memory until it returns.

When the task returns, the SDK adds `fetch-failures` and `fetch-failures-<reason>` to its metrics
and uploads its lines. A task that raises records nothing: its retry records its own. After
`run()` returns, the framework task `merge_fetch_failures` merges every task's lines into
`{run prefix}/fetch-failures.ndjson`, adds the run artifact `fetch-failures`, and a `SUCCESS`
result is marked `PARTIAL_SUCCESS`. A run that records nothing is unchanged. Bounding and
fail-open storage are as for `skip_record`: `MAX_SKIPPED_RECORDS` caps the lines and warnings, and
`fetch-failures-truncated` / `fetch-failures-unpersisted` account for every failure not in the file.
The merge writes `{run prefix}/fetch-failures.incomplete.json` = `{"pending": true}` *before* it
merges, then overwrites it with `{"truncated": N, "unpersisted": M}` when a *scoped* line may be
missing (past the scoped bound, or in a part that failed to upload), or deletes it otherwise. Lost
unscoped lines protect nothing, so they stay metrics only. A reader can so tell from storage alone
whether every scope is in the file; a marker left by a failed merge or delete only makes it keep
more. A
`record_fetch_failure` call that lands after its task returned is logged but lost: no metric or
marker reflects it. On a `PublishInputMixin` result the workflow sets `fetch_failures_path` to the merged file's key
(`{run prefix}/fetch-failures.ndjson`, where the merge writes, whatever `output_path` is) and
`fetch_failure_count` to the run's `fetch-failures` count (0 when none; the default `-1` means
unknown).

Fetch failures survive `continue_with()`. The hop carries the chain's fetch-failure counts, the
IDs of earlier runs that recorded any, and the scoped lines each uploaded, in the continue-as-new
memo. The final run's count, merged file, bounds and marker then cover every run of the chain: the
merge reads the earlier runs' parts first. If the carry cannot be read (or has no `lines`), or an
earlier run's parts hold fewer scoped lines than it uploaded (a part is gone), the marker stays
(with `"missing_runs"`) and those scoped lines count as `fetch-failures-unpersisted`, so Publish
keeps everything. Unscoped lines are not checked: one an earlier run lost to the line cap counts as
`fetch-failures-truncated`, as in a single run, and does not keep the marker. An app that calls
`workflow.continue_as_new` directly carries nothing.

Use `skip_record` for a record the app *received* and chose not to emit; use
`record_fetch_failure` when there is no record because the fetch failed. See
[ADR-0022](../adr/0022-skipped-record-capture.md).

### Asset-Validation Outcome

`App.upload()` runs a **warn-only** validation of transformed asset NDJSON against the pyatlan_v9
`.validate()` backbone (plus a connection-prefix check on every qualifiedName and a same-connection referential/orphan pass) before the SDR→Atlan handoff. It never blocks
and never fails the upload — invalid or orphaned assets are reported, not rejected.

The results are surfaced as a structured outcome event (the sibling of the preflight gate's outcome
event above) so they are queryable in ClickHouse, not just greppable in log bodies. Because the event
is emitted from inside the `upload` activity, the Temporal context (`workflow_run_id`, `app_name`) is
auto-stamped and each row joins to the workflow outcome by run id:

- It fires on **every validated upload** — `outcome="clean"` as well as `outcome="flagged"` — so
  there is a denominator to rank flag-rate against (mirrors the gate's `would_block` reporting).
- Five scalar counts land as their own `LogAttributes`: `assets_total`, `assets_passed`,
  `assets_invalid`, `assets_orphaned`, `assets_undeserializable`.
- Per-failure detail rides in one compact JSON attribute, `asset_validation_matrix` (bounded to a
  fixed number of rows per axis so it can't grow unbounded); the human-readable report, capped to the
  same number of rows per axis, is also logged as a WARNING body, but only for flagged runs.
- The scan runs in an isolated child process, and the event and the capped report are built there:
  only those come back to the worker, never the full list of failures. A batch where every record
  fails costs the worker the same memory as a clean one.
- Complete counts ride in `asset_validation_summary`: one row per `(kind, type_name, detail)` over
  **every** failure in the batch (e.g. `invalid` / `Column` / `required_for_creation:schema_qualified_name`),
  so fleet-wide "which types fail which checks" queries are not limited by the matrix sample.
- Batch context rides alongside: `assets_upload_kind`, `assets_parts_validated`,
  `assets_parts_not_local` and `assets_referential_check`, so an orphan count can be read against
  how the hand-off was assembled and whether the orphan pass ran at all.

Uploads with nothing to validate emit nothing at all: when `ATLAN_VALIDATE_ASSETS_ON_UPLOAD=false`
or when the path is not a `transformed/` subtree (e.g. a raw upload), no outcome event is produced.
See [Monitoring](monitoring.md#asset-validation-outcome-event) for the attribute list as it reaches
OTLP.

> **One check, reached through the wrapper.** This check *is* the generic artifact wrapper's
> NDJSON × `ModelSource` cell ([ADR-0020](../adr/0020-artifact-validation.md)) — the hook calls
> `validate_artifact(target, ModelSource(model=Asset))`, and the model the declaration delegates to is
> pyatlan_v9's `Asset`. Nothing about the check, its process isolation or its event changed in that
> move: the event name and every attribute key above are a shipped contract that dashboards and alert
> rules match verbatim. One hand-off emits one row, so this hook does **not** also emit the generic
> `"Artifact validation outcome"`.

> **On by default (CNCT-85).** The scan runs in an isolated child process
> (process-isolation fix [#2769](https://github.com/atlanhq/application-sdk/pull/2769)), so a native
> fault in the decode path is contained and downgraded to a best-effort skip rather than killing the
> worker. Set `ATLAN_VALIDATE_ASSETS_ON_UPLOAD=false` to disable per-deployment.

#### Opt-in creation rules

By default the check runs exactly what pyatlan_v9's `.validate(for_creation=True)` checks. pyatlan
11.5.0 derives SQL parents from the qualifiedName in its `creator()` helpers, so it stopped
reporting SQL-family assets that lack their parents: a `Schema` without `database` /
`database_name` / `database_qualified_name`, a `Table` without `atlan_schema`, and `Table`, `View`,
`Column`, `Procedure` and the other SQL-family types without their `schema_*` / `database_*`
names. A transform that writes NDJSON by hand can still emit those assets, and publish needs those
fields. An app opts back in to the checks by naming a rule set:

```python
from application_sdk.validation import AssetCreationRules


class MyApp(App):
    asset_validation_rules = frozenset({AssetCreationRules.SQL_PARENTS})
```

`App.asset_validation_rules` applies to both `upload()` and `upload_refs()`. The check stays
warn-only. Rule messages use pyatlan's `"<field> is required for creation"` wording, so they land in
`asset_validation_summary` under the same `required_for_creation:<field>` keys. Suites still on the
deprecated HTTP scenario framework declare the same set on `BaseIntegrationTest.asset_validation_rules`,
with a per-`Scenario` override; both leave in v4.0.0 (FND-4659, FND-4911). `validate_asset`, `validate_transformed_dir` and `validate_assets_as_artifact` take it
as `creation_rules=`. The default is an empty set, which keeps the SDK aligned with pyatlan.

### Declaring artifact schemas

Data crosses app boundaries as **files**, and at every hand-off the producer's idea of the
artifact's shape and the consumer's idea of it are independent beliefs that nothing checks. A
production RCA traced 73 days of frozen lineage to one column that had become a string where the
consumer expected a timestamp — every workflow in the chain reported success throughout. Checksums
do not help: storage integrity attests that the bytes read are the bytes written, and is explicit
that this proves nothing about the artifact being semantically what the reader expects.

`artifactSchemas` in your pkl contract is where that shape gets written down.

**Required on an entry point's boundary. Optional on a `@task`.**

| Surface | Declaration | Why |
|---|---|---|
| An entry point's `input` / return contract | **Required** | Public by definition — another app or the platform DAG reads it |
| An internal `@task` contract | Optional | App-internal processing; the app decides whether it wants the check |
| A field marked `AssetArtifact` | n/a | Already declared — by an executable model. See below |

There is no special case for `run()`. The default `run()` method is registered as an *implicit*
entry point carrying the same metadata as an explicit `@entrypoint`, so "every entry point's
contracts" already means "every public boundary". `@task` contracts never become entry points, so
they are exempt by construction — not by a list that could drift.

#### Fields whose declaration is a model, not a field map

Some artifacts cannot usefully be described by a field list, and the Atlas asset hand-off is the
case that proves it: 500+ types and 4000+ properties with diamond inheritance, where the nested
format omits every unset attribute, so nothing beyond pyatlan's mandatory set (`type_name`, `name`,
`qualified_name`) is guaranteed per record. Any envelope you hand-write for one is a partial
restatement of `Asset` — and if you pick `required` from what your connector happens to emit, you
have encoded a connector-local observation as a cross-app boundary contract.

So those fields are declared by the model instead, with the `AssetArtifact` marker:

```python
from typing import Annotated

from application_sdk.contracts.types import AssetArtifact, FileReference

class ExtractionOutput(Output):
    transformed_files: Annotated[list[FileReference], AssetArtifact()] = []
```

The marker does two things at once, and neither of them is "turn the check off":

* The interceptor validates a marked field against **the whole `pyatlan_v9` `Asset` backbone** —
  every record decoded and `.validate()`d, plus the referential/orphan pass — instead of against a
  field map. The outcome row reads `artifact_schema_source=model`.
* The registration-time guard and conformance **K016** treat a marked field as declared, so you are
  not asked to hand-author an envelope for it. That matters most at **v4.0**, when a missing
  boundary declaration stops being a warning.

**You almost certainly do not need to write this.** `ExtractionOutput.transformed_files` is the
SDK's own field — declared by the SDK, populated by `SqlApp.run()`, written by
`SqlApp.transform_entity` — so every SQL connector inherits the marker and needs no
`artifactSchemas` entry for it. Your `MyExtractionOutput(ExtractionOutput)` is covered with no
change, and stays covered if you **redeclare** the field to narrow its type or attach your own
`Field(...)`: the marker is resolved across the contract's MRO, so a subclass cannot silently
undeclare an inherited artifact. Mark a field of your own only when its bytes really are one Atlas
entity per line in the nested format.

A leftover `artifactSchemas` entry for a marked field is **ignored** — a field cannot have two
declarations, and of the two the model is the stronger. Deleting the entry changes nothing at
runtime, which is what makes it safe to remove.

Declare it keyed by the **contract field name**, never by a storage path (a path-shaped key fails
generation, by design — path-shape inference is what let an earlier upload-time hook match nothing
and silently validate zero records):

```pkl
artifactSchemas {
  ["raw_queries"] = new ArtifactSchema {
    format = "parquet"   // or "ndjson" — the content format, not the file suffix
    fields {
      new ArtifactField {
        name = "QUERY_ID"
        type = "string"
        description = "Warehouse-assigned query id; the parser's join key."
      }
      new ArtifactField {
        name = "START_TIME"
        type = "timestamp"
        description = "When the query began executing. A stringified timestamp here is the defect this declaration exists to catch."
      }
    }
  }
}
```

`description` is required on every field and is never asserted at runtime — it is read by whoever is
debugging the hand-off that just failed, so `name` + `type` alone do not satisfy it.

**Inputs are declarable too.** For a cross-app hand-off the **consumer** declares what it requires of
its input, and the producer references the consumer's published declaration rather than re-authoring
the field list. Ownership stays with the consumer.

**Where the generated file lands** is decided by your *contract*, not by how many `@entrypoint`
methods you wrote. The warning reads the committed `app/generated/` tree and names the file your
toolkit output actually writes:

| Generated tree | Artifact-schema path |
|---|---|
| One `manifest.json` at the root | `app/generated/artifact_schemas.json` |
| A `manifest.json` per entry-point subdirectory (a bundle) | `app/generated/{entry-point}/artifact_schemas.json`, one per entry point |
| A UI-less system entry point in a bundle (no manifest of its own) | `app/generated/{entry_point_snake}/artifact_schemas.json`, the snake_case dir its `_input.py` imports from |

A **route/card-split** app — one marketplace card plus extra `@entrypoint`s the DAG invokes by
`workflow_type` — has a flat tree, so all of its entry points share the one flat file. That is why
the entry-point count is the wrong signal: counting it as a bundle would send you to a nested path
the toolkit never writes for that app.

`artifactSchemas` is a **per-entry-point** property, like `pipeline` and `uiConfig`. Declaring it on
a **bundle root** is a generation error: the root has no contract model, so a key there could not
name a real field. Two entry points that genuinely share an artifact assign one shared
`ArtifactSchema` value into both contracts.

Regenerate with `pkl eval -m . contract/app.pkl` (or `uv run poe generate`). Never hand-edit the
generated `artifact_schemas.json` — it is a pkl eval output and the next toolkit run reverts the
edit.

#### What you will see if you skip it

**A warning today, an error in v4.0.** An undeclared boundary `FileReference` is reported at worker
build, naming the field, the entry point and the file the declaration belongs in:

```
App 'my-connector' entry point 'run': output contract 'ExtractOutput' declares a
FileReference field 'transformed_entities' with no artifact schema. […] Declare it in
the app's pkl contract as artifactSchemas { ["transformed_entities"] = new
ArtifactSchema { ... } } and regenerate, so it lands in
app/generated/artifact_schemas.json. […] This is a warning today and will be an error
in v4.0.
```

It arrives as both a `DeprecationWarning` and a `warning` log line, and it never blocks
registration. Conformance rule **K016** (`EntrypointArtifactSchemaMissing`, WARN-tier) reports the
same gap in review, before a worker is ever built.

A *malformed* `artifact_schemas.json` is not treated as "declares nothing" — the entry point is
skipped with a log line saying why, so one bad JSON blob cannot produce a warning on every boundary
field.

#### What a declaration buys you at runtime

The activity interceptor validates every `FileReference` artifact against its declaration on both
sides of every task — at ingest (right after the file is materialised, before your code reads it)
and at hand-off (right after your task returns, while the bytes are still local so a flag blames the
producer). By default it is report-only: a mismatch is logged and counted, never blocked.

Every artifact emits one `"Artifact validation outcome"` row either way, including the negatives —
`not_declared`, `unsupported`, `absent` — because a check that reports nothing is indistinguishable
from a check that passed. So a boundary field you never declared is visible in ClickHouse as
`outcome=not_declared, boundary=true` rather than as an app that quietly validates zero records. See
[Monitoring — Artifact-validation outcome event](monitoring.md#artifact-validation-outcome-event).

#### Blocking on a bad artifact

Once an app's outcome rows show a false-positive rate it trusts, it can opt into blocking:

```python
class MyApp(App):
    artifact_validation_mode = "hard"   # default: "soft"
```

In `hard` mode a bad artifact fails the activity — blast radius one workflow, and at hand-off the
producing task is still on the stack, so the failure names whoever wrote the file rather than
whoever reads it three hops later. In `soft` mode the identical outcome emits
`artifact_enforcement="would_block"` and the run continues, which is how you measure what
graduating would cost before paying it.

Two things never block, whatever the mode: a failure of the SDK's own validator (it always fails
open — a defect in the check may not fail a healthy run), and an *undeclared* artifact on an
internal `@task` contract, since declaration is optional there by design. `ATLAN_ARTIFACT_VALIDATION_MODE`
overrides the attribute at deploy time, and only the literal `hard` enforces. See
[Monitoring — Artifact-validation posture](monitoring.md#artifact-validation-posture).

See [FileReference & App.upload()](file-reference.md) for what a `FileReference` is and how it moves,
and the contract toolkit's `examples/artifact-schemas/` for a full worked contract.

## Workflow Sandbox and Passthrough Modules

Workflow code (`run()`, `@entrypoint` methods, `@signal` / `@query` / `@update` handlers, and the helpers in your app's package that they call) runs inside Temporal's workflow sandbox. For every workflow run the worker re-imports your app's own package in the sandbox, so Temporal checks that code for non-determinism. A call your code makes directly to a restricted standard-library function fails the **workflow task**: a wall-clock read (`datetime.now()`), a random UUID (`uuid.uuid4()`), `os.environ` / `os.getenv`, `tempfile`, `open()`, a filesystem probe such as `os.path.exists()`. Temporal retries a failed workflow task, so the run waits until a fixed build is deployed, then continues.

The check covers your package's code, not the libraries it calls. Third-party libraries are passed through (see below) and run as ordinary host code, so a call into one is never checked: `httpx.get()` from `run()` makes the request instead of failing. Do not call a library from workflow code unless the call is deterministic; put network, file and database access in a `@task`.

- Use the SDK's deterministic seam in workflow code: `self.now()`, `self.uuid()`, `from application_sdk.app import sleep`.
- Read environment variables at module level. Import-time reads are allowed in the sandbox, and the value is fixed for the life of the process.
- Do file and network I/O in a `@task`. Activities run outside the sandbox.
- The string-only `os.path` functions (`join`, `dirname`, `basename`, `split`, `splitext`, `normpath`, `isabs`, ...) are allowed on every Python version. Functions that read the filesystem or working directory (`exists`, `isdir`, `getmtime`, `abspath`, `realpath`, ...) are not.

Third-party libraries your app imports are passed through automatically: the worker passes through every library already imported when it starts, so they are not re-imported for each run. The SDK's own packages are passed through too, except `application_sdk.templates`, whose `run()` bodies are workflow code and are checked like yours.

Declare `passthrough_modules` only for a library that workflow code imports lazily (inside a function) and that cannot be re-imported in the sandbox:

```python
class MyConnector(App):
    passthrough_modules = {"third_party_lib"}
    ...
```

The type is `ClassVar[set[str] | None]` — use a set literal, not a list. In v2, passthrough modules were passed to the `Worker` constructor. In v3, they live on the `App` subclass as a `ClassVar`. Do **not** pass `passthrough_modules` as a class-kwarg — it is not accepted by `App.__init_subclass__`. Do **not** list your app's own package: a passed-through module is never checked, so that turns the sandbox off for your workflow code.

## Customizing SQL Queries

For SQL template apps, override SQL query class attributes or load from files:

```python
from application_sdk.common.sql_filters import read_sql_files

SQL_QUERIES = read_sql_files("/path/to/queries")

class MyExtractor(SqlApp):
    fetch_database_sql = SQL_QUERIES.get("FETCH_DATABASES")
    fetch_table_sql = SQL_QUERIES.get("FETCH_TABLES")
```

## Testing Apps

Test `@task` methods directly without Temporal or Dapr:

```python
import pytest
from application_sdk.testing import MockSecretStore, MockStateStore
from application_sdk.infrastructure import (
    InfrastructureContext,
    clear_infrastructure,
    set_infrastructure,
)
from application_sdk.testing import clean_app_registry  # noqa: F401

@pytest.fixture
def infra():
    ctx = InfrastructureContext(
        secret_store=MockSecretStore({"api-key": "test-secret"}),
        state_store=MockStateStore(),
    )
    set_infrastructure(ctx)
    yield ctx
    clear_infrastructure()

async def test_fetch(infra):
    connector = MyConnector()
    output = await connector.fetch_data(
        ExtractionInput(connection_id="test")
    )
    assert output.rows_extracted > 0
```

Use the `clean_app_registry` fixture to prevent `App` subclass registrations from leaking between tests:

```python
# conftest.py
from application_sdk.testing import clean_app_registry  # noqa: F401
```

For testing credential resolution, use `MockCredentialStore`:

```python
from application_sdk.testing import MockCredentialStore

store = MockCredentialStore()
ref = store.add_api_key("my-service", api_key="secret123")
# Or: store.add_basic("db", username="user", password="pass")
# Or: store.add_bearer_token("svc", token="tok")

ctx = InfrastructureContext(secret_store=store.secret_store)
set_infrastructure(ctx)
```

For testing tasks that emit heartbeats, use `MockHeartbeatController`:

```python
from application_sdk.testing import MockHeartbeatController

controller = MockHeartbeatController()
# Pass to AppContext or inject via fixture; inspect calls after the task runs:
calls = controller.get_heartbeat_calls()
```

---

## App State

`app_state` is in-memory state scoped to the current run (`workflow_id`, `run_id`) **on the current worker**. Use it to cache values between tasks on the same worker without encoding them in task contracts: a client, a lookup table.

It is process-local. A task that Temporal schedules on another worker (another replica, a `pool=` queue, a restarted pod) sees an empty slot, so never rely on it for data a later task *needs*; pass that in the task contracts. Once the run has closed, every worker that ran any of its tasks releases what it holds for the run within about a minute: it deletes the run's [scratch directory](#run-scratch-directory-selfrun_scratch_dir) on that worker (unless the run started with cleanup off), and closes each value in the slot that has `aclose()` or `close()`. A worker waits until nothing of the run still runs there, neither an attempt of a terminated run nor a thread such an attempt left running in `run_in_thread`. A cached client is therefore closed for you; do not store an object another run still uses. Whatever is left is released when the worker shuts down.

State that must outlive the worker goes through the state store: `self.context.save_state(key, value)` and `load_state(key)`. The value must be a JSON value (dicts with `str` keys, lists, strings, 64-bit ints, finite floats, booleans, `None`); tuples are written as arrays and `StrEnum` / `IntEnum` members as their value. A `datetime`, `Decimal` or `NaN` raises `NonJsonValueError` before anything is sent; it is not retried and routes to the app owner, because the same value fails the same way every time. Pub/sub `publish` and `storage.put_json` apply the same rule.

```python
class MyConnector(App):
    async def run(self, input: ExtractionInput) -> ExtractionOutput:
        await self.fetch_databases(FetchDbInput(connection_id=input.connection_id))
        return await self.transform_data(TransformInput(...))

    @task
    async def fetch_databases(self, input: FetchDbInput) -> FetchDbOutput:
        out = await self._do_fetch(input)
        # Store inside a @task — app_state requires an active activity context:
        self.app_state.set("db_list", out.databases)
        return out

    @task
    async def transform_data(self, input: TransformInput) -> TransformOutput:
        dbs = self.app_state.get("db_list")
        ...
```

---

## Continuing with New Input

`continue_with()` restarts the current App with new input while preserving correlation context. It truncates the Temporal workflow history and starts a new run — useful for long-running Apps that accumulate too much history.

```python
class IncrementalExtractor(App):
    async def run(self, input: ExtractionInput) -> ExtractionOutput:
        out = await self.fetch_batch(FetchInput(cursor=input.cursor))
        if out.has_more:
            # Restart with the next cursor — never accumulates unbounded history
            self.continue_with(ExtractionInput(cursor=out.next_cursor))
        return ExtractionOutput(total=out.count)
```

`continue_with()` does not return — it raises a framework signal internally.

---

## Worker Pools

By default every task runs on the app's primary Temporal task queue. Use `pool=` on `@task` to route a task to a dedicated worker pool — useful for activities that need different resource profiles (CPU-heavy crawls, memory-intensive exports, etc.).

```python
from application_sdk.app import App, task

class MyConnector(App):

    @task(pool="heavy")
    async def bulk_export(self, input: ExportInput) -> ExportOutput: ...

    @task  # runs on the default queue
    async def fetch_schema(self, input: SchemaInput) -> SchemaOutput: ...
```

**Pool name rules:** pool names must be lowercase kebab-case (e.g. `"heavy"`, `"cold-tier"`). The `@task` decorator enforces this at decoration time.

**Queue resolution** (evaluated at workflow-run time):

1. `ATLAN_POOL_<POOL>_QUEUE` — explicit override. Hyphens in the pool name are normalised to underscores: `pool="cold-tier"` looks up `ATLAN_POOL_COLD_TIER_QUEUE`.
2. `${ATLAN_TASK_QUEUE}-<pool>` — derived from the app's base queue when the explicit env var is absent. Unless `ATLAN_TASK_QUEUE` is set, the base queue is the SDK's derived one: `atlan-{app}-{deployment}` in a deployed app, or the bare app name when `ATLAN_DEPLOYMENT_NAME` is unset (so `dbt-heavy` locally). See [Task-queue naming](../configuration.md#task-queue-naming). A pool queue inherits a pinned value too. Do not pin `ATLAN_TASK_QUEUE` in a deploy or pool env: the on-demand (`-od`) worker breaks (K031).
3. If neither is set, a warning is emitted at startup and the activity falls back to the default queue.

**Pkl contract:** every pool used in `@task` must be declared in `deploy.pools` of the app contract, so the contract-toolkit deploys a worker pool that polls its queue. The **first** key is the app's main worker: it polls the base queue and runs every task without `pool=`. Only keys after the first get a dedicated worker pool, so a `pool=` must name one of those. The one exception is a pool you route with a non-empty `ATLAN_POOL_<POOL>_QUEUE` override (step 1 above) in the main worker's env (the first pool's `env`; the workflow runs there, so a dedicated pool's env never reaches it) to a queue a worker you deploy yourself polls; that pool needs no `deploy.pools` key:

```pkl
deploy = new DeployConfig {
  pools {
    ["default"] = new Pool {   // main worker: tasks without pool=
      keda { minReplicaCount = 1 }
    }
    ["heavy"] = new Pool {     // @task(pool="heavy")
      keda { minReplicaCount = 2 }
    }
    ["cold-tier"] = new Pool { // @task(pool="cold-tier")
      keda { minReplicaCount = 0; cooldownPeriod = 600 }
    }
  }
}
```

Conformance checks the two sides agree. K032 (blocking) fails a `pool=` that names no dedicated pool (a typo, a removed pool, or the first key), because nothing polls its queue and the task's activities hang until they time out. K033 (warning) flags a dedicated pool that no `@task(pool=)` names.

See [ADR-0016](../adr/0016-multi-pool-worker-routing.md) for the full design including rollout-drain requirements.

---

### Choosing a pool from measurements

Picking a pool means guessing a resource profile unless you have measured one. Activity sizing telemetry records peak container memory, CPU throttling and input bytes per execution, which is what turns "this feels memory-intensive" into a number you can size against. It is off by default and opt-in per activity — see [Monitoring → Activity Sizing Telemetry](monitoring.md#activity-sizing-telemetry).

## Retry Policies

Pass a `RetryPolicy` to `@task` via `retry_policy` to override the default (3 attempts, exponential backoff: initial 1s, coefficient 2.0, capped at 5 minutes):

```python
from application_sdk.app import App, RetryPolicy, task

class MyConnector(App):
    @task(retry_policy=RetryPolicy(max_attempts=1))
    async def send_webhook(self, input: WebhookInput) -> WebhookOutput: ...

    @task(retry_policy=RetryPolicy(max_attempts=10, backoff_coefficient=1.5))
    async def fetch_flaky_api(self, input: FetchInput) -> FetchOutput: ...
```

A `retry_policy` replaces the `retry_max_attempts`, `retry_initial_interval_seconds` and `retry_max_interval_seconds` arguments: the task is dispatched with the policy and those three are never read. Put the values on the policy instead. Passing any of them together with `retry_policy` warns at decoration today and raises `TaskDeclarationError` from v4.0.0.

`RetryPolicy` is a frozen dataclass with fluent builder methods:

```python
policy = RetryPolicy().with_max_attempts(5).with_non_retryable(ValueError)
```

A non-retryable error raised in a task (an `AppError` whose `retryable` resolves to `False`) is non-retryable for the whole run. The task is not retried, and a workflow-level `RetryPolicy` does not re-run the workflow either: the generated workflow re-raises the failure as a top-level non-retryable `ApplicationError` that keeps the task's `type` and `details`. A retryable error that uses up the task's attempts still fails the workflow retryably, so a workflow-level retry applies.

---

## Catching Client-Side Workflow Failures

Code that calls `TemporalClient.execute_workflow(...)` or waits on a workflow handle
(test harnesses, admin tooling, anything outside `run()`/`@task`) can catch the
Temporal failure/cause exception family directly from `application_sdk.execution` —
no need to import `temporalio` yourself:

```python
from application_sdk.execution import (
    TemporalActivityError,
    TemporalApplicationError,
    TemporalCancelledError,
    TemporalWorkflowFailureError,
)

try:
    await temporal_client.execute_workflow(MyConnector.run, input, id=run_id, task_queue=queue)
except TemporalWorkflowFailureError as e:
    match e.cause:
        case TemporalActivityError():
            ...  # an @task raised
        case TemporalCancelledError():
            ...  # the workflow was cancelled
        case TemporalApplicationError():
            ...  # run()/@entrypoint itself raised directly
        case _:
            ...  # any other cause — still log/handle it, don't ignore silently
```

`TemporalWorkflowFailureError` wraps the terminal-state cause on `.cause` — commonly
one of `TemporalActivityError`, `TemporalApplicationError`, `TemporalCancelledError`,
`TemporalChildWorkflowError`, `TemporalTerminatedError`, or `TemporalTimeoutError`, but
not limited to those — always include a catch-all case. Which level holds the error
depends on where it was raised:

- An `@task` raised: `e.cause` is `TemporalActivityError`, and the task's own error is
  one level down, at `e.cause.cause` (a `TemporalApplicationError`).
- `run()`/`@entrypoint` raised: the SDK wraps any non-Temporal exception in an
  `ApplicationError`, so `e.cause` is a `TemporalApplicationError` directly.

These six are re-exported (not wrapped) with a `Temporal` prefix so they don't collide
with SDK types of the same short name, e.g.
`application_sdk.common.error_codes.ActivityError`,
`application_sdk.errors.leaves.CancelledError` and
`application_sdk.execution.ApplicationError` (a subclass for raising; a failure read
back from Temporal is never an instance of it, so match on `TemporalApplicationError`).

This is distinct from error handling *inside* `run()`/`@task` code: there, raise
and catch `application_sdk.errors.AppError` leaves (`CancelledError`,
`AppTimeoutError`, etc.) instead — those carry the SDK's classified failure
metadata (category, code, retryable). The `Temporal*Error` types above are raw
client-side signals for code observing a workflow from the outside.

---

## Atlan Client Mixin

Mix in `AtlanClientMixin` when your App needs to call the Atlan API. It provides `get_or_create_async_atlan_client()`, which caches the `AsyncAtlanClient` per execution.

```python
from application_sdk.credentials import AtlanClientMixin

class MyConnector(AtlanClientMixin, App):
    @task
    async def update_lineage(self, input: LineageInput) -> LineageOutput:
        client = await self.get_or_create_async_atlan_client(input.credential)
        await client.asset.upsert(...)
        return LineageOutput(updated=True)
```

Import path: `application_sdk.credentials.AtlanClientMixin`.
