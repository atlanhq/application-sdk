# Monitoring

The Application SDK exposes Prometheus metrics covering workflow / activity
execution, HTTP server traffic, custom application metrics, and Temporal
SDK internals — all through a single endpoint per pod. Scrape configuration
differs by deployment topology (combined-mode pods are scraped directly;
worker-only pods push to a Pushgateway).

## Architecture

The SDK funnels every metric source into the in-process
`prometheus_client.REGISTRY` and exposes that registry to operators by
one of two transports, depending on pod role:

| Pod role | Transport | Endpoint |
|---|---|---|
| **Combined** | Direct scrape | `http://<pod>:8000/metrics` (FastAPI, including proxied Temporal Rust-core metrics when enabled) |
| **Handler** | Direct scrape | `http://<pod>:8000/metrics` (FastAPI in-process metrics; Temporal Rust-core proxy disabled by default) |
| **Worker** (split deployment) | Push | Pushgateway at `ATLAN_PROMETHEUS_PUSHGATEWAY_URL` |

The Temporal SDK's Rust-core Prometheus endpoint (`127.0.0.1:9464`) is
bound **loopback only** and is not externally reachable. The FastAPI
`/metrics` handler proxies it in-process for combined pods; handler-only
pods skip that proxy by default because no local worker/runtime is started
with the handler process. The worker's `TemporalCoreCollector` reads it
locally and includes the families in each Pushgateway push. So scrape
configurations always target the FastAPI port (or the Pushgateway), never
`:9464` directly.

### What's in the metric body

Every emitted series carries one inlined resource-attribute label —
`app_name` — so the most common operator query (filter by connector)
works without a `target_info` join. Per-release attributes
(`app_version`, `app_release_id`, `app_sdk_version`,
`app_release_channel`) and the rest of the OTel `Resource` travel via
the `target_info` gauge (one row per pod) and are recovered at query
time with `* on(instance) group_left(...) target_info`. See
[Metrics Standards](../standards/metrics.md) for the cardinality rules
that bound the rest of the label set.

The FastAPI `/metrics` endpoint (or a worker push) merges:

- **Custom metrics** from `record_metric()` calls and direct OTel meter
  use (`application_sdk.observability.metrics`)
- **HTTP server instrumentation** (FastAPIInstrumentor) using stable
  OTel HTTP semantic conventions: `http.request.method`, `http.route`,
  `server.address`, `network.protocol.version`,
  `http.response.status_code`. The metric is named
  `http_server_request_duration_seconds` (seconds, not milliseconds).
  Stable conventions are enabled via `OTEL_SEMCONV_STABILITY_OPT_IN=http`,
  which the handler service sets itself before instrumenting, so every
  runtime (chart-deployed, local dev, self-deployed) emits the same names.
  An explicit value in the environment wins; if you set one, include
  `http` (or `http/dup` to also emit the legacy `http_server_duration_milliseconds`).
- **Temporal SDK** families from `MetricsInterceptor` (counters and
  histograms emitted by activity/workflow execution) plus, when enabled
  and reachable, the Rust-core families proxied from `127.0.0.1:9464`
  (`temporal_request_*`, `temporal_workflow_task_*`,
  `temporal_sticky_cache_*`, `temporal_num_pollers`, etc.). Every read of
  that endpoint (this proxy, the worker's `TemporalCoreCollector` and the
  poll-state diagnostic) is capped at `ATLAN_TEMPORAL_CORE_METRICS_MAX_BYTES`;
  an oversize body is skipped, never read whole
- **`prometheus_client` defaults** (`process_*`, `python_gc_*`,
  `python_info`)

### `ATLAN_ENABLE_TEMPORAL_CORE_METRICS`

This env var **does not gate the FastAPI `/metrics` route** — that
endpoint is always registered. The flag controls whether worker/combined
mode creates a Temporal Runtime that binds `127.0.0.1:9464`:

| Value | Effect |
|---|---|
| `true` (default) | Rust core binds 9464 in worker/combined mode; combined FastAPI proxy + worker `TemporalCoreCollector` can read it |
| `false` | Rust core builds an explicit `Runtime` with log forwarding but no Prometheus listener; FastAPI `/metrics` still serves SDK + HTTP + python defaults but lacks the `temporal_*` Rust-core families |

`run_dev_combined()` proactively sets it to `false` in local dev so a
hot-reload-restarted process doesn't fail to bind 9464 (which the
previous process is still holding in `TIME_WAIT`).

### Pushgateway for worker pods

Worker-only pods (split deployment) don't run a FastAPI server, so
Prometheus has no scrape target. Instead, they push the local registry
to a Pushgateway every `ATLAN_PROMETHEUS_PUSHGATEWAY_INTERVAL_SECONDS`
(default 30 s) plus a final push on shutdown. Configuration:

```bash
ATLAN_PROMETHEUS_PUSHGATEWAY_URL=http://prometheus-pushgateway.monitoring.svc.cluster.local:9091
ATLAN_PROMETHEUS_PUSHGATEWAY_INTERVAL_SECONDS=30
ATLAN_PROMETHEUS_PUSHGATEWAY_DELETE_ON_SHUTDOWN=true            # default
ATLAN_PROMETHEUS_PUSHGATEWAY_SWEEP_STALE_ON_START=true          # default
ATLAN_PROMETHEUS_PUSHGATEWAY_SWEEP_STALENESS_SECONDS=300        # default
ATLAN_PROMETHEUS_PUSHGATEWAY_HTTP_TIMEOUT_SECONDS=10            # default; derived from ATLAN_SHUTDOWN_GRACE_SECONDS when set
ATLAN_PROMETHEUS_PUSHGATEWAY_SHUTDOWN_DELETE_DELAY_SECONDS=35   # default; derived from ATLAN_SHUTDOWN_GRACE_SECONDS when set
```

Hardening behaviors that ship by default: graceful exits DELETE the
group from the gateway (no leak); each new worker sweeps stale
predecessor groups left by OOM/eviction, in the background so the sweep
never delays the worker's first poll, stopping at the first DELETE that
times out; every gateway HTTP call is
bounded to 10 s; the final push is held for 35 s before DELETE so
Prometheus has a full scrape window. The final push, hold and DELETE run
under the post-drain exit deadline. When the pod's grace period is
declared (`ATLAN_SHUTDOWN_GRACE_SECONDS`), the timeout and hold are derived
from it, so a short grace shrinks them and SIGKILL does not land mid-hold. See [ADR-0012](../adr/0012-observability-consolidation.md)
for the design rationale.

### Available Temporal SDK metrics

A non-exhaustive subset of what flows through the Rust-core path:

| Metric | Description |
|--------|-------------|
| `temporal_activity_execution_latency` | Activity execution duration (histogram) |
| `temporal_activity_schedule_to_start_latency` | Time from activity schedule to start (histogram) |
| `temporal_workflow_completed_total` | Total completed workflows (counter) |
| `temporal_workflow_endtoend_latency` | End-to-end workflow duration (histogram) |
| `temporal_request_latency` | gRPC request latency to Temporal server (histogram) |
| `temporal_long_request_total` | gRPC long-poll requests (counter) |
| `temporal_worker_task_slots_available` | Available worker task slots (gauge) |
| `temporal_worker_task_slots_used` | In-use worker task slots (gauge) |
| `temporal_worker_activity_slots_limit` | Activity slots the worker runs with, labelled `task_queue` and `worker_type="ActivityWorker"` (gauge). Published by the SDK at worker start, not by the Rust core; read by KEDA (see [cross-repo contracts](../standards/cross-repo-contracts.md)) |
| `temporal_sticky_cache_hit_total` | Sticky cache hits (counter) |
| `temporal_sticky_cache_size` | Current sticky cache size (gauge) |

