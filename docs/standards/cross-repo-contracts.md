# Cross-Repo Contracts

Some values this SDK produces are read by code that does not live here — the
Automation Engine, the runtime scenario suite, Heracles. For those, "the tests
pass" is not the whole bar: a rename or a relocation can be locally invisible
and still red another repo's suite, or worse, silently mis-route production
work.

Each entry below names one such value, what reads it, and the test in this repo
that pins it. **Before changing anything on this list, read the entry.** If you
are adding a value that another repo will read, add an entry and a pinning test
with it.

## The typed failure envelope (`FailureDetails`)

| | |
|---|---|
| **Produced by** | `AppError.to_failure_details()` in `application_sdk/errors/base.py`, wrapped into `ApplicationError(details=…)` by `_to_application_error()` in `application_sdk/execution/_temporal/activities.py` |
| **Served at** | `ApplicationError.details[0]` on every failed activity, plus `non_retryable` on the error itself |
| **Key** | `category`, `code`, `retryable`, `audience` at the top level; per-error context under `evidence` |
| **Read by** | The Automation Engine, which attributes a failed run from these fields instead of parsing exception strings; connector-pulse, which buckets runs by `failure_category` / `failure_code` for the failure boards |
| **Pinned by** | `TestFailureEnvelopeWireContract` in `tests/unit/errors/test_wire_contract.py` |

The envelope is the whole point of the typed-error hierarchy: a consumer is
supposed to branch on a field rather than regex a message. That makes the field
*names*, the enum *spellings*, and the category-to-code relationship a contract,
not an implementation detail.

`message` and `suggested_action` are **redacted where the envelope is built**, by
a `field_validator` on the model: URL userinfo of any shape
(`scheme://user:pass@host` or a bare token as the username → `scheme://***@host`;
only the Azure blob schemes' `container@account` addressing is left alone, and
only while no password is present) and secret-named query or DSN parameters
(`password=`, `api_key=`, `pwd=`, … → `***`). A consumer must not expect raw credential text in either
field, and must not rely on either as a stable identifier — the same handler
line can arrive redacted differently if the redaction rules change. The pass is
idempotent, so an envelope replayed off the wire compares equal. `evidence` is
handled by key name instead: a secret-named key is rejected, not masked.

What this means in practice:

- **`category` is coarse; `code` is the specific cause.** A consumer that keys a
  customer-facing attribution on `category` alone will mis-attribute the moment
  any app adds a leaf in that category — and every category already has several.
  This is not hypothetical; it has happened. If you need a `code` that does not
  exist yet, add one here rather than inferring it from the category downstream.
- **Renaming a field, or changing an enum's spelling, is a breaking change** for
  a consumer that cannot vote in this repo's CI. `FailureCategory` and
  `Audience` serialise by member *name*, so renaming a member is a wire change
  even though it looks like a local refactor.
- **`evidence` is per-`service`, not comparable across producers.** Two raise
  sites may report the same `code` and still populate `evidence` differently —
  the object-store write path sets `target` to a `scheme://bucket/key` URI,
  while the boot-time preflight gate sets it to the Dapr binding name for the
  same condition. Both are "what we were talking to" for their own producer.
  A consumer may group by `code` and read `evidence` for context, but must not
  assume a key holds the same *kind* of value across every producer of that
  code. If you need one that does, say so here and make it so at both sites.
- **Merging or re-categorising a code is a wire change too.** FND-4298 retired
  four codes: `INVALID_INPUT_CREDENTIALS_PARSE` (SQL) and
  `INVALID_INPUT_AZURE_CREDENTIALS_PARSE` now arrive as
  `INVALID_INPUT_CREDENTIAL_PARSE`; `TIMEOUT_SQL_CLIENT_CONNECT` and
  `TIMEOUT_SQL_PROBE` now arrive as `SOURCE_UNAVAILABLE_SQL_CLIENT_CONNECT_TIMEOUT`
  and `SOURCE_UNAVAILABLE_SQL_PROBE_TIMEOUT`, category `SOURCE_UNAVAILABLE`.
  `retryable` and `audience` did not change. A board keyed on an old code
  should add the new one.
- **Adding an `evidence` key is safe; repurposing one is not.** Evidence is the
  producing dataclass's fields, so a new field appears automatically — but a
  field that changes meaning silently changes what a consumer reads. Note that
  `evidence` keys are also gated by `is_secret_name` in `errors/base.py`
  (checked in `errors/wire.py`), which rejects the envelope outright rather
  than dropping the key.
- **`retryable` is not advisory.** It becomes `non_retryable=not
  effective_retryable` on the `ApplicationError`, so it *is* Temporal's retry
  decision. Flipping it for an existing failure class changes production retry
  behaviour, not just a dashboard label — coordinate it before landing.
- **A non-retryable task failure is non-retryable for the whole workflow.**
  Temporal reads `non_retryable` only on a workflow's *top-level* failure, and
  a task's error arrives wrapped in an `ActivityError`. So the generated
  workflow (`_lift_non_retryable_activity_failure()` in
  `application_sdk/execution/_temporal/app_workflow.py`) re-raises a non-retryable cause as a
  top-level `ApplicationError` with the same `type`, `message` and `details`,
  `non_retryable=True`, chained `from` the `ActivityError`. A workflow-level
  `RetryPolicy` then stops after one attempt instead of re-running a run that
  fails the same way each time. The workflow's terminal failure therefore
  carries the envelope at `details[0]` on the top level as well as on the
  wrapped activity failure underneath. A consumer may read either, but must
  not assume the top level is an `ActivityError`. `WorkerEvicted` is not
  lifted: it is non-retryable only so the eviction re-dispatch loop sees it at
  once. A retryable cause that used up its task retries is not lifted either.

## The served manifest's resolved `task_queue`

| | |
|---|---|
| **Produced by** | `resolve_manifest_tokens()` in `application_sdk/common/task_queue.py`, applied by the manifest route in `application_sdk/handler/metadata_routes.py`, which both the worker's handler service and the consolidated host (`handler/asgi.py`) register |
| **Served at** | `GET`/`POST /workflows/v1/manifest` (and the deprecated unversioned `/manifest` alias) |
| **Key** | `task_queue`, at `dag.<node>.task_queue`, `dag.<node>.inputs.task_queue`, and top level on single-node manifests |
| **Read by** | The Automation Engine, which writes it into the DAG and submits work to it; from FND-224, the runtime scenario suite's contract tier, which diffs it against the TWD trigger, the KEDA metadata and the rerouter's formula |
| **Pinned by** | `TestServedManifestTaskQueueContract` in `tests/unit/handler/test_service_manifest.py` |

The value is **stamped, not derived**: the route hands `resolve_manifest_tokens`
the queue this process was configured with — the same value `create_worker`
receives — and that value is copied into the manifest verbatim. It is
deliberately not re-derived from the environment at serve time, because an
explicit `ATLAN_TASK_QUEUE` / `--task-queue` override is not reproducible by
re-derivation. Two paths deriving the same answer is a convention that holds
until someone's inputs differ; one path copying the other's answer is
structural.

**On the consolidated host** the serving process is not the worker, so it
cannot copy the worker's in-process value. It stamps the worker's
`ATLAN_TASK_QUEUE` override when the host's app-env sync carries one
(`ATLAN_APPENV__<APP>__ATLAN_TASK_QUEUE`, from the app's `atlan.yaml`
`deploy.env`), and otherwise derives from the app's name and the deployment
name. It never reads the bare `ATLAN_TASK_QUEUE` or `ATLAN_APPLICATION_NAME`:
an override and an app name are one app's, and the host serves many
(`resolve_manifest_tokens(from_process_env=False)`). The deployment name is
`ATLAN_APPENV__<APP>__ATLAN_DEPLOYMENT_NAME` when set, else the host's own
`ATLAN_DEPLOYMENT_NAME`: the atlan-app chart gives the host and every app's
worker the same tenant-wide `deploymentName`. A Self-Deployed Runtime run
polls a different queue, but Heracles re-stamps every agent-side node with
`atlan-<sdr deployment>` on create and update (`stampSDRTaskQueue`), so the
served queue only reaches cloud-side nodes. With no deployment name at all it
stamps nothing and logs an ERROR. The residual risk is an override set on the
worker some other way (not in `deploy.env`): the host cannot see it. Pinned by
`test_metadata_route_parity.py`.

That is the FND-195 fix, and the failure it removed is silent by construction:
when the served queue and the polled queue disagree, nothing errors. AE submits
to one queue, the worker polls another, and the run sits unclaimed until its 24h
heartbeat backstop (CONNECT-183; the same gap stripped failure attribution in
HYP-1954).

