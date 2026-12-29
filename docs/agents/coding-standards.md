# Coding Standards

- Primary coding standards live in `docs/standards/coding.md` (formatting, naming, docstrings for all functions/classes/modules).
- Logging, exception, and performance guidance are in `docs/standards/logging.md`, `docs/standards/exceptions.md`, and `docs/standards/performance.md`.
- Metric / Prometheus label cardinality rules are in `docs/standards/metrics.md` — read before adding a `record_metric()` call or a new OTel instrument.
- Tooling enforcement is defined in `.pre-commit-config.yaml` (ruff for lint, format and import sorting; pyright).

## Key Rules Enforced by Pre-commit

Each rule names the hook in `.pre-commit-config.yaml`, or the ruff code that hook selects, that fails it. `tests/unit/test_coding_standards_docs.py` checks every named ruff code is selected in `pyproject.toml` and every named hook exists, so a rule with nothing behind it cannot be listed here.

1. **No bare `except:`** - Always use `except Exception:` or a specific exception type. Enforced by: ruff `E722`
2. **No useless f-strings** - Don't use `f"string"` if there are no `{placeholders}`. Enforced by: ruff `F541`
3. **Import sorting** - Imports must be sorted (`uv run ruff check --fix` sorts them). Enforced by: ruff `I001`
4. **Type hints** - `reportArgumentType`, `reportAttributeAccessIssue` and `reportFunctionMemberAccess` are errors; findings that predate that are in `pyright_baseline.json`, which may only shrink. Enforced by: hook `pyright`
5. **Suppress with `# pyright: ignore[<rule>]`, never `# type: ignore`** - `# type: ignore` is switched off (`enableTypeIgnoreComments = false`), and a `# pyright: ignore` that no longer suppresses anything is an error (`reportUnnecessaryTypeIgnoreComment`). Enforced by: hook `pyright`
6. **Conventional commits** - Commit messages must follow conventional format (e.g., `fix:`, `feat:`, `chore:`). Enforced by: hook `conventional-pre-commit` (commit-msg stage)

## Rules No Hook Enforces

Nothing fails these for you; check them yourself.

- **No customer names** - Never reference customer names, tenant names, run IDs, or any customer-identifiable information in code, comments, docstrings, commit messages, or PR descriptions. Use generic language: "a production incident", "a prior RCA".
- **The SDK stays generic** - What only one source or app needs (a driver's error code, a vendor branch or default, a workaround for one connector's bug) goes in that connector, not in `application_sdk/`. If the connector has no way to supply it, add a generic hook here and the specifics there. lens reviews for this (`.github/lens/cards/sdk-stays-generic.md`).
- **ASCII in `print()` output** - Prefer ASCII (`PASS`, `FAIL`, `WARNING`) over emojis such as `✓` or `❌` in `print()` calls. A console that is not UTF-8, as on some Windows runners, can raise `UnicodeEncodeError` printing them. The tree has existing non-ASCII `print()` calls; no check rejects them.

## Log Levels: WARNING Handled, ERROR Failed

The customer-facing log view filters at ERROR, so an ERROR record reads as a
failed run. Use ERROR only when the operation failed: the handler raises,
exits, or returns a failure result. A failure the code caught and recovered
from (a fallback, a best-effort close, a skipped item) is a WARNING with
`exc_info=True`. Conformance L022 reports `logger.error()` in an `except` that
does none of those. The full level table is in `docs/standards/logging.md`.

## Serialization & Type Systems

Use the right type system for each zone:

| Zone | Type System | When to Use | Example |
|------|-------------|-------------|---------|
| **Temporal contracts** | `pydantic.BaseModel` | Anything serialized through Temporal wire (workflow/activity I/O) | `Input`, `Output`, `FileReference`, `CredentialRef` |
| **High-volume / low-level** | `msgspec.Struct` or plain dicts | Performance-critical paths: pyatlan_v9 asset types, logging internals | pyatlan_v9 types, log record construction |