The full list is defined by the [Temporal Python SDK](https://docs.temporal.io/references/sdk-metrics).

### Prometheus scrape configuration (combined / handler pods)

In Kubernetes the `atlan-app` chart provisions a ServiceMonitor when
`metrics.enabled: true` is set in the app's values. The scrape uses the
Service's named port `http`:

```yaml
spec:
  endpoints:
    - port: http        # main Service declares 8000 as `name: http`
      path: /metrics
      interval: 60s     # configurable via metrics.interval
```

For raw Prometheus configurations, target the handler port directly:

```yaml
scrape_configs:
  - job_name: <app>-handler
    static_configs:
      - targets:
          - <handler-host>:8000
    metrics_path: /metrics
```

### Stall-watchdog metrics

The in-process stall watchdog (ADR-0018) emits two histograms, and they have **two
different audiences**: an app author reading their own work-list, and an operator being
paged. See [Progress and Stalls](progress-and-stalls.md#reading-your-warn-report) for the
author-side queries.

| Metric | Records | Labels | Read by |
|---|---|---|---|
| `task_no_progress_gap_seconds` | one entry per gap that exceeded `max_no_progress_seconds` | `task_name`, `progress_last_label`, `watchdog_mode` | The author's work-list **and** the `AtlanAppTaskStalled` alert — while an app is in `warn`, this is the containment |
| `task_hold_duration_seconds` | one entry per hold released — every hold, not only long ones | `task_name`, `hold_label`, `hold_bounded`, `hold_lapsed` | The author's work-list only — deliberately not alerted |

`watchdog_mode` is what keeps warn-mode observations and enforced kills aggregating
separately; `hold_bounded="false"` isolates the sites still relying on the duration
backstop.

The accompanying log lines are **INFO by design**, not WARNING: warn mode is a
fleet-wide default, so one gap observation is an expected observation rather than an
actionable failure, and alerting off the log level would manufacture exactly the
fleet-wide noise ADR-0018 exists to reduce. **The alert reads the metric**, and it is
deliberately not one-gap-sensitive — see the threshold below.

- **Alert rule:** `AtlanAppTaskStalled` in
  [`atlanhq/atlan-alerts`](https://github.com/atlanhq/atlan-alerts/blob/main/alerting/rules/App-Platform/atlan-apps-task-stall-alerts.yaml).
- **Runbook:** [Stalled task](../runbooks/stalled-task.md) — how an operator tells a
  wedge from a healthy-but-quiet spot, and what to do with each.
- **Dashboard:** import
  [`task-stall-dashboard.json`](../static/observability/task-stall-dashboard.json)
  into Grafana against the Prometheus/VictoriaMetrics datasource.

!!! warning "Split-deployment workers need the Pushgateway to be configured"

    Activities run in the worker process, so in a split deployment these series only
    reach VictoriaMetrics if `ATLAN_PROMETHEUS_PUSHGATEWAY_URL` is set. With it unset the
    worker logs a warning at startup and pushes nothing — no task-level series exists for
    that app, so neither the work-list nor the stall alert works for it.
    Combined-mode pods are covered by the FastAPI `/metrics` scrape.

### Recommended Alerts

| Alert | Condition | Severity |
|-------|-----------|----------|
| High activity failure rate | `rate(temporal_activity_execution_failed_total[5m]) > 0.05` | Warning |
| Worker slots exhausted | `temporal_worker_task_slots_available == 0` | Critical |
| Elevated workflow latency | `histogram_quantile(0.99, temporal_workflow_endtoend_latency_bucket) > 300` | Warning |
| Temporal server errors | `rate(temporal_long_request_failure_total[5m]) > 0` | Warning |
| Task stalled (wedged but alive) | `AtlanAppTaskStalled` — see below | High |
| Run past its length SLA | `increase(task_run_length_over_sla_seconds_count[15m]) > 0` — see below | Warning |

The stall alert is **not optional while an app is in `warn`.** Warn mode cannot fail an
activity, so an alert on this metric is what stands in for the kill: a wedged attempt is
visible within `max_no_progress_seconds`, but it will hold its worker slot until the 24h
backstop unless a human intervenes. Once an app runs in `enforce`, the same series
measures its kill rate instead.

It is the one alert here that ships as a real rule rather than a suggestion —
`AtlanAppTaskStalled` in `atlanhq/atlan-alerts`, with the
[stalled-task runbook](../runbooks/stalled-task.md) behind it:

```promql
sum by (clusterName, domainName, app_name, task_name,
        progress_last_label, watchdog_mode) (
  increase(task_no_progress_gap_seconds_sum{app_name!="", task_name!=""}[1h])
) >= 3600
```

**Seconds of silence per hour, not a count of gaps** — and the difference matters. In
warn mode *every* app with an uninstrumented quiet spot emits gaps; that is what warn
mode is for, and paging each one would manufacture the fleet-wide noise ADR-0018 exists
to reduce. Only *sustained* silence separates a wedge from a healthy-but-quiet spot,
because both emit nothing and only the wedge keeps emitting nothing. `3600` is one
permanently-silent attempt, and N concurrent wedges reach it N times faster — so the page
arrives soonest exactly when worker-slot exhaustion is the real risk. A single gap belongs
on the dashboard and in the app's own work-list, not in an operator's inbox.

### Run length: the run no stall and no timeout catches

The stall alert above catches an attempt that goes *silent*. It cannot catch a run
that keeps making **some** progress: every progress signal re-arms the watchdog, so
no gap is ever observed, and with `start_to_close` raised to a backstop no timeout
fires either. `temporal_workflow_duration_seconds` does not help — it is recorded
when a run *ends*, so it can never describe a run that has not ended. That run is
bounded by nothing, which is why ADR-0018 → *Bounding total time* replaces the
duration **kill** with a duration **alert**.

Every executing task attempt compares its run's age against
`ATLAN_RUN_LENGTH_SLA_SECONDS` (24 h by default; `0` disables) on the same tick as
its heartbeat. Past the SLA it emits:

| Signal | Shape |
|---|---|
| `task_run_length_over_sla_seconds` | Histogram of the run's age, labels `task_name`, `temporal_workflow_type`. Recorded **only** while a run is over its SLA, and re-asserted once a minute for as long as it stays over |
| One `WARNING` log line per attempt | The age, the SLA, the task that was running and the workflow type |

```promql
increase(task_run_length_over_sla_seconds_count[15m]) > 0
```

**A count, here, where the stall alert needs accumulated seconds** — and the
asymmetry is the point. Gaps are emitted by every warn-mode app with an
uninstrumented quiet spot, so only sustained silence distinguishes a wedge from a
healthy pause. This series is emitted *only* by a run already past the length its
own operator declared, so there is nothing to threshold: one observation is the
finding. `histogram_quantile` over `_bucket` then answers "how far over". Because
the observation re-asserts every minute, the window only has to exceed a minute —
`[15m]` leaves slack and resolves within one window of the run ending.

**Runbook:** [Long-running run](../runbooks/long-running-run.md) — how an operator
separates healthy-but-slow from wedged, and what to do with each.

!!! warning "Same Pushgateway requirement as the stall metric"

    This series is emitted from the worker process, so in a split deployment it
    only reaches VictoriaMetrics if `ATLAN_PROMETHEUS_PUSHGATEWAY_URL` is set.

**Blind spot, stated.** The observation rides an activity's heartbeat tick, so a
run is measured only while at least one of its tasks is executing. A run parked
between activities, a run whose worker is gone entirely, and a task with
heartbeating disabled are not covered — those are "no worker / no activity"
conditions, and the worker-liveness and activity-failure alerts above are what see
them.

---

## Distributed Tracing (OTLP)

Enable OpenTelemetry trace export to send spans to your cluster's OTLP collector:

```bash
ENABLE_OTLP_LOGS=true                              # export log records via OTLP
OTEL_EXPORTER_OTLP_ENDPOINT=http://$(K8S_NODE_IP):4317  # node-local collector
ATLAN_ENABLE_OTLP_TRACES=true                      # export trace spans
# Metrics use the Prometheus path (FastAPI /metrics + Pushgateway).
# The previous OTLP metric exporter was removed in PR #1573.
```

`run_main` installs the process-wide tracer provider at startup, beside the meter provider, so the
Temporal `TraceInterceptor` exports workflow and activity spans over OTLP. Spans go to OTLP only.
To also print them to stdout while developing locally, set `ATLAN_ENABLE_TRACES_CONSOLE=true`; leave
it off in deployed pods, where it would put every span on the log stream.

**Who owns the tracer provider.** OpenTelemetry keeps exactly one global tracer provider per
process, and the first one installed wins. If your process installs its own before `run_main` (or
OTel auto-instrumentation does), the SDK uses that provider and attaches none of its exporters: spans
go wherever your provider sends them. To supply your own, install it with
`opentelemetry.trace.set_tracer_provider(...)` before calling `run_main`.

**Function spans with `@observability`.** Decorating a sync or async function with
`@observability()` (from `application_sdk.observability.decorators.observability_decorator`) records,
per call:

- one `function_calls` counter increment, labelled `function`, `outcome` and `error_type`;
- one span named after the function, from the call's start to its end, as a child of the span current
  at the call site (for example the Temporal activity span). The span is only created when
  `ATLAN_ENABLE_OTLP_TRACES` is on;
- one `tracing`-level log line, plus an ERROR line with the traceback when the call raises. The
  exception is re-raised unchanged.

The span is emitted when the call returns. It is not current while the function runs, so spans the
function itself opens are siblings of it, not children. Trace records are not buffered or written to
the object store.

In Kubernetes, set `OTEL_EXPORTER_OTLP_ENDPOINT` using the Downward API:

```yaml
env:
  - name: K8S_NODE_IP
    valueFrom:
      fieldRef:
        fieldPath: status.hostIP
  - name: OTEL_EXPORTER_OTLP_ENDPOINT
    value: "http://$(K8S_NODE_IP):4317"
```

---

## Structured Logging and `self.logger`

`self.logger` is available in both `run()` and `@task` methods. It is automatically bound with:

| Field | Value |
|-------|-------|
| `app_name` | The running entry-point's app name (see note below) |
| `workflow_run_id` | Temporal workflow run ID (canonical name; `run_id` is a backwards-compat alias) |
| `correlation_id` | Platform-level correlation identifier |
| `source` | Which layer emitted the line — `sdk`, `dependency`, or the app's own name (see [Log provenance](#log-provenance-the-source-field)) |
| `deployment_name` | The deployment the worker runs in |
| `workflow_id`, `workflow_type`, `activity_id`, `activity_type`, `attempt`, `task_queue`, `namespace` | In a `@task`: the Temporal identity of the activity that logged, the same fields the SDK's `activity.started` / `activity.ended` lifecycle lines carry |

These fields appear on every log entry without any manual binding — use `self.logger` directly. In a `@task`, `self.logger` writes through the same SDK logger as `get_logger`, so an app's own lines filter and join on workflow id, activity type and attempt exactly as the SDK's lines do.

> **`app_name` is per-entry-point (CNCT-93).** It is resolved from the workflow's
> own input args, which the contract toolkit stamps with each DAG node's own
> `app_name`. For a single-entry-point connector this is just its kebab-case name
> (e.g. `mysql`). For a **multi-entry-point bundle** it is the *entry-point's*
> name — `powerbi-crawler`, `powerbi-miner` — **not** the connector-level bundle
> name, so each entry-point's logs are queryable on their own. This is the value
> the run UI queries a node's logs by. When the workflow input carries no
> `app_name` (an older, not-yet-regenerated app), it falls back to the process-wide
> `ATLAN_APPLICATION_NAME` env — i.e. prior behaviour. The SDK logger always
> stamps this value, even over an `app_name` the log call passes itself (as a
> keyword or inside `extra=`), because a record under any other `app_name` drops
> out of the run UI's log view ([ADR-0026](../adr/0026-app-names-derive-from-the-marketplace-name.md),
> which supersedes [ADR-0025](../adr/0025-log-app-name-is-the-run-read-identity.md)). The per-entry-point value
> is a **log-only** field: metrics (both the `temporal_*` lifecycle families and
> `record_metric()` custom metrics) and the trace-level `app.name` (OTel
> Resource) deliberately stay **connector-level**, so for a bundle a metric's or
> trace's `app_name` may differ from the `app_name` on its correlated log lines
> — by design. See [Metrics Standards](../standards/metrics.md).
>
> **Naming convention.** The step name is `{app}` for a one-tile app and
> `{app}-{tile}` for a multi-tile app, where `app` is the marketplace name. Every
> other app name (registered App, workflow and activity types, task queue,
> object-store prefixes) derives from `app` too. See
> [ADR-0026](../adr/0026-app-names-derive-from-the-marketplace-name.md) for the full
> table and the plan to stamp `app` and the step name on every signal.

```python
class MyConnector(App):
    @task
    async def fetch_data(self, input: FetchInput) -> FetchOutput:
        self.logger.info("fetching page=%d", page_num)
        # Emits: {"level":"INFO","msg":"fetching page=3","app_name":"my-connector","workflow_run_id":"...","correlation_id":"..."}
```

Use **%-style** message bodies (`"fetching page=%d", page_num`) rather than keyword arguments. See [Logging Standards](../standards/logging.md) and [ADR-0011](../adr/0011-logging-level-guidelines.md).

### Structured attributes and the OTLP allowlist

Structured kwargs on a log call (e.g. `logger.info("event", outcome="clean", assets_total=42)`) are
not forwarded to OTLP wholesale. Only keys on an SDK-side **allowlist**
(`_KNOWN_EXTRA_KEYS` in `application_sdk/observability/logger_adaptor.py`) become `LogAttributes` on
the exported record; unlisted keys are dropped. This keeps the exported attribute set intentional —
adding a new queryable field is a deliberate one-line change next to the emitter. Certain dotted
prefixes (`atlan.`, `temporal.`, `failure.`, `exception.`, `otel.`, `tenant.`, `workflow_run.`) pass
through without being individually listed.

A dropped key is not silent. Each drop adds 1 to the `log.extra_key.dropped` counter, labelled with
the dropped `key` (at most 64 distinct labels per process; later keys share `_other`). The first drop
of each key also logs one DEBUG line naming it; past 1024 distinct keys per process, new keys are
only counted, so a stream of data-derived keys cannot grow the worker's memory. A unit test (`tests/unit/observability/test_log_extra_allowlist.py`)
fails when an SDK log call passes a literal field that is not allowlisted, so in practice the counter
measures app fields and third-party `extra=` keys, which the test cannot see.

`AtlanLoggerAdapter` accepts a stdlib-style `extra={...}` dict and spreads its entries into the bound
fields; an explicit keyword field wins over an `extra` entry with the same name. The SDK installs the
adapter as Temporal's `workflow.logger`, so code written for a stdlib logger keeps its fields.

Each record's source location names the code that logged it: the OTLP attributes `code.filepath`,
`code.function` and `code.lineno`, and the object-store row's `file`, `function` and `line`. This holds
for `get_logger(...)` calls (every level method, `log()`, `exception()` and `opt(...)`) and for stdlib or
third-party loggers routed through the bridge; the SDK's and stdlib `logging`'s own frames are skipped,
as stdlib `Logger.findCaller` skips them.

### Log provenance: the `source` field

Every record carries a low-cardinality `source` attribute answering *which layer emitted this line*.
It is stamped centrally — by both `AtlanLoggerAdapter` and the stdlib-logging bridge — so app authors
cannot get it wrong, and it is allowlisted for OTLP, so it is queryable alongside `app_name`:

| `source` | Records it covers |
|----------|-------------------|
| `sdk` | Anything logged from inside `application_sdk` — framework internals and the interceptor lifecycle lines |
| `dependency` | Known third-party loggers (`httpx`, `daft_io`, `temporalio`, …) and the forwarded `daprd` sidecar lines |
| *the app label* | Everything else — by default the app's own `APPLICATION_NAME` (e.g. `mysql`), so a reader sees *which* app spoke |

`source` answers a different question from `app_name`: `app_name` says *which app / entry-point* the
record came from (per-entry-point for a bundle — see the note above), `source` says *which layer
within it*. That makes `source = sdk` the filter for "is this the framework or the connector's own
code" during triage.

The app label is overridable with the `ATLAN_LOG_SOURCE` environment variable — the Automation
Engine sets `ATLAN_LOG_SOURCE=ae` so its orchestration lines are attributable to the engine rather
than to whichever app it happens to be running. Apps should leave it unset. See
[Common Utilities → Logging Configuration](common.md#configuration).

An explicit `source=` kwarg on an individual log call still wins over the derived value.

### Log↔trace correlation (`trace_id` / `span_id`)

OTLP log records carry real trace context: `trace_id` and `span_id` are populated from the span
active in the emitting thread, so a log line joins to its span in the trace UI. Previously both were
hard-coded to zero, which made log↔trace correlation impossible.

When no span is active — which includes the case where trace export is off
(`ATLAN_ENABLE_OTLP_TRACES` unset, the current production default) — both fall back to zero and the
record is exported untraced, exactly as before. Enabling traces is therefore what turns this
correlation on.

`correlation_id` remains the business-level join key and is **not** replaced by trace context: it
spans an entire platform-level operation across process and workflow boundaries, whereas a
`trace_id` covers one trace. See [Correlation IDs](#correlation-ids).

### Lifecycle log lines

`LogInterceptor` emits four lifecycle lines per run, with OTel semantic-convention attributes
attached. The **event token is the exact message prefix** — that is the stable, greppable contract
for dashboards and alerts:

| Token | Level | Message body |
|-------|-------|--------------|
| `workflow.started` | INFO | `workflow.started <WorkflowType>` |
| `workflow.ended` | INFO / WARNING / ERROR | `workflow.ended <WorkflowType> OK (<ms>ms)`, `… BLOCKED (preflight gate): <message>`, or `… FAILED (<code>): <message> — at <file>:<line> in <fn>` |
| `activity.started` | INFO | `activity.started <ActivityType>` |
| `activity.ended` | INFO / WARNING / ERROR | same three shapes as `workflow.ended` |

`workflow.started` and `workflow.ended` are logged once per run even when the run spans several
workflow-instance lifetimes (a cache eviction, or a worker restart that hands the run to another
worker). `workflow.started` comes from the lifetime that runs the first workflow task live;
`workflow.ended` comes from the lifetime that finishes the run live. A lifetime that rebuilds the run
by replaying history logs no `started`, and eviction teardown logs no `ended`. The `(<ms>ms)` duration
and `temporal.workflow.duration_ms` are history time measured from the run's first workflow task, so
they stay correct when the finishing worker did not see the start.

The body after the token is a **human-readable summary, not a contract** — it names the subject and,
on failure, folds in the first line of the exception message (truncated) and the root-cause frame, so
a line stays diagnosable in renderers that drop structured attributes. Match on the token prefix and
the structured attributes, never on the body text.

!!! note "Token stability"

    The task-level tokens (`activity.started` / `activity.ended`) and workflow-level tokens
    (`workflow.started` / `workflow.ended`) are a stable contract — dashboard queries, saved log
    searches, and alert rules may match on these literal prefixes. The bodies after the token are
    human-readable summaries and may change; match on the token prefix and the structured
    attributes, not the body text.

#### Build identity in the App lifecycle messages

The `App started` and `App completed` lines name the build that produced the run, so a run's
exported logs answer "what was running when this broke?" on their own, with no Temporal access:

```
App started sdk=3.37.0 app=0.2.3 commit=184ae7b
App completed sdk=3.37.0 app=0.2.3 commit=184ae7b
```

| Key | Source | Meaning |
|-----|--------|---------|
| `sdk` | `application_sdk.__version__` | The application-sdk actually running. Always present. |
| `app` | baked `app/atlan_build.json`, then `ATLAN_APPLICATION_VERSION` | The app release exactly as Global Marketplace stores it — a release tag for semver apps, a sha7 for CD apps. |
| `commit` | baked `app/atlan_build.json`, then `ATLAN_COMMIT_SHA` | The git commit the image was built from. |

**Why the message and not a structured attribute.** The message is the only field that survives
every hop of the run-logs path. `observability.app_logs` has a fixed Iceberg schema whose ingest
pipe maps a known field list onto columns, and the tenant edge then re-projects each record through
closed structs that declare no attributes bag — so a new attribute reaches neither the run-log panel
nor the downloaded export without a schema change in two services. A marker in the message needs
none of that.

A carrier with no value drops its key rather than emitting a bare `app=`, which would read as a
value of its own. `sdk` is always known, so the marker is never empty and a reader never has to
tell "no marker" from "no version". Keys are `k=v` and ASCII so an engineer grepping an exported
run log for a version actually hits.

Both boundaries carry it: a run whose logs are truncated from the top still has to answer which
build produced it, and a failed run may never reach the end. The value is resolved once at import —
no carrier can change for the life of the container, and both call sites run inside Temporal's
workflow sandbox where per-call work is a determinism risk.

See [Release flow → Image identity](../standards/release-flow.md#image-identity) for where the
values come from.

### Asset-validation outcome event

`App.upload()`'s warn-only asset validation (see [Apps → Asset-Validation Outcome](apps.md#asset-validation-outcome))
emits a structured event named `"Transformed-asset validation outcome"` on **every validated
upload**, from inside the `upload` activity — so the Temporal context (`workflow_run_id`, `app_name`)
is auto-stamped and each row joins to the workflow outcome by run id in ClickHouse. The following
attributes are allowlisted and reach OTLP:

| Attribute | Meaning |
|-----------|---------|
| `outcome` | `"clean"` or `"flagged"` |
| `assets_total` | records seen in the batch |
| `assets_passed` | records that passed per-asset `.validate()` |
| `assets_invalid` | per-asset validation failures |
| `assets_orphaned` | referential-integrity (orphan) failures |
| `assets_undeserializable` | records that could not be decoded |
| `asset_validation_matrix` | compact JSON array of per-failure detail (bounded rows per axis), `JSONExtract`-able |
| `asset_validation_summary` | JSON array of complete counts per `{kind, type_name, detail}` over the whole batch (see below) |
| `assets_referential_check` | whether the orphan pass ran: `ran`, `not_requested` (an incomplete fan-in turned it off) or `skipped_unavailable` (no spill store). `assets_orphaned = 0` means "none found" only when this is `ran` |
| `assets_upload_kind` | `upload` (one path) or `upload_refs` (every declared part of a fan-in, validated as one batch) |
| `assets_parts_validated` | local paths validated together |
| `assets_parts_not_local` | declared transformed parts not on this pod; non-zero turns the orphan pass off |

Emitting `outcome="clean"` too gives a denominator, so a dashboard can rank connectors by
flag-rate rather than only seeing failures.

The matrix is a **sample** (capped per axis); `asset_validation_summary` is the **aggregate**. Each
row is `{"kind", "type_name", "detail", "count"}`:

| `kind` | `detail` | `count` |
|--------|----------|---------|
| `invalid` | rule key: `required:<field>`, `required_for_creation:<field>`, `one_of_required_for_creation:<a>\|<b>`, `pattern:<field>`, `connection_prefix:<field>` (the asset's own `qualified_name`, or a relationship whose reference lacks `default/<connector>/<id>/`), or `other` | assets breaking that rule (an asset breaking several rules counts in each) |
| `undeserializable` | `decode:<reason>` — `malformed_json`, `schema_mismatch:<field path>` (e.g. `schema_mismatch:columnCount`), or the exception class; `type_name` is probed from the raw record | records |
| `orphan` | the relationship the missing target was referenced through; `type_name` is the missing target's type. Only targets under the referrer's own connection count — cross-connection lineage and unscoped targets (glossary terms) are not orphans | distinct missing targets, plus `references` |
| `truncated` | empty | summed count of rows past the cap (100), plus `references` summed over the orphan groups among them |

Rule keys never carry record values (a `pattern:` row drops the offending qualifiedName). Fleet-wide
breakdown by app, tenant, type and rule. Two things make it return correct numbers:

- Bound `Timestamp` and prefix-filter `ServiceName` first. `Body` is not indexed, and an unbounded
  fleet scan of `service_logs` does not return.
- Re-aggregate in an outer query. A single `GROUP BY` over `service_logs` has been observed to
  return the same key on several rows with partial counts; the outer `sum` merges them. Distinct
  workflow runs go through `uniqExactState` / `uniqExactMerge` so a run split across partial rows
  is still counted once.

`uploads` counts outcome events (one per validated upload, so a run with several uploads counts
several times); `runs` counts distinct `workflow_run_id`s.

```sql
SELECT app, tenant, kind, type_name, detail,
       sum(n) AS n, sum(uploads) AS uploads, uniqExactMerge(runs_state) AS runs
FROM (
  SELECT LogAttributes['app_name'] AS app,
         TenantName AS tenant,
         JSONExtractString(row, 'kind') AS kind,
         JSONExtractString(row, 'type_name') AS type_name,
         JSONExtractString(row, 'detail') AS detail,
         sum(JSONExtractUInt(row, 'count')) AS n,
         count() AS uploads,
         uniqExactState(LogAttributes['workflow_run_id']) AS runs_state
  FROM otel_logs.service_logs
  ARRAY JOIN JSONExtractArrayRaw(LogAttributes['asset_validation_summary']) AS row
  WHERE Timestamp >= now() - INTERVAL 1 DAY
    AND ServiceName LIKE 'atlan-%'
    AND Body = 'Transformed-asset validation outcome'
    AND LogAttributes['outcome'] = 'flagged'
  GROUP BY app, tenant, kind, type_name, detail
)
GROUP BY app, tenant, kind, type_name, detail
ORDER BY n DESC
```

Uploads with nothing to validate (validation disabled, or
a non-`transformed/` path) emit no event.

Since [ADR-0020](../adr/0020-artifact-validation.md) this check is the artifact wrapper's
NDJSON × `ModelSource` cell, reached as `validate_artifact(target, ModelSource(model=Asset))`. **The
event above is unchanged by that** — name, keys, `outcome` vocabulary and matrix row keys are all a
shipped contract, and the fold-in was a refactor behind it. One hand-off emits one row, so this
upload does not additionally emit `"Artifact validation outcome"`; the two events are two
vocabularies, not two checks.

### Artifact-validation outcome event

The generic artifact-validation wrapper ([ADR-0020](../adr/0020-artifact-validation.md)) emits
`"Artifact validation outcome"` — one row per artifact hand-off, whatever the format and whichever
schema source declared it.

Rows are emitted automatically by the activity interceptor. Every `@task` in every app funnels
through one seam, and both enforcement points come off the one declaration there:

```
  materialize_file_refs(...)   # durable -> local
+ validate(ingest)             <- consumer side, re-validate on read
  result = await task_method(input_data)
+ validate(handoff)            <- producer side, BEFORE persist, while the bytes are still local
  persist_file_refs(...)          so a flag blames the producer, not whoever reads it three hops on
```

The interceptor resolves declarations from the app's generated contract, so every row it emits
carries `artifact_schema_source=contract` — NDJSON checked record by record, parquet by diffing the
file footer with no row read. The `model` source is reached the other way, from the upload hook's
asset cell, and that hand-off emits the *asset* event above rather than this one: one hand-off, one
row. The single cell that still answers `unsupported` is parquet x `ModelSource` — a model carries no
column mapping, so a footer diff would have nothing to diff against, and it says so out loud rather
than going quiet.

Whether a negative outcome **blocks** is the app's own posture, and the default is that it never
does — see [Artifact-validation posture](#artifact-validation-posture) below. Set
`ATLAN_VALIDATE_ARTIFACTS=false` to turn the whole hook off for a deployment — note this stops the
outcome events too, so an app then has no denominator at all.

| Attribute | Meaning |
|-----------|---------|
| `outcome` | `clean`, `flagged`, `not_declared`, `unsupported` or `absent` |
| `reason` | short explanation, chiefly for the three non-scan outcomes |
| `artifact_format` | `ndjson`, `parquet` — empty when nothing was read |
| `artifact_schema_source` | `contract` or `model` |
| `artifact_field` | output-contract field the artifact came from; with `entrypoint` this keys the declaration |
| `artifact_side` | `ingest` (consumer side, after materialise) or `handoff` (producer side, before persist) |
| `artifact_unit` | what the counts count: `record` (streaming scan) or `column` (footer diff) |
| `artifact_total` | units examined — always the whole artifact, never a sample |
| `artifact_passed` | units with no failure |
| `artifact_failed` | units that failed |
| `artifact_undecodable` | units that could not be parsed at all |
| `artifact_fields_declared` | fields the declaration named (0 for a model declaration) |
| `boundary` | whether the hand-off sits on an entrypoint's public interface |
| `artifact_classification` | `verdict`, `artifact_unverifiable` or `validator_broken` — see below |
| `artifact_validation_mode` | the app's resolved posture: `hard` or `soft` |
| `artifact_enforcement` | `blocked`, `would_block`, or empty when the outcome was never blockable |
| `artifact_validation_matrix` | compact JSON array of per-failure detail (bounded rows), `JSONExtract`-able |

Two properties are worth relying on. **Every hand-off emits**, the negative outcomes included — a
check that reports nothing is indistinguishable from a check that passed, so `not_declared`,
`unsupported` and `absent` are rows, not silence. And **every attribute is present on every
outcome**, the matrix as `"[]"` when there is nothing to show, so a consumer parses it
unconditionally instead of branching on presence.

`boundary` is what makes `not_declared` actionable. An entry point's `input_type`/`output_type` are a
public interface, so a missing declaration there is a finding against the app; the same gap on an
internal `@task` contract is informational. The set of boundary contract classes is resolved once at
worker build, so the attribute costs nothing per hand-off.

The event body and its attribute keys are a pinned contract, like the three preflight events and
the asset-validation one; all six names live in `application_sdk/observability/events.py`.

### Artifact-validation posture

An app declares whether an artifact-validation outcome may fail the activity, exactly as it does for
the preflight gate:

```python
class MyApp(App):
    artifact_validation_mode = "hard"   # default: "soft"
```

`ATLAN_ARTIFACT_VALIDATION_MODE` overrides the declaration at deploy time, so a fleet that starts
flagging can be stood down without an app release. **Only the literal `hard` enforces** — a typo, a
`true`, an unset variable all resolve to soft, so a run is never blocked by accident. Both the
attribute and the variable are read **once at worker build** and baked into the activity closure, so
a worker's blocking behaviour cannot change under a running activity.

In hard mode a blockable outcome raises `ArtifactValidationBlockedError`, which the activity path
translates into a non-retryable `ApplicationError` carrying `FailureDetails` — the field, the side
and the declared-vs-found detail land in the red activity pane without anyone parsing a message. In
soft mode the identical outcome emits `artifact_enforcement="would_block"` and the hand-off
continues. Both values come off one call on one report, so the soft rows are an exact forecast of
what hard mode would have done: that is what makes graduating a measured decision.

`artifact_classification` is the second axis, and it is what keeps hard mode safe:

| Classification | Meaning | Subject to posture? |
|----------------|---------|---------------------|
| `verdict` | a scan ran and answered | yes |
| `artifact_unverifiable` | nothing on the SDK's side broke; there was nothing to check, or nothing to check against | yes |
| `validator_broken` | the SDK's own plumbing failed — a plug-in raised, a declaration file was unreadable | **no, always fails open** |

Every plumbing failure degrades to `outcome=absent`, which it shares with the honest "the artifact
was not there", so the outcome alone cannot separate them — the classification can, and only one of
the two is ever allowed to block. One more outcome is exempt: `not_declared` off a public boundary
never blocks, because declaration is deliberately optional on app-internal `@task` contracts.

To find every hand-off a hard-mode graduation would break, without graduating:

```sql
SELECT LogAttributes['app_name'] AS app,
       LogAttributes['artifact_field'] AS field,
       LogAttributes['artifact_side'] AS side,
       count() AS n
FROM otel_logs.service_logs
WHERE Body = 'Artifact validation outcome'
  AND LogAttributes['artifact_enforcement'] = 'would_block'
GROUP BY app, field, side
ORDER BY n DESC
```

### Artifact-validation posture event

`"Artifact validation posture"` fires **once per registered app at worker build** — soft apps and
switched-off deployments included. It carries `app_name`, `asset_validation_on_upload`
(`on`/`off` — whether `App.upload()` runs the transformed-asset check on this deployment, so an
app with no asset outcome rows can be told apart from one with that check off) and `artifact_validation_mode`
(`hard`/`soft`/`off`, where `off` means `ATLAN_VALIDATE_ARTIFACTS` is down for that deployment).

It exists because the outcome events cannot supply a denominator. An app whose tasks hand off no
artifacts, or whose worker never runs one, emits no outcome row at all — so from outcomes alone a
hard-mode app that has never blocked anything is indistinguishable from one that is not registered.
This row is what makes adoption and posture drift measurable rather than a code-search artifact.

### Lineage coverage outcome event

An app that tracks lineage coverage ([ADR-0024](../adr/0024-lineage-coverage.md),
`application_sdk.observability.lineage`) gives every asset it emits a verdict (`VALID`, `INVALID`,
`MISSING`, `VALID_NONE`, `PENDING`) and, when lineage is missing or partial, a reason class. The
per-asset rows carry asset names, so they stay in the tenant's store (run artifacts, or the app's
own lakehouse tables). Only counts leave the run, as one `"Lineage coverage outcome"` row per run.
`run_coverage_step` logs it; the app logs nothing:

```python
from application_sdk.observability.lineage import run_coverage_step

summary = run_coverage_step(paths, output_dir, spec, recorder, registry)
# The row is already logged, including when the step failed. The same fields
# are in summary["outcome"].
```

| Attribute | Meaning |
|-----------|---------|
| `lineage_coverage_status` | the coverage step's own status: `OK`, `DEGRADED` (rows written but known incomplete) or `FAILED` (no rows; every count is 0) |
| `lineage_assets_total` | assets assessed in the run |
| `lineage_valid`, `lineage_invalid`, `lineage_missing`, `lineage_valid_none`, `lineage_pending` | assets per verdict |
| `lineage_coverage_rate` | `VALID / (VALID + INVALID + MISSING)`, 4 decimals; empty when nothing settled. `PENDING` and `VALID_NONE` stay out |
| `lineage_coverage_summary` | JSON `{"gap": {<GapCategory>: n}, "category": {<ReasonCategory>: n}, "kind": {<kind>: {<Verdict>: n}}}`. `gap` and `category` are over `INVALID` and `MISSING` assets. `kind` counts every asset's verdict under `RELATIONSHIP` (lineage between assets of one connection), `CROSS_SOURCE` (lineage from another connection) or `UNKNOWN`; read the two kinds separately, since `lineage_coverage_rate` mixes them |

Reason codes are per-app and high-cardinality, so they never appear here; only the closed
`GapCategory` and `ReasonCategory` sets do. The same two ClickHouse rules as the asset-validation
query apply: bound `Timestamp`, and re-aggregate in an outer query.

Latest coverage per app and tenant:

```sql
SELECT app, tenant,
       uniqExactMerge(runs_state) AS runs,
       argMaxMerge(assets_state) AS latest_assets,
       argMaxMerge(rate_state) AS latest_rate
FROM (
  SELECT LogAttributes['app_name'] AS app,
         TenantName AS tenant,
         uniqExactState(LogAttributes['workflow_run_id']) AS runs_state,
         argMaxState(LogAttributes['lineage_assets_total'], Timestamp) AS assets_state,
         argMaxState(LogAttributes['lineage_coverage_rate'], Timestamp) AS rate_state
  FROM otel_logs.service_logs
  WHERE Timestamp >= now() - INTERVAL 1 DAY
    AND ServiceName LIKE 'atlan-%'
    AND Body = 'Lineage coverage outcome'
  GROUP BY app, tenant
)
GROUP BY app, tenant
ORDER BY tenant, app
```

Missing or partial lineage by reason category:

```sql
SELECT app, category, sum(n) AS assets, uniqExactMerge(runs_state) AS runs
FROM (
  SELECT LogAttributes['app_name'] AS app,
         kv.1 AS category,
         sum(kv.2) AS n,
         uniqExactState(LogAttributes['workflow_run_id']) AS runs_state
  FROM otel_logs.service_logs
  ARRAY JOIN JSONExtractKeysAndValues(
      JSONExtractRaw(LogAttributes['lineage_coverage_summary'], 'category'), 'UInt64') AS kv
  WHERE Timestamp >= now() - INTERVAL 1 DAY
    AND ServiceName LIKE 'atlan-%'
    AND Body = 'Lineage coverage outcome'
  GROUP BY app, category
)
GROUP BY app, category
ORDER BY assets DESC
```

### Replay suppression

`self.logger` suppresses log output during Temporal workflow replay by default, matching the behaviour of Temporal's native `workflow.logger`. This prevents duplicate bare lines (missing `workflow_id`/`run_id`) that would otherwise appear in Grafana when a worker replays history after a sticky-cache eviction.

If you need replay logs — for example when using `temporalio.worker.Replayer` locally to inspect workflow history — re-enable them in two ways:

- **Per-instance** (in-code): `self.logger.log_during_replay = True`
- **Globally** (env flag): `ENABLE_WORKFLOW_REPLAY_LOGS=true`

### Console output is written off the event loop

Console lines (WARNING and below to stdout, ERROR and above to stderr) are formatted on the thread that logs, so trace and correlation ids are captured where they're set. A background thread then writes them. A stalled stdout or stderr, such as a full pipe or a slow log collector, delays console output but can't block the event loop or the activity heartbeats.

- The queue holds up to 10,000 lines. When it's full, the **oldest** line is dropped. Drops are counted, and at most once every 30 seconds a line like `console log queue full: dropped N records (total M)` is written once the stream accepts writes again.
- `logger.error()` / `critical()` called on a thread with no running event loop waits up to 1 second for the queue to drain, which gives the error a chance to reach the console before the call returns. It's a best-effort wait: if stdout or stderr is still stalled after 1 second, the call returns with the line still queued. On the event loop it doesn't wait.
- At interpreter exit the queue gets up to 2 seconds to drain.
- `application_sdk.observability.console_sink.flush_console_logs(timeout_seconds=...)` drains on demand, for example in tests that read `capsys`. `console_log_drop_count()` returns the drop total.

The OTLP and object-store sinks are unaffected.

---

## Memory pressure and OOM diagnostics

OOM kills produce no application-level log — the kernel sends SIGKILL and the
process vanishes silently. The SDK surfaces four log signals so operators have
a clear evidence trail and a short time-to-diagnosis.

### Log surfaces (grep patterns)

| # | When | Level | Where | Grep |
|---|------|-------|-------|------|
| 1 | Worker/combined/handler startup | `INFO` | pod log (first lines) | `"Process memory at start"` |
| 2 | During an active task while RSS ≥ 80 % of limit — on crossing, on each 5-point band climbed, and every 5 min in between | `WARNING` | pod log | `"Memory pressure on task"` |
| 3 | Immediately after pod restart, if `exitCode == 137` | `CRITICAL` | pod log (first lines of new pod) | `"exit code 137 = SIGKILL"` |
| 4 | When Temporal re-dispatches an activity after worker loss | `WARNING` | workflow log | `"re-dispatched after worker eviction"` |

Signal 1 establishes a baseline (RSS at startup, limit, %) so you can see
where memory stood when the pod was last healthy. Signal 2 fires on crossing
80 %, again each time the ratio climbs another 5 points (85 / 90 / 95 %), and
every 5 minutes while it stays within a band. A warned band re-arms once the
ratio falls a full band below it, so a fall and second climb warns again, and
the warning fully re-arms once the ratio drops below 75 %. Each repeat carries the change since the previous line (e.g.
`+0.60 GiB in 40s`), so a fast climb to a kill shows its rate, and the
container's cgroup usage (`container 0.95 GiB`), which also counts child
processes such as the offload pool that the process RSS misses. The throttle is
per process, not per activity: concurrent activities share it. Together these
give pre-kill leading indicators in the killed pod's log. Signal 3 fires in the **replacement** pod's
entrypoint immediately on restart — before any Temporal heartbeat timeout — so
the first thing you see in `kubectl logs` is the exit code, along with the
diagnostic commands to run. Signal 4 names OOM kill (pod exit 137) explicitly
alongside KEDA scale-down, spot preemption, and rolling deploys.

### Where the limit comes from

Signal 2 and signal 1's percentage need the container's memory limit. The SDK
reads the enforced cgroup limit (`/sys/fs/cgroup/memory.max`, or
`memory/memory.limit_in_bytes` on cgroup v1) first. No pod-spec wiring is
needed, and because the heartbeat re-reads it every minute, a VPA resize
(including an in-place one mid-activity) is picked up. Only when the cgroup reports no limit does it fall back
to `K8S_POD_MEMORY_LIMIT`, which can still be injected via the Downward API:

```yaml
env:
  - name: K8S_POD_MEMORY_LIMIT
    valueFrom:
      resourceFieldRef:
        resource: limits.memory
        divisor: "1"          # raw bytes; parse_pod_memory_limit() also accepts Ki/Mi/Gi suffixes
```

When neither supplies a limit the memory-pressure warning is silently disabled
(no false positives in local dev / non-Kubernetes environments).

### Diagnostic runbook (OOM kill)

1. **Check exit code in the new pod** (`kubectl logs <pod>` — look for the exit-137 CRITICAL line at the top, or the process memory at start line showing a high baseline).
2. **Confirm OOM kill** — `kubectl describe pod <pod>` → `lastState.terminated.reason: OOMKilled`.
3. **Check cluster events** — `kubectl get events -n <namespace> --field-selector=reason=OOMKilling`.
4. **Review memory trajectory** — search the killed pod's log for `Memory pressure on task` lines to see how fast RSS climbed before the kill.
5. **Check eviction retries** — search the workflow log for `re-dispatched after worker eviction` to understand how many attempts Temporal made.

---

## Correlation IDs

The `correlation_id` propagates automatically across:

- The handler (set by the incoming request from Heracles)
- All `@task` log entries (bound by the framework)
- Cross-app correlation (propagated via `correlation_id` when one App's output triggers another via Automation Engine DAG)

In Grafana/Loki, filter by `correlation_id` to see the full trace of a multi-phase connector run across all apps.

Access the current correlation ID programmatically:

```python
from application_sdk.observability import get_correlation_context

ctx = get_correlation_context()
cid = ctx.correlation_id if ctx else None  # str (empty when unset) or None when ctx is None
```

---

## Observability Store Sink

By default, logs and metrics are also written to gzip-compressed NDJSON files (`.json.gz`) in the object store under `artifacts/apps/observability/{sdr|non-sdr}/{logs|metrics|sizing}/year=YYYY/month=MM/day=DD/hour=HH/`. Traces are never written to the object store; they leave as spans through the tracer provider (OTLP, plus stdout when the development-only `ATLAN_ENABLE_TRACES_CONSOLE` is on). `sdr` is used when `ENABLE_ATLAN_UPLOAD` is true, `non-sdr` otherwise. Each file name carries the deployment and app names. This enables historical querying even when the live pipelines (OTLP for logs/traces, Prometheus scrape / Pushgateway push for metrics) are unavailable.

Control with:

```bash
ATLAN_ENABLE_OBSERVABILITY_STORE_SINK=true   # default: true
```

Batching:

```bash
ATLAN_LOG_BATCH_SIZE=2000
ATLAN_LOG_FLUSH_INTERVAL_SECONDS=10
```

The SDK never deletes exported files; retention is the bucket owner's job, by design (see [ADR-0012](../adr/0012-observability-consolidation.md#addendum-retention-of-exported-files-belongs-to-the-bucket-not-the-sdk-fnd-4889)). To bound how long they are kept, add a lifecycle rule to the bucket that expires objects under `artifacts/apps/observability/`. The `ATLAN_LOG_*`, `ATLAN_METRICS_*` and `ATLAN_SIZING_*` `RETENTION_DAYS` / `CLEANUP_ENABLED` variables are no longer read; setting one logs a startup warning.

See [Configuration](../configuration.md#logging) for all observability variables.

### The background flush loop

Every periodic flush (logs, metrics, sizing) and the Segment sender run on one daemon thread, `atlan-observability-loop`, with one event loop. It starts on first use, not at import. At interpreter exit it stops everything within one bound, `ATLAN_OBSERVABILITY_SHUTDOWN_TIMEOUT_SECONDS` (default 10): each periodic flush makes its final flush, then the Segment sender sends its last batch, and a batch flush already writing is waited for, not cancelled. A process forked after the loop started gets its own loop, with every sink's periodic flush restarted on it. Past the bound the rest is abandoned and the process exits. This runs before Python closes its thread pools at exit, so the final batch of a short-lived script (a probe, a notebook, a one-shot CLI) is uploaded too.

The console writer stays a separate thread on purpose. It does blocking writes to stdout and stderr, and on the shared loop a stalled pipe would stall every flush.

### Flushing under failure

A full batch is written by a background flush task. At most four run per signal at once; while an object-store outage holds them, new records wait in the buffer and the next flush takes them. Shutdown (`AtlanObservability.flush_all()`) waits for in-flight flushes before writing what is left, so the last records before a worker drains are not lost. A failed periodic flush is logged and retried on the next interval.

`logger.error()` and `logger.critical()` also request a log flush. On an event loop or on a worker thread with no loop (a sync activity, a `run_in_thread` body), the request goes to the background flush loop and the call returns without waiting for the upload; requests made while one is pending or running join it, so a burst of errors costs one or two uploads, not one per line. If the background flush loop is not running, a call on an event loop starts a flush task there instead, at most four at once, as batch flushes do; past that, the lines wait in the buffer for the next flush. A call on the main thread with no event loop running in that thread (a short script) still flushes synchronously, whether or not the background flush loop is running; so does a worker thread once that loop has shut down. To wait until the lines are stored, run `AtlanLoggerAdapter.flush_all()` (for example `asyncio.run(AtlanLoggerAdapter.flush_all())` on a worker thread): it waits for a flush requested this way too, within `ATLAN_OBSERVABILITY_SHUTDOWN_TIMEOUT_SECONDS`.

An unhandled asyncio exception schedules a flush too, but only one at a time and at most one every 5 seconds, so an exception storm against an unreachable OTLP collector does not pile up flushes or `otlp-log-flush` threads. Only one `otlp-log-flush` thread is alive at a time; a flush that finds an earlier one still exporting waits for it within its own timeout instead of starting another.

`flush_otlp_logs(timeout_seconds=...)` and `flush_console_logs(timeout_seconds=...)` both take their bound in seconds (default 5). The older `flush_otlp_logs(timeout_millis=...)`, also its first positional argument, and `flush_console_logs(timeout=...)` still work until 4.0.0 and raise a `DeprecationWarning`; a positional `flush_otlp_logs(5)` therefore still means 5 milliseconds until then, so pass `timeout_seconds` by keyword.

Segment metrics are bounded twice: at most 10,000 events (`max_queue_size`) wait to be handed to the client's worker loop, and at most 10,000 sit in its queue. Past either cap, new events are dropped and counted (`SegmentClient.dropped_count`), with one warning per overflow episode. A negative `max_queue_size` raises `ValueError`. A flush sends the backlog in `ATLAN_SEGMENT_BATCH_SIZE` chunks. After `close()`, further metrics are dropped.

The workflow and activity start/end counts (`workflow_started`, `workflow_completed`, `activity_started`, `activity_ended`) are sent only after the lifecycle event is published, through the event binding or its direct-HTTPS fallback. A failed publish attempt sends no count, so the `publish_event` activity's retries do not inflate them, and an event Atlan never received is not counted. Each count carries the event's `event_id` label, the same `metadata.event_id` the event itself carries, so a consumer can dedupe the rare re-send of an event that was delivered but not acknowledged. A field in the event's `data` becomes a label too, unless its name is one the SDK sets (`tenant_id`, `workflow_id`, `event_id` and the other workflow, activity and application labels): those are dropped, so a payload field cannot change which tenant or run a count is attributed to.

---

## Per-Activity CPU and Memory

`MetricsInterceptor` emits `temporal_activity_cpu_seconds` and `temporal_activity_mem_gib_seconds` for every activity whose start and end could both be sampled; where process sampling is unavailable (Windows), neither is emitted. A worker runs many activities in one process, and the OS cannot say which of them used a given CPU second, so these are **fair shares**: the process is sampled at every activity start and end, and what it consumed between two boundaries is split evenly across the activities in flight.

- They never exceed the process total, so they are safe to add up for cost. When every boundary sample succeeds, the sum equals what the process used while at least one activity ran. A failed sample drops that activity's value while it still counted toward the split, so the sum falls short by its share.
- With one activity at a time the value is exact. Under concurrency, a CPU-heavy activity running beside idle ones is under-charged and the idle ones over-charged: read per-type values as an even split, not a profile.
- For what one activity needs from its container (peak memory, throttling), use [Activity Sizing Telemetry](#activity-sizing-telemetry) below and its `is_attributable` flag.

Earlier SDK versions charged each activity with the whole process's consumption over its own window, which over-counted by the number of concurrent activities. Dashboards built on these series drop by that factor after the upgrade.

---

## Activity Sizing Telemetry

Records what one activity execution actually consumed — peak container memory, CPU time and throttling, input bytes, duration, outcome — so pod sizing can be derived from measurements instead of guesswork. Collection only: nothing in this path reads or changes how an activity is routed.

**Off by default.** A version bump alone changes nothing, and being enabled is not on its own enough — the allow-list must name the activities to measure:

```bash
APPLICATION_SDK_ENABLE_SIZING_TELEMETRY=true          # master switch (default: false)
APPLICATION_SDK_SIZING_TELEMETRY_ACTIVITIES=merge     # comma-separated; "*" for all
APPLICATION_SDK_SIZING_TELEMETRY_POLL_SECONDS=1.0     # memory poll interval (usage and working-set peaks)
```

The allow-list is **fail-closed**: with the switch on and the list empty, nothing is collected and the worker logs a warning at startup saying so. Names match either the bare task name (`merge`) or the qualified form (`my-app:merge`).

Attached as a Temporal `ActivityInboundInterceptor`, so an app is covered without changing any code — but only for the activities it names. Measure the ones whose resource use varies with their data; rows from fixed-cost activities add nothing to the dataset a tier table is fitted from.

### What a row contains

One row per activity execution, emitted two ways: eight OTel histograms under `activity.sizing.*` for dashboards, and a `sizing` prefix in the object store (see [Observability Store Sink](#observability-store-sink)) plus one `activity_sizing_observation` JSON log line for offline fitting.

Five fields decide how a row may be used:

| field | why it matters |
|---|---|
| `peak_delta_bytes` | Peak **above** the memory already resident when the activity started. Fit multipliers on this. `memory.current` is pod-wide and cumulative, and allocators do not return freed pages promptly, so the Nth activity in a pod starts from whatever the (N−1)th left pooled — pooling absolute peaks across pods with different histories fits the slope to that carryover as much as to the workload. |
| `peak_working_set_bytes` | The peak of usage less inactive file cache (`memory.current` minus `inactive_file` from `memory.stat`; on cgroup v1, `total_inactive_file`), which is the kubelet's working set. **Provision and fit tiers on this.** The kernel reclaims that cache before any OOM kill, and the SDK writes every chunk to local disk before upload, so an activity heavy on file I/O can read near its limit in `peak_memory_bytes` while its working set is a few percent of it. `peak_working_set_fraction` is the same as a fraction of the limit. The kernel keeps no working-set high-water mark, so this is always polled (at the poll interval, plus once at entry and once at exit) and can miss a spike shorter than the interval. Files on tmpfs count as `shmem`, not `inactive_file`, so they stay in the working set: without swap they cannot be reclaimed. `None` when `memory.stat` cannot be read. Added in schema version 4. |
| `peak_memory_bytes` | The absolute peak of container usage, **page cache included**. It is the counter the limit is charged against, not what the OOM path acts on: a value near the limit with a small working set is reclaimable cache, not an OOM risk. `peak_delta_bytes` includes cache too, so for a file-heavy activity it grows with bytes written rather than memory held. |
| `is_attributable` | `False` means the peak is pod-wide rather than this activity's, because other activities shared the process (`concurrency_max > 1`). Still useful — for fitting a *pod* envelope, not an activity's. Written out rather than left to be derived, since a consumer that forgets it pools two different quantities. |
| `peak_source` | `watermark` (kernel high-water mark, catches a spike of any duration), `poll` (background sampling, blind to sub-interval spikes), or `unavailable` (no cgroup). A tier fitted to a silent mix of the first two is fitted to an unknown error profile. On cgroup v2 from Linux 6.12, where the worker can write `memory.peak`, every activity gets `watermark`: each resets `memory.peak` through its own file descriptor, a reset no other reader sees, so concurrent activities do not disturb each other. Where it cannot be opened for writing or reset (no write access to the cgroup file, or a reset that does not take), the activity is treated as on a kernel before 6.12. On cgroup v1 only an activity running alone gets it, because resetting the counter resets it for everyone. On cgroup v2 before 6.12 the peak cannot be reset, so only an activity that runs alone and starts with no higher earlier peak in the pod gets `watermark`; the rest get `poll`. |

`input_bytes` is the driver variable: peak memory alone says a tier is wrong, but not what to key it on. The SDK's own file readers report it automatically; an app fetching data another way calls `report_input_bytes()` directly:

```python
from application_sdk.observability.sizing_inputs import report_input_bytes

report_input_bytes(len(payload))
```

Every reader returns `None` rather than a guessed `0` — a missing reading has to stay distinguishable from a real zero, or sizing picks the smallest tier. Sizing the input happens after the activity returns, still inside its attempt, so it is bounded. It gets at most 10 seconds and never more than the attempt has left before its `start_to_close` or `schedule_to_close` deadline (less a 1-second margin), or half its heartbeat timeout. Past that, the row is recorded with input size unknown. The walk runs on its own single thread, so a walk stuck on an unresponsive filesystem cannot take threads from other offloaded work. While a walk is still running, later rows skip it and record input size unknown.

With no reported reads, input size comes from walking the activity's materialised `FileReference`s (`input_basis` `file_reference`). The walk stats at most 10,000 files per activity, across all its references. A walk that stops at that cap records `input_truncated=True`: `input_bytes` is then a lower bound, and `delta_per_input_byte` and `peak_per_input_byte` are inflated, so leave those rows out of a fit. `input_truncated` is `False` for a complete count and `None` when input size is unknown. Added in schema version 5.

**Telemetry never changes an activity's outcome.** The row is recorded after the activity has finished, and an error there, or a cancel arriving then (for example a worker shutdown past its graceful timeout), drops the row with a WARNING. The activity's result or original error is what Temporal sees, so a completed activity is never retried because of its own measurement.

Nothing is emitted at all unless a cgroup reading was obtained, so on a host without one (local macOS/Windows, or a pod with no memory controller) no rows are produced.

### Batching and shutdown

Rows are buffered and flushed on a timer as well as on batch size, because these workers commonly handle a handful of activities and then scale to zero — a size-only trigger would leave a pod's whole buffer unflushed. **Worker shutdown flushes the last batch**, which on a low-rate workload is otherwise most of the data.

```bash
ATLAN_SIZING_BATCH_SIZE=500
ATLAN_SIZING_FLUSH_INTERVAL_SECONDS=60
```

This signal writes to the object store even when `ATLAN_ENABLE_OBSERVABILITY_STORE_SINK` is off. That switch covers logs, metrics and traces together, and an app disabling it to stop shipping those would otherwise silently lose a dataset it explicitly opted into — with an empty prefix as the only symptom. Collection is already gated twice, by the switch and the allow-list, so nothing is written unless an operator asked for it by name.

### Cost

About four file reads per activity plus two per poll tick, and no RPC — all local `/sys/fs/cgroup` reads. Telemetry never fails the activity it measures: every failure path costs the observation, not the activity's real outcome, and a failed shutdown flush does not block shutdown.

---

## Forwarding daprd Sidecar Logs

The `daprd` sidecar's own logs go straight to the container's stdout/stderr and don't enter the SDK observability pipeline on their own.

- **On atlan-infra** (`ENABLE_ATLAN_UPLOAD=false`) this is fine: a node-level filelog collector scrapes every container's stdout — daprd included — and ships it to the central log backend.
- **In SDR mode** (`ENABLE_ATLAN_UPLOAD=true`, i.e. customer infra) there is **no** such node-level collector, so daprd's logs would be invisible to Atlan — only present in the customer's own pod logs.

So in SDR mode the SDK **automatically** forwards daprd's logs through its own pipeline (the same path as the app's logs, so they land in the lakehouse `app_logs` table with `app_name` / `is_sdr` populated), while still echoing them to the container's own logs. No configuration is required — it is gated on `ENABLE_ATLAN_UPLOAD`. Under the hood the container entrypoint runs daprd under `application_sdk.observability.dapr_log_forwarder`, which streams each daprd log line into a `dapr.runtime` logger and forwards `SIGTERM` so graceful shutdown is unaffected.

> **Note (`kubectl logs` format in SDR mode):** In SDR mode daprd's stdout/stderr is piped into the forwarder, so `kubectl logs` shows the SDK's re-emitted format (with level, `app_name`, timestamp) rather than daprd's raw `--log-as-json` lines. The content is the same; only the format differs.

daprd is chatty, so control the volume at the source with its log level:

```bash
DAPR_LOG_LEVEL=info   # the base image default; raise to warn or error to drop the rest
```

`DAPR_LOG_LEVEL` is a minimum-severity floor — `warn` captures both warnings **and** errors. It's the recommended knob for controlling daprd log volume reaching the lakehouse. The base image sets it to `info` (`ENV DAPR_LOG_LEVEL=info` in the SDK Dockerfile); the entrypoint's own `warn` fallback only applies when the variable has been unset.

Setting it **below** the app's `LOG_LEVEL` also works, and is how to see why a Dapr API call failed — the Dapr HTTP API logs the reason for a failed output-binding invoke (upstream status code, dial/TLS error) only at `debug`. The forwarder runs as its own process and gates itself at the more verbose of `LOG_LEVEL` and `DAPR_LOG_LEVEL`, so a daprd `debug` line arrives as a real `DEBUG` record in the container log, in OTel `severity_number`, and in the lakehouse `level` column. The app process is a sibling and keeps its own `LOG_LEVEL`:

```bash
DAPR_LOG_LEVEL=debug  # daprd debug lines reach kubectl logs and the lakehouse at DEBUG
```

"More verbose wins" applies to `ATLAN_LOG_LEVEL` too: if you have quietened the app with `ATLAN_LOG_LEVEL=ERROR` and left `DAPR_LOG_LEVEL=debug`, the forwarder process still gates itself at `DEBUG` for daprd's lines. The override is scoped to that one process — the app process is a sibling and stays at `ERROR`.