What this means in practice for a change to `task_queue.py` or the manifest
route:

- **Renaming the key, or the path it sits at, is a breaking change** for a
  consumer that cannot vote in this repo's CI. It needs coordinating, not just
  a passing test run.
- **Reverting to token substitution** — filling `{app_name}` /
  `{deployment_name}` in place rather than replacing the whole template —
  reintroduces the original divergence. The module docstring in
  `task_queue.py` explains why at length; read it before proposing it again.
- **The unset case must stay loud.** A missing app name resolves to `None` and
  leaves the literal `{app_name}` token visible, rather than manufacturing
  `atlan-default-<deployment>`, which reads as a legitimate queue and hangs the
  run silently.

## The directory `FileReference` manifest (`manifest_path`)

| | |
|---|---|
| **Produced by** | The upload engine's directory pass, `_persist_directory()` in `application_sdk/storage/reference.py`, behind both `persist_file_reference()` and `transfer.upload()` / `App.upload()`; model `DirectoryManifest` in `application_sdk/storage/_manifest.py` |
| **Served at** | `FileReference.manifest_path` on every durable directory ref, in Temporal payloads passed between tasks — and between apps when one app's output is another's input |
| **Format** | JSON `{"version": 1, "files": [{"path", "sha256", "size_bytes"}]}`; `path` is relative to the ref's `storage_path` prefix, `/`-separated; `sha256` is lowercase hex |
| **Read by** | `materialize_file_reference()` and `App.verify_refs()` in consuming apps on an SDK that knows the field. An app on an older SDK drops `manifest_path` on decode and lists the data prefix instead (see below), so it never reads the manifest |
| **Pinned by** | `tests/unit/storage/test_directory_manifest.py` |

The manifest is the hand-off's statement of exactly which objects it covers.
It is written **last**, so its presence means every listed object landed, and
it is read instead of listing the prefix.

- **The location is carried, not derived.** The key is on the ref; it lives
  under the tier's `file_refs/` namespace (`{base}/file_refs/{uuid}.sdk-manifest`)
  and is never inside the data prefix or beside it. The suffix must never be
  `.json`: publish converters and apps glob run prefixes with `**/*.json` and
  would parse it as asset records (the same constraint as the current-state
  `.sdk-manifest` below). One case is unavoidable: `App.upload()`'s default
  directory prefix is the run root itself (`RETAINED`, no `storage_subdir`),
  and the run's `file_refs/` namespace sits under it. There the manifest is
  inside the data prefix, in the SDK-owned `file_refs/` subtree that already
  holds interceptor-persisted refs and their manifests, so an older SDK listing
  that prefix already sees objects of the same kind. Without a run prefix (a
  direct `transfer.upload()` call), a `RETAINED` upload writes no manifest and
  its ref lists as before. A consumer must read
  `manifest_path` and never compute it from `storage_path`. Do not move the
  manifest inside the prefix: an SDK that predates manifests lists the prefix
  and would read it as a data file.
- **The field is additive, and must stay optional.** An older SDK decodes a new
  ref with the default `extra="ignore"`, drops `manifest_path`, and falls back to
  listing — which is why the manifest must stay out of the prefix. Making the
  field required, or forbidding extras on `FileReference`, breaks mixed-version
  hand-offs mid-deploy.
- **Adding a manifest field is safe; changing `version`, renaming a field, or
  changing what `path` is relative to is not.** `DirectoryManifest` pins
  `version` to `1`, so an older reader rejects a v2 manifest with
  `StorageIntegrityError` rather than misreading it. Bumping it needs a reader
  that accepts both, shipped first.

## The `FileReference` store tag (`store`)

| | |
|---|---|
| **Produced by** | `App.download()` / `App.upload()` (`_tag_ref_store` in `application_sdk/storage/_app_tasks.py`), which set `StoreTarget.UPSTREAM` when they read from or wrote to a distinct upstream store |
| **Served at** | `FileReference.store` in Temporal payloads, as `"deployment"` or `"upstream"` |
| **Read by** | `materialize_file_refs()` / `fetch()` (via `_resolve_ref_store` in `application_sdk/storage/file_ref_sync.py`), which pick the store a ref is materialised from |
| **Pinned by** | `tests/unit/app/test_transfer_ref_store.py` |

- **The field is additive and must stay optional, defaulting to `deployment`.**
  A producer on an older SDK sends no `store`. It is read as `deployment`, which
  is where that SDK's interceptor always read. A consumer on an older SDK drops
  the field and reads `deployment` as before.
- **Do not rename the two values.** They are `StoreTarget`'s string values, and
  `VerifyRefsInput.store` shares them.
- **An `upstream` ref with no upstream store bound reads the deployment store.**
  This mirrors `App.download()`'s own `upstream_storage or storage` routing.
- **The tag works only inside one run, so it does not cross app boundaries.**
  Every payload that enters a run from outside has `store=upstream` reset to
  `deployment` on every ref: the start input (`_validate_workflow_input`, which
  also covers `continue_with`) and every `@update` argument (the interaction
  relay). Signals and queries carry no payload. Honouring the tag on those
  payloads would let any external caller materialise any key in the upstream
  bucket. The reset reaches typed fields, model extras, and plain dicts shaped
  like a dumped ref (`storage_path`, `is_durable` and `store` keys). The dicts
  are covered because an app may round-trip refs through untyped state with
  `model_dump()` and `FileReference(**raw)` across `continue_with`. A ref that one app outputs and
  another app takes as input therefore reads the deployment store, as before
  this field existed. That consumer should go through `App.download(ref=...)`,
  which routes to upstream itself.
- **The fix needs the consuming worker on an SDK that knows the field.** Within
  one app, `download()`/`upload()` and the task they hand off to run on the
  same worker build, so one SDK bump covers both sides. Do not rely on an older
  worker honouring the tag during a rolling deploy: it drops the field and
  reads the deployment store.

## The `FileReference` size hint (`size_bytes`)

| | |
|---|---|
| **Produced by** | `persist_file_reference()` and the single-file branch of `materialize_file_reference()` in `application_sdk/storage/reference.py` |
| **Served at** | `FileReference.size_bytes` in Temporal payloads, an `int` or `null` |
| **Read by** | `materialize_file_refs()` / `has_refs_to_materialize()` (via `_local_copy` in `application_sdk/storage/file_ref_sync.py`), as one condition for reusing `local_path` on the same pod without a download |
| **Pinned by** | `TestSizeBytesWireContract` in `tests/unit/storage/test_file_ref_handoff.py` |

- **The field is additive and must stay optional, defaulting to `null`.** A
  producer on an older SDK sends none, and the consumer falls back to the
  local marker alone. A consumer on an older SDK drops the field on decode.
- **It is a hint, never a check of the stored object.** A wrong value can only
  force a re-hash or a re-download, never make a stale file look current —
  the local marker's stat and digest still have to agree. That is why a value
  from outside the run needs no reset at the workflow boundary, unlike `store`.
- **Directory refs leave it `null`.**

## The skipped-records artifact, layout and metrics

| | |
|---|---|
| **Produced by** | `skip_record` and `merge_run_skips` in `application_sdk/outputs/skipped.py`; scheduled by `App.merge_skipped_records` ([ADR-0022](../adr/0022-skipped-record-capture.md)) |
| **Layout** | `{run prefix}/skipped-records.ndjson` (merged, one per run) and `{run prefix}/skipped-records/parts/{activity_id}.ndjson`, where the run prefix is `WORKFLOW_OUTPUT_PATH_TEMPLATE` |
| **Line shape** | `{"record_id", "entity_type", "reason", "detail", "record"}`; `reason` is a `SkipReason` value (`blank_identity`, `missing_required_field`, `malformed_record`, `unsupported_type`); `detail` is a string or `null`, at most 2 KB of UTF-8, and a longer one is cut on a character boundary and ends with `…[truncated N bytes]` |
| **Run outputs** | artifact `skipped-records`; metrics `skipped-records`, `skipped-records-<reason>` (kebab-case), `skipped-records-truncated`, `skipped-records-unpersisted`; status `partial_success` |
| **Read by** | Run-output consumers (the Automation Engine UI) and anyone aggregating skips across the fleet |
| **Pinned by** | `tests/unit/outputs/test_skipped.py`, `TestSkippedRecordsThroughInterceptors` in `tests/unit/execution/_temporal/interceptors/test_output_interceptor.py`, `tests/unit/app/test_merge_skipped_records.py` |

**Absence means zero.** A run that skipped nothing has none of these: no artifact,
no metric, no file. Consumers must treat a missing `skipped-records` metric as 0
rather than as "unknown". Renaming a `SkipReason` value or a metric breaks
fleet-wide aggregation across SDK versions, so add new members rather than
renaming existing ones.