**Rules:**
- All contracts (`Input`, `Output`, `HeartbeatDetails`, `Record`, `FileReference`, `CredentialRef`, credential types) **MUST** be `pydantic.BaseModel` subclasses (typically via helpers in `contracts/base.py` or `contracts/types.py`; `CredentialRef` and credential types live in `application_sdk.credentials`). They are serialised through Temporal via `pydantic_data_converter`.
- Frozen contracts: `FileReference`, `GitReference`, `ConnectionRef`, `ConnectionAttributes`, `CredentialRef` and every built-in credential type. Assigning to one of their fields raises.
- Mutable contracts: `Input`, `Output`, `HeartbeatDetails` and `Record`. The framework assigns `workflow_id` and `correlation_id` on an `Input` after it is built, so `input.x = ...` is not a violation, and an app's `Input` or `Output` subclass must not add `frozen=True`. `Input.config_hash()` reflects the fields at the moment it is called: take it after the last assignment.
- `tests/unit/contracts/test_contract_frozenness.py` checks both lists against each class's `model_config`. Change the test with the list.
- Define contracts as plain class bodies — no `@dataclass` decorator. Pydantic handles `__init__`, validation, and serialization automatically.
- For frozen (immutable) contracts (e.g., `FileReference`, `CredentialRef`): use `class Foo(BaseModel, frozen=True)` or `model_config = ConfigDict(frozen=True)`.
- Use `Field(default_factory=...)` for mutable defaults (lists, dicts, nested models). Do **not** use `__post_init__` — that is a dataclass pattern.
- Avoid Pydantic on high-volume paths (e.g., every log line). Use plain dicts instead — Pydantic validation overhead accumulates significantly.
- Always use Pydantic v2 `model_config = ConfigDict(...)` style. Do not use the v1 inner `class Config:` pattern.
- Do not set `ser_json_inf_nan` on a contract subclass. The contract bases set it to `"constants"` so `NaN` and `Infinity` survive Temporal; the pydantic default (`"null"`) turns them into values the workflow cannot decode.

## Temporal Determinism (CRITICAL)

Code in `run()` and `@entrypoint` methods MUST be deterministic. Temporal replays workflows from history on worker restart — non-deterministic code corrupts the replay.

| DO | DON'T |
|----|-------|
| `self.now()` | `datetime.now()`, `datetime.utcnow()` |
| `self.uuid()` | `uuid.uuid4()`, `uuid.uuid1()` |
| `await self.my_task(input)` | `await http_client.get(url)` |
| Framework-provided random | `random.random()`, `random.choice()` |

All I/O, network calls, and non-deterministic operations go in `@task` methods.

## Preflight Gate (HYP-1883)

Every extraction workflow runs a `{app}:preflight` Temporal activity as its first
step. The activity resolves credentials, calls `handler.preflight_check(PreflightInput)`,
and aborts before extraction when the returned `PreflightOutput.status` is `NOT_READY`
(`READY` proceeds; `PARTIAL` is deprecated and proceeds exactly like `READY`).

### What the gate does

- The **workflow** builds a `PreflightGateInput` — a secret-free envelope containing
  credential references and a raw `model_dump()` snapshot of the extraction input.
- The **activity** resolves credentials, converts the snapshot into `PreflightInput`
  metadata, and calls the handler.
- Field reads from the extraction input therefore happen **inside the activity** (not
  in the deterministic workflow context), which is required for Temporal replay safety.

### `PreflightInput.metadata` / `connection_config` on the gate path

The gate derives `metadata` and `connection_config` from `extraction_snapshot` via
`_config_from_snapshot()` (runs in the activity frame). That helper:

- Excludes credential-routing fields (`extraction_method`, `credential_guid`, etc.).
- Produces both the original field name and its hyphenated variant so handlers that
  use either naming convention work on the gate path (e.g. `include_filter` and
  `include-filter`).
- Drops credential-routing fields and *genuinely* empty values (None, empty string,
  empty container), but preserves `False` and `0` — a handler reading a bool/int
  config field off the gate sees the real value, not a silent default.

If no snapshot is present (gate inputs built without a `model_dump`-capable extraction
input, e.g. manually constructed in tests), the activity falls back to `input.metadata`.

### Adopting the gate — two clauses

**(i) The input must be gate-eligible.** The gate only fires when the entrypoint's
input is `CredentialResolvable` — it declares `extraction_method`, `credential_guid`,
and `agent_json` as **top-level** fields. Declare them as real fields, not Pydantic
extras or nested config: extras are not a portable way to satisfy the protocol (the
`isinstance` check ignores them on Python 3.12+). A toolkit-generated `AppInputContract(ExtractionInput)`
satisfies this automatically — `ExtractionInput` declares the fields and its
`_normalize_ae_payload` lifts them out of the nested AE `metadata`. A hand-written input
that omits them (or keeps them nested) is **silently skipped** — so the SDK warns at
worker startup for any registered entrypoint whose input is not gate-eligible. The fix
is to put the input on `ExtractionInput` (via the toolkit) rather than hand-rolling the
lift.

