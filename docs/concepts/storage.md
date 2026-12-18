# Storage

The SDK uses `obstore` for all object storage operations, bypassing the Dapr sidecar entirely. The same API works with S3, GCS, Azure Blob, and local filesystem backends.

---

## Two-Store Architecture

The SDK maintains two distinct object-store references, each serving a different
purpose:

| Dapr component | SDK reference | Owner | Purpose |
|----------------|--------------|-------|---------|
| `objectstore` | `infra.storage` | Customer / deployment | Task-to-task `FileReference` durability within a run |
| `atlan-objectstore` | `infra.upstream_storage` | Atlan | Final artifact hand-off to Atlan system apps (publish, QI, lineage) |

**Task-to-task transfers** use `infra.storage`. The activity interceptor
automatically uploads every `FileReference` returned from a `@task` to this
store, keeping all intermediate data inside the customer's deployment perimeter.
`objectstore` can be any backend the customer controls (S3, Azure Blob, GCS,
local disk) — Atlan's infrastructure never reads from it. It is **required**:
startup fails with `DeploymentObjectStoreMissingError` when the component is
absent, which happens when the app's contract sets `deploy.dapr.objectstore` to
`false` (see [Configuration](../configuration.md#the-deployment-object-store-is-required)).

**App-to-app hand-off** uses `infra.upstream_storage`. When a connector's
extract activity produces artifacts that Atlan's publish or lineage apps must
consume, the connector calls `App.upload()` explicitly. In SDR deployments
`upstream_storage` points to `atlan-objectstore` (Atlan's S3-compatible
blobstorage proxy); in local dev it is `None` and `App.upload()` falls back to
the deployment store.

```
Connector run (customer's cluster)
  @task extract  ──► FileReference ──► objectstore (infra.storage, customer-owned)
  @task transform ──► FileReference ──► objectstore
  run()          ──► App.upload()  ──► atlan-objectstore (infra.upstream_storage, Atlan-owned)
                                         │
                                         ▼
                                  Atlan publish app reads → Atlas
```

**The key rule:** rely on the interceptor for intra-run durability; call
`App.upload()` explicitly for any data that must cross into Atlan's
infrastructure. Relying on the interceptor alone for the app-to-app
hand-off produces a silent failure — all DAG nodes succeed but the publish
app finds nothing to publish.

See [ADR-0014](../adr/0014-two-store-storage-architecture.md) for the full
rationale, fallback behaviour, and consequences.

---

## Basic Operations

```python
from application_sdk.storage import upload_file, download_file

# Upload a local file to object storage (returns the SHA-256 hex digest of the uploaded file)
digest = await upload_file(
    "artifacts/my-app/output.json",  # key: destination object-store path
    local_path="/tmp/output.json",   # source local file
)

# Download from object storage to a local file
await download_file(
    "artifacts/my-app/output.json",  # key: source object-store path
    local_path="/tmp/output.json",   # destination local file
)
```

`key` is the object-store path. Leading slashes and `./local/tmp/...` workflow prefixes are stripped automatically by `normalize_key`. `local_path` is the local filesystem path.

### One positional argument; the rest by keyword

A storage call names one thing positionally: the key or prefix it acts on (for `upload_prefix`, `CloudStore.upload` and `CloudStore.upload_dir`, the local source). The other endpoint and `store` are keyword arguments. A payload stays positional beside its key: `upload_bytes(key, data)` and `put_json(key, obj)`.

A key and a local path are both `str`, and a key also accepts a `./local/tmp/...` path, so `upload_file(local_path, key)` type-checks and, when both are real local paths, uploads the wrong file without an error. Naming the second endpoint makes that swap impossible to write.

Passing a later parameter positionally (`upload_file(key, local_path)`, `exists(key, store)`, `CloudStore.upload(local_path, key)`, `CloudStore.upload_dir(local_dir, prefix)`) still works and emits a `DeprecationWarning` that names the parameters to pass by keyword. In v4.0.0 those parameters become keyword-only.

Bytes already in memory go through `upload_bytes(key, data)`, the one byte-put primitive. It runs on the same streaming transport as `upload_file` (part size, transfer budget, progress marks, telemetry), with the same post-write size check and `.sha256` sidecar, without staging the bytes on disk. A small payload is still a single PUT. `upload_file_from_bytes` is a deprecated alias for it, to be removed in v4.0.0.

### Which entry point to use

| You have / want | Use |
|---|---|
| Bytes in memory → one key | `upload_bytes(key, data)` |
| A JSON value → one key | `put_json(key, obj)`: a plain PUT, with no post-write size check and no sidecar |
| One small key → bytes in memory | `get_bytes(key)`: `None` on a miss. Small objects only: an object over `max_bytes` (8 MiB by default) raises `StorageObjectTooLargeError` before its body is read. A file goes through `download_file` |
| One JSON key → a JSON value | `get_json(key)`, the reader for `put_json`, with the same cap: `None` on a miss, and for a stored `null` (use `get_bytes` to tell them apart) |
| A local file → one key | `upload_file(key, local_path=...)` |
| One key → a local file | `download_file(key, local_path=...)`; `download_file_chunked` for GB-class objects |
| A directory, from a `@task` or `run()` | `App.upload` / `App.download` (adds validation and `FileReference` tagging) |
| A `FileReference`, outside `App` | `transfer.upload` / `transfer.download` |
| A state directory mirrored as-is (RocksDB, DuckDB, a parquet dataset) | `upload_prefix` / `download_prefix` (no local markers, no manifest) |
| A customer's own bucket | `CloudStore` |

Every row except `put_json`, `get_bytes` and `get_json` ends in the same primitives: `upload_file` / `upload_bytes` for writes and `download_file` / `download_file_chunked` for reads, so transfer integrity is the same whichever of those you call. `put_json` writes small configs with a plain PUT and skips both the readback and the sidecar; use `upload_bytes(key, msgspec.json.encode(obj))` when a JSON object needs them. `get_bytes` and `get_json` read a small object into memory with a plain GET and do not check its `.sha256` sidecar, even when `upload_bytes` wrote one; use `download_file` when a read must be verified. `put_json` takes only JSON values — dicts with `str` keys, lists, strings, 64-bit ints, finite floats, booleans and `None` — plus tuples, written as arrays, and `StrEnum` / `IntEnum` members, written as their value. It raises `NonJsonValueError` before writing anything else, rather than storing a `datetime` as a string or `NaN` as `null`. The state store's `save` and pub/sub `publish` apply the same rule. The same table is in the `application_sdk.storage` module docstring.

### Additional operations

```python
from application_sdk.storage import delete, exists, list_keys

await delete("artifacts/my-app/output.json")
found = await exists("artifacts/my-app/output.json")
keys = await list_keys("artifacts/my-app/")  # returns list[str]
```

`list_folders(prefix)` returns the names of the folders directly under a
prefix, one level deep and sorted: with `state/snowflake/1/a.parquet` and
`state/snowflake/2/x/b.parquet` in the store, `list_folders("state/snowflake/")`
returns `["1", "2"]`. It is a delimiter listing, so the store never sends the
keys inside the folders; use it instead of deriving folder names from
`list_keys`, which lists every key below the prefix. A key directly under the
prefix is not a folder, and a prefix that does not exist returns `[]`. It takes
the same `store` and `normalize` keywords as `list_keys`.

An empty "folder" object (an S3 `folder/` key, a GCS console folder) or an empty
local directory counts as a folder, but `list_keys` skips those markers, so
`list_keys` on a folder that `list_folders` named can return `[]`. The local
store keeps a directory after its keys are deleted, so there a folder stays
listed until the directory itself is removed. If the store,
or a proxy in front of it, ignores the delimiter and sends back nested keys,
`list_folders` raises `StorageError` rather than returning `[]`.

`delete_prefix(prefix)` removes every object under a prefix and returns the
number of objects this call actually removed. A key that vanishes between the
listing and the delete — a concurrent writer removed it first — is benign (the
desired end state is already true for it): it is logged as a warning naming the
prefix and excluded from the returned count rather than failing the caller.
Every other deletion error still raises `StorageError`.

`delete_prefix` refuses a prefix that names the store root — `""`, `"."`,
`"/"`, or the staging root `./local/tmp` itself — with `StorageRootKeyError`
(an `InvalidInputValueError`) before it lists anything: each of those
normalises to the empty prefix, which is every object in the bucket. With
`normalize=False`, `""` and an all-`/` prefix are refused.

### Prefix downloads

`download_prefix` writes one of two layouts, and picking the wrong one is
silent — the bytes arrive, just not where the reader looks:

```python
from application_sdk.storage import download_prefix

# Default: the full store path is preserved under local_dir.
# key "artifacts/run/transformed/table/a.json" → "<out>/artifacts/run/transformed/table/a.json"
await download_prefix("artifacts/run/transformed", local_dir="<out>")

# strip_prefix=True: only the tree *under* the prefix lands in local_dir.
# key "artifacts/run/transformed/table/a.json" → "<out>/table/a.json"
await download_prefix("artifacts/run/transformed", local_dir="<out>", strip_prefix=True)
```

Use `strip_prefix=True` whenever `local_dir` already names the same directory as
the prefix (the usual shape when recovering a run's `transformed/` or
`current-state/` tree), otherwise the prefix appears twice and a reader keyed on
a fixed subpath such as `<out>/table` finds nothing.

### Prefix fan-out: failure, cancellation, mirroring

`download_prefix`, `upload_prefix` and `delete_prefix` transfer objects
concurrently. If one transfer fails, or the caller is cancelled, the rest are
cancelled and the call **waits for their in-flight file I/O to stop** before it
propagates the error or cancellation. That includes a sync's index write and
prune. The error is still a bare `StorageError`, not an `ExceptionGroup`.

The wait lasts only while that I/O is making progress:
- **It finishes.** When the wait ends because the I/O stopped, nothing is still
  writing under `local_dir` (or to the prefix) when the error arrives, so a
  retry cannot race the previous attempt.
- **It gives up.** If none of the in-flight calls finishes within the task's
  no-progress allowance (`max_no_progress_seconds`, 900s by default), the call
  stops waiting, logs a WARNING naming them, and propagates anyway. Those calls
  are still running and **may still write**. A wedged local volume is the usual
  cause; see the
  [stalled-task runbook](../runbooks/stalled-task.md#a-storage-fan-out-that-stopped-waiting-for-its-threads).

This limit is enforced whatever `ATLAN_PROGRESS_WATCHDOG` is set to, because
the alternative is an unwind that never finishes.

### Memory: one transfer budget per process

The concurrency limits nest: refs in a task, files in a directory ref, range
GETs in a file. Their product is what a worker holds in memory, so one byte
budget bounds it. Every range GET, streaming download and multipart upload
behind the file transfers (`download_file`, `upload_file`, the prefix
operations, FileReference hand-offs) reserves the buffer bytes it will hold
before it holds them, `CloudStore`'s file and prefix transfers included.
`upload_bytes` (and so `CloudStore.upload_bytes()`) streams through the same
writer and reserves its part buffers too; the payload itself is the caller's
memory. Whole-object reads and small writes are outside it: `put_json`,
`get_bytes`, `get_json` and `CloudStore.get_bytes()` hold each object in memory without reserving. A transfer that does not
fit waits, and keeps marking progress while it waits, so the stall watchdog
does not kill it. A single transfer larger than the whole budget runs on its
own. The budget defaults to a quarter of the container memory limit; set
`ATLAN_STORAGE_TRANSFER_MEMORY_BUDGET_BYTES` to change it.

Both prefix transfers can mirror instead of adding:

```python
# local tree == listing: current files are skipped, unlisted files deleted
await download_prefix("artifacts/run/state", local_dir="<out>", strip_prefix=True, sync=True)

# prefix == local tree: keys this call did not upload are deleted
await upload_prefix("<out>", prefix="artifacts/run/state", prune=True)
```

`sync=True` skips an object when the listing's size and etag match what it was
downloaded at, and its local file still has the size and modification time it
had right after that download. A local file replaced with different bytes of the
same size is therefore downloaded again, unless the replacement also restored the
original modification time (`cp -p`, `touch -r`). These values are recorded in a
`.sdk-sync/` index inside the mirrored tree, which every walker and
`upload_prefix` skip. A listing with an object keyed inside `.sdk-sync/` (or any
other SDK working directory) is refused with `StorageConfigError`, since that
object would collide with the SDK's own files. Pruning happens only after every
download succeeds, and only inside the tree the prefix maps to. `prune=True` deletes nothing if an upload fails, keeps each uploaded key's
`.sha256` sidecar, and refuses an empty prefix.

---

## FileReference

`FileReference` is a serialisable pointer to a file in object storage. Use it in task contracts to pass large data between tasks without embedding it in the Temporal payload (which has a 2 MB limit).

```python
from application_sdk.contracts import FileReference, StorageTier

ref = FileReference(
    storage_path="artifacts/my-app/batch-001.parquet",
    tier=StorageTier.TRANSIENT,
)
```

### Fields

| Field | Type | Description |
|-------|------|-------------|
| `storage_path` | `str \| None` | Object-store key (single file) or prefix (directory) |
| `local_path` | `str \| None` | Local filesystem path, set after download |
| `tier` | `StorageTier` | Cleanup tier (see below); default `TRANSIENT` |
| `is_durable` | `bool` | `True` once the file has been uploaded to the object store; default `False` |
| `file_count` | `int` | Number of files this reference covers (default `1`) |

`FileReference` is safe to include in `Output` models because it is small (a path string + an enum). The actual file stays in object storage.

---

## StorageTier

`StorageTier` controls when `cleanup_storage()` deletes a file:

| Tier | Path prefix | Cleanup |
|------|------------|---------|
| `TRANSIENT` | `file_refs/` | Always removed at end of run, unless a `RETAINED`/`PERSISTENT` ref in the same run points at the same key |
| `RETAINED` | `{run_prefix}/file_refs/` | Removed only when `include_prefix_cleanup=True` (opt-in) |
| `PERSISTENT` | `persistent-artifacts/apps/{app_name}/…` | Never deleted by cleanup |

```python
from application_sdk.contracts import StorageTier

# Intermediate working file — deleted at end of every run
FileReference(storage_path="…", tier=StorageTier.TRANSIENT)

# Output artifact — kept for downstream consumers, removed on opt-in cleanup
FileReference(storage_path="…", tier=StorageTier.RETAINED)

# Connection config or incremental marker — kept forever
FileReference(storage_path="…", tier=StorageTier.PERSISTENT)
```

---

## App-Level Upload / Download

`App` provides two built-in methods for directory-level transfers with automatic `FileReference` tracking. Both accept `UploadInput` / `DownloadInput` objects:

```python
from application_sdk.contracts import UploadInput, DownloadInput, StorageTier

class MyConnector(App):
    async def run(self, input: ExtractionInput) -> ExtractionOutput:
        # Upload a local directory; returns UploadOutput with a single FileReference
        up = await self.upload(
            UploadInput(
                local_path="/tmp/output/",
                tier=StorageTier.TRANSIENT,
            )
        )
        # up.ref is a single FileReference (not a list)

        # Later, download back to a local path using a FileReference
        dl = await self.download(
            DownloadInput(
                ref=up.ref,
                local_path="/tmp/downloaded/",
            )
        )
        ...
```

Tracked `FileReference` objects are automatically registered for cleanup by `cleanup_storage()` at the end of the run.

The ref `download()` returns gets its tier from `DownloadInput.tier`. When that is unset, a download that re-materialises `ref` keeps `ref.tier`, so the run's own `TRANSIENT` output is still cleaned up. Any other download (a `storage_path` the run did not write, such as another app's output or the connection cache) is `RETAINED`, so end-of-run cleanup never deletes bytes the app does not own.

---

## Cleanup

`App` runs two cleanup tasks in `on_complete()`:

- **`cleanup_files()`** — removes local temp paths from tracked `FileReference` objects, then the run's scratch directory (`{TEMPORARY_PATH}/artifacts/apps/{app}/workflows/{workflow_id}/{run_id}/`), or instead the directories listed in `ATLAN_CLEANUP_BASE_PATHS` when that is set. A `download()` or materialise with no `local_path` lands in the run's scratch directory, so the default sweep removes it. `ATLAN_CLEANUP_BASE_PATHS` replaces that sweep rather than adding to it. `cleanup_files()` runs on one worker; every other worker that ran one of the run's tasks deletes its own copy of the run's scratch directory once the run has closed and nothing of it still runs there, whatever `ATLAN_CLEANUP_BASE_PATHS` says. A run started with cleanup off keeps it on every worker. That also covers a run that was terminated or timed out, which never reaches `cleanup_files()`.
- **`cleanup_storage()`** — deletes remote files according to their `StorageTier`. It sees the refs tracked on the worker it runs on and the stored refs the workflow read off every task's input and result, so a `TRANSIENT` file uploaded by a task on another worker is deleted too. The workflow passes at most 2000 refs, durable ones first; in a run with more, a `TRANSIENT` ref left out is deleted only if the cleanup runs on the worker that tracked it, and otherwise stays until the store's own expiry.

Tracked refs live in the run's in-memory app state on the worker that ran the task. Once the run has closed, each worker releases that state: it closes any cached client and, unless the run was started with `APPLICATION_SDK_ENABLE_CLEANUP_INTERCEPTOR` `false`, deletes the local files of the refs it tracked. The value pinned on the run decides, not the releasing worker's own, so a run started with cleanup off keeps those files on every worker.

Both are called automatically by the default `on_complete()` implementation. Do not call them directly from `run()` — cleanup is tied to workflow completion, not mid-run state.

---

## Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `ATLAN_MAX_CONCURRENT_STORAGE_TRANSFERS` | `4` | Max concurrent upload/download operations |
| `ATLAN_TEMPORARY_PATH` | `./local/tmp/` | Base path for local temporary files |
| `ATLAN_CLEANUP_BASE_PATHS` | _(empty)_ | Extra prefixes to clean up (comma-separated) |
| `ATLAN_OBSTORE_READ_TIMEOUT` | `90s` | Progress-based liveness bound — fail only if no bytes arrive for this long |
| `ATLAN_OBSTORE_TIMEOUT` | `30m` | Overall per-request wall-clock backstop |
| `ATLAN_STORAGE_RESUME_DOWNLOADS` | `true` | Resume interrupted chunked downloads from their checkpoint sidecar |
| `ATLAN_STORAGE_PROGRESS_LOG_INTERVAL_SECONDS` | `30` | Heartbeat log interval during long transfers (`0` disables) |
| `ATLAN_STORAGE_UPLOAD_PART_SIZE_BYTES` | `8388608` (8 MiB) | Multipart part size for uploads. Raise it when the destination makes part *count* expensive (e.g. an S3 proxy fronting GCS, which emulates multipart with 32-source-capped `compose` round trips) |
| `ATLAN_STORAGE_UPLOAD_MAX_CONCURRENCY` | `12` | Parts uploaded concurrently. Peak upload memory is roughly part size times this — lower it alongside a larger part size to hold memory steady |
| `ATLAN_STORAGE_TRANSFER_MEMORY_BUDGET_BYTES` | `0` (derived) | Transfer buffer bytes the SDK's file transfers may hold at once across the process; `put_json` and `CloudStore.get_bytes` are not covered (see [Memory](#memory-one-transfer-budget-per-process)). `0` takes a quarter of the container memory limit, at least 128 MiB, or 1 GiB when no limit is known |
| `ATLAN_STORAGE_VERIFY_TRANSFERS` | `true` | Validate every transfer's bytes (see [Transfer integrity](#transfer-integrity)) |
| `ATLAN_STORAGE_WRITE_SIDECARS` | `true` | Emit the `{key}.sha256` sidecar that downstream verification reads |

The `ATLAN_OBSTORE_*_TIMEOUT` values are durations such as `30s` or `1h 30m`. An empty value, or one that is not a duration (a bare `30` has no unit; `0` alone is accepted as zero), keeps the default; the second also logs a warning. Before, either one failed every object-store client construction with `failed to parse ... as Duration`.

---

## Transfer integrity

A producing app that dies part-way through a write — the motivating case was
`ENOSPC` during a state carry-forward — leaves a *truncated* artifact in the
object store and still reports success. The consuming app then downloads that
file on every retry and fails inside its parser (`Malformed JSON … unexpected
end of data`), burning the whole retry budget on a deterministically corrupt
input and attributing the failure to the consumer instead of the producer.

The SDK closes that loop at the byte layer both apps share, so every transfer
path is covered by the same checks rather than each caller rolling its own:

**On upload** (`upload_file`, and therefore `App.upload`, `FileReference`
persist, `upload_prefix`, and the writer chunk uploads):

1. the local file must not shrink between the opening `stat` and the read
   reaching EOF — a file truncated under the reader would put a prefix of the
   intended artifact in the store (`StorageIntegrityError`);
2. a HEAD after the writer closes must report the byte count that was sent —
   this is what catches a backend silently dropping the object (`StorageError`,
   retryable);
3. the SHA-256 computed during the upload pass is written to `{key}.sha256`.

**On download** (`download_file` / `download_file_chunked`, and therefore
`App.download`, `FileReference` materialize, `download_prefix`, and the
incremental-state fetches):

1. the bytes written to disk must match the size the store declared for the
   object — a shortfall is a truncated transfer (`StorageError`, retryable);
2. when `{key}.sha256` exists, the content must hash to it. A mismatch means
   the stored object is corrupt at source and raises `StorageIntegrityError` —
   **non-retryable**, naming the key and both digests, because a byte-stable
   corrupt file fails identically on every attempt.

Sidecars are SDK bookkeeping, never data: every listing helper
(`list_data_keys`, `list_data_objects`, …) excludes them, and `download_prefix`
consumes rather than mirrors them, so a directory handed to a reader that globs
it never contains files the producer did not write.

Objects written before this protocol existed, or by a non-SDK producer, simply
have no sidecar; those downloads keep the size check and skip the digest check.

The consolidated API host's file upload route (`POST /workflows/v1/file`) is a
producer too: it writes the same `{key}.sha256` sidecar beside every upload, so
a worker that downloads a setup-form file verifies it against the digest the
host recorded. The host cannot import `application_sdk.storage`, so the sidecar
key convention, the failure table and the gateway no-route retry both stacks
use live in the obstore-free `application_sdk/_storage_classify.py`.
The worker-only classifiers, which may name obstore's exception classes, live
beside the storage package's other private modules in
`application_sdk/storage/_classify.py`: the preflight probe's access buckets
(which the write path also reads to recognise a bucket relocation), the etag
precondition rule chunked downloads restart on, and the 401/403 evidence
`CloudStore` turns into a typed USER error.

### What this does not prove

The sidecar attests to **the bytes the SDK read at upload time**, not to the
artifact being semantically complete. A producer that wrote a truncated file to
disk and *then* uploaded it gets a sidecar recording the truncated content as
the expected digest, and every downstream check passes — exactly the intended
bytes moved, as far as the transfer layer can tell.

Closing that half is [atomic artifact writes](#atomic-artifact-writes) below.
What the transfer layer buys on top of it is narrower, and still worth having:
a file truncated *while the upload reads it* is caught; any corruption after a
good upload is caught on the next download rather than surfacing as a parser
error; and the failure is attributed to the artifact and its producing key
instead of to whichever consumer opened it.

---

## Atomic artifact writes

Every SDK writer that produces an app artifact writes it **atomically**: the
bytes go to a staging file, are flushed to the filesystem, and are renamed onto
the artifact's path in one step. The artifact's final path therefore either does
not exist or holds a complete file. A partial artifact is *unnameable*.

That matters because a truncated file at an artifact's real name is
indistinguishable from a correct one. It gets carried forward, uploaded, and
integrity-checked against its own truncated bytes, and the failure surfaces much
later inside a consuming app's parser — at a byte offset that is identical on
every retry, which is what makes it look like a consumer bug.

Covered writers: the incremental carry-forward state copy, the incremental
marker, incremental diff metadata, writer chunk output and its statistics
sidecar, and the local `.sha256` sidecar. Downloads get the same treatment:
`download_file` and `download_file_chunked` stage in `.sdk-partial/` and
publish with `os.replace`, so a shared `local_path` never exposes a partial
file to a concurrent reader (CONNECT-1126). Two consequences of the rename
publish: the destination is a fresh inode with mode `0600` on every download
(previously a pre-existing file kept its inode and mode), and a `local_path`
that is a symlink is replaced by a regular file rather than written through. `JsonFileWriter` chunks are the one
exception — successive calls append to the same file, and an append cannot be
staged and renamed without rewriting it — so those get the typed error below
without the atomicity.

Staging lives in a `.sdk-partial/` directory beside the artifact rather than as
a `.tmp` suffix next to it, so it is never picked up by a directory listing, a
directory `FileReference`, or a prefix upload. `safe_list_directory` and
`upload_prefix` read one shared definition of what to skip (`.sdk-partial/`,
`.sdk-writer-staging/`, and the `.sdk-sync/` index of a synced download).

The chunked staging file (`.sdk-partial/{name}.part`) and its resume checkpoint
are deterministic functions of the destination, so `download_file_chunked`
itself holds a per-destination lock for the whole transfer — two concurrent
downloads to one `local_path` serialise no matter which entry point they came
through (`materialize_file_reference`, `download_prefix`, batch, or a direct
call). A queued waiter marks activity progress on a short interval
(`ATLAN_STORAGE_LOCK_WAIT_PROGRESS_SECONDS`) so it is never killed as stalled
behind another activity's multi-GB download.

An app that opens its own file handle bypasses all of this. The guarantee covers
the writers the SDK owns, which is where app artifacts actually come from.

### Running out of disk

A write that fails for lack of space raises `DiskFullError` — a
`ResourceExhaustedError` leaf naming the path, the step, the bytes needed, and
the bytes free. A bare `OSError` is what this replaces: it carries no category,
so it lands in whatever broad `except` is in the call stack and the run reports
some unrelated downstream symptom instead.

The SDK's own writers raise it at the write. A write the SDK does not wrap — an
app's or template's own file handle, a `RollingFileWriter` flush — is typed at
the activity boundary instead: an `ENOSPC` / `EDQUOT` `OSError` whose path is
under `TEMPORARY_PATH` or `artifacts/` reaches Temporal as `DiskFullError`
(`SdrDiskFullError` on a Self-Deployed Runtime agent). An `OSError` on any other
path, or with no path, still reaches Temporal untyped, because it says nothing
about the app's volume.

This includes a download: `download_file` (and `download_file_chunked` below its
chunking threshold) raises `StorageDiskFullError` when the local volume runs out
of space (`ENOSPC` / `EDQUOT`), or has less free space than the store declared
for the object. It is a `DiskFullError` (code `RESOURCE_EXHAUSTED_DISK_FULL`),
so it names the volume to resize, and also a `StorageError`, so existing
`except StorageError:` blocks and the concurrent-download unwrapping keep
working. Any other failure writing the downloaded file is still a plain
`StorageError`.

The classification depends on object size today: above the chunking threshold,
`download_file_chunked` still reports the same `ENOSPC` as a plain `StorageError`
(tracked in FND-3279), and `download_prefix` routes every file
through that entry point, so one prefix download can fail as either type.

**This error is the signal that a deployment needs more ephemeral storage.**
Requests and limits are deployment configuration and are deliberately not
requested from the SDK or from app code — neither can know the number. The error
tells the operator which deployment to raise and roughly by how much.

Before a large write whose size is known up front, the SDK checks free space
first, so a plainly undersized volume fails in seconds with `needs ~N GiB, has
M` rather than corrupting output forty minutes in. The check is strict — free
space is not padded with an invented margin — so it catches the impossible write,
not the marginal one; a marginal write that still runs out is caught during the
write and reported identically.

---

## Backend Selection

The object-store backend is configured via Dapr component YAML at deploy time (see `components/objectstore.yaml` in the repo). No code changes are needed to switch between S3, GCS, Azure Blob, or local filesystem. For local development, the default components target a local filesystem path.

The SDK finds the component in `DAPR_COMPONENTS_PATH` the way the Dapr sidecar does: `*.yaml` and `*.yml` files, several `---`-separated components in one file, and a file that does not parse skipped with a `WARNING` rather than failing the lookup. A component the sidecar registers is one the SDK resolver sees.

---

## Supported Auth Modes

`create_store_from_binding` translates the Dapr component `spec.metadata` fields into the correct obstore configuration. Supported modes per provider:

### S3 (`bindings.aws.s3` / `bindings.s3`)

| Mode | Required fields |
|------|----------------|
| Static access key | `accessKey` + `secretKey` (+ optional `sessionToken` for temporary/STS-derived base creds) |
| AssumeRole via STS | `assumeRoleArn` (+ optional `sessionName`, `externalId` for a trust policy with an `sts:ExternalId` condition, `accessKey`/`secretKey`/`sessionToken` for base identity) |
| Instance profile / IRSA / env vars | Omit all credential fields |

`boto3` and `azure-identity` are core SDK dependencies — no extra install is required for these auth modes. The `[iam_auth]` and `[azure]` extras install nothing more. They are deprecated and removed in v4.0.0; drop them from `pyproject.toml` (conformance rule D017 warns on each).

### Azure Blob (`bindings.azure.blobstorage`)

Priority order when multiple modes are present: account key > SAS token > certificate > service principal > workload identity > managed identity.

| Mode | Required fields |
|------|----------------|
| Account key | `accountKey` |
| SAS token | `sasToken` or `sasKey` |
| Certificate-based service principal | `azureTenantId` + `azureClientId` + (`azureCertificateFile` or `azureCertificate`) |
| Service principal (client secret) | `azureTenantId` + `azureClientId` + `azureClientSecret` |
| AKS Workload Identity | `azureTenantId` + `azureClientId` (no secret; AAD webhook injects `AZURE_FEDERATED_TOKEN_FILE`) |
| User-assigned managed identity | `azureClientId` only |
| System-assigned MI / DefaultAzureCredential | Omit all credential fields |

Use `azureEnvironment` to target sovereign clouds (`AzurePublicCloud`, `AzureChinaCloud`, `AzureUSGovernmentCloud`, `AzureGermanCloud`).

### GCS (`bindings.gcp.bucket` / `bindings.gcs`)

| Mode | Required fields |
|------|----------------|
| Inline service-account key | Any SA JSON field that includes `private_key` or `private_key_id` |
| ADC / Workload Identity / metadata server | `bucket` + `project_id` only (no `private_key`) |

### `CloudStore` (customer buckets)

`CloudStore.from_credentials` reads the `csa-connectors-objectstore` credential (`authType`, `username`, `password`, `token`, `extra`) and builds its store through the same settings as the Dapr binding, so the same credentials give the same store on both paths. For S3:

| Field | Effect |
|-------|--------|
| `username` + `password` | Static access key; `token` adds the STS session token for temporary credentials |
| `extra.aws_role_arn` | AssumeRole via STS (+ optional `aws_external_id`, `aws_role_session_name`); `username`/`password`/`token` become the base identity |
| `extra.endpoint` | S3-compatible endpoint (MinIO, R2, ...). Must be `https://`: CloudStore always uses TLS with certificate verification and refuses an `http://` endpoint. A non-AWS endpoint disables object tagging and skips the bucket-region lookup (an AWS endpoint keeps the lookup) |
| `extra.force_path_style`, `extra.disable_tagging` | Path-style requests; explicit tagging override (wins over the non-AWS auto-detect) |
| `extra.conditional_put`, `extra.copy_if_not_exists`, `extra.checksum_algorithm` | obstore's `aws_conditional_put`, `aws_copy_if_not_exists`, `aws_checksum_algorithm` |
| `extra.server_side_encryption`, `extra.sse_kms_key_id` | Server-side encryption on writes |

`CloudStore` has no transfer code of its own. `get_bytes` reads through the same primitive as every other small read, so it rides out the gateway's "no Route matched" 404 and fails with the same typed leaves and evidence. `upload` and `upload_bytes` call `upload_file` and `upload_bytes`, `upload_dir` runs on the same tree upload as `upload_prefix`, and `download` runs on the same engine as `download_prefix`. Sidecars are off for all of them, because a customer bucket is not part of the SDK's sidecar protocol: no `.sha256` is written, and a `.sha256` file in the bucket or the local directory is moved as ordinary data. Every `CloudStore` write runs the post-write size check, so the credential must be allowed to HEAD the object it just wrote (`s3:GetObject`, `storage.objects.get`, or Blob read). `upload` and `upload_dir` have done this since FND-306; `upload_bytes` now does too. For a bucket whose policy grants PUT only, pass `upload_bytes(..., verify=False)`, or set `ATLAN_STORAGE_VERIFY_TRANSFERS=false` to turn the check off for the whole process.

ADLS also accepts `extra.endpoint` (`https://` only). GCS without a `password` uses Application Default Credentials, including a Workload Identity Federation (`external_account`) file, as the binding does.

Store construction lives in `application_sdk/_obstore_config.py`: each front-end (the Dapr binding, `CloudStore`, the API host) fills an `S3StoreSettings`, `AzureStoreSettings` or `GCSStoreSettings`, and `build_*_store` is the only code that turns settings into obstore config. A fix to that translation reaches every path.

---

## Required Cloud Permissions

The SDK uses a fixed set of object-level operations — no bucket creation, versioning, lifecycle, or presigned-URL generation. The tables below list the minimum permissions the access identity must hold on the target bucket or container.

### S3

Apply object-level actions to `arn:aws:s3:::BUCKET/*` and the list action to `arn:aws:s3:::BUCKET` in separate IAM statement entries.

| IAM action | Operations covered |
|---|---|
| `s3:GetObject` | GetObject (full and byte-range), HeadObject |
| `s3:PutObject` | PutObject, CreateMultipartUpload, UploadPart, CompleteMultipartUpload |
| `s3:AbortMultipartUpload` | Abort in-flight multipart upload on error (required for streaming write error paths) |
| `s3:DeleteObject` | DeleteObject and DeleteObjects (bulk batch — same IAM action) |
| `s3:ListBucket` | ListObjectsV2 — bucket-level permission, not object-level |

Minimal policy skeleton:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "s3:GetObject",
        "s3:PutObject",
        "s3:AbortMultipartUpload",
        "s3:DeleteObject"
      ],
      "Resource": "arn:aws:s3:::YOUR-BUCKET/*"
    },
    {
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::YOUR-BUCKET"
    }
  ]
}
```

**AssumeRole**: when using `assumeRoleArn`, the caller identity additionally needs `sts:AssumeRole` on the target role ARN. The role itself holds the bucket policy above.

### GCS

| IAM permission | Operations covered |
|---|---|
| `storage.objects.get` | GetObject (full and byte-range), object metadata / HeadObject equivalent |
| `storage.objects.create` | PutObject, resumable / streaming write |
| `storage.objects.delete` | DeleteObject (GCS has no native bulk-delete API — `delete_prefix` issues parallel single-object deletes) |
| `storage.objects.list` | ListObjects |

No `storage.buckets.*` permissions are needed. The smallest predefined role that covers all four is **`roles/storage.objectAdmin`** scoped to the bucket. Alternatively, create a custom role with exactly these four permissions.

### Azure Blob Storage / ADLS Gen2

**RBAC** — assign at container or storage-account scope:

| RBAC action | Operations covered |
|---|---|
| `Microsoft.Storage/storageAccounts/blobServices/containers/blobs/read` | GetBlob, GetBlobProperties (HEAD), ListBlobs, byte-range GET |
| `Microsoft.Storage/storageAccounts/blobServices/containers/blobs/write` | PutBlob, PutBlock + PutBlockList (streaming / block write) |
| `Microsoft.Storage/storageAccounts/blobServices/containers/blobs/delete` | DeleteBlob, BlobBatch delete (bulk — up to 256 keys per request) |

The smallest predefined role covering all three is **`Storage Blob Data Contributor`**. `Storage Blob Data Owner` is a superset and is only needed if you additionally require POSIX ACL management on ADLS Gen2.

**SAS token** — minimum permissions at container scope: `r` (read) + `w` (write) + `d` (delete) + `l` (list), i.e. a container-scoped SAS with **`rwdl`**.

**ADLS Gen2 with POSIX ACLs**: if the storage account has hierarchical namespace enabled and you use ACL-based access control instead of RBAC, the principal needs Execute (`X`) on every parent directory and Read / Write / Delete on the objects in scope. RBAC (`Storage Blob Data Contributor`) is simpler and is recommended unless you have a specific ACL requirement.

### What you do not need

These are commonly over-provisioned by accident:

- S3: any `s3:*Bucket*` action beyond `s3:ListBucket` (no lifecycle, versioning, ACL, tagging, or CORS operations)
- GCS: any `storage.buckets.*` permission
- Azure: `Microsoft.Storage/storageAccounts/blobServices/containers/write` (container creation)