## The lineage coverage rows, ref hash and outcome event

| | |
|---|---|
| **Produced by** | `run_coverage_step` in `application_sdk/observability/lineage/run.py` ([ADR-0024](../adr/0024-lineage-coverage.md)); the ref hash by `components_hash` in `identity.py`; the event fields by `coverage_outcome_fields` in `outcome.py` |
| **Layout** | In the directory the app passes: `lineage-coverage-assets.json` (NDJSON, one row per asset), `lineage-coverage-refs.json` (NDJSON, one row per lookup ref), `lineage-coverage.json` (summary) |
| **Asset row keys** | Always: `assetType`, `qualifiedName`, `name`, `assetKey`, `verdict`, `reasonCode`, `reasonCategory`, `gapCategory`, `expectedBasis`, `customerMessage`, `funnelBucket` (a `FunnelBucket` code, not label text; an app override that is not one is ignored), `appReasonCode`, `ambiguousRefCount`, `otherLineage`, `hasLineage`, `lineageKind` (`RELATIONSHIP`, `CROSS_SOURCE` or null), `processCount`, `processQualifiedName`, `inputCount`, `concreteInputCount`, `crossSourceInputCount`, `refCount`, `resolvableRefCount`, `refConnectors`, `fieldsTotal`, `fieldsWithLineage`, `fieldsPending`, `columnRefCount`, `resolvableColumnRefCount`. When recorded: `recordedCode`, `failedAttempts`, `partialFailures`, `unusable`, `reasonDetails`, `attributes`, `fieldReasons`, `entityAttributes`. Provisional, because the code behind them is still private (ADR-0024): the values of `funnelBucket`, and `appReasonCode`, `ambiguousRefCount` and `otherLineage`, which only matter once the lookup reports per ref (until then `appReasonCode` is null and `ambiguousRefCount` is 0) |
| **Ref row keys** | `qualifiedName`, `processQualifiedName`, `componentsHash`, `identityVersion`, `components`, `matchTypeNames`, `noMatchAction`, `expected` |
| **Ref hash** | SHA-256 over `connectorType\|databaseName\|schemaName\|tableName\|name` of `arsIdentity.components` (`name` falls back to `columnName` when it is null, not when it is blank), `identityVersion` 2. Each value is stripped; `connectorType` is lower-cased, the rest upper-cased; a null is the empty string. The asset lookup must compute the same string to join its per-ref outcomes |
| **Summary** | When rows were written (`OK`, `DEGRADED`), keys `appName`, `ledgerVersion`, `coverageStatus`, `recorderError`, `recorderSkippedCalls`, `refineErrors`, `orphanRecordedKeys`, `orphanRecordedAssetKeys`, `orphanRecordedReasons`, `unregisteredReasonCodes`, `warnings`, `run`, `totals`, `verdicts`, `byType`, `byKind`, `gaps`, `categories`, `read`, `outcome`. `byKind` counts verdicts per lineage kind (`RELATIONSHIP`, `CROSS_SOURCE`, `UNKNOWN`) and `totals.coverageRateByKind` gives the rate within each. A `FAILED` summary has `appName`, `ledgerVersion`, `coverageStatus`, `coverageError`, `run` and `outcome` only. `coverageStatus` is `OK`, `DEGRADED` or `FAILED`; `ledgerVersion` is bumped with any change to the asset row keys or what one means |
| **Event** | `"Lineage coverage outcome"`, one per run, with `app_name`, `lineage_coverage_status`, `lineage_assets_total`, `lineage_valid`, `lineage_invalid`, `lineage_missing`, `lineage_valid_none`, `lineage_pending`, `lineage_coverage_rate`, `lineage_coverage_summary` |
| **Read by** | Support tooling that answers "why does this asset have no lineage" from the rows; each app's lakehouse mapping (the Tableau app writes them to `apps.tableau.lineage_*`); ClickHouse queries over the event; the asset lookup (publish), once it reports per-ref outcomes on the hash |
| **Pinned by** | `tests/unit/observability/lineage/test_wire_contract.py` (row keys, ref row keys, summary keys, event keys, status values, the reasons that expect no lineage), `test_funnel.py` (the `FunnelBucket` values) and `tests/unit/observability/lineage/test_identity.py` (the hashed string) |

The rows carry asset names and stay in the tenant's own store. Only the event
leaves the run, and it holds counts and the status, never a reason code.

**`matchTypeNames` is not in the hash**, so two refs to the same name that
request different types share one: a consumer that needs one outcome per ref
compares `matchTypeNames` too. **A reason with `expected = True`** turns a
missing asset into `VALID_NONE` and takes it out of the coverage rate, so adding
one changes every app's rate; the pinned list is the place to notice.

## The fetch-failures artifact, layout and metrics

