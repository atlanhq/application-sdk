# ADR-0025: A Log Record's `app_name` Is the Run's Read Identity

> **Status: Superseded by [ADR-0026](0026-app-names-derive-from-the-marketplace-name.md).**
>
> ADR-0026 writes down every name an app has, derived from its marketplace name. It
> keeps rule 1 below (the framework stamps `app_name`, and no caller can override it)
> and the tests in Enforcement. It drops rule 3 (another app's name under its own
> key): every record now carries the framework-stamped `app`, so a caller never names
> an app. Rule 4 is no longer needed for the same reason. The content below is kept
> for its context.

## Status
**Superseded** by [ADR-0026](0026-app-names-derive-from-the-marketplace-name.md).
Originally accepted to write down a rule set by application-sdk #2951 (CNCT-129),
which #5266 (FND-5241) broke and FND-6315 restored. See also the `app_name` note in
[Monitoring](../concepts/monitoring.md).

## Context

Every SDK log record carries `app_name`. Inside a run, the log interceptor resolves it
from the workflow's own input, where the contract toolkit stamps each DAG node's
`app_name`. For a single-entry-point app this is the app's name (`mysql`). For a
bundle it is the entry-point's name (`powerbi-crawler`, `powerbi-miner`), not the
registered app's (`power-bi-app`). Outside a run it falls back to
`ATLAN_APPLICATION_NAME`.

**That value is how a run's logs are read back.** The run page in the Workflow
Center finds a step's logs by the DAG node's `app_name`. A record written under any
other value doesn't appear on that run's page, even though it reached the log store.
Conformance rules K013 and L002 already describe this failure from the write side:
"No error logs available" for a step that logged everything.

### Why `app_name` is the step's name: a fix, not a workaround

This was decided once already, in application-sdk #2951 (CNCT-129, July 2026).

- **The problem.** Logs for crawler+miner and other bundle apps were missing from the
  tenant UI. The SDK stamped every log's `app_name` from the process-wide
  `ATLAN_APPLICATION_NAME` (`powerbi`). The UI asks for a step's logs by the step's
  own name from the manifest (`powerbi-crawler`). Nothing linked the two names, so
  the panel showed nothing.
- **The read path, traced end to end in that PR.** The log's `app_name` becomes an
  OTLP attribute. The lakehouse ingest maps it to an `app_name` column. Heracles
  filters that column **by equality** with the step's name. `app_name` is the
  load-bearing key; `source` and the rest aren't used for this.
- **Why the step's name, not one app-wide name.** The UI filters per step on
  purpose: a crawler's run and a miner's run are separate steps, and each step's
  log panel should show only that step. A single app-wide name can't support that,
  and the apps were already split by step in the manifest (each DAG node has its own
  `app_name`). So the SDK adopted the manifest's per-step value instead of inventing
  a second identity.