**(ii) Express the verdict by returning `NOT_READY`, not by raising.** The handler
reports readiness by **returning** `PreflightOutput(status=NOT_READY, ...)`. Attach a typed
`error` to each failed check — `PreflightCheck(passed=False, error=AuthError(message=...,
suggested_action=..., cause=exc))` — and the gate carries the primary failure's
`FailureDetails` on the abort. Catch probe exceptions and turn them into checks; the
returned status is what both surfaces render.

Raising is not a no-op, though, and the error's type decides what happens — see below.

### Fail-open semantics

Enforcement is scoped by **who raised**, not by the error's category and not by whether a
verdict was reached.

- **Source-attributable** (`gate_classification="source_unverifiable"`) — a `NOT_READY`
  verdict, anything the handler raises (typed or not), a probe overrunning
  `Posture.gate_timeout_seconds`, a killed attempt whose earlier attempt left typed
  evidence, or a provably absent credential. Subject to the posture's `gate_mode`: soft reports
  `would_block` and proceeds; hard aborts the run only when the attributed failure's category
  is `AUTH`, `PERMISSION`, `INVALID_INPUT`, `PRECONDITION`, `NOT_FOUND` or (on the final
  attempt only) `SOURCE_UNAVAILABLE` or `RATE_LIMITED`, and otherwise reports `would_block` and proceeds — it
  never blocks on `TIMEOUT` or the deprecated fail-open categories. A verdict is reached on
  the attempt it happens on, except that a hard gate retries `SOURCE_UNAVAILABLE` and
  `RATE_LIMITED` until its final attempt.
- **Frame lost** (`gate_classification="frame_lost"`) — Temporal ended a running attempt
  and nothing survived: a probe that stalled the loop past the gate's cancel, or a worker
  that died under it. The chain cannot tell them apart, so this is its own value. Its
  evidence is a `TIMEOUT`, so hard mode reports it rather than blocking.
- **Gate plumbing** (`gate_classification="gate_broken"`) — the gate's own credential
  resolution failing (secret-store outage, a collapsed not-found wrapping a transport error),
  or no worker ever running the attempt. **Always** fails open, in both postures: a platform
  blip must never fail a healthy run.
- **Deprecated fail-open** (`gate_classification="deprecated_fail_open"`) — a typed leaf in
  `DEPENDENCY_UNAVAILABLE`, `RESOURCE_EXHAUSTED` or `CANCELLED` raised from
  `preflight_check`. The pre-3.35 gate treated these as plumbing, and every hard-mode app that
  predates the origin rule raises them on purpose, so they keep failing open in both postures
  until 3.40.0 with a `DeprecationWarning` naming the app and the leaf. From 3.40.0 they are
  source-attributable like any other raise, and still never block a hard gate.

So a handler signals "ask me later" on a check the run needs by **raising** a retryable
SOURCE_UNAVAILABLE, RATE_LIMITED or TIMEOUT leaf: the source said nothing, so there is no verdict to
return. A `READY` carrying the transient as a failed row would start the run against an unverified
source, and an untyped `NOT_READY` is attributed to `PRECONDITION`, which blocks a hard gate on a
blip. A transient on an advisory check stays a failed row on `READY`; cold compute is reported from
`Handler.warmup`. The full rule is in `docs/concepts/apps.md` under "How a handler signals a
transient".

Every gated run emits a structured `Preflight gate outcome` event
(`outcome ∈ {proceeded, blocked, would_block, no_verdict, skipped}`), plus a
`Preflight gate posture` event per app at worker boot. Every row but `skipped`
also carries `gate_decision` (`blocked` / `proceeded`) and `gate_decision_reason`
(the `GateReason` of the `gate_action()` row that decided), passed to
`gate_outcome_row` by the site that enforced it; `/check` and SDR rows never do. An app that declares a warmup
also stamps `gate_tier` and `warmup_outcome` on its rows (plus `warmup_duration_ms` /
`warmup_transitions` once the wait has ended); every new row key must be added to
`_KNOWN_EXTRA_KEYS`, or it is dropped before export and cannot be queried.
`tests/unit/observability/test_log_extra_allowlist.py` scans every literal log
field in `application_sdk` (keyword fields, literal `extra={...}` keys and
`_safe_log` fields) and fails on one that is not allowlisted or prefixed.