| | |
|---|---|
| **Produced by** | `record_fetch_failure` and `persist_activity_fetch_failures` in `application_sdk/outputs/fetch_failures.py`, merged by `merge_run_log`; scheduled by `App.merge_fetch_failures` ([ADR-0022](../adr/0022-skipped-record-capture.md)) |
| **Layout** | `{run prefix}/fetch-failures.ndjson` (merged, one per run), `{run prefix}/fetch-failures/parts/{activity_id}.ndjson`, and `{run prefix}/fetch-failures.incomplete.json`, written as `{"pending": true}` (plus `"unpersisted"`) before the merge, overwritten with `{"truncated": N, "unpersisted": M}` (scoped lines) when a scoped line may be missing, and deleted otherwise (a present marker means "incomplete"; lost unscoped lines are metrics only); the run prefix is `WORKFLOW_OUTPUT_PATH_TEMPLATE`. the workflow sets `PublishInputMixin.fetch_failures_path` (the merged file's key) and `fetch_failure_count` (the run's `fetch-failures` count; `-1` unknown) on the result |
| **Line shape** | `{"record_id", "entity_type", "reason", "endpoint", "http_status", "detail", "scope"}`; `reason` is a `FetchFailureReason` value (`source_unavailable`, `not_found`, `forbidden`, `rate_limited`, `invalid_request`); `scope` is `null` or `{"prefix": <qualified-name prefix>, "types": null \| [<type name>, ...]}` (`FetchFailureScope`; spaces allowed; `types` sorted and deduplicated), kept once per (prefix, types, reason) outside the line cap; `detail` is capped as for skipped records (2 KB of UTF-8, `…[truncated N bytes]` marker) |
| **Run outputs** | artifact `fetch-failures`; metrics `fetch-failures`, `fetch-failures-<reason>` (kebab-case), `fetch-failures-truncated`, `fetch-failures-unpersisted`, `fetch-failures-scoped-truncated`, `fetch-failures-scoped-unpersisted`, `fetch-failures-scoped-duplicates`; status `partial_success` |
| **Read by** | Run-output consumers (the Automation Engine UI), anyone aggregating extraction gaps across the fleet, and the Publish App (through `fetch_failures_path`, once a connector's AE manifest maps it), which keeps cached assets inside a line's `scope` and skips deletes when the incomplete marker exists |
| **Pinned by** | `tests/unit/outputs/test_fetch_failures.py`, `TestFetchFailuresThroughInterceptors` in `tests/unit/execution/_temporal/interceptors/test_output_interceptor.py`, `tests/unit/app/test_merge_fetch_failures.py`, `tests/unit/contracts/test_sdr_egress_publish_path_contract.py` |

**Absence means zero**, as for skipped records: a run that recorded no fetch failure has no
artifact, metric or file. Add `FetchFailureReason` members rather than renaming existing ones.

## The connection-scoped `persistent-artifacts` layout

| | |
|---|---|
| **Produced by** | `get_persistent_s3_prefix()` in `application_sdk/common/incremental/helpers.py`, from `PERSISTENT_ARTIFACTS_S3_PREFIX_TEMPLATE` in `application_sdk/constants.py`; local counterpart `get_persistent_artifacts_path()` |
| **Layout** | `persistent-artifacts/apps/{application_name}/connection/{connection_id}/`, where `connection_id` is the **last** segment of `connection_qualified_name` |
| **Written under it** | `marker.txt` (the incremental watermark, via `persist_marker`), `current-state/`, and per-app siblings such as a miner's own marker file |
| **Read by** | Every connector app doing incremental extraction — the crawler and the miner of the same connection both key off this prefix, in separate repos, and must agree; the object store retains it across runs, so past runs read what past SDK versions wrote |
| **Pinned by** | `TestExtractEpochId` and `TestGetPersistentS3Prefix` in `tests/unit/common/incremental/test_helpers.py`; conformance `P048`/`P049` enforce that apps derive it from here rather than re-deriving it |

This prefix is **state, not just a path**. It is the address of a watermark that
outlives the run that wrote it, so a change to how it is derived does not fail —
it silently relocates every existing connection's marker. The next run finds no
marker at the new address, treats itself as a first run, and re-extracts from
the beginning; the old marker is orphaned where nothing will look for it again.
Nothing errors, and the only visible symptom is a full extraction where an
incremental one was expected.

Two consequences for changes here:

- **Changing the segment choice, the template, or the `application_name`
  fallback is a data migration**, not a refactor. Existing markers live at the
  old address. `ATLAN_APPLICATION_NAME` is not set in every app's `atlan.yaml`,
  so apps that pass `application_name` explicitly and apps that rely on the
  fallback resolve different directories for the same connection — aligning
  those two is exactly such a migration and needs its own plan.
- **A non-epoch last segment must keep warning rather than raising.**
  Connections named after a workflow (`default/oracle/some-name`) are produced
  by tenants that provision programmatically; they crawl normally, so failing
  them here would fail one leg of a connection whose other leg works. An app
  that re-derives the segment and raises reintroduces CONNECT-1136, where a
  miner rejected names its own crawler accepted and one tenant's query lineage
  went missing with every test green. The one rejected case is an *empty* last
  segment, which is not a name and would collapse every such connection onto a
  single shared directory.

## The S3 current-state layout, its manifest, and the incremental diff

| | |
|---|---|
| **Produced by** | `CurrentStateStore.commit()` in `application_sdk/common/incremental/state/store.py`, called by `create_current_state_snapshot()` in `state/state_writer.py`; the diff by `create_incremental_diff()` / `_write_metadata()` in `state/incremental_diff.py`, uploaded by `create_current_state_snapshot()` before the commit |
| **Layout** | Under the connection-scoped prefix (previous entry), `persistent-artifacts/apps/{app}/connection/{id}/`: **current state** at `current-state/{entity}/{stamp}--{file}.json` plus `current-state/.sdk-manifest`; **incremental diff** at `runs/{run_id}/incremental-diff/` (`INCREMENTAL_DIFF_SUBPATH_TEMPLATE`) with `table/`, `column/`, `schema/`, `database/`, `delete/table/`, `delete/column/` and `metadata.json` |
| **Shape** | `.sdk-manifest` is JSON: `version`, `run_id`, `committed_at`, `keys` → size. `{stamp}` is 12 hex characters derived from the committing run ID. After the manifest is written, the commit prunes every key the manifest does not name — the snapshot it replaced, a failed run's uploads, and unstamped legacy keys — except keys with its own run's stamp, since two attempts of one run can overlap. An earlier attempt's leftovers go with the next run's commit. It then re-uploads any key the manifest names that the store no longer holds. Between a failed run and the next commit, a listing can hold stamped keys the manifest does not name — the manifest, not the listing, is the snapshot. This relies on one run per connection at a time, which scheduling guarantees. `metadata.json` is JSON with `is_incremental`, `tables_created`, `tables_updated`, `tables_backfill`, `tables_deleted`, `columns_total`, `columns_deleted`, `schemas_total`, `databases_total`, `total_changed_entities`, `total_files` |
| **Read by** | **Argo publish templates** in marketplace-packages — the incremental connectors pass `current-state/` as `transformed-input-path` (marketplace-scripts' `convert_transformer_file_structure` globs it with `**/*.json` and takes the parent directory as the asset type), and `metadata.json` routes the publish (diff with entities → stream publish; no diff → batch publish; diff with zero entities → skip). **atlan-snowflake-app**, which duplicates the layout: it builds the `persistent-artifacts/apps/{app}/connection/{id}` prefix and the `current-state` subpath from its own constants rather than from this SDK. **atlan-oracle-app**, which rebuilds the object keys under that prefix itself. The SDK's own `probe()` on the next run |
| **Pinned by** | `tests/unit/common/incremental/test_current_state_store.py` (`test_manifest_name_is_invisible_to_the_publish_glob`, the commit/prune tests, the two-run end-to-end test), the FND-3061 regressions in `test_state_lifecycle_characterization.py`, and `TestWriteMetadata` in `tests/unit/common/incremental/test_incremental_diff.py` (`test_metadata_key_set_is_the_argo_routing_contract` pins the exact `metadata.json` key set) |

Constraints that come from the readers:

- **The manifest must never match `**/*.json`.** A root `_manifest.json` would
  be parsed by the publish converter as asset records under an asset type
  named `current-state`. Hence the dot-prefixed, suffix-less `.sdk-manifest`.
- **Entity files must stay directly under `{entity}/`.** The converter reads
  the asset type from the file's parent directory, so the run stamp goes in
  the file name, never in a subdirectory. Readers must glob `{entity}/*.json`:
  file names change every commit.
- **The prefix, `current-state`, and `runs/{run_id}/incremental-diff` are
  spelled out in other repos.** atlan-snowflake-app and atlan-oracle-app do
  not import them from here, so renaming or relocating any segment strands
  those apps' state exactly as the previous entry describes for the marker —
  silently, with a full re-extraction as the only symptom. Coordinate the
  change with both apps, and with the Argo templates, before landing it.
- **A key a reader rebuilds must still exist after the prune.** An app that
  constructs a current-state key by name rather than listing the prefix will
  miss run-stamped files; that app must list `{entity}/`, not guess a name.
- **The snapshot is the manifest, not the listing.** A reader that lists or
  globs `current-state/` — the Argo publish converter, atlan-oracle-app's
  direct `download_prefix` reads — also sees stamped keys no manifest names: a
  failed commit's upload, until the next commit prunes it (see **Shape**).
  New readers go through `CurrentStateStore.probe()` / `materialize()`, which
  read only the manifest's keys. Glob readers that run after a commit, such as
  Argo publish, see only its snapshot. A glob reader that runs before the next
  commit, such as atlan-oracle-app's carry-forward reads, still sees a failed
  run's copy, and the fix for it is to read through the manifest. The old
  layout was worse on both counts: it never pruned at all.
- **A damaged manifest resets the connection to a full extraction.** If
  `.sdk-manifest` is unreadable or names a key the store does not hold, the
  template's probes treat the snapshot as absent (`DamagedManifestPolicy.TREAT_AS_ABSENT`):
  the run extracts in full, writes no diff, and its commit replaces the
  manifest and prunes every key it does not name. For readers this means a
  damaged manifest is followed by one full snapshot — and a batch publish, not
  a stream one — rather than a connection that fails every run. A failed
  listing or manifest read still fails the task, so a transient outage never
  becomes a full extraction.
- **`metadata.json` keys are routing inputs.** Adding a key is safe; renaming
  or dropping one — or writing it non-atomically — changes which publish mode
  Argo picks. It is written with `atomic_write` because a truncated counts
  block reads as zero entities and turns a stream publish into a skipped one.
- **Diff before commit.** The diff is uploaded before `CurrentStateStore.commit`
  moves the snapshot, so any committed snapshot has a durable diff behind it;
  a publish step reading both never sees a committed snapshot without its diff.

## The preflight gate's Temporal failure payload

| | |
|---|---|
| **Produced by** | `_gate_error()` and `_plumbing_error()` in `application_sdk/execution/_temporal/preflight_gate.py`, on every error that leaves the `{app}:preflight` activity, and on the block the workflow raises for a dead gate frame (`build_workflow_block()`, which routes through `_gate_error()`) |
| **Shape** | An `ApplicationError` whose `details[0]` is one `FailureDetails` (category, code, audience, retryable, message, suggested_action, evidence) and whose `details[1]` is `{"status": ..., "checks": [...], "attempt": N}`, every check in wire form. `status` is `not_ready` on every exit the gate attributes to the source, and `null` on a gate-plumbing failure, where no verdict was reached and the run proceeds. `attempt` is the activity attempt that raised. The wire `type` is `PreflightFailed` for the block, `PreflightNoVerdict` for a non-final attempt's retry marker, and the raising class name (e.g. `DependencyUnavailableError`) for a gate-plumbing failure. `details[0]` is present even when the raising leaf's own evidence cannot be serialised; the gate synthesises one rather than leave the position empty. For a verdict with no typed error, `details[0].message` is the handler's `result.message`, else every failed check's line joined with `; `, else a fixed line — the same string the raised error's message and the log rows carry |
| **Read by** | The Automation Engine, which attributes a failed run from `details[0]` of the terminal failure and of the gate activity's failure; the Temporal UI's activity pane, which renders `details[1]`; the workflow itself, which reads `attempt` and the marker's evidence off a killed frame's chain |
| **Pinned by** | `TestEveryExitCarriesFailureDetails`, `TestPlumbingPayloadNeverLosesItsPrimary` in `tests/unit/execution/test_preflight_gate_classification.py`, and `TestEveryGateErrorCarriesTheAttempt` in `tests/unit/execution/test_preflight_gate_classification_attempts.py` |

Every exit shares one builder on purpose. A consumer must be able to read a killed attempt's
chain and find the previous attempt's typed evidence, so the retry marker cannot carry less
than the block does; and a plumbing failure that left the activity as a bare class name gave
the reader nothing to attribute at all. The workflow parses this payload inside its own
`except`, so it reads tolerantly: a `details[0]` it cannot parse is `gate_broken` and fails
open rather than failing the workflow task, and a single check it cannot parse is dropped
from `checks` while the block stands on `details[0]`. `checks` may therefore be shorter
than the handler's list, and it is empty on the `frame_lost` block the workflow raises for
a killed attempt that left no evidence. A consumer must attribute from `details[0]` and
treat `checks` as supplementary, never index `checks[0]`.

`details[0]` is `_primary_failure()` in `application_sdk/preflight/outcome.py` (re-exported from `application_sdk/handler/_preflight_outcome.py`): the
verdict's aggregate `result.error` when set, else the most decisive failed check (the first in
<!-- gate-policy:deterministic-blocking -->`AUTH`, `PERMISSION`, `NOT_FOUND`, `INVALID_INPUT`, `PRECONDITION`<!-- /gate-policy -->, then the first in
<!-- gate-policy:retried -->`RATE_LIMITED`, `SOURCE_UNAVAILABLE`<!-- /gate-policy -->, then the first typed error;
the sets are `application_sdk.preflight.policy`).
Before FND-3774 it was the first failed check, so a verdict mixing an unreachable or timed-out row
with a later `AUTH` row now names the `AUTH` row. Since FND-3774 a hard gate also raises
`PreflightNoVerdict` on a non-final attempt whose `details[0]` is in
<!-- gate-policy:retried -->`RATE_LIMITED`, `SOURCE_UNAVAILABLE`<!-- /gate-policy -->, so that
marker now appears on ordinary runs, not only with storage verification opted in.

## Submission-time validation: `/workflows/v1/validate` and `/start`'s 422

| | |
|---|---|
| **Produced by** | `validate_workflow_config` in `register_metadata_routes()` (`application_sdk/handler/metadata_routes.py`, in the api distribution), which resolves the contract through the same `_resolve_input_contract` as `/input-contract`; `/start`'s 422 comes from `_parse_start_request()` in `application_sdk/handler/service.py`. Both 422 bodies are built by the `RequestContractError` handler in `application_sdk/handler/routes.py` |
| **Served at** | `POST /workflows/v1/validate?entrypoint=<name>` on the consolidated API host and on the worker (200 or 422, never dispatches), and the same 422 shape from the worker's `POST /workflows/v1/start` |
| **Key** | 422: `success: false`, `message`, `detail[]` of `{field, message, type}`. `field` is the dotted pydantic location (a missing required field has `type: "missing"`); pydantic's `input` is never included, and the SDK's own validators never embed the value in `message` (an app's custom validator is passed through as written). Missing credential fields (FND-502) use three prefixes: `credentials.<path>` (inline credential), `agent_json.<auth-type>.<path>` (agent mapping) and `credential_guid` (no reference) |
| **Read by** | Workflow creation callers (Heracles), which call `/validate` on the API host with the body they will later send to `/start`, and surface `detail[]` to the user |
| **Pinned by** | `tests/unit/handler/test_validate_route_host.py` and `tests/unit/handler/test_validate_route_credentials.py` (host), `TestValidateWorkflowConfig` in `tests/unit/handler/test_service_entrypoints.py` and `test_start_contract_misfit_answers_422_naming_the_field` in `tests/unit/handler/test_service_start.py` (worker) |

`/validate` judges the body against the **published** contract, the model
`/input-contract` serves. The schema a caller reads and the verdict it gets
come from one resolution, so they cannot drift. Don't give `/validate` its own
contract lookup. A caller must treat 422 as final: the same body never succeeds
on retry. Before FND-501, `/start` answered these as 500 "Failed to start
workflow", so a caller that retried 5xx retried them uselessly.

## The preflight-results write route

The one entry here that runs the other way: the SDK is the **caller**, not the
producer. It holds another repo's address, route path and request shape.

| | |
|---|---|
| **Produced by** | `PREFLIGHT_RESULTS_ENDPOINT` in `application_sdk/constants.py`; the row is built by `build_check_result()` from the `verdict` of the gate's `OutcomeRow` (`application_sdk/preflight/outcome.py`), the same object the gate logs, and sent by `post_check_result()` in `application_sdk/execution/_temporal/preflight_persist.py`, from the injected preflight gate |
| **Sent to** | `POST http://system-workflows.system-workflows-app.svc.cluster.local:8000/continuous-preflight/check-results` — the **whole URL is one constant**, never composed from a base plus a path |
| **Body** | `PreflightCheckResult`: `workflow_slug`, `origin`, `payload`, `extraction_method`, `connection_qualified_name`, `app_id`, `app_version`. Field names must match the receiver's request model exactly; `origin` and `extraction_method` are validated server-side against closed enums |
| **Read by** | The `system-workflows` app (`atlanhq/atlan-system-workflows-app`, `app/continuous_preflight/api.py`), which holds the only writer principal for the tenant's `apps.system-workflows` Iceberg namespace and derives the table's own columns from `payload` |
| **Pinned by** | `TestThePreflightResultsRouteContract` in `tests/unit/execution/test_preflight_persist.py` |

The SDK ships the **whole URL, path included**, because the route belongs to the
app that serves it: holding a base address and appending a path here would
hardcode another repo's route layout and ship it stale the day that entrypoint's
prefix changes. The host is safe to pin — the receiving app cannot be renamed
without moving the Iceberg namespace its table lives in, so its name, and
therefore its Service DNS, cannot change. The **path** carries no such
protection, which is exactly why it is written down here.

Three consequences, and the first two are silent by construction — the write is
scheduled and abandoned, its response is never recorded beyond a status code, and
nothing retries. A break costs rows, not runs, and nothing goes red:

- **Renaming the route path is a breaking change** for every already-deployed SDK
  version, not just the next release. That app's own docs describe the prefix as
  "the entrypoint's own name", a locally-chosen convention it has renamed once
  before; from this constant's first release it is frozen. Coordinate it, and
  serve both paths until the old SDK versions retire.
- **The route is unauthenticated, and this caller depends on that.**
  `post_check_result` deliberately sends no `Authorization` header — forwarding
  the run's token to a service that does not check it would widen that token's
  reach for nothing. Putting auth in front of that route therefore drops every
  row the fleet writes, with no error anywhere. It needs the header added here,
  released, and the fleet bumped **first**.
- **Nothing authenticates this write, and that is accepted for the first ship.**
  Any workload that can reach
  `system-workflows.system-workflows-app.svc.cluster.local:8000` can POST a row
  for any `workflow_slug`, `app_id` and verdict — every field that attributes a
  row is asserted by the caller — and because the write is abandoned, neither side
  can tell a forged row from a real one afterwards.

  What bounds it: the address is a cluster-internal Service DNS name, so the trust
  boundary is "any workload already running inside the tenant's cluster", not the
  internet; the Iceberg writer principal stays in the receiving app; and the
  `payload` narrowing above means no row carries handler-authored text either way.
  What does **not** bound it, despite being the obvious candidate: this repo
  neither owns nor asserts a `NetworkPolicy` in front of that Service. If one is
  wanted it belongs to the receiving app's chart, and this SDK would not notice
  its absence — so do not read this entry as a record that one exists.

  What that makes the rows worth: unauthenticated, self-asserted observability
  data, good for counting and trending preflight outcomes across the fleet, which
  is what they exist for. Nothing that has to be *trustworthy* should be built on
  them — billing, access decisions, or anything a customer sees as authoritative.

  What would change the answer: the table starts feeding a decision that must be
  trustworthy, the receiver becomes reachable beyond the cluster, or a tenant
  begins hosting workloads that are not first-party. The fix is then the one the
  SDK cannot make alone — workload identity, or a short-lived service token bound
  to `app_id` — agreed with the `system-workflows` owners and rolled out in the
  order the bullet above demands: header added here, released, fleet bumped,
  *then* enforced at the receiver.
- **A run that waits on a warmup writes two rows, told apart by per-check `tier`.**
  When a run's first `Handler.warmup` probe is not `READY`, the gate dispatches
  once for the `preflight` tier and once more for the `warmup` tier, and each
  dispatch persists its own verdict over only that tier's checks. A run whose
  first probe is `READY` (every app that does not override `warmup`) writes one
  row, as before. The probe itself is a separate `{app}:preflight_warmup`
  activity that persists nothing. `payload.preflight.checks[].tier` is on the wire only for a
  `warmup` check; a `preflight` check, the default, carries no `tier` key, so an
  untiered app's payload is byte-for-byte what it was. A reader that counts runs
  must group on `workflow_slug` and the run, not count rows. The warmup phase's
  own outcome, duration and observed transitions are deliberately **not** sent:
  they describe the gate's wait, not the verdict, and live on the
  `Preflight gate outcome` log row (`warmup_outcome`, `warmup_duration_ms`,
  `warmup_transitions`). Adding `tier` relies on the receiver tolerating keys
  it does not derive a column from inside `payload` — the relay contract this
  entry already assumes for `payload`, but not separately verified against the
  receiver here.
- **The two enum vocabularies must stay in step.** `PreflightResultOrigin` and
  `ExtractionMethod` are validated against the receiver's own enums; a value it
  does not accept is a 422 and a dropped row, visible only as one WARNING
  carrying a status code. Adding a member on either side is additive; renaming
  one is not.

## The warmup tier's wire values

| | |
|---|---|
| **Produced by** | `CheckTier`, `WarmupState`, `WarmupObservation` and `PreflightStatus.PENDING` in `application_sdk/handler/contracts.py`; the `/workflows/v1/check` and `/workflows/v1/warmup` routes in `application_sdk/handler/service.py`; `PreflightRowOutcome.WARMUP_EXHAUSTED` in `application_sdk/handler/_preflight_outcome.py` and `WarmupOutcome` in `application_sdk/execution/_temporal/preflight_gate.py`, stamped on the `Preflight gate outcome` row |
| **Shape** | Tier strings `preflight` / `warmup`, in the `/check` request's `tiers` and on a check's `tier`. A `preflight` check omits `tier` everywhere a check is serialised (`PreflightCheck.to_wire`, the `/check` body, `check_matrix`), so only a `warmup` check carries one. `preflight.status` gains `pending` on a tiered `/check`, with `preflight.warmup` set to the observation (`state`, `source_state`, and `queued_queries` / `next_poll_seconds` when set) or `null`. `POST /workflows/v1/warmup` answers `data` = the observation plus `ceiling_seconds`, `success` `false` only for `state: "unavailable"`. `WarmupState` strings are `cold` / `warming` / `queued` / `ready` / `unavailable`. On the gate row: `outcome` gains `warmup_exhausted`; `gate_tier` is `preflight` / `warmup`; `warmup_outcome` is `warming` / `ready` / `unavailable` / `failed` / `exhausted` / `broken`; `warmup_transitions` is a JSON list of `{"state", "at_ms"}` |
| **Read by** | The connector-setup UI, which sends `tiers` to `/check`, polls `/warmup` until `ready` or `ceiling_seconds`, and renders a `pending` verdict from `preflight.warmup`; connector-pulse, which buckets `warmup_exhausted` (and a newest row with `warmup_outcome = 'warming'`) as "warming", apart from `no_verdict` |
| **Pinned by** | `TestContracts`, `TestCheckPreflightTierOnly`, `TestCheckWarmupTier` and `TestWarmupRoute` in `tests/unit/handler/test_warmup.py`; `TestTheCeiling` and `TestTheWarmupRowFields` in `tests/unit/execution/test_preflight_warmup.py` |

Every value here is additive for a caller that does not know about tiers: a
`/check` without `tiers` never probes and never answers `pending`, an app that
does not override `Handler.warmup` writes the gate row it always did
(its run gains one `{app}:preflight_warmup` activity, which writes no row), and a
`preflight` check is serialised exactly as an untiered check was. A consumer
that does read them must treat `pending` as "not yet verified", never as a
pass or a failure, and must not branch on `source_state`, which is the
source's own display label. The strings are shipped values: renaming one is a
breaking change for the UI and the dashboards, adding one is not.

## The gate row's decision (`gate_decision`, `gate_decision_reason`)

| | |
|---|---|
| **Produced by** | `gate_outcome_row()` in `application_sdk/execution/_temporal/preflight_gate.py` (the log view of the gate's `OutcomeRow`; the keys are written by `GateFields` in `application_sdk/preflight/outcome.py`), from the `GateAction` that `gate_action()` returns and the gate enforces (the activity and the workflow frame each call it once per decision); the vocabularies are `GateDecision` and `GateReason` in `application_sdk/preflight/policy.py` |
| **Shape** | Two keys on the `Preflight gate outcome` log row. `gate_decision` is `blocked` / `proceeded` (`deferred` is in the vocabulary, but a deferring attempt emits no row). `gate_decision_reason` is the `GateReason` value of the `gate_action()` table row that decided: `ready`, `soft_posture`, `blocking_category`, `non_blocking_category`, `unidentifiable_connection`, `duplicate_workflow`, `gate_broken`, `deprecated_fail_open`, `warmup_posture` (`retried_category` and `storage_retry` are deferrals, so no row carries them). Present on every row the worker gate decided on; absent on a `skipped` row, which ran no gate |
| **Read by** | Dashboards built on the gate row (connector-pulse's preflight boards). Additive: a reader that ignores the keys sees the row it always did |
| **Pinned by** | `TestTheVocabulary`, `TestTheActivityRow` and `TestTheWorkflowFrameRow` in `tests/unit/execution/test_preflight_gate_decision.py`; the warmup rows in `TestUnavailable` and `TestTheCeiling` in `tests/unit/execution/test_preflight_warmup.py` |

A NOT_READY verdict reads the same whether the gate stopped the run or let it
go on: soft mode, a hard gate on a category it does not block on, and a
`warmup_exhausted` row under either warmup posture all carry it. `outcome`
already says `blocked` or `would_block` for a verdict, but not for
`warmup_exhausted`, and reading it as a decision needs the category policy.
`gate_decision` states the decision directly, and `gate_decision_reason` names
why, so a reader never re-derives the policy.

Only the worker gate writes these keys. The interactive surfaces, HTTP
`/workflows/v1/check` (including the hosted `/check`) and the SDR
`sdr:preflight_check` activity, return the handler's verdict and decide no run,
so their `Preflight check outcome` rows and the `/check` response never carry
them. The host's SDK version can also differ from the worker's, so a decision
reported there could disagree with the one the run got.

The strings are shipped values: renaming one is a breaking change for the
dashboards, adding one is not. The persisted preflight-results row
(`payload.preflight`, above) does not carry the decision.

## The streaming event-trigger contract (`trigger_config` keys ↔ `$.event.*` args)

This one runs **both ways**, which is why it is here rather than only in the
Automation Engine: the toolkit produces the trigger config AE reads, and AE
produces the event shape an app's DAG reads through paths the toolkit renders.

| | |
|---|---|
| **Produced by (toolkit → AE)** | The `triggers.events[].trigger_config` block rendered by `contract-toolkit/src/App.pkl` from `EventTriggerConfig` |
| **Produced by (AE → app)** | `event_context` in `automation_engine/workflows/streaming_batch.py`, constructed there and nowhere else; `workflows/executor.py` forwards it unchanged into `$.event.*` |
| **Key (toolkit → AE)** | `streaming_enabled`, `ack_paths`; `max_retries` is deliberately **not** rendered under streaming |
| **Key (AE → app)** | Exactly four: `batch_key` (always set), `batch` (the events inline, or `null` above AE's inline cap), `event_count`, `topic` |
| **Read by** | The Automation Engine, which registers the trigger and picks a dispatch shell from `streaming_enabled`; every streaming consumer app, whose extract-node args resolve `$.event.batch` / `$.event.batch_key` |
| **Pinned by** | `contract-toolkit/tests/streaming_trigger_config_test.pkl` (render shape, both schemas, and every eval-time refusal, asserted with `module.catch`) |
| **Owner (AE side)** | Anurag Badoni — change `event_context` or the `TriggerConfig` keys through this entry |
| **Design record** | DISTR-973 |

Both directions fail **silently** by default, which is what makes this worth an
entry rather than a comment:

- **AE ignores unknown `trigger_config` keys.** Pydantic drops what it does not
  model, so a toolkit-side key AE has not implemented registers as a trigger
  with that key absent — for `streaming_enabled` that means a contract reading
  as streaming and running as batch, with nothing logged. Ship the AE side
  first, always.
- **A `$.event.*` path AE does not send fails the node** with `did not match
  any value` at run time, not at render time. Adding a key to `event_context`
  is safe; renaming or removing one breaks every DAG wired to it, and the
  toolkit cannot catch it because the path is a string it renders faithfully.
- **`batch` is permanent, but it is not the contract.** `batch_key` is always
  set — AE writes the object before deciding whether the batch fits inline.
  `batch` is present-but-`null` above the cap, deliberately: an *absent* key
  raises `did not match any value`, while a null one lets the consumer fall
  through to the key. A DAG that reads `batch` alone applies nothing on the
  first over-cap batch and reports success, and Kafka was acked when the run
  started. Handle `batch_key`; treat `batch` as an optimisation.
- **An SDK app receives only `batch_key`.** The generated input model declares
  `batch_key` and not `batch`, and the SDK's `Input` drops undeclared keys. The
  `{id, topic, data}` envelope has no typed contract, and an untyped list of
  dicts fails the SDK's payload-safety check, so `batch` stays undeclared until
  the envelope gets a real type definition. Giving it one, on either side, is
  a change to this entry.
- **`ack_paths` renders under streaming even though it is inert there**, because
  AE's `_validate_event_ack_paths` rejects an event trigger with a falsy value.
  `[""]` is AE's fire-and-forget form. Suppressing it needs the AE change
  shipped first — the same ordering as the first bullet.

## The declared-source `agent_json` (format 2)

| | |
|---|---|
| **Produced by** | The SDR setup form (Agent widget) through Heracles, and any one-off migration that rewrites a published workflow's `agent_json` (create-version → publish) |
| **Read by** | `AgentCredentialSpec` (`application_sdk/credentials/spec.py`) at ingress; resolution in `application_sdk/credentials/agent.py` |
| **Key** | Top-level `"format": 2`; every non-envelope field is `{"value": X}` or `{"valueFrom": {"secretKeyRef": {"name", "key"}}}` / `{"valueFrom": {"fileRef": {"path"}}}`; internal round-trip key `value-sources` |
| **Pinned by** | `tests/unit/credentials/test_agent_json_declared_sources.py` |

The full field rules are in [credentials](../concepts/credentials.md#declared-sources-format-2).
This entry is about rollout, because the producer and the reader ship
separately:

- **The reader must ship first.** An SDK without this parser receives
  `{"value": 3306}` where `port: int` expects an int and fails typed
  validation; it would also probe the `format` value. Emit format 2 only for
  an app whose SDK reads it. The contract toolkit's generated credential config
  is the planned gate (FND-4361).
- **Migrating a published workflow** has the same ordering: bump and deploy
  the app first, then publish the new version.
- **`value-sources` is internal.** It is the normalized form a re-parsed spec
  carries (`to_raw_dict()`, serialized workflow inputs). Producers never write
  it; a producer that sends it alongside `"format": 2` is rejected.
- **A legacy payload is unchanged on the wire**, and its serialized form gains
  no key. Legacy probing, and the FND-4407 single-key fallback that keeps a
  value the store rejects, are removed only once no legacy payload remains.

## The sealed `agent_json` (`agent-json-envelope`) and the worker's public key

| | |
|---|---|
| **Produced by** | The worker: `agent_json_public_key` on `worker_start` (`WorkerStartEventData`) and the same key as flat strings `agent_json_key_alg` / `_kid` / `_pub` / `_kem_kid` / `_kem_pub` / `_since` on every `token_refresh` (`WorkerTokenRefreshEventData`), both from `application_sdk/credentials/envelope.py`. Heracles (interactive `sdr:*` dispatch) and the Automation Engine (`resolve_agent_json`): the envelope |
| **Read by** | event-ingress, which copies a valid key into the agent's Heracles `specs` as the same six flat strings; Heracles and the Automation Engine, which seal for that key; `AgentCredentialSpec.sealed` and `open_agent_spec` here |
| **Key** | `agent_json` = `{"agent-name", "agent-type", "agent-json-envelope": <envelope>}`. v2 envelope = `{"v": 2, "alg": "X25519-MLKEM768-HKDF-SHA256-A256GCM", "kid": <kem_kid>, "epk", "kem_ct", "iv", "ct"}`; v1 envelope = `{"v": 1, "alg": "X25519-HKDF-SHA256-A256GCM", "kid", "epk", "iv", "ct"}`. Public key (`worker_start`) = `{"v": 2, "alg": "X25519-MLKEM768-HKDF-SHA256-A256GCM", "kid", "pub", "kem_kid", "kem_pub", "since"}`, where `kid`/`pub` are the v1 X25519 values. `token_refresh`: `agent_json_key_alg` = `X25519-HKDF-SHA256-A256GCM` (v1, unchanged), `agent_json_key_kid`, `agent_json_key_pub`, `agent_json_key_kem_kid`, `agent_json_key_kem_pub`, `agent_json_key_since` (unix seconds, decimal string); all strings, all empty without a key. Byte-level format in the `envelope.py` module docstring |
| **Pinned by** | `tests/unit/credentials/test_envelope.py`, including the cross-language vectors in `tests/unit/credentials/data/agent_json_envelope_vectors.json` (`vectors`: v1; `v2_vectors`: v2), which Heracles and the Automation Engine test against too |

Every SDR worker of a deployment derives the same keys from its OAuth client
secret (or `ATLAN_SDR_AGENT_JSON_KEY_SEED`), and only the public halves leave
it, so sealing needs no stored key and no new route to Atlan.

**Threat model.** Sealing protects the configuration from anyone who can read
Temporal history or the event payloads that carry it. It does not protect it
from someone with access to Atlan's identity provider, which holds the OAuth
client secret the keys derive from, unless the customer sets
`ATLAN_SDR_AGENT_JSON_KEY_SEED`. v2 adds ML-KEM-768 to X25519, so a recorded
history stays sealed unless both are broken.

Rollout rules, because the producers and the reader ship separately:

- **Seal only for a worker that reported a key.** No `agent_json_key_*`
  in the agent's `specs` means no usable key was reported: an SDK without
  this reader, or a current SDK that holds no secret or could not derive its
  key. Either way that worker gets the plaintext `agent_json`, as before. Heracles replaces `specs` on
  every registration, so a downgraded worker drops back to plaintext by
  itself.
- **Seal with the strongest suite the specs allow.** `kem_pub` and `kem_kid`
  present, and `kem_kid` equal to the first 16 characters of unpadded
  base64url(SHA-256(`pub` || `kem_pub`)): v2. Otherwise the v1 fields: v1.
  Otherwise plaintext, counted and logged by the sender. Never drop the v1
  fields: released senders read only them.
- **The routing keys stay in the clear.** Heracles routes on `agent-name`,
  and the Automation Engine's preflight checks `agent-type`. Workflow code here
  routes a sealed spec to the agent path on `may_be_populated()` without
  opening it; `is_populated()` is False for a sealed spec, and resolution
  decides on the opened spec, so a sealed name-only placeholder is treated
  like a plaintext one.
- **Open only in activity code.** The workflow input, every activity input the
  SDK copies it into (`credential_ref`), and the preflight snapshot carry
  ciphertext; the opened spec stays in the activity's memory.
- **`token_refresh` keeps the key current.** `worker_start` is sent once per
  boot and never retried, so event-ingress syncs the agent's key `specs` to
  what each `token_refresh` reports: a lost `worker_start`, a rotated client
  secret or a downgrade (no key reported) heals within one refresh. The six
  fields are empty strings, never absent, on an SDK that has them, so the
  payload stays all strings. During a rolling rotation old and new replicas
  report different keys: event-ingress applies a report whose kids differ
  from the stored ones only if its `since` is not older than the stored one.
- **A changed key is retryable; a damaged envelope is not.** A run sealed for
  a `kid` the worker does not hold (current, or previous via
  `ATLAN_SDR_AGENT_JSON_PREVIOUS_KEY_SEED`) fails with the retryable
  `AgentJsonKeyMismatchError` (`application_sdk.credentials.errors`, code
  `AUTH_AGENT_JSON_KEY_MISMATCH`, a `CredentialError`), so a retry can reach a
  replica that holds the key. A malformed or tampered envelope fails with the
  non-retryable `CredentialParseError`.
- **A worker that holds a key and receives plaintext says so**: a warning and
  the counter `sdr_agent_json_plaintext_received_total`.
- **Changing the format means a new `v`.** Keep accepting the previous one
  until no producer emits it.

## The worker's activity-slot limit gauge (`temporal_worker_activity_slots_limit`)

| | |
|---|---|
| **Produced by** | `_publish_activity_slots_limit()` in `application_sdk/execution/_temporal/worker.py`, called by `create_worker()` once the slot count is resolved |
| **Served at** | Wherever the Rust core's `temporal_worker_task_slots_*` gauges are, since it is recorded on the same Runtime: the Temporal Prometheus endpoint (`ATLAN_TEMPORAL_PROMETHEUS_BIND_ADDRESS`, default `127.0.0.1:9464`, loopback only), and the handler's `/metrics` route (default port 8000), which proxies that endpoint's series |
| **Key** | Series `temporal_worker_activity_slots_limit`; labels `task_queue` (the worker's task queue) and `worker_type="ActivityWorker"`; value = the activity slots the worker runs with |
| **Read by** | The KEDA temporal scaler in atlanhq/keda (`workerActivitySlotsLimitMetric` in `pkg/scalers/temporal_scaler.go`), which scrapes each worker pod |
| **Pinned by** | `tests/unit/execution/test_activity_slots_limit_gauge.py` (name, labels and value through a real Runtime's metric buffer) and `tests/integration/test_activity_slots_limit_scrape.py` (the rendered line, scraped from a real Prometheus endpoint) |

The scaler counts a pod's busy activity slots as this limit minus
`temporal_worker_task_slots_available`, because `available` is accurate where
`temporal_worker_task_slots_used` can carry phantom slots. Workers size their
slots from their own container limits, and a vertical pod autoscaler sets those
per pod, so only the worker knows the number.

- **Renaming the series or a label silently breaks autoscaling.** The scaler
  finds no limit and falls back to the limit configured on its ScaledObject,
  which can be far from what the pod runs with. Keep the old name published
  until the scaler reads the new one everywhere.
- **The value must be the count the worker actually runs with**, whatever its
  source: a value passed to `create_worker`, `TEMPORAL_MAX_CONCURRENT_ACTIVITIES`,
  or the derived default. A different number makes the scaler count idle slots
  as busy, or busy ones as idle.
- **`TelemetryConfig.metric_prefix` does not apply** to meter-created metrics,
  so the full name, `temporal_` included, is the gauge's own name.

## The PR test-command statuses and dispatch inputs (`/e2e`, `/gate-check`)

| | |
|---|---|
| **Produced by** | `.github/scripts/pr_test_command.py` (the comment command), `tests-reusable.yaml`'s e2e verdict steps, and `.github/scripts/gate_check_verdict.py` |
| **Served at** | Commit statuses on a PR's head commit: `e2e` and `gate-check` (connector repos), `e2e-request` and `gate-check` (application-sdk). `workflow_dispatch` of a connector's `tests.yaml` with `run_e2e: only` and `head_sha` |
| **Key** | Context names; the `running: <workflow files>` description of a pending `gate-check`; the `E2E_ONLY_MARKER` line (`inputs.run_e2e == 'only'`) in the scaffolded `tests.yaml` |
| **Read by** | Every connector repo's Release Gate (`.github/scripts/release_gate.py` here, run from `main` by the scaffolded `release-gate.yaml`; reads `gate-check` and `connector-reviewer`; a repo that has not resynced since FND-5321 still runs its vendored copy), its scaffolded `tests.yaml` / `test-commands.yaml` (bootstrap templates, resynced per repo, so a rename reaches the fleet only on resync) |
| **Pinned by** | `.github/scripts/tests/test_pr_test_command.py` (contexts, marker, workflow names), `.github/scripts/tests/test_release_gate.py::test_the_gate_reads_the_context_test_commands_writes` and `::test_the_contexts_and_identity_are_the_reviewers` |

A connector keeps whatever template it last resynced, while the scripts here
run at `@main`. So the command refuses a branch whose `tests.yaml` lacks the
marker rather than dispatching it: an older file would publish an e2e-only run
under the required `tests / …` checks and override the PR's real results
(FND-3839). Renaming a context or the dispatch inputs needs the old name
accepted until every repo has resynced.

## The trigger workflow slug (`EventStartedE2ETest.trigger_workflow_slug`)

| | |
|---|---|
| **Produced by** | Local Marketplace: `workflow_slug()` in `src/deployment_orchestrator/schedule_reconciler.py`, over `sanitize_kubernetes_name()` in `src/commons/utils.py` (`atlanhq/atlan-local-marketplace-app`) |
| **Served at** | The slug of the AE workflow that carries an entrypoint's `triggers.schedules` / `triggers.events` |
| **Key** | `<app name>-<entrypoint name>`, lower-cased, spaces and underscores to hyphens, anything outside `[a-z0-9.-]` dropped, runs of `-` / `.` collapsed to one `-`, at most 63 characters |
| **Read by** | the private `_trigger_workflow_slug()` in `application_sdk/testing/e2e/event_started.py`, reached through `EventStartedE2ETest.trigger_workflow_slug()`, which finds the run an event started |
| **Pinned by** | `test_slug_matches_the_local_marketplace_rule` in `tests/unit/testing/e2e/test_event_started_e2e.py` |
| **Also read** | the `description` Local Marketplace stamps on the workflows it creates (`_CREATE_DESCRIPTION` in the same file), copied as `_LM_RECONCILER_DESCRIPTION`. Used only to list near-matching slugs when the derived one does not resolve |

This one runs the other way: the SDK reads a value another repo produces, and
the pinning test checks only this repo's copy. If Local Marketplace changes the
derivation, every event-started suite fails with `EventTriggerNotInstalledError`
on a tenant where the app is installed, and the error names the managed
workflows whose slugs are close to the derived one. A suite can pin
`ae_workflow_slug` to carry on while the copy here is corrected. The rule is
private so it can move to one SDK-owned place that Local Marketplace calls as
well.

## The e2e routing key (`routeToCommonAPIServerOnTargetedRelease`)

| | |
|---|---|
| **Produced by** | `with_common_host_route()` in `.github/scripts/e2e_tenant_app.py`, on the e2e install of a hosted api app (`--route-to-common-host`) |
| **Sent as** | A top-level key of the deploy config the e2e registration publishes to GM, beside `routeToCommonAPIServer`, set to `common-api-server-e2e` |
| **Read by** | local-marketplace's `route_target()` (`src/commons/common_api_server.py`): on a `specific`-channel release, with that exact value, and only when the e2e host is installed, the app is aliased to the e2e-only host; the shared host never claims it |
| **Pinned by** | `test_the_route_key_and_host_match_what_local_marketplace_reads` in `.github/scripts/tests/test_e2e_tenant_app.py` |

Only the e2e install sets it, and only for an app that already sets
`routeToCommonAPIServer: true`. Renaming the host on one side fails the install:
LM refuses any value but `common-api-server-e2e`. Renaming the key on one side
is silent: LM sees no key, treats the release as an ordinary canary and serves
the app from its own pods, which tests the PR code but not on a host. The
contract test above is what guards the key.

## The resolved app names (`names`, `previous_names`)

| | |
|---|---|
| **Produced by** | The contract toolkit (`contract-toolkit/src/App.pkl`: `renderNames`, `atlanYamlNames`, `previousNamesOf`), from the marketplace `name`, the tile names and the root contract's `legacy` block (ADR-0026) |
| **Served at** | `app/generated/[<ep>/]manifest.json` → `names` (and `previous_names`); `atlan.yaml` → `names` (with `by_entrypoint` on a bundle) and `previous_names` |
| **Key** | `names`: `app`, `registered_app_name`, `entrypoint` (bundle only), `step_name`, `workflow_type`, `task_queue_prefix`, `connector_config_name`, `persistent_name`, and `streaming_workflow_type` on a streaming entrypoint. Each is the name the app runs on: its `legacy` entry, else a deprecated hand-set value, else the derived one. `previous_names`: only in a switch-over release (`legacy { switchOver = true }`), generated, never declared: each `names` key whose value the `legacy` block changed, plus `node_app_names`; `atlan.yaml` nests the per-entrypoint ones under `by_entrypoint` |
| **Read by** | The SDK (FND-6319), which reads the names it runs on from the manifest; the platform's switch-over migration hooks (FND-6317), which read `previous_names`; the marketplace reads `atlan.yaml` and ignores the keys today |
| **Pinned by** | `contract-toolkit/tests/legacy_names_test.pkl` and the committed example outputs under `contract-toolkit/examples/` |

`names` holds resolved values: each is the `legacy` entry where there is one, else the
derived value, so a reader never re-derives a name. `registered_app_name` is the
registered App name, not a step name; the DAG nodes' `app_name` keeps meaning the
step name. The SDK's `AppManifest` ignores unknown keys, so an older SDK reading a
manifest with `names` is unaffected. Renaming a key, or changing a value from resolved to
derived-only, breaks every reader above.