- **The mechanism.** The contract toolkit stamps each DAG node's `app_name` into that
  node's workflow input. The log interceptor reads it from there and the logger
  stamps it on every record. `app_name` became a framework-owned key: a tenant-facing
  form field of that name is a generation error. Conformance K013 (#3056) later
  flagged manifests whose node `app_name` disagrees with the app that runs the node.
- **Deliberately left connector-level.** Metric labels and the OTel Resource
  `app.name`. Splitting those per step would break existing dashboards' series, and
  #2951 pinned that with a scope test.

So the overwrite in the logger was never a quirk to remove. It is the write half of
the contract the run page reads by.

Some SDK log calls pass an `app_name` of their own, and the value they pass is the
**registered** app name:

- the preflight gate's outcome row ("Preflight gate outcome") and posture row
  ("Preflight gate posture"), and the interactive "Preflight check outcome" row;
- about 13 App lifecycle lines in `application_sdk/app/base.py`, among them
  `App failed` (ERROR) and `App blocked by preflight gate`.

Until 2026-12-01, `AtlanLoggerAdapter.process` replaced that value with the context's
`app_name`, so the passed value never reached the store. An audit (FND-5241) read the
replacement as a defect, because connector-pulse wanted the registered name on the
gate row. PR #5266 let a non-empty caller value win.

**What broke.** For a bundle app, a blocked run's only ERROR record, the gate's outcome
row, was stored under `power-bi-app` instead of `powerbi-crawler`. The run page showed
"No error logs available" at its default Error filter. The reason appeared only under
All levels, carried by the WARN lifecycle lines, which pass no `app_name` and so kept
the step's name. This was confirmed in the log store for a production run. The
ERROR-level `App failed` line, which passes `app_name` the same way, very likely
dropped off the run page too.

The overwrite was doing the job #2951 set up, but the reason lived only in that PR's
description. No test checked that a caller couldn't override it, and the comment next
to it didn't say why it existed.

## Decision

1. **The SDK logger always stamps `app_name` with the context's value.** Inside a run
   that is the DAG node's `app_name`; outside a run, `ATLAN_APPLICATION_NAME`. A log
   call through the SDK logger (`get_logger`, `self.logger`, `workflow.logger`) can't
   override it: not with an `app_name=` keyword, not inside `extra=` (which is
   flattened before the stamp), and not with `bind()`. Records from plain
   `logging.getLogger` go through the stdlib bridge, which is out of scope (below).
2. **`app_name` means one thing: who the record is filed under.** It isn't a
   free-form "which app is this about" field.
3. **A record that needs to name a different app carries that name under its own key**
   (for example, a key such as `preflight_app_name`), never under `app_name`. Add the
   key to the logger's export allowlist, or OTLP drops it.
4. **Consumers that need the registered app derive it from what the SDK already
   names after it**, not from `app_name`:
    - The activity type `{app}:{task}`, for example `power-bi-app:preflight`.
    - The workflow type `{app}:{entrypoint}`, for example `power-bi-app:extract`.

   connector-pulse's gate pages do this as of FND-6315.

### What stays out of scope

- **The stdlib bridge.** `InterceptHandler` (third-party and `logging.getLogger`
  records) still lets an `extra={"app_name": ...}` win, as it did before #5266. SDK
  and app code use the adapter (L002), so no known caller goes through it with an
  `app_name`. Change it only with its own decision.
- **The posture row.** It's emitted at worker boot, outside any run. Its `app_name` is
  `ATLAN_APPLICATION_NAME`, so a worker that registers several apps writes the same
  name on every one of its posture rows. A consumer can't recover the per-app name from
  that row, because it carries no activity or workflow type. If a consumer needs it,
  the answer is point 3 (a separate key), not `app_name`.

## Enforcement

The rule is pinned by tests that go through the real log sink, not a mocked logger.
A mocked logger is what let #5266 pass:

- `tests/unit/observability/test_logger_adaptor_app_name.py`:
    - `test_process_stamps_the_context_app_name_over_a_callers`: a caller's `app_name`,
      empty or not, never replaces the context's.
    - `test_a_records_app_name_at_the_sink_is_the_runs_not_the_callers`: at ERROR, for
      a keyword and for `extra=`.
- `tests/unit/execution/test_preflight_gate_activity_outcome.py`:
    - `test_blocked_row_is_filed_under_the_runs_app_name`: a blocked run's ERROR
      outcome row carries the run's `app_name`.
- `tests/unit/app/test_context.py`:
    - `test_a_callers_app_name_never_replaces_the_entrypoint_name`: `self.logger`
      in a task, for a keyword, `extra=` and `bind()`.

Each of these fails with #5266's adapter and passes with this decision. Before changing how
`app_name` is stamped, read this ADR and update those tests. Don't mark them
`xfail`.

## Alternatives considered

- **Let a caller's `app_name` win (#5266).** Rejected. A record under a name the run
  page doesn't read disappears from the run. The records most likely to pass their own
  name (gate outcomes, `App failed`) are the ones a user most needs to see.
- **Revert only the gate rows' own `app_name=` arguments, keep caller-wins.**
  Rejected. It leaves the trap for the next caller, and the App lifecycle lines would
  still drift. A rule held by the logger can't be forgotten at one call site.
- **Have the run page read by the registered name too.** Rejected for now. It would
  pull a bundle's other entry-points' logs into each step's view, and the run page is
  outside this repo.

## Consequences

**Positive:**
- Every record a run emits through the SDK logger shows on that run's page at its
  true level, including blocked-run reasons at the default Error filter. (A
  `logging.getLogger` record that sets its own `app_name` in `extra=` still keeps it;
  see the stdlib bridge above.)
- For SDK-logger records, `app_name` has one meaning across the log store, so a filter
  on it returns exactly one step's records.

**Negative:**
- A record can't use `app_name` to point at another app. Consumers that want the
  registered app must derive it (point 4) or use a dedicated key (point 3).
- The posture row keeps the boot-time env name. Per-app posture for multi-app workers
  needs a dedicated key if anyone needs it.

## References

- [Monitoring](../concepts/monitoring.md): the `app_name` note (per-entry-point,
  CNCT-93).
- [ADR-0012](0012-observability-consolidation.md): the observability pipeline.
- Conformance K013 (`ManifestNodeAppNameMisattributed`) and L002: the write-side
  causes of "No error logs available".
- application-sdk #2951 (CNCT-129): why `app_name` is the step's name, and the
  read path traced end to end.
- application-sdk #3056: conformance K013.
- application-sdk #5266 (FND-5241): the change this ADR reverses. FND-6315: the
  regression and its fix.