### Logging contract

One record per gate event: the outcome row itself carries the level (FND-901 — the
customer-facing log view filters at ERROR, so a block must be the ERROR record, not a WARN
beside one). Each row stamps `failure.audience` (who must act) except `proceeded`/`skipped`.

- **Verdict blocks** (`PreflightFailed` from a handler `NOT_READY`) — the outcome row at
  `error`, no stack trace, audience from the primary check's typed error (typically `USER`),
  plus `failure.check` / `failure.message` naming the check and why it failed.
  The block is an expected typed outcome, not a crash — but it aborted the customer's run.
- **No-verdict outcomes** (budget overrun, handler crash — `source_unverifiable`; a killed
  frame — `frame_lost`) — the outcome row at `error` with `exc_info`, in both modes: the
  failure is real even when soft mode proceeds. There is a real exception behind these and it
  is the only diagnostic.
- **Gate plumbing failures** (exception during dispatch — `gate_broken`) — the workflow's
  `no_verdict` row at `error` with `exc_info=True`, audience `APP_OWNER`, and `failure.message`
  from the envelope the plumbing error left at `details[0]` when it is readable.
- **Advisory failures** (`proceeded` with any failed check — PARTIAL, or READY with a failed
  advisory row) — the outcome row at `warning`. F005 bans the handler from logging the
  warning itself, so the gate owns the one level that case is semantically for.
- **Clean `proceeded` / `skipped` / verdict `would_block`** — `info`.
- The interceptor's `workflow.ended` / `activity.ended … BLOCKED (preflight gate)` lifecycle
  records stay `warning` with no stack or frame, but carry the block's attributed sentence — the
  same `details[0].message` the outcome row's `failure.message` holds — so the reason is findable
  by a `Body` search and the two surfaces cannot disagree. A soft-mode `would_block` raises no
  block, so it has no such record and is reachable through `failure.message` only.
- **Interactive surfaces** (the HTTP `/workflows/v1/check` endpoint and the SDR
  `sdr:preflight_check` activity) emit the sibling `Preflight check outcome` row via
  `emit_preflight_check_outcome`, with `preflight_surface` naming the surface. The gate's row and
  this one are both `OutcomeRow` (`application_sdk/preflight/outcome.py`): build a row through it,
  never a dict of your own. On the API host, `LoggingPreflightObserver` records the same row at the
  same level, passing its attributes as `extra=`. The level
  follows whether the log is the delivery channel: HTTP rows stay `info` (the verdict IS
  the response body rendered in the setup form); SDR failures surface through a workflow
  run log read at the default ERROR filter, so SDR rows mirror the gate — `not_ready` at
  `error`, advisory failure at `warning`, clean at `info`. Handler crashes stay `error`
  at each surface's boundary handler and additionally emit one
  `outcome="crashed"` row at `error` on every interactive surface
  (`emit_preflight_crash_outcome`), so the funnel sees the worst case; a typed
  client-input error that raises (wrong password, 4xx-class category) is counted
  as `outcome="client_fault"` instead — at `info` on HTTP where the response is
  the channel, at `error` on SDR where the row is — so it never pollutes the
  crash series and never drops from the denominator. The surface is
  the `PreflightSurface` enum, not a
  string, and its level policy is the `_LOG_ROW_IS_ONLY_CHANNEL` table — a new surface
  fails `test_every_surface_has_a_level_policy` until someone routes it.
- **The setup form's other two routes** (`/workflows/v1/auth` and `/workflows/v1/metadata`)
  emit one `Auth test outcome` or `Metadata fetch outcome` row per call, on the worker and the
  API host (`_log_route_outcome` in `application_sdk/handler/routes.py`). Same keys as the
  preflight row: `outcome` (the `AuthStatus` value or `success` for a returned result,
  `client_fault` or `crashed` for a raise, and for a 5xx `HTTPException`; a 4xx writes no row),
  `reason` (the failure's code, else `outcome`), `entrypoint` (`<implicit>` when empty), and
  `failure.audience`, `failure.message`, `failure.suggested_action` for a typed failure. Rows are
  `info`, except a `crashed` raise at `error`, as on `/check`.

## Contract Evolution

- NEVER remove or rename fields on Input/Output classes
- NEVER change field types
- Add new fields with defaults only (`field: str = ""`)
- Use `Field(default_factory=list)` for mutable defaults, never `field: list = []`

Breaking a contract silently corrupts in-flight Temporal workflows.

## Blocking Operations

Use an async-native library first (`httpx` not `requests`, `asyncpg` not `psycopg2`,
`aioboto3` not `boto3`), then an SDK async helper (`self.context.storage`,
`self.context.state`). `self.run_in_thread()` is the last resort, for a blocking call
with no async alternative. Never call blocking code directly on the loop:

```python
# Wrong — blocks event loop, kills heartbeats
result = requests.get(url)

# Right — async-native
async with httpx.AsyncClient(timeout=30) as client:
    result = await client.get(url)

# Last resort — no async driver exists; the call has its own timeout
rows = await self.run_in_thread(legacy_client.fetch, query, timeout=30)
```

Python cannot stop a thread from outside. When the task is cancelled, the awaiting
coroutine returns but the thread runs on, holding its memory, connection and pool
slot, while the worker starts its next activity. So:

- Give the blocking call its own driver-level timeout (see below).
- If the driver can cancel the call from another thread, register its cancel on
  `current_cancel_handle()` from inside the thread (or bind a `CancelHandle`), so a
  cancel stops the call itself. See
  [Tasks → Cancelling a blocking call at the driver](../concepts/tasks.md#cancelling-a-blocking-call-at-the-driver).
- In blocking work that loops (batches, pages), check `self.is_cancelled()` between
  steps and return when it is `True`, or call `raise_if_cancelled()`. Code with no
  `self` imports both from `application_sdk.execution.heartbeat`.

Give the blocking call its own driver-level timeout (connect, socket, statement). An
`asyncio.wait_for` / `asyncio.timeout` around `run_in_thread` cancels the call the
same way a Temporal cancel does: it fires any registered driver cancel and makes
`is_cancelled()` true inside the thread. A thread that neither registered a cancel
nor checks keeps its pool slot until the driver returns, and is reported as
*stranded* (a WARNING plus the `offload.stranded_threads` gauge, per app).

When `ATLAN_OFFLOAD_MAX_THREADS_PER_APP` is set, an app with that many calls in flight
gets a retryable `ResourceExhaustedError` instead of queueing. See ADR-0010 →
*Addendum: containing stranded threads per app*.

## Writing Files

Never write an artifact directly to its final name. Use `application_sdk.common.atomic`:

```python
from application_sdk.common.atomic import atomic_write

# Wrong — a write that dies part-way leaves a truncated file at the real name.
# Nothing downstream can tell it from a correct one, so it gets carried forward
# and uploaded, and the failure surfaces in a consuming app's parser instead.
Path(out).write_text(payload)

# Right — the final path either does not exist or holds a complete file.
with atomic_write(out, operation="entity export") as handle:
    handle.write(payload.encode())
```

`operation` is a short phrase naming the step; it goes into the failure message and
its evidence. Two companions:

- `atomic_path(path, operation=...)` for writers that take a filename rather than a
  handle (`pq.write_table`, `shutil.copy2`), and `atomic_copy(src, dst)` for copies.
- `disk_full_guard(path, operation=...)` for a write that genuinely cannot be atomic
  — an append across calls. It types the failure without the atomicity.

A full disk raises `DiskFullError` naming the path and the shortfall, which is the
signal an operator reads to raise a deployment's ephemeral storage. Pass
`required_bytes=` when the size is known up front and the check happens before the
first byte moves. See `docs/concepts/storage.md` → *Atomic artifact writes*.

Every SDK writer already goes through this, so a `Writer`, `FileReference`, or the
incremental helpers need nothing from you. This rule is for code that opens a file
itself.

## Long-Running Tasks: Progress and Stalls

A task that goes quiet for longer than `max_no_progress_seconds` (900s) is reported as a
stall — and failed, in an app that enforces. The SDK covers its own write, transfer and
page loops, and auto-holds every `run_in_thread` offload; what it cannot see is a custom
async loop or an opaque single `await` against the connector's own source client. Those
need one line: `self.heartbeat(...)` in the loop, or
`async with self.holding_progress(label, timeout=...)` around the opaque call.

`timeout` is *how long you would let this one call run before you would rather it
failed* — not a prediction of its duration. Err generous; too tight false-kills a
healthy run, and stall kills retry.

Read [Progress and Stalls](../concepts/progress-and-stalls.md) before writing a
long-running task, and [ADR-0018](../adr/0018-progress-aware-heartbeat.md) if you need
the design rationale.

## Large Payloads and FileReference

Use `FileReference` for any data that cannot fit in Temporal's 2 MB payload limit.
See `docs/concepts/file-reference.md` for the full guide: decision matrix, lifecycle,
the `Lazy()` marker for selective materialization, dedup behaviour, and observability events.

### App-to-app hand-off (required for SDR deployments)

`FileReference` auto-durability writes to the **customer-owned `objectstore`**
(`infra.storage`) — it is designed for task-to-task data passing within a single run.

**Silent-failure rule:** if a connector returns a `FileReference` from a `@task` but
never calls `App.upload()` from `run()`, the DAG completes successfully but the publish
app finds nothing in Atlan's bucket. This produces no error — the failure is invisible
in the Temporal UI.

To hand off artifacts to Atlan system apps (publish, lineage, quality), call
`App.upload()` explicitly from `run()` — it routes to the Atlan-owned
`atlan-objectstore` (`infra.upstream_storage`) in SDR deployments:

```python
from application_sdk.contracts import UploadInput

async def run(self, input: MyInput) -> MyOutput:
    fetch_out = await self.fetch_data(input)
    # Required: push artifact to Atlan's upstream store
    await self.upload(UploadInput(local_path=fetch_out.output_path))  # RETAINED is the default tier
    return fetch_out
```

**Anti-pattern: calling `App.upload()` for task-to-task data.** `App.upload()` routes
to `atlan-objectstore` in SDR — using it for intermediate pipeline data (instead of
`FileReference`) has three harms: pollutes Atlan's bucket with internal artifacts;
bypasses SHA-256 dedup (every call is a full re-upload, even for identical files);
and does not wire into cross-worker auto-materialization. Declare `FileReference` on
task `Input`/`Output` contracts instead — the interceptor handles persistence and
re-download automatically.

See [file-reference.md § App-to-app hand-off](../concepts/file-reference.md) and
[ADR-0014](../adr/0014-two-store-storage-architecture.md) for the full rationale.

## Replacing `ParquetFileWriter` / `JsonFileWriter` (v4.0 removal path)

`ParquetFileWriter`, `JsonFileWriter`, `ParquetFileReader`, and `JsonFileReader`
emit `DeprecationWarning` on construction and **will be removed in v4.0**.
Migrate now — the replacement is fully supported and fully optimised
(SHA-256 dedup + sidecars + parallel transfers via `_run_bounded`).

### Recommended: `RollingFileWriter`

`application_sdk/storage/rolling.py` provides a small format-agnostic helper
that encapsulates the common pattern:

- Owns a scoped output sub-directory (so the resulting `FileReference`
  covers only your chunks — never sibling content in `base_path`).
- Buffers appended batches and rolls over to a new chunk file when **any**
  of the configured policies fire:
  - `chunk_interval_seconds` — wall clock (default **30s**)
  - `max_buffer_bytes` — buffer ceiling in bytes (default **50 MB**)
  - `max_buffer_records` — buffer ceiling in records (default `None`,
    opt-in)

  Set any of the three to `None` to disable it. At least one must stay
  set; disabling all three raises `InvalidRolloverPolicyError`.
- If the `async with` block raises or is cancelled, the writer does not
  flush: the unflushed buffer is dropped and the block's exception
  propagates unchanged. Chunks rolled earlier stay on disk.
- If `flush_fn` raises, the writer tries to remove the chunk file it was
  writing before the error propagates. The removal is best-effort: if the
  unlink fails, a WARNING is logged and the partial file stays in the output
  directory. A caller that catches an explicit `flush()` failure and still
  returns `writer.file_reference` would then hand off that partial chunk.
- Optional `on_chunk_complete(chunk_index, chunk_path)` callback for
  per-chunk checkpointing. Heartbeat with the SDK's `self.heartbeat(...)`.
  A plain-function callback runs in the SDK's blocking pool, like `flush_fn`,
  so it never stalls the event loop. `self.heartbeat` works from there.
- `writer.file_reference` returns an ephemeral `FileReference` for your
  typed Output; the activity interceptor uploads on task return.

**Why the default policy bundle:** the SDK runs in two extreme streaming
regimes — slow JDBC streams (~200 rows/min) and fast msgspec transforms
(~10 000 records/ms). A pure record-count threshold like `chunk_size=10_000`
either never trips (slow stream → one huge final file, blocks heartbeat)
or trips every millisecond (fast stream → thousands of tiny files). A
pure wall-clock interval handles the slow case but leaves no ceiling on
memory when the stream is fast. The default bundle (time + bytes, plus
opt-in records) gives:

- Predictable checkpoint cadence regardless of upstream throughput.
- Bounded peak memory: a runaway fast upstream hits the 50 MB ceiling
  long before it can OOM a typical pod.
- An optional records-based escape hatch for callers who think in rows.

For advanced cases (e.g. fixed-size exports where only size matters), pass
a custom `rollover_policy=` — see :class:`TimePolicy`, :class:`SizePolicy`,
:class:`CountPolicy`, and :class:`AnyOfPolicy` exposed from
`application_sdk.storage.rolling`.

#### Parquet (pandas)

```python
import pandas as pd

from application_sdk.contracts.types import FileReference
from application_sdk.storage.rolling import RollingFileWriter


def _flush_parquet(batches: list[pd.DataFrame], path: str) -> None:
    pd.concat(batches, ignore_index=True).to_parquet(path)


async def extract_users(self, inp: ExtractInput) -> ExtractOutput:
    async with RollingFileWriter[pd.DataFrame](
        base_path=inp.output_path,
        extension=".parquet",
        flush_fn=_flush_parquet,
        chunk_interval_seconds=60.0,
        # optional: per-chunk checkpoint, resumable via get_last_heartbeat_details()
        on_chunk_complete=lambda idx, path: self.heartbeat(f"wrote {path}"),
    ) as writer:
        async for df in self._stream_users():
            await writer.append(df)
    return ExtractOutput(data=writer.file_reference)
```

#### JSON (line-delimited, `msgspec`)

```python
import msgspec

from application_sdk.contracts.types import FileReference
from application_sdk.storage.rolling import RollingFileWriter


def _flush_jsonl(batches: list[list[dict]], path: str) -> None:
    with open(path, "wb") as f:
        for batch in batches:
            for record in batch:
                f.write(msgspec.json.encode(record))
                f.write(b"\n")


async def extract_events(self, inp: ExtractInput) -> ExtractOutput:
    async with RollingFileWriter[list[dict]](
        base_path=inp.output_path,
        extension=".json",
        flush_fn=_flush_jsonl,
        chunk_interval_seconds=60.0,
    ) as writer:
        async for records in self._stream_events():
            await writer.append(records)
    return ExtractOutput(data=writer.file_reference)
```

To support a new format, write a 3-line `flush_fn` and plug it in. CSV via
`pandas.to_csv`, Arrow IPC via `pyarrow.ipc`, msgpack via `msgpack.pack` —
all the same shape.

#### Throughput vs the deprecated writers

Each run writes 200k rows (20 batches of 10k, 4 columns), with uploads
excluded on both sides. `RollingFileWriter` uses the two examples above:
DataFrame batches for Parquet, `list[dict]` + msgspec for JSON.

| Writer | Parquet | JSON |
|---|---|---|
| `ParquetFileWriter` / `JsonFileWriter`, as shipped (per-slice `gc.collect()`) | 0.77 s | 0.80 s |
| same, `gc.collect()` removed | 0.11 s | 0.19 s |
| `RollingFileWriter` | **0.07 s** | **0.07 s** |

Measured on arm64 macOS, Python 3.12, with the worker's imports loaded.
The `gc.collect()` cost grows with the heap. With a production-sized heap
the deprecated writers took 11.7 s (Parquet) and 15.5 s (JSON); without the
GC they took 1.1 s and 1.4 s.

`tests/unit/storage/test_rolling_throughput.py` re-runs this comparison once
per CI run, in the `Unit Perf Tests` job (it is marked `perf`). It fails if `RollingFileWriter` is slower than the deprecated
writer it replaces.

### Alternative: bare copy-paste (no helper class)

If you want zero new dependencies, the loop the helper wraps is small enough
to inline directly.

**Parquet:**

```python
import os
import uuid
import pandas as pd
from application_sdk.contracts.types import FileReference


async def extract_users(self, inp: ExtractInput) -> ExtractOutput:
    output_dir = os.path.join(inp.output_path, f"users_{uuid.uuid4().hex[:8]}")
    os.makedirs(output_dir, exist_ok=True)
    chunk_index = 0
    async for df in self._stream_users():
        df.to_parquet(os.path.join(output_dir, f"chunk-{chunk_index}.parquet"))
        chunk_index += 1
    return ExtractOutput(data=FileReference.from_local(output_dir))
```

**JSON (line-delimited):**

```python
import os
import uuid
import msgspec
from application_sdk.contracts.types import FileReference


async def extract_events(self, inp: ExtractInput) -> ExtractOutput:
    output_dir = os.path.join(inp.output_path, f"events_{uuid.uuid4().hex[:8]}")
    os.makedirs(output_dir, exist_ok=True)
    chunk_index = 0
    async for records in self._stream_events():
        with open(os.path.join(output_dir, f"chunk-{chunk_index}.json"), "wb") as f:
            for record in records:
                f.write(msgspec.json.encode(record))
                f.write(b"\n")
        chunk_index += 1
    return ExtractOutput(data=FileReference.from_local(output_dir))
```

The bare pattern has no rollover or heartbeat awareness — each iteration of
your stream loop produces one chunk file. Prefer `RollingFileWriter` when
you want predictable checkpoint cadence on long-running activities.

### Reading a `FileReference` (replaces `ParquetFileReader` / `JsonFileReader`)

Declare the upstream artifact as a `FileReference` field on the consuming
task's typed Input. The activity interceptor auto-materialises it to a local
path before the task runs (with sidecar verification + parallel transfers).
Read it directly with the library of your choice:

```python
class TransformInput(Input):
    data: FileReference                              # auto-materialised

async def transform_users(self, inp: TransformInput) -> TransformOutput:
    df = pd.read_parquet(inp.data.local_path)
    ...
```

For JSON inputs, swap `pd.read_parquet` for an `msgspec.json.decode` loop over the
file lines. `JsonFileReader` coerced values through pandas: an int column
with a missing key came back as float (`3` → `3.0`), the missing key as
`NaN`. The msgspec loop returns the values in the file, so fix the callers
that relied on the coercion rather than rebuilding a DataFrame:

- `row[key]` on an optional key raises `KeyError` — use `row.get(key)`.
- `pd.isna` / `math.isnan` checks for absence — use `is None` or
  `key not in row`.
- A value formatted into a published key or qualified name changes
  (`"3.0"` → `"3"`) — record it as an owner decision, don't paper over it.

No
`ParquetFileReader` / `JsonFileReader` construction required — they exist
only to bridge the legacy inline-upload contract and will be deleted in v4.0.

### Transitional opt-in on the legacy `ParquetFileWriter`

If you cannot migrate to the direct pattern immediately but want the SHA-256
+ parallel-transfer benefits today, `ParquetFileWriter` accepts a
`defer_uploads=True` flag. Default (`False`) preserves the pre-3.8 inline-
upload behaviour so existing call sites are unaffected; `True` switches to
the `FileReference` boundary. `close()` always returns a `WriterResult` that
subclasses `TaskStatistics` (so `result.total_record_count` etc. continue to
work via inheritance) and gains a `result.files: FileReference | None`
field — `None` in default mode (no double-upload risk), ephemeral in opt-in
mode.

```python
async with ParquetFileWriter(
    path=base, typename="users", defer_uploads=True,
) as writer:
    await writer.write(df)
result = writer.last_result
return MyOutput(statistics=result, data=result.files)
```

The opt-in flag is a bridge for in-flight migrations only. New code should
go straight to the direct copy-paste pattern above.

**A writer's own files appear only after `close()`.** Both legacy writers stage
their chunks in a private directory (a hidden `.sdk-writer-staging/` sibling of
the output path) and move them into the output directory in one step at
`close()`. Chunk filenames, object-store keys, and the `statistics/` layout are
exactly what they always were — only the moment the files land changes. Do not
read a writer's output directory before its `close()` returns. Publishing only
adds: anything already in a reused output directory stays there, and a deferred
writer's `FileReference` covers it too.

The reason is cancellation. A cancelled activity leaves an orphaned worker
thread that cannot be killed and is still writing to a path it resolved before
the cancel; the chunk name it holds (`chunk-<n>-part<m>`) is identical to the
one the retry will resolve. Staging means only a writer that reaches `close()`
ever touches the output directory, so a retry can neither have its file
overwritten by that orphan nor sweep the orphan's other files into its own
`FileReference` (FND-315, FND-317).

## Before Every Commit

```bash
uv run pre-commit run --files <changed-files>
```

Or install hooks to run automatically:
```bash
uv run pre-commit install
```
