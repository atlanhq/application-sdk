# App Contract Toolkit — Reference Documentation

One `app.pkl` contract generates every artifact for an Atlan native app: `atlan.yaml`, `app.yaml`, workflow config, credential config, AE manifest, and typed Python input model. The v0.10.0 canonical template is `App.pkl` — one `amends` line, one `pkl eval`, everything emitted at the repo root.

## Architecture

```
contract/app.pkl (developer writes)
    │
    ├─▶ atlan.yaml                        — Marketplace manifest (repo root)
    ├─▶ app.yaml                          — SDR CI shim (repo root)
    ├─▶ app/generated/{name}.json         — Workflow config (setup form)
    ├─▶ app/generated/atlan-connectors-{name}.json  — Credential config
    ├─▶ app/generated/manifest.json       — AE DAG
    └─▶ app/generated/_input.py           — Python AppInputContract
```

**Generated Python is ruff-stable.** Every generated `.py` file
(`_input.py`, `_e2e_base.py`, `_e2e_credential.py`, `_e2e_substitutions.py`
and their per-entrypoint copies in a bundle) is passed through
`src/PyFormat.pkl` before it is written. That module lays the file out exactly
as ruff does with its default settings:

- **Imports** are sorted the way ruff's isort rules (`I001`) sort them:
  `__future__`, standard library, then third-party sections; `import x` before
  `from x import ...`; modules in order; names ordered constants, then classes,
  then the rest; one module imported once. `application_sdk` is third-party, as
  it is in an app repo, so it shares a block with `pydantic` and `orjson`.
- **Lines over 88 columns** are wrapped in ruff's order of preference. First,
  split the value's own brackets, with the arguments on one indented line if
  they fit, else one per line with a trailing comma. Next, wrap the value in
  parentheses. Next, split the annotation (`Literal[...]`, `Annotated[...]`,
  or `X | None` in parentheses). Last, split both. Width is measured as ruff
  measures it: East Asian wide characters count as two columns.
- **Strings** use double quotes, unless a string holds more `"` than `'`; then
  it is single-quoted (`'say "hi"'`), as ruff writes it.
- **Docstrings:** a nested object's class docstring is laid out as ruff lays
  out docstrings (first line trimmed, continuation lines indented to the class
  body). Field docstrings are written as given, including multi-line ones,
  because ruff does not treat them as docstrings.

What changes: nothing in what the files declare, only their layout. Running
`ruff check --fix` and `ruff format` on them changes nothing. What does not
change: an app with a non-default ruff config (another `line-length`, isort
`known-*` sections) may still see ruff rewrite them; the toolkit renders for
the defaults. `scripts/check-ruff-stable.py` checks every example against the
SDK's locked ruff.

**Consumption flow:**
```
pkl eval --project-dir contract -m . contract/app.pkl
    → SDK serves at /workflows/v1/configmap/{id}
    → SDK wraps in K8s ConfigMap format
    → Frontend JSON.parse(data.data.config)
    → Renders setup wizard with steps/properties/anyOf
    → User submits → Heracles substitutes {{params}} in manifest
    → AE orchestrates DAG
```

---

## Package Setup

### PklProject

Always use the latest release. Check for the latest version:
```bash
gh release list --repo atlanhq/application-sdk --limit 50 --json tagName --jq '[.[] | select(.tagName | startswith("contract-toolkit-v"))][0].tagName | sub("^contract-toolkit-v"; "")'
```

```pkl
amends "pkl:Project"

dependencies {
  ["app-contract-toolkit"] {
    uri = "package://atlanhq.github.io/application-sdk/contracts/app-contract-toolkit@<LATEST_VERSION>"
  }
}
```

Resolve after creating or updating the version:
```bash
pkl project resolve contract
```

To bump an existing project to the latest toolkit version, update the version in `PklProject`, then re-resolve:
```bash
# Update version in PklProject, then:
pkl project resolve contract
pkl eval --project-dir contract -m . contract/app.pkl
```

### app.pkl — single amend line (v0.10.0+)

```pkl
amends "@app-contract-toolkit/App.pkl"
import "@app-contract-toolkit/Connectors.pkl"
```

`Connectors.pkl` must be imported explicitly by consuming contracts. All other domain classes and widget types are available directly (no extra `import` lines needed).

### Generate (run from the **app repo root**)

```bash
pkl eval --project-dir contract -m . contract/app.pkl
```

`--project-dir contract` is required from the repo root: pkl looks for `PklProject` in the current directory, so without it the `@app-contract-toolkit` amend fails with "no project found".

Output files carry full paths relative to the repo root (`atlan.yaml`, `app.yaml`, `app/generated/…`) so a single invocation lays everything down in the right place.

---

## App.pkl — Canonical Template (v0.10.0+)

The single entry point for all native app contracts.

### App Metadata

| Property | Type | Default | Description |
|---|---|---|---|
| `name` | String | required | App slug (e.g. `"snowflake"`). Drives configmap names, task queues, file names. |
| `displayName` | String | `name.capitalize()` | UI display name. |
| `connector` | Connectors.Type? | null | Connector from the registry. Required when `hasCredentialConfig = true`. |
| `icon` | String | required | Icon URL. |
| `docsUrl` | String | `""` | Documentation link. Emitted as top-level `docs_url` in `atlan.yaml` (omitted when empty). |
| `logo` | String | `icon` | Logo URL. |
| `helpdeskLink` | String | `""` | Helpdesk link for credential form. |
| `type` | String | `"connector"` | Marketplace type, emitted as top-level `type`. `"system"` switches on system-app mode; see [System Apps](#system-apps). |
| `visibility` | String | `"public"` | Marketplace visibility. |
| `argoPackageNames` | Listing\<String\> | `[]` | Argo WorkflowTemplate package names — the single knob for Argo package naming. Rendered into `atlan.yaml` as `argo_package_names` (between `visibility` and `build_tag`) when non-empty, consumed by the marketplace; the e2e harness's `argo_package_name` is taken from the first entry (falls back to `@atlan/{name}` when empty). |
| `buildTag` | String | `"v1"` | Emitted as `build_tag`. |
| `selfDeployedRuntime` | Boolean | `true` | Emitted as `self_deployed_runtime`. |
| `shortDescription` | String | `""` | One-line marketplace card description. Emitted as top-level `short_description` (omitted when empty). |
| `longDescription` | String | `""` | Long-form marketplace detail-page description (markdown). Emitted as top-level `long_description` (omitted when empty); multi-line strings render as YAML literal blocks. |
| `tags` | Listing\<String\> | `[]` | Marketplace search tags. Emitted as top-level `tags` (omitted when empty). Build & Publish syncs them to the marketplace after each publish, which serves them as the app's keywords on every card; marketplace search matches on them. Tags are app-level: there is no per-entrypoint override. |
| `categories` | Listing\<String\> | `[]` | Single-entrypoint apps only: the tile's marketplace categories (e.g. `"database"`, `"miner"`), rendered as the implicit entrypoint's `categories`. Distinct from `tags`, which describe the app row. A multi-entrypoint app sets `Entrypoint.categories`; setting the app-level one there fails at `pkl eval`. |

### Workflow & Manifest

| Property | Type | Default | Description |
|---|---|---|---|
| `workflowType` | String? | null | Workflow type emitted verbatim into `manifest.json` as `workflow_type`. When unset (the default), the toolkit kebab-cases `name` to derive the value. Set explicitly only when the runtime keys on a string that must not be transformed (e.g. `"NetSuiteMetadataExtractionWorkflow"` or `"teradata-app:crawler"`). |
| `taskQueuePrefix` | String | `"atlan-{name}"` | Task queue prefix. Override for multi-entrypoint apps sharing a deployment. |

### Schedules (background jobs)

For **cron-scheduled background jobs**, declare `schedules` on the entrypoint's
contract. When non-empty, the toolkit renders a `triggers.schedules` block into the
generated `manifest.json` (Automation Engine `ScheduleTrigger` shape). A reconciler
(Local Marketplace) reads it from the served `/manifest` and creates the AE workflow
+ native Temporal schedule(s) — **the app never calls AE directly**. Default is empty
(no `triggers` key emitted), so existing apps are unaffected. Only background/cron
entrypoints set this; UI/event-triggered workflows leave it empty.

| Property | Type | Default | Description |
|---|---|---|---|
| `schedules` | `Listing<ScheduleSpec>` | `new Listing {}` | Cron schedules for this entrypoint. Rendered into `manifest.json` `triggers.schedules` when non-empty. `name`s must be **unique within the entrypoint** (enforced at eval time — duplicates would collapse to one AE trigger). |

**`ScheduleSpec`:**

| Field | Type | Default | Description |
|---|---|---|---|
| `name` | String | — | Stable reconcile identity key → AE `trigger_id`. Never rename/reuse (a rename is a delete + recreate downstream); must be unique within the entrypoint. |
| `cronExpression` | String | — | Standard 5-field cron, e.g. `"0 0 * * *"`. |
| `timezone` | String (IANA, format-validated) | `"UTC"` | e.g. `"America/New_York"`. Validated for format at eval time. |
| `status` | `"ACTIVE"\|"PAUSED"` | `"ACTIVE"` | Closed set. Ship a disabled job as `"PAUSED"` (don't omit it) — a free-string typo would otherwise silently pause a schedule downstream. |

```pkl
schedules {
  new ScheduleSpec {
    name = "daily-midnight"
    cronExpression = "0 0 * * *"          // timezone defaults to UTC, status to ACTIVE
  }
  new ScheduleSpec {
    name = "six-hourly-disabled"
    cronExpression = "0 */6 * * *"
    status = "PAUSED"
  }
}
```
→ generated `manifest.json`:
```jsonc
"triggers": {
  "schedules": [
    { "name": "daily-midnight",       "cron_expression": "0 0 * * *",   "timezone": "UTC", "status": "ACTIVE" },
    { "name": "six-hourly-disabled",  "cron_expression": "0 */6 * * *", "timezone": "UTC", "status": "PAUSED" }
  ]
}
```

**Placement:** `schedules` is a single-entrypoint manifest-shaping property, exactly
like `pipeline` / `uiConfig` / `extraNodes` — for a single-entrypoint app it feeds
that app's manifest. For a **multi-entrypoint** app, declare `schedules` on each
[entrypoint's `contract`](#multi-entrypoint-bundle) (per-entrypoint), since each
entrypoint renders its own manifest.

See [`examples/scheduled/`](../examples/scheduled/) for a full worked example.

### Trigger-only contracts (no setup form)

A contract that declares `schedules` or `events` and **no `uiConfig`** is a
trigger-only job, for example an event-triggered reverse sync or a nightly
roll-up that takes no form input. It renders `app/generated/manifest.json`,
because the triggers live there, and its extract node's args are
`{"app_name": name}`: the log identity the SDK reads per entrypoint
(`interceptors/log.py` takes it from `args.app_name`).

```pkl
hasCredentialConfig = false
pipeline { publish = null }
events {
  new EventTriggerSpec {
    name = "glossary-changes"
    source = new EventSource { name = "atlan-kafka"; topic = "example.glossary.changes" }
  }
}
// no uiConfig: no placeholder field is needed for the manifest to render
```

**What it renders:** `manifest.json` (triggers, the extract node with its usual
`activity_name`, display name, `app_name`, `workflow_type`, `task_queue` and
`error_handling`, and any other declared node), `_input.py` (an input class
with no form fields, so conformance K004 is satisfied), `__init__.py`, the e2e
base and `atlan.yaml`.

**What it does not render:** a workflow config or credential config (there is
no form), `credential`, the SDR routing pair (`agent_json`,
`extraction_method`) or any `{{placeholder}}` in the extract args. A streaming
trigger still gets `batch` / `batch_key`, which the streaming run reads.
`inputs` (a system sub-contract's caller args) are not added to the args.

**What does not change:** a contract with a `uiConfig` renders exactly as
before, and a contract with neither a `uiConfig` nor triggers still renders no
manifest. In a system bundle, a trigger-only entrypoint keeps its kebab-case
directory (the SDK and Local Marketplace read its manifest under the wire name),
unlike a UI-less entrypoint with no triggers.

Before this, such a job needed a hidden placeholder field (and a `uiConfig`)
only so the manifest rendered, which also put `credential`, the routing pair and
`{{placeholder}}` in its args. Contracts that do that keep working; dropping the
placeholder and the `uiConfig` moves them to this shape.

See [`examples/trigger-only/`](../examples/trigger-only/).

### Streaming Dispatch on Event Triggers

By default an event trigger fires a **fresh top-level workflow run** per ingest batch,
and that run reads its events back out of the workflow's Iceberg events table. For a
genuinely continuous, high-volume, seconds-level-latency workload that round trip is
the cost — so AE offers a second dispatch shell: one short run per Kafka micro-batch,
handed its events directly, with no Iceberg write on the path at all.

Opt in per trigger via `EventTriggerConfig`:

**`EventTriggerConfig`:**

`EventTriggerConfig` separates two categories. **Contract** — what this app consumes
and what it asserts about delivery (`maxRetries`, `ackPaths`) — survives any change to
how AE dispatches. **Dispatch mechanics** — which AE execution shell to use — lives
under `streaming` and is meaningless outside AE's current implementation.

| Field | Type | Default | Meaning |
|---|---|---|---|
| `maxRetries` | `Int` (≥ 0) | `3` | Redelivery bound for the batch path. **Inert under `streaming.enabled`, and suppressed from the rendered manifest** — the streaming path reads neither it nor `ack_paths`; a run's retries are Temporal's, set by AE. |
| `ackPaths` | `Listing<String>` | `new Listing {}` | JSONPaths to the ack parquet. Empty renders AE's fire-and-forget `[""]`, never `[]` — and `[""]` is still rendered under streaming, because AE rejects a workflow whose event trigger has no `ack_paths` at all. **Declaring a real path alongside `streaming.enabled` is refused at eval time** — see Caveats. |
| `minIntervalSeconds` | `Int` (≥ 30)? | `null` | Rate-limit floor for the batch path: AE fires the workflow at most once every N seconds. Rendered as `trigger_config.min_interval_seconds` after `ack_paths`; `null` omits the key and AE applies its own default (600). Lower it, to AE's floor of 30, for near-real-time push-fire (AE suggests raising `maxRetries` to match). Below 30 is refused (AE rejects it). **Declaring it alongside `streaming.enabled` is refused at eval time** — the streaming path dispatches before AE's rate-limit check. |
| `streaming.enabled` | `Boolean` | `false` | Route this trigger to the streaming shell instead of a per-batch top-level run. |

`enabled` is the whole surface. There is deliberately **no size or timing knob**: AE
bounds a micro-batch by BYTES, not by a count the contract picks, and the unit of work
is one Dapr bulk delivery split to fit the object it writes. A per-trigger count would
not survive that split, and would describe a queue this shell does not have.

The entrypoint also needs **`streamingWorkflowType`** — the workflow type the
DAG dispatches when any of its triggers stream:

| Field | Type | Default | Meaning |
|---|---|---|---|
| `streamingWorkflowType` | `String?` | `null` | Workflow type dispatched under streaming. **Required** when any trigger sets `streaming.enabled`. |

Streaming is a different execution, not a faster one: the batch shell's workflow reads
the entrypoint's Iceberg events table, while the streaming shell hands the run its
events directly and never writes that table. Those are two different workflow types in
the app, so one `workflowType` cannot
serve both.

#### Your streaming workflow must handle both delivery forms

When streaming is on, the extract node renders the streaming type and gains **two**
args:

| Arg | Value | When |
|---|---|---|
| `args.batch` | `$.event.batch` | the events inline (a list of `{id, topic, data}`) when the serialised micro-batch fits AE's inline cap — otherwise `null` |
| `args.batch_key` | `$.event.batch_key` | **always** — the object-store key the batch can be read from |

Read the key whenever `batch` is null. A workflow that only ever reads `batch` works
perfectly in testing and then applies **nothing, silently**, the first time a batch
goes over the cap — and because AE acks Kafka once the run starts, those events are
gone. Both args are rendered together for exactly this reason; there is no contract
shape that yields one without the other.

**In an SDK app, only `batch_key` reaches your code.** The generated
`AppInputContract` (`app/generated/_input.py`) declares `batch_key: str` while
streaming is on, and does **not** declare `batch`. The SDK's `Input` drops undeclared
keys, so the inline `batch` never arrives; the SDK logs it as an unknown key once per
run. Read the events from `batch_key` every time.

`batch` is left out on purpose. Its envelope (`{id, topic, data}`, with an arbitrary
`data` payload) has no typed contract yet, and an untyped `list[dict[str, Any]]`
fails the SDK's payload-safety check (`AAF-CTR-002`) even with `MaxItems`, because
the inner dict is unbounded too. Declaring it would mean opting the whole input class
out of that check. For `batch` to reach an SDK app, the envelope first needs a real
typed definition.

**Both directions are refused at eval time**, because both leave a contract saying one
thing while the node renders the other:

| Declared | Refused because |
|---|---|
| triggers stream, no `streamingWorkflowType` | the node dispatches the **batch** workflow, which starts with no events in its arguments |
| `streamingWorkflowType` set, nothing streams | the node renders the batch type and the declared streaming type is dropped |

The first was observed end to end on a tenant before the refusal existed: AE dispatched
the run, the batch workflow started with nothing to apply, and nothing reported an
error — streaming was on in name only. The second is its mirror and fails just as
quietly, which is why a declared-but-inert value is refused here the same way it is
for `ackPaths`.

Streaming is declared **per entrypoint**, like `schedules` and `artifactSchemas`. A
trigger binds to an entrypoint by containment — `events` lives in that entrypoint's
`contract` — so for a **multi-entrypoint** app, declare `events` and
`streamingWorkflowType` on each [entrypoint's `contract`](#multi-entrypoint-bundle),
since each entrypoint renders its own manifest. Declaring either on a bundle root is
refused at eval time: the root renders no manifest, so both would be dropped silently.

An app may therefore have as many streaming entrypoints as it likes, each with its own
topics and its own workflow type. One entrypoint has exactly one
`streamingWorkflowType`, because the extract node it names is per-entrypoint.

### A streaming entrypoint holds streaming triggers and nothing else

An entrypoint renders **one** extract node, and every trigger on it — each schedule,
each event trigger — starts that same node. Its `workflow_type` is therefore a
property of the entrypoint, not of the trigger that fired, and it has only two
possible shapes: the batch type, which reads the Iceberg events table, or the
streaming type, which reads `args.batch`. They are mutually exclusive.

So a streaming entrypoint may not also carry a schedule or a non-streaming event
trigger. Both are refused at eval time, because both fail silently otherwise:

| On a streaming entrypoint | What happens without the refusal |
|---|---|
| a non-streaming event trigger | starts the streaming workflow with `args.batch` resolving to nothing; applies nothing |
| a schedule | same, and a scheduled run carries no events at all |

Put the streaming triggers on their own entrypoint — `examples/streaming` is that
shape, and `examples/scheduled` is the batch-plus-schedules shape.

```pkl
// Required whenever any trigger below streams.
streamingWorkflowType = "example-app:cdc-stream"

events {
  // Streaming: one short run per Kafka micro-batch.
  new EventTriggerSpec {
    name = "cdc-user-realtime"
    source = new EventSource { name = "atlan-kafka"; topic = "example.cdc.user_realtime" }
    triggerConfig = new EventTriggerConfig {
      streaming { enabled = true }
    }
  }
  // A second topic on the same shell — same declaration, no knobs to tune.
  new EventTriggerSpec {
    name = "cdc-audit"
    source = new EventSource { name = "atlan-kafka"; topic = "example.cdc.audit" }
    triggerConfig = new EventTriggerConfig {
      streaming { enabled = true }
    }
  }
}
```

Renders into each trigger's `trigger_config`:

```json
{
  "ack_paths": [""],
  "streaming_enabled": true
}
```

Note the absence of `max_retries`: it is inert on this path, so it is not rendered
rather than shipped as a key AE will not act on. AE defaults it to `3` when absent.

**Writing the DAG.** A streaming DAG does not read the Iceberg events table — it reads
its events inline from the `$.event.*` jsonpath namespace:

| Path | Shape |
|---|---|
| `$.event.batch_key` | **Always set.** The object-store key holding the batch as a list of `{id, topic, data}` envelopes. Read it whenever `batch` is null. |
| `$.event.batch` | The same list inline when the batch fits AE's inline cap — **`null` when it does not**. |
| `$.event.event_count` | Always set: how many events the batch holds. |
| `$.event.topic` | Always set: the Kafka topic the batch came from. Not derivable from the payload — a Debezium record carries `__op` and `__source_ts_ms`, nothing naming its table. |

These four are the whole namespace. AE builds the event context in one place
(`automation_engine/workflows/streaming_batch.py`) and sends nothing else, so a DAG
reading any other `$.event.*` path fails its node with `did not match any value`.

**Caveats.**

- The streaming keys are emitted **only** when `streaming.enabled` is true, so a trigger
  that does not opt in renders byte-identically to before this feature existed.
- **`ackPaths` together with `streaming.enabled` is refused at eval time.** Declaring an
  ack path is an explicit at-least-once durability assertion, and the streaming path
  writes no acks and has no watchdog backstop — so the contract would read as "acked once
  the DAG produced its output" and behave as fire-and-forget. That costs events, not
  latency, so it is refused rather than silently voided. Drop `ackPaths`, or drop
  `streaming`.
- **`minIntervalSeconds` together with `streaming.enabled` is refused at eval time.**
  It bounds how often AE starts a fresh top-level run, and a streaming trigger is
  routed before that check, so the value would render and be ignored.
- **Handle `batch = null`.** Over AE's inline cap only the key is sent. A workflow that
  reads `batch` alone applies nothing and reports success, and Kafka is already acked
  by then — see *Your streaming workflow must handle both delivery forms* above. An
  SDK app's generated input model carries only `batch_key`, so it reads the key every
  time.
- There is no watchdog backstop on this path. A run that exhausts its Temporal retries
  is not recovered: its events were acked to Kafka when the run started.
- The streaming DAG receives its events at `args.batch` (`$.event.batch`) when they fit
  inline, and otherwise reads `args.batch_key` (`$.event.batch_key`), which is always
  set. It must not expect to read the Iceberg events table — the streaming path never
  writes it.


### Legacy Workflow Type Aliases

A migration renames an app's Temporal workflow type, but external callers keep
dispatching the old one. `legacyWorkflowTypes` declares those old types as **inbound-only
aliases**: the worker keeps accepting them, while every SDK-initiated dispatch still
emits the canonical `{app-name}:{entrypoint-name}` type. Because an alias is accepted but
never produced, the `temporal.workflow.type` telemetry dimension counts exactly the
callers that have not migrated — delete the alias once that count reaches zero.

The generated manifest is the **contracted declaration site**. The SDK's
`App.legacy_workflow_types` class attribute must declare the same pairs; conformance
`K015` compares the two and fails the app on any disagreement. Apps with no contract tree
keep the class attribute as their only declaration site.

Default is empty, and no `legacy_workflow_types` key is emitted, so existing manifests are
unaffected.

| Property | Type | Default | Description |
|---|---|---|---|
| `legacyWorkflowTypes` | `Listing<LegacyWorkflowTypeSpec>` | `new Listing {}` | The app's inbound-only aliases. Rendered into `manifest.json` `legacy_workflow_types.aliases` when non-empty. `alias`es must be **unique** (enforced at eval time — a duplicate would collapse to one entry and route callers to the wrong entry point). |
| `legacyWorkflowTypesRemovalVersion` | String | `""` | Opt-in expiry, as an SDK version string. Mirrors the SDK's app-level `legacy_workflow_types_removal_version`: once the installed SDK reaches this version, registration fails while any alias remains. Empty emits no `removal_version` key. The expiry is app-level, not per-alias, because the SDK gates the whole declaration on one version. |

**`LegacyWorkflowTypeSpec`:**

| Field | Type | Default | Description |
|---|---|---|---|
| `alias` | String | — | The wire type an unmigrated caller still dispatches. No whitespace, at least one alphanumeric character — the same shape the SDK enforces at registration. A `:` is allowed: a legacy type may itself be a qualified `{app-name}:{wire-name}` string. |
| `entrypoint` | String | — | Entry-point name the alias routes to. Must match an `@entrypoint` name in the app's code. |

```pkl
legacyWorkflowTypes {
  new LegacyWorkflowTypeSpec {
    alias = "FullFeaturedWorkflow"
    entrypoint = "full-featured"
  }
  new LegacyWorkflowTypeSpec {
    alias = "legacy-app:full-featured"
    entrypoint = "full-featured"
  }
}
legacyWorkflowTypesRemovalVersion = "4.2.0"
```
→ generated `manifest.json`:
```jsonc
"legacy_workflow_types": {
  "aliases": [
    { "alias": "FullFeaturedWorkflow",       "entrypoint": "full-featured" },
    { "alias": "legacy-app:full-featured",   "entrypoint": "full-featured" }
  ],
  "removal_version": "4.2.0"
}
```

The matching SDK declaration:

```python
class FullFeaturedApp(App):
    legacy_workflow_types = {
        "FullFeaturedWorkflow": "full-featured",
        "legacy-app:full-featured": "full-featured",
    }
    legacy_workflow_types_removal_version = "4.2.0"
```

**Placement — app-level, unlike `schedules`.** The SDK's `App.legacy_workflow_types` is
one map across the whole app, and its values name entry points other than the declaring
one, so the block cannot be split per entrypoint. A
[multi-entrypoint bundle root](#multi-entrypoint-bundle) renders no `manifest.json` of
its own and cannot reach into an entrypoint's already-generated output, so declaring
aliases there is **refused at eval time**. Declare the **same block on every entrypoint
contract** instead: each generated manifest then carries an identical copy, and
conformance `K015` fails the app if a copy is missing or diverges.

A contract that generates no manifest at all — a single-entrypoint contract with no
`uiConfig` — is refused for the same reason.

See [`examples/full/`](../examples/full/) for the single-entrypoint form, and
[`examples/bundle/crawler.pkl`](../examples/bundle/crawler.pkl) plus
[`examples/bundle/miner.pkl`](../examples/bundle/miner.pkl) for the duplicated
app-level form.

### Artifact Schemas (data hand-off declarations)

Data crosses app boundaries as files: a connector writes NDJSON entities the publish
app reads, a miner writes partitioned parquet a parser reads. At each hand-off the
producer's idea of the artifact's shape and the consumer's idea of it are independent
beliefs, and nothing checks that they agree. A production RCA traced a 73-day frozen
lineage marker to one column that had become a string where the consumer expected a
timestamp — every workflow in the chain reported success throughout.

`artifactSchemas` is where an app declares those shapes. The toolkit renders them to
`app/generated/artifact_schemas.json`; the SDK checks the real artifact against the
declaration at the hand-off (see ADR-0020 in the SDK repo).

**The toolkit is transport, not owner.** Every field is authored by the app, the SDK
ships no field list, and the artifact is per-app. What the toolkit owns is the *type
vocabulary* and the file shape — nothing in `src/` names a column.

Default is empty, and an app that declares nothing generates **byte-identical** output
to before this block existed, so adoption is per-app and per-entrypoint.

| Property | Type | Default | Description |
|---|---|---|---|
| `artifactSchemas` | `Mapping<ContractFieldName, ArtifactSchema>` | `new Mapping {}` | Declared shapes for this entrypoint's artifacts, keyed by contract field name. Rendered to `app/generated/artifact_schemas.json` when non-empty; no file at all when empty. |

**Keys are contract field names, never paths.** A key is the name of a `FileReference`
field on this entrypoint's input or output contract model — a Python identifier,
validated at eval time. The runtime resolves a declaration from the contract field it
is materialising, so nothing is inferred from the shape of a storage path. (Path-shape
inference is what let an earlier upload-time hook match nothing and silently validate
zero records; a key like `"artifacts/raw/*.parquet"` fails generation.)

**Inputs are declarable too.** For a cross-app hand-off the **consumer** declares what
it requires of its input, and the producer references the consumer's published
declaration by pinned version rather than re-authoring the field list. Ownership stays
with the consumer.

**`ArtifactSchema`:**

| Field | Type | Default | Description |
|---|---|---|---|
| `format` | `ArtifactFormat` | — | `"ndjson"` or `"parquet"`. No default: each format has its own validator with its own cost and dependency floor, and the answer is not derivable from the contract field. This is the *content* format — SDK NDJSON artifacts conventionally carry a `.json` suffix and are still `"ndjson"`. |
| `fields` | `Listing<ArtifactField>` | — | Declared fields. Must be **non-empty** and names must be **distinct**, both enforced at eval time. A zero-field schema reports as declared while asserting nothing; a duplicate name would silently collapse to one assertion. |
| `description` | String? | null | What this artifact is. Free-form, never asserted; omitted from the output when unset. |

**`ArtifactField`:**

| Field | Type | Default | Description |
|---|---|---|---|
| `name` | `ArtifactFieldPath` | — | Path to the field within a record, built from two step kinds: `.name` descends into a container's named member (`"a.b"`), `[]` descends into an array's element (`"tags[]"`, `"columns[].name"`). Empty segments (`".a"`, `"a."`, `"a..b"`) and malformed brackets (`"[]"`, `"a["`, `"a[0]"`) fail generation. |
| `type` | `ArtifactFieldTypeExtended` | `"any"` | Logical type asserted for this field. |
| `required` | Boolean | `true` | Whether the field must be present in every record / in the parquet schema. Always rendered. |
| `description` | String (non-empty) | — | **Required.** What the field carries and what the consumer expects of it. Never asserted at runtime — it is documentation, enforced at authoring time, and always present in the output. |

#### The logical-type vocabulary

Two typealiases, the second layering additively on the first, so the base stays a
guaranteed floor while extension members can be declared before every validator
supports them:

```pkl
/// Types every validator must map, for every format. The stable floor.
typealias ArtifactFieldType =
  "string"|"int"|"float"|"bool"|"timestamp"|"date"|"json"|"any"

/// Additive extension. A member here may resolve to "unsupported for this
/// format" without widening the floor above.
typealias ArtifactFieldTypeExtended =
  ArtifactFieldType|"decimal"|"binary"|"time"|"array"|"struct"|"map"
```

Field declarations use `ArtifactFieldTypeExtended`. The vocabulary is *logical*, not
physical — one member covers several physical encodings.

The SDK owns this vocabulary (`application_sdk.validation.artifacts`). `src/SdkNames.pkl`
copies its members and those of `ArtifactFormat`; `tests/artifact_schemas_test.pkl` checks
each typealias accepts exactly its copy, and `scripts/test-sdk-import.py` checks each copy
equals the SDK's constant.

| Logical | parquet / arrow | NDJSON / JSON |
|---|---|---|
| `string` | `string`, `large_string` | JSON string |
| `int` | any `int*` / `uint*` | JSON number, integral |
| `float` | `float*`, `double` | JSON number |
| `decimal` | `decimal128`, `decimal256` | JSON number **or** string (both lossless carriers) |
| `bool` | `bool` | JSON `true`/`false` |
| `timestamp` | `timestamp[*]` — **any unit, tz-aware or not** | ISO-8601 string or epoch number |
| `date` | `date32`, `date64` | ISO-8601 date string |
| `time` | `time32`, `time64` | ISO-8601 time string |
| `binary` | `binary`, `large_binary`, `fixed_size_binary` | base64 string |
| `json` | `string` whose content parses as JSON | nested object/array, or a JSON-in-string |
| `array` | `list`, `large_list`, `fixed_size_list` | JSON array |
| `struct` | `struct` | JSON object |
| `map` | `map` | JSON object |
| `any` | any type | any type |

#### Why `description` is required on every field

A declaration is read by whoever is debugging the hand-off that just failed. A bare
`name` + `type` pair states the assertion but not why it holds — and there are two
cases where the pair states almost nothing on its own: a `type = "any"` field, whose
description is the only place it can say what it carries, and a `required = false`
field, whose description is the only place it can say *when* it appears. A field with
no description also cannot be reviewed: a reviewer sees `"YEAR": "int"` and has no way
to tell a considered assertion from a guess.

Generation refuses a missing or empty description, naming the field. `description` is
therefore always present in the generated artifact, so a consumer never branches on it.
The schema-level `description` stays optional.

The load-bearing row is `timestamp`: arrow `timestamp[*]` satisfies it at any unit,
tz-aware or not, and arrow `string` does **not**. That single asymmetry is the check
the RCA above needed. `json` exists so a parquet column that is physically a string
but semantically a JSON blob keeps its own check. `any` means "must be present, type
not asserted" — declare it rather than inventing a wrong type to satisfy the enum.

#### Nesting

Nested payloads are declared as **paths plus a container type**, not a recursive type
grammar. There are two step kinds:

| Step | Means | Example |
|---|---|---|
| `.name` | descend into a container's named member | `attributes` (`struct`) → `attributes.name` (`string`) |
| `[]` | descend into an array's **element** | `columns` (`array`) → `columns[]` (`struct`) → `columns[].name` (`string`) |

An array of scalars carries a leaf type on the element step instead of a struct:
`tags` as `array`, `tags[]` as `string`.

`[]` is the explicit "descend into the list" step precisely because the physical
encoding is not. Parquet spells the same leaf `columns.list.element.name` under the
3-level list encoding and `columns.bag.array.name` under the legacy 2-level one, so a
declaration written in physical terms would be pinned to an encoding the producer can
change without telling anyone. `[]` says what is *meant*; each validator resolves it
for its own format.

On an element path, **`required` reads per element**: `columns[].name` required means
every element must carry `name`, and an empty array satisfies it vacuously. Declaring
the array itself `required = false` is the separate statement that the array may be
absent entirely.

**Every path prefix must itself be declared, with a container type that can hold what
the path descends into.** Declaring `attributes.name` while leaving `attributes`
undeclared fails generation — it would drop exactly the check that catches a producer
which flattened the struct away, since the leaf assertion can still pass against a
flattened record. Declaring `attributes` as `string` alongside `attributes.name` fails
too: that is a contradiction the validator would otherwise have to resolve by guessing.
A `.name` step needs its container declared `struct`/`map`/`json`/`any`; an `[]` step
needs `array`/`any`.

Index selection (`columns[0]`) is rejected by the grammar: a schema describes every
element, not one of them.

Deeply-nested cases with thousands of properties are not declared here at all — the
SDK's model-backed schema source delegates to the executable model instead.

```pkl
artifactSchemas {
  ["raw_queries"] = new ArtifactSchema {
    format = "parquet"
    description = "Query-history rows written for the downstream parser."
    fields {
      new ArtifactField {
        name = "QUERY_ID"
        type = "string"
        description = "Warehouse-assigned query id. The parser's join key."
      }
      new ArtifactField {
        name = "START_TIME"
        type = "timestamp"
        description = "When the query began executing."
      }
      new ArtifactField {
        name = "CREDITS_USED"
        type = "float"
        required = false
        description = "Compute credits billed. Absent on warehouses that do not meter per query."
      }
    }
  }
  ["transformed_entities"] = new ArtifactSchema {
    format = "ndjson"
    fields {
      new ArtifactField {
        name = "typeName"
        type = "string"
        description = "Atlan type this record instantiates. Publish routes on it."
      }
      new ArtifactField {
        name = "attributes"
        type = "struct"
        description = "Container for the entity's attributes."
      }
      new ArtifactField {
        name = "attributes.qualifiedName"
        type = "string"
        description = "Stable identity of the entity. Publish upserts on it."
      }
      new ArtifactField {
        name = "attributes.columns"
        type = "array"
        required = false
        description = "Child columns carried inline. Absent for types that have none."
      }
      new ArtifactField {
        name = "attributes.columns[]"
        type = "struct"
        description = "One column."
      }
      new ArtifactField {
        name = "attributes.columns[].name"
        type = "string"
        description = "Column name as it appears in the source."
      }
    }
  }
}
```
→ generated `app/generated/artifact_schemas.json`:
```jsonc
{
  "version": 1,
  "schemas": {
    "raw_queries": {
      "format": "parquet",
      "description": "Query-history rows written for the downstream parser.",
      "fields": [
        { "name": "QUERY_ID",     "type": "string",    "required": true,  "description": "Warehouse-assigned query id. The parser's join key." },
        { "name": "START_TIME",   "type": "timestamp", "required": true,  "description": "When the query began executing." },
        { "name": "CREDITS_USED", "type": "float",     "required": false, "description": "Compute credits billed. Absent on warehouses that do not meter per query." }
      ]
    },
    "transformed_entities": {
      "format": "ndjson",
      "fields": [
        { "name": "typeName",                 "type": "string", "required": true,  "description": "Atlan type this record instantiates. Publish routes on it." },
        { "name": "attributes",               "type": "struct", "required": true,  "description": "Container for the entity's attributes." },
        { "name": "attributes.qualifiedName", "type": "string", "required": true,  "description": "Stable identity of the entity. Publish upserts on it." },
        { "name": "attributes.columns",       "type": "array",  "required": false, "description": "Child columns carried inline. Absent for types that have none." },
        { "name": "attributes.columns[]",     "type": "struct", "required": true,  "description": "One column." },
        { "name": "attributes.columns[].name","type": "string", "required": true,  "description": "Column name as it appears in the source." }
      ]
    }
  }
}
```

`version` is the envelope version of the file shape, read by the SDK loader. It is
bumped only on a breaking change to the file's structure — not when an app edits its
own declarations.

**Placement:** `artifactSchemas` is a per-entrypoint property, exactly like `pipeline` /
`uiConfig` / `schedules`. A single-entrypoint app declares it at the top level and the
file lands at `app/generated/artifact_schemas.json`. A **multi-entrypoint** app declares
it on each [entrypoint's `contract`](#multi-entrypoint-apps), and each entrypoint's file
is re-exported to `app/generated/{entrypoint}/artifact_schemas.json` by the standard
re-export path — no bundle-specific wiring. The entrypoint dimension is therefore the
file's *location*, and the keys inside the file stay contract field names, so nothing
has to be re-keyed on relocation.

Declaring `artifactSchemas` on a **bundle root** is a generation error. The root has no
contract model of its own, so a key there could not name a real `FileReference` field,
and the shared file it would emit could be picked up as a fallback for an entrypoint
that declares nothing — checking the wrong declarations silently. Two entrypoints that
genuinely share an artifact assign one shared `ArtifactSchema` value into both contracts.

Unlike the workflow config and manifest, this file does **not** depend on `uiConfig`: a
declaration describes data hand-offs, which an app has whether or not it renders a setup
form.

See [`examples/artifact-schemas/`](../examples/artifact-schemas/) for a full worked
example.

### E2E Test Harness

These fields are emitted into `app/generated/_e2e_base.py` and are required by `BaseE2ETest` / `SQLAppE2ETest`. The defaults are derived from `name`; 95% of connectors never need to override them.

| Property | Type | Default | Description |
|---|---|---|---|
| `argoTemplateName` | String | `"atlan-{name}"` | Argo WorkflowTemplate resource name as deployed in-cluster. Matches `taskQueuePrefix` by default. |
| `appServiceUrl` | String | `"http://{name}.{name}-app.svc.cluster.local"` | In-cluster Dapr service URL forwarded to by the e2e harness. Override when the app's Kubernetes service name deviates from the standard `{name}-app` pattern. |
| `e2eOverrides` | E2EOverrides | `{}` | E2E-harness-only overrides for a single-entrypoint app. Optional `connectorShortName`, `connectionType` and `connectionCategory` replace the values generated into `app/generated/_e2e_base.py`; an unset field keeps the derived value, so the default output is byte-identical. Setting `connectorShortName` changes which app the run targets (the harness fills the manifest's `{app_name}` token from it); when the app writes its primary credential configmap (`uiConfig` set, `hasCredentialConfig`, and `credentialAuthOptions` set) it also emits `connector_config_name` (the root `connectorConfigName`; never on a system app), and an alias on an app whose only credential configs are `additionalCredentialConfigs` is refused. `argoPackageName`, `argoTemplateName` and `connectorConfigName` are refused here: set the root properties of the same names. Changes no other generated file, and not the base class, which still follows `connector.category`. Use `connectionType` / `connectionCategory` when the app enriches a connection of a source it does not declare as its `connector`, e.g. a query-history miner whose user picks any database connection: `e2eOverrides { connectionType = "postgres"; connectionCategory = "database" }`. `"warehouse"` is the harness default, so the toolkit never emits it. `requiredDagNodes` (default `null`) emits `required_dag_nodes` with exactly those nodes; unset, the base names none and the harness default `("extract", "publish")` applies. Set it when the DAG lacks `extract` or `publish`. Every name must be a node of the generated DAG, listed once, and the listing may not be empty, or eval fails; refused on a contract with no `uiConfig`, which generates no manifest to check against. See [Required DAG nodes](#required-dag-nodes). Refused on a multi-entrypoint bundle root and on an entrypoint's `contract`; use `Entrypoint.e2eOverrides` there. |

A system app (`type = "system"`) gets a base that extends `SystemAppE2ETest` instead. That class submits straight to Automation Engine on the system-app tenant pool, so the base carries only `connector_short_name` (plus `connection_type` / `connection_category` when a `connector` is declared or `e2eOverrides` names them): no `argo_*` names and no `app_service_url`, because no Heracles envelope is sent. A bundle entrypoint of a system app is generated the same way and keeps its `manifest_path` and `entrypoint`. When the app generates no `manifest.json`, the base carries a comment telling the suite to set `manifest_path` to a fixture DAG copied from a calling connector's manifest, and to set `required_dag_nodes`.

The class attributes a generated base may assign are listed in `SdkNames.e2eBaseAttributes`, and `App.pkl` refuses to emit any other. `scripts/test-sdk-import.py` checks each listed name is declared on `BaseE2ETest`, and that every name a generated example's base assigns is declared on its SDK base class, so an SDK rename fails CI instead of leaving a dead attribute in every connector. `connection_category` is left out when it equals the SDK default (`SdkNames.e2eConnectionCategoryDefault`, `"warehouse"`). A generated `_e2e_substitutions.py` never redeclares a field its SDK parent declares (`SdkNames.mustacheSubstitutionFields` / `sqlMustacheSubstitutionFields`, checked equal to the SDK models' fields).

#### Credential bodies in `_e2e_credential.py` — direct + agent (both always emitted)

Every credential-config app (`hasCredentialConfig` + non-empty `credentialAuthOptions`) gets **two** classes in `app/generated/_e2e_credential.py`. There is **no contract flag** — the credential mode is a per-test-run concern, so the e2e test imports whichever shape a given run needs (an app can be tested in both modes):

- **`<Name>CredentialBody`** — the **direct** body: `name`, `auth_type`, and every typed field derived from `credentialCommonFields` / `credentialUrlGroup` / `credentialAuthOptions` (host, port, username, password, …) plus any nested `extra` model. This is the full body the AE submit needs to *create* a credential when the e2e connects directly from the Atlan tenant.
- **`<Name>AgentCredentialBody`** — the **agent / self-deployed-runtime (SDR)** body: `name`, `auth_type`, `connector_config_name`, and an open `extra` dict, with **no** inline credential fields. In agent mode the real host/username/password live in the agent's secret store and are resolved at runtime via agent-json ref keys. The harness serialises the body with a plain `model_dump(by_alias=True)` (no `exclude_unset`), so an inline credential field would be sent on the wire and make the orchestrator treat the submit as a *direct* credential — skipping credential creation and leaving `{{credentialGuid}}` unsubstituted. That's why the agent body must omit them.

Only `_e2e_credential.py` carries both classes; the credential configmap (`atlan-connectors-{name}.json`) and the workflow config are unaffected. See [`examples/agent-e2e/`](../examples/agent-e2e/).

> **ConditionalInput value space:** when an `extraction-method` (or any radio `ConditionalInput`) exposes extra options via a condition's `overrideEnum`, the generated `_e2e_substitutions.py` types that field as the **union** of `baseEnum` and every `overrideEnum` (e.g. `Literal["direct", "agent"]`), so an agent-mode e2e run can submit `"agent"`.

> **DateInput and FileUploader:** `_e2e_substitutions.py` types a `DateInput` as `int` (default `0`, or its `default` when set) and a `FileUploader` as `dict[str, Any] | None` (default `None`), matching the `int` and `FileReference | None` fields `_input.py` declares for them. The harness substitutes the dumped default into the DAG arg, so a `str` default of `""` would fail the app's own input validation on a default e2e submission.

> **multiSelect DropDown — `defaultSelection`, never a stringified `default`:** a `DropDown` with `multiSelect = true` submits a *list* of keys, so `_e2e_substitutions.py` types it `list[str]` (never `Literal[...]`, which describes a single choice).
>
> The frontend's multi-select widget reads its pre-selection from `default` as a **JSON-stringified array**. A contract never writes that string — it declares the keys structurally in `defaultSelection` and the toolkit renders it:
>
> ```pkl
> ["asset-scope"] = new DropDown {
>   title = "Asset ingestion scope"
>   possibleValues {
>     ["S3Bucket"] = "Bucket"
>     ["S3Object"] = "Object"
>   }
>   defaultSelection { "S3Bucket"; "S3Object" }
>   multiSelect = true
> }
> ```
>
> renders `"default": "[\"S3Bucket\",\"S3Object\"]"` into the workflow config, and types the substitution field `list[str] = Field(default_factory=lambda: ["S3Bucket", "S3Object"])`.
>
> Three things are rejected at generation time: assigning `default` by hand on a multi-select (the message names `defaultSelection`), setting `defaultSelection` without `multiSelect = true`, and naming a key absent from `possibleValues` (the message names the unknown keys). A single-select DropDown sets `default` directly, as before.
>
> `_input.py` types the same field `Annotated[list[str], MaxItems(1000)]` with `default_factory=list`; the input contract's default stays empty because an absent key there means "the caller sent nothing", not "the form's pre-selection".

### Pipeline Block

The typed `pipeline` block replaces per-flag properties. Each step is nullable to opt out.

| Property | Type | Default | Description |
|---|---|---|---|
| `pipeline.extract` | ExtractStep? | `new ExtractStep {}` | Extract node. `name` and `displayName` overridable. Null to omit (rare). |
| `pipeline.parseQueries` | ParseQueriesStep? | null | Query Intelligence node (default-off). |
| `pipeline.popularity` | PopularityStep? | null | Popularity node (default-off). |
| `pipeline.lineage` | LineageStep? | null | Lineage app node (default-off). |
| `pipeline.publish` | PublishStep? | `new PublishStep {}` | Publish node (default-on). `errorHandling` defaults to 3-day (259200s) `startToCloseTimeoutSeconds`. Set null for utility apps. |

`publish` and `lineage-publish` both default to a **3-day (259200s)** `startToCloseTimeoutSeconds` — both write to Atlas and can be heavy on large tenants. Every other node — `extract`, `qi`, `popularity`, `lineage-app`, `extraNodes`, and the `notifications` node — inherits a **1-day (86400s)** default from `DAGNode`. AE's own default for workflow nodes is 2h, which is too tight for non-trivial work. Override `errorHandling` on any node for a different value (up to the 10-day cap), or set it to `null` to fall back to AE's default.
| `extraNodes` | Mapping<String, DAGNode> | `{}` | Custom nodes outside the typed pipeline. `"publish"` key replaces auto-generated publish. A `DAGNode` can reuse the extract node's form args through [extractFormArgs](#extractformargs). |

**Pipeline step classes:**

```pkl
class ExtractStep {
  name: String = "extract"               // override for non-extract apps (e.g. "apply")
  displayName: String = "Extract"        // compact AE step label
  errorHandling: ErrorHandlingConfig? = new ErrorHandlingConfig {
    startToCloseTimeoutSeconds = 86400   // 1-day default (base DAGNode default)
  }
}

class ParseQueriesStep {                 // wraps QueryIntelligenceNode
  // all QueryIntelligenceNode fields available here
  vendorName: String?
  vendorKey: String?
  sqlKey: String                         // required
  // ... (see QueryIntelligenceNode below for full field list)
  errorHandling: ErrorHandlingConfig?    // inherits DAGNode's 1-day default
}

class PopularityStep {                   // wraps PopularityNode
  tenantId: String                       // required
  parsedDataPrefix: String               // required
  minedDataPrefix: String                // required
  connectionCachePath: String            // required
  outputPrefix: String                   // required
  // ... (see PopularityNode below for full field list)
  errorHandling: ErrorHandlingConfig?    // inherits DAGNode's 1-day default
}

class LineageStep {                      // wraps LineageNode
  connectorName: String                  // required
  sqlUnquotedCase: String                // required
  ignoreAllCase: Boolean                 // required
  // ... (see LineageNode below for full field list)
  errorHandling: ErrorHandlingConfig?    // inherits DAGNode's 1-day default
}

class PublishStep {
  executorEnabled: Boolean|String = true
  includeInputFields: Boolean = true     // generates output_dir/load_to_atlan/publish_dry_run in _input.py
  connectionEntity: String? = "{{connection}}"  // args["connection_entity"]; null omits it AND sets connection_creation_enabled=false
  transformedNonDataPrefix: String? = null      // args["transformed_nondata_prefix"]; null omits it
  zeroOutConfig: ZeroOutSpec? = null            // args["zero_out_config"]; null omits it (zero-out off in publish)
  lineagePublish: LineagePublishStep?    // opt-in lineage publish (default-off)
  errorHandling: ErrorHandlingConfig? = new ErrorHandlingConfig {
    startToCloseTimeoutSeconds = 259200  // 72h default — AE's 2h is too tight for large tenants
  }
}

class LineagePublishStep {               // wraps LineagePublishNode
  // ... (see LineagePublishNode below for full field list)
  errorHandling: ErrorHandlingConfig? = new ErrorHandlingConfig {
    startToCloseTimeoutSeconds = 259200  // 3-day default, matching publish
  }
}
```

**Migration from old API:**

| Old property | New pipeline equivalent |
|---|---|
| `hasPublishStep = false` | `pipeline.publish = null` |
| `hasPublishInputFields = false` | `pipeline.publish.includeInputFields = false` |
| `publishExecutorEnabled = "{{x}}"` | `pipeline.publish.executorEnabled = "{{x}}"` |
| `extractActivityDisplayName = "Apply"` | `pipeline.extract.displayName = "Apply"` |
| `extractNodeErrorHandling = ...` | `pipeline.extract.errorHandling = ...` |
| `publishNodeErrorHandling = ...` | `pipeline.publish.errorHandling = ...` |
| `extraNodes { ["qi"] = new QueryIntelligenceNode { ... } }` | `pipeline.parseQueries = new ParseQueriesStep { ... }` |
| `extraNodes { ["popularity"] = new PopularityNode { ... } }` | `pipeline.popularity = new PopularityStep { ... }` |
| `extraNodes { ["lineage-app"] = new LineageNode { ... } }` | `pipeline.lineage = new LineageStep { ... }` |
| `extraNodes { ["lineage-publish"] = new LineagePublishNode { ... } }` | `pipeline.publish.lineagePublish = new LineagePublishStep { ... }` |

### Credential Config

| Property | Type | Default | Description |
|---|---|---|---|
| `hasCredentialConfig` | Boolean | `true` (`false` when `type = "system"`) | Whether to generate credential JSON. |
| `connectorConfigName` | String | `"atlan-connectors-{name}"` | Credential configmap name. Override to share credentials across entrypoints. |
| `credentialConnectorType` | String | `"rest"` | Default connector type (`"jdbc"`, `"rest"`). |
| `credentialCommonFields` | Listing<CredentialFieldEntry> | `[]` | Fields shared across all auth types. |
| `credentialSharedExtraFields` | Listing<CredentialFieldEntry> | `[]` | Fields under shared top-level `extra`. |
| `credentialSharedExtraBefore` | String? | null | Render the shared `extra` group just before this common field; null renders it last. See [Revealed fields and form-wide rules](#revealed-fields-and-form-wide-rules). |
| `credentialRules` | Listing<UIRule> | `[]` | Conditional-required rules: those requiring only shared extra fields render into `extra.anyOf`, the rest are appended to `config.anyOf` after the auth-type branches. See [Credential rules](#credential-rules-credentialrules). |
| `credentialAuthOptions` | Mapping<String, AuthOption>? | null | Auth type options. |
| `credentialAuthTitle` | String | `"Authentication"` | Auth radio label. |
| `credentialAuthDefault` | String? | null | Default auth type (defaults to first key). |
| `credentialAuthRules` | Listing<ValidationRule>? | null | Validation rules for auth-type radio. |
| `credentialAuthPlaceholder` | String? | null | Placeholder for auth-type radio. |
| `credentialAuthHelp` | String? | null | Tooltip below auth-type radio. |
| `credentialAuthWidth` | Int? | null | Grid width for auth-type radio. |
| `credentialAuthHiddenEnumListForCreating` | Listing<String>? | null | Auth-type enum values hidden during credential creation. |
| `credentialNamePlaceholder` | String | `"Host Name"` | Placeholder for hidden credential `name` field. |
| `credentialConnectorDefault` | String? | null | Default for the hidden credential `connector` field. |
| `credentialConnectorTypeDefault` | String? | null | `default` for the hidden credential `connectorType` field, rendered after its `ui`. See [Hidden connectorType default](#hidden-connectortype-default). |
| `credentialUrlGroup` | AdvancedJDBCUrlGroup? | null | Opt-in JDBC Host↔URL credential form. Requires all `credentialAuthOptions` to be `JDBCUrlAuthOption`. |
| `credentialConfigReplacement` | Resource? | null | Ship a hand-maintained file as `<connectorConfigName>.json` instead of the generated credential config. See [Replacing a generated form](#replacing-a-generated-form-with-a-hand-maintained-file). |
| `credentialIcon` / `credentialLogo` / `credentialHelpdeskLink` | String? | null | Envelope of the primary credential config; default the app's `icon` / `logo` / `helpdeskLink`. See [Reproducing a legacy credential config](#reproducing-a-legacy-credential-config). |
| `credentialOmitDefaultConnectorType` | Boolean | `false` | Leave `defaultConnectorType` out of the primary credential config. |
| `credentialTopLevelBeforeConfig` | Mapping<String, Any> | `{}` | Extra top-level keys between the envelope and `config`. Owned keys refused. |
| `additionalCredentialConfigs` | Listing<CredentialConfig> | `[]` | Extra credential configmaps beyond `<connectorConfigName>.json`; `wrapper` / `identityProperties` reproduce legacy shapes. See [CredentialConfig](#credentialconfig--additional-credential-configmaps). |
| `credentialExtraTopLevel` | Mapping<String, Any> | `{}` | Top-level keys the toolkit does not model (`jdbcCredentialTemplate`, `sageTemplate`, ...), written after `config`. See [Extra top-level keys](#extra-top-level-keys-on-credential-and-workflow-configs). |

The auth-type radio's `ui.hidden` is auto-derived from `credentialAuthOptions.length == 1` — when the connector declares a single auth option, the radio is hidden and the default value is still emitted. No manual flag is required. An additional `CredentialConfig` can override this per config with `authHidden` (see [CredentialConfig](#credentialconfig--additional-credential-configmaps)).

#### Hidden connectorType default

Every credential form carries a hidden `connectorType` property, and the frontend
submits it with every credential save. The top-level `defaultConnectorType`
(`credentialConnectorType`) is only a fallback Heracles applies when a credential
body has *no* `connectorType` key, so with an empty hidden field it never runs.
Set `credentialConnectorTypeDefault` (or `connectorTypeDefault` on an additional
`CredentialConfig`) when every saved credential must carry a type, e.g. `"dual"`
for a JDBC connector whose credentials go through Heracles' JDBC merge:

```pkl
credentialConnectorType = "dual"
credentialConnectorTypeDefault = "dual"
```

- **Default:** `null`. No `default` is rendered and existing forms are unchanged.
  It is not derived from `credentialConnectorType`.
- **Changes:** `config.properties.connectorType.default`, written after the
  property's `ui` block.
- **Does not change:** `defaultConnectorType`, `_input.py`, the manifest or the
  e2e credential model.
- **Refused:** on an additional config with `identityProperties = false`, which
  has no hidden `connectorType` property.

### Workflow Config

| Property | Type | Description |
|---|---|---|
| `uiConfig` | UIConfig | Setup form definition with tasks, rules. |
| `workflowConfigReplacement` | Resource? | Ship a hand-maintained file as `<workflowConfigName>.json` instead of the form rendered from `uiConfig`. Default `null`. See [Replacing a generated form](#replacing-a-generated-form-with-a-hand-maintained-file). |
| `hiddenExtractionMethod` | HiddenExtractionMethod? | A hidden single-option `extraction-method` radio in the workflow config only; see [Legacy workflow and credential form keys](#legacy-workflow-and-credential-form-keys). |
| `inputs` | Mapping<FieldName, InputField> | Typed inputs with no setup-form widget. System apps only; see [System App Inputs](#system-app-inputs). |
| `workflowConfigName` | String | Workflow configmap name and file stem. Default `name`. |
| `workflowConfigExtraTopLevel` | Mapping<String, Any> | Top-level keys the toolkit does not model (legacy parallelism keys, ...), written after `config`. See [Extra top-level keys](#extra-top-level-keys-on-credential-and-workflow-configs). |

#### Legacy workflow and credential form keys

Three knobs reproduce keys a legacy marketplace configmap carries. All three
are off by default, so contracts that do not set them generate byte-identical
output. See [`examples/legacy-form-keys/`](../examples/legacy-form-keys/).

| Knob | Default | Generated output when set | Unchanged |
|---|---|---|---|
| `FieldSpec.byocDisabledAtRoot: Boolean?` | unset: nothing at the root | `"BYOCdisabled": <value>` at the credential property's root, after `ui` | `ui.BYOCdisabled` (still from `byocDisabled`; set both to emit both), `_input.py`, e2e credential codegen |
| `hiddenExtractionMethod: HiddenExtractionMethod?` | `null`: nothing | the radio below, appended after every `uiConfig` property, and `"extraction-method"` listed first in `task`'s step | manifest, `_input.py`, e2e codegen, credential config |
| `UIConfig.emitEmptyAnyOf: Boolean` | `false`: no `anyOf` key when `rules` is empty | `"anyOf": []`, between `properties` and `steps` | everything else; no effect when `rules` is non-empty |

```pkl
credentialCommonFields {
  new FieldSpec { name = "port"; fieldType = "number"; byocDisabled = true; byocDisabledAtRoot = true }
}

uiConfig {
  tasks { ["Credential"] { inputs { ["credential-guid"] = new CredentialInput { credType = "atlan-connectors-x" } } } }
  emitEmptyAnyOf = true
}

hiddenExtractionMethod {
  task = "Credential"                 // the uiConfig.tasks key whose step lists the radio first
  help = "Method for extracting metadata from the source"
  // mode = "direct" (default) | "agent"; label = "Extraction Method" (default)
}
```

`hiddenExtractionMethod` renders:

```json
"extraction-method": {
  "type": "string",
  "enum": ["direct"],
  "default": "direct",
  "required": true,
  "ui": { "widget": "radio", "hidden": true, "label": "Extraction Method", "help": "..." }
}
```

Use it for a connector that runs in one mode but whose legacy form still
posts `extraction-method`. It is deliberately not a `uiConfig` property:

- A modelled `extraction-method` makes the extract node pass the arg from the
  form-field loop instead of the fallback slot, which moves it in
  `manifest.json`.
- It would also add a form field to the e2e substitutions.

With `hiddenExtractionMethod`, the manifest still carries
`"extraction_method": "{{extraction-method}}"` exactly as for any app that does
not model the field. That template now resolves to the radio's value. For a
connector with more than one mode, model `extraction-method` in `uiConfig`
instead, as a `Radio` or an apitree-style `ConditionalInput` (see
[`examples/agent-e2e/`](../examples/agent-e2e/)).

Refused at generation:

- with no `uiConfig`, including on a bundle root (set it on each entrypoint's
  `contract`);
- when `uiConfig` already declares `extraction-method`;
- when `task` is not a `uiConfig.tasks` key. The error lists the keys.

`emitEmptyAnyOf` pairs with removing `rules` when the legacy configmap had an
empty `anyOf`. For example, a `whenInputs { ["extraction-method"] = "direct" }`
rule that a post-generate hook used to overwrite with `[]`.

### Extra top-level keys on credential and workflow configs

Three properties add top-level keys the platform reads from a configmap but the
toolkit does not model. Each replaces a `contract/post-generate.sh` step that
loads the generated JSON and assigns keys.

| Property | File it changes |
|---|---|
| `credentialExtraTopLevel` | the primary credential config, `app/generated/<connectorConfigName>.json` |
| `CredentialConfig.extraTopLevel` | one additional credential config, `app/generated/<name>.json` |
| `workflowConfigExtraTopLevel` | the workflow config, `app/generated/<workflowConfigName>.json` |

**Default.** Empty. An empty mapping leaves the file byte-identical.

**Output.** Each key is written after `config`, in declaration order, as JSON.
That is where a hook that loads the file, assigns keys and dumps it back puts
them, so a migrated contract regenerates the same bytes. Nothing else changes:
the form under `config`, the envelope keys, `manifest.json` and `_input.py` are
rendered exactly as before.

**Values.** Any JSON value. Read a text template verbatim with
`read("templates/jdbc.j2").text`, and a JSON template with
`new json.Parser { useMapping = true }.parse(read("templates/sage.json").text)`
(`import "pkl:json"`); `useMapping = true` keeps the file's key order. `read`
resolves a relative path against the module that calls it.

```pkl
import "pkl:json"

credentialExtraTopLevel {
  ["TestAuthV2"] = "true"
  ["jdbcCredentialTemplate"] = read("templates/jdbc.j2").text
  ["sageTemplate"] = new json.Parser { useMapping = true }.parse(read("templates/sage.json").text)
}

workflowConfigExtraTopLevel {
  ["tables"] = "10"
}
```

**Migrating a hook.** For each `payload["key"] = value` the hook assigns to a
configmap's top level, declare `["key"] = value` in the same order, then delete
that step. Keep any step that edits inside `config` (a reordered or rewritten
property); these properties do not reach into the form. Regenerate and check that
`app/generated/` is unchanged.

**Caveats.**

- The JSON renderer omits `null` values, at any depth. A template that relies on
  an explicit `null` loses it.
- The SDK's `/workflows/v1/configmap/{name}` route returns only `config` and
  `defaultConnectorType`. These keys reach the platform only through the generated
  file itself, as the hook-written keys they replace did.
- A hook that writes with Python's default `json.dumps` escapes non-ASCII
  characters as `\uXXXX`; the toolkit writes them as UTF-8. The JSON is equal, but
  the bytes differ for a template with non-ASCII text.
- Values must be JSON-representable: strings, numbers, booleans, `Listing`,
  `Mapping` / `Dynamic`. A `Duration`, `DataSize` or class instance fails when the
  file renders, with an error that does not name this property.
- A key here is one the toolkit does not render today. If a later release adds a
  typed property that renders the same key, that key becomes refused (the error
  names the new property). Move the value to the typed property when you upgrade.
- In a bundle, every entrypoint contract that emits the same credential config
  must declare the same keys, since the hoisted copies must be identical. Put them
  in a shared module and assign it in each contract.

**Refused at generation:**

- a key the toolkit renders itself. The error names the typed property to set
  instead:

  | Config | Key | Set instead |
  |---|---|---|
  | credential | `icon`, `logo`, `helpdeskLink`, `connector` | the property of the same name |
  | credential | `defaultConnectorType` | `credentialConnectorType` (`connectorType` on a `CredentialConfig`) |
  | credential | `config` | `credentialAuthOptions` / `credentialCommonFields` / `credentialSharedExtraFields` |
  | workflow | `id` | `workflowConfigName` |
  | workflow | `name` | `displayName` |
  | workflow | `logo` | `logo` |
  | workflow | `config` | `uiConfig` |

  A `CredentialConfig` with `wrapper = false` is refused the envelope keys too:
  set `wrapper = true` and the typed property.
- `credentialExtraTopLevel` on a contract that emits no primary credential config
  (no `uiConfig`, `hasCredentialConfig = false`, or no `credentialAuthOptions`);
- `workflowConfigExtraTopLevel` on a contract with no `uiConfig`;
- either property on a multi-entrypoint bundle root: declare it on the `contract`
  of the entrypoint that emits the config.

Example: `examples/extra-top-level/`.

#### Replacing a generated form with a hand-maintained file

`workflowConfigReplacement: Resource?` and `credentialConfigReplacement: Resource?` (both default `null`) ship a hand-maintained JSON file in place of the setup form the toolkit renders as `<workflowConfigName>.json`, or the credential config it renders as `<connectorConfigName>.json`. Use them only for a legacy form the widget catalog and the `credential*` properties cannot express, such as custom frontend widgets, config-level `anyOf` rules across tasks, or a credential nested under per-auth objects with their own pickers. They replace a `post-generate.sh` step that copies the file over the generated one. Prefer extending the catalog when the gap is one widget.

```pkl
workflowConfigReplacement = read("fivetran.json")
credentialConfigReplacement = read("atlan-connectors-fivetran.json")
```

- **What changes:** the replaced file is written as is (`Resource.text`), so it is byte-identical to the source.
- **What doesn't change:** `uiConfig` and the `credential*` properties are still required, and they still drive `manifest.json` (extract args), `_input.py`, `_e2e_substitutions.py`, `_e2e_credential.py` and `connector_config_name`. Keep them describing the same fields as the files; the toolkit can't compare them.
- **Bundles:** set them on the entrypoint's `contract`. The workflow form moves to `app/generated/<entrypoint>/` with that contract's files. The credential config is hoisted and deduplicated like a generated one, so entrypoints sharing `connectorConfigName` must ship identical content.
- **Refused at generation:**
  - on a multi-entrypoint bundle root;
  - `workflowConfigReplacement` with no `uiConfig`, since no form is generated;
  - `credentialConfigReplacement` when the primary credential config is not generated (`hasCredentialConfig = false`, no `credentialAuthOptions`, or no `uiConfig`). To ship a credential form with no typed counterpart, keep `hasCredentialConfig = false`;
  - `workflowConfigReplacement` with `workflowConfigExtraTopLevel` or `hiddenExtractionMethod`, and `credentialConfigReplacement` with `credentialExtraTopLevel` or `credentialTopLevelBeforeConfig`: they only shape the generated file, so the replacement would drop them. Put those keys in the file;
  - a file that is not a JSON object with a `config` object (invalid JSON fails with the parser's error);
  - a workflow form whose `id` differs from `workflowConfigName`, because the SDK serves the form by file stem and the e2e setup-route check compares that `id` with the card id.
- **Not covered:** adding a file the toolkit does not generate. Each property replaces exactly one generated file.

See [`examples/config-replacement/`](../examples/config-replacement/).

### Deploy Configuration

`deploy: DeployConfig? = null` — leave unset (null, the default) to let Heracles apply platform defaults. Set to `new DeployConfig { … }` to emit a `deploy:` block (and `pools:` when pools are configured) in `atlan.yaml`.

Singleton fields (`executionMode`, `splitDeployment`, `dapr`) apply to the whole deployment. Per-pool scaling (KEDA, resources, VPA, env) goes inside `deploy.pools`.

All deployment classes (`DeployConfig`, `Pool`, `DaprComponents`, `KedaConfig`, `KedaTemporalConfig`, `ResourceConfig`, `VpaConfig`) are defined in `Deployment.pkl` and re-exported by `App.pkl` — amending contracts do not need a supplemental import.

#### What `deploy.pools` generates

`pools` is a mapping, but the `atlan-app` Helm chart reads a **list** of dedicated pools under `deploy.workerPools`, with a **flat** `keda` block. The toolkit owns that translation — a contract never writes `workerPools` by hand:

| Contract | Generated `atlan.yaml` | Read by |
|---|---|---|
| the **first** `pools` key | `deploy:` — `keda`, `resources`, `vpa`, `env` synthesised from it | chart, as the app's main worker |
| **every key after the first** | one `deploy.workerPools[]` entry, `name` = the pool key | chart, as a dedicated pool: its own TemporalWorkerDeployment, ScaledObject, VPA, task queue |
| the whole map | top-level `pools:` mirror | tooling reading the contract shape directly |

Two consequences worth knowing:

- **The first pool is the main worker, not an extra one.** A single-pool contract emits no `workerPools` at all. Order therefore matters: putting a scale-to-zero pool first synthesises a scale-to-zero `deploy:` block.
- **The pool key is the only source of the pool's task queue.** No `taskQueue` is ever generated. The chart renders `atlan-<app>-<deploymentName>-<key>` and `application_sdk`'s `resolve_pool_queue()` derives the same string from `ATLAN_APPLICATION_NAME` + `ATLAN_DEPLOYMENT_NAME`, so the routing target and the pool worker's poll target cannot drift. `ATLAN_POOL_<POOL>_QUEUE` remains an explicit override for local dev.

`replicaCount`, `env`, `envOverrides`, and `keda.enabled` are generated into `workerPools[]` entries but **not yet honored per-pool by the chart**, which reads only `name`, `taskQueue`, `resources`, `keda`, `vpa`, `capacityType`, `maxConcurrentActivities`, and `terminationGracePeriodSeconds`. They are emitted rather than dropped so the contract stays the declaration of intent and the gap is visible in the generated manifest. Tracked in ARUN-1041.

Generated `deploy` blocks are validated in CI against the platform's infra ceilings (`.github/scripts/config_validator.py`), including per-pool resources, VPA, and KEDA bounds.

| Property | Type | Default | Description |
|---|---|---|---|
| `deploy` | DeployConfig? | null | Deployment configuration. Null = Heracles defaults. Set to emit `deploy:` in `atlan.yaml`. |

**DeployConfig class:**

| Property | Type | Default | Description |
|---|---|---|---|
| `deploy.executionMode` | String | `"native"` | Emitted as `execution_mode`. |
| `deploy.splitDeployment` | Boolean | `true` | Emitted as `splitDeploymentEnabled`. |
| `deploy.dapr` | DaprComponents | `new DaprComponents {}` | Dapr sidecar toggles — app-wide, not per-pool. Emitted under `dapr:` when any component is enabled (or `customComponents` is non-empty). `objectstore` defaults to `true`, so every `deploy` block emits one by default. |
| `deploy.overrides` | Mapping<String, Any> | `{}` | Global escape hatch. Deep-merged on top of the rendered `deploy:` block after first-pool `overrides`. |
| `deploy.pools` | Mapping<KebabCase, Pool> | `{}` | Named worker-pool map. Pool keys must be lowercase kebab-case and match `@task(pool="…")` in Python. When non-empty, emits `deploy:` (synthesised from the first pool), one `deploy.workerPools[]` entry per pool after the first, and the top-level `pools:` mirror. See [What `deploy.pools` generates](#what-deploypools-generates). |

**Pool class:**

```pkl
class Pool {
  replicaCount: Int? = null     // static replica count (ignored when keda.enabled = true)
  keda: KedaConfig = new KedaConfig {}
  resources: ResourceConfig? = null
  vpa: VpaConfig? = null        // per-pool VPA; the chart gates a pool's VPA on THIS block alone
  env: Mapping<String, String> = new Mapping {}
  envOverrides: Mapping<String, Mapping<String, String>> = new Mapping {}
  overrides: Mapping<String, Any> = new Mapping {}  // deep-merged last (escape hatch)
}
```

There is deliberately no `taskQueue` field — see [What `deploy.pools` generates](#what-deploypools-generates).

**DaprComponents:**

```pkl
class DaprComponents {
  objectstore: Boolean = true   // required by the SDK — keep it on
  secretstore: Boolean? = null  // unset: true when the app resolves credentials
  statestore: Boolean = false
  eventstore: Boolean = false
  subscription: Boolean = false
  configurationstore: Boolean = false
  lock: Boolean = false
  customComponents: Mapping<String, Any> = new Mapping {}
}
```

`objectstore` is the deployment object store, and the SDK requires it: worker and
handler startup fails with `DeploymentObjectStoreMissingError` when the atlan-app
chart omits the component, which it does when `atlan.yaml` carries
`deploy.dapr.objectstore: false`. It therefore defaults to `true`, and conformance
rule K029 flags a contract or `atlan.yaml` that sets it to `false`.

What changes in the generated `atlan.yaml`:

- Every contract with a `deploy` block now emits a `dapr:` block with
  `objectstore: true`, even when it sets no Dapr toggle. The Local Marketplace
  deployer fills each component `atlan.yaml` leaves out with its own default —
  `true` for `objectstore` and `secretstore`, `false` for the rest — but honours
  every value the block states. So a rendered `false` switches a component off
  even where the deployer's default would have turned it on.
- `dapr { secretstore = true }` (any other component enabled) emits
  `objectstore: true`. Earlier toolkit releases emitted `objectstore: false`
  here, which left the app unable to start.
- An explicit `objectstore = false` is rendered as written when another Dapr
  component is enabled (or `customComponents` is non-empty), and conformance
  rule K029 flags it in `atlan.yaml`. With all other Dapr fields at their
  defaults, no `dapr:` block is emitted, so `objectstore = false` does not
  appear in `atlan.yaml`; K029 still flags the explicit value in the source
  contract.

`secretstore` is the Dapr secret store the SDK resolves every credential through
(preflight, `resolve_credential_raw`, `context.get_secret`). Leave it unset and
the toolkit renders `true` when the app resolves credentials and `false`
otherwise. "Resolves credentials" means `hasCredentialConfig` (on by default,
off for `type = "system"`) or a non-empty `additionalCredentialConfigs`, on the
app or on any entrypoint's contract, so a bundle root with
`hasCredentialConfig = false` whose entrypoints carry credentials still gets the
store. An explicit value is rendered as written. Conformance rule K030 flags an
explicit `false`, or a `secretstore: false` in `atlan.yaml`, on an app that
resolves credentials: without the store every credential lookup fails with HTTP
500.

Toolkit releases between the `objectstore` default change and this default
rendered `secretstore: false` for every contract with a `deploy` block, so a
credential app regenerated on one of them lost its secret store. Bump the
toolkit and regenerate, or pin `dapr { objectstore = true; secretstore = true }`.

**KedaConfig:**

```pkl
class KedaConfig {
  enabled: Boolean = true
  minReplicaCount: Int = 0
  maxReplicaCount: Int? = null  // replica ceiling; omit to inherit the chart's chain
  cooldownPeriod: Int? = null  // seconds to wait after queue drains before scaling to zero
  temporal: KedaTemporalConfig = new { targetQueueSize = 5 }
}
class KedaTemporalConfig { targetQueueSize: Int }
```

`targetQueueSize` must be set via `keda.temporal.targetQueueSize` — in a generated `workerPools[]` entry it lands flat, as `keda.targetQueueSize`, because that is the shape the chart reads. `cooldownPeriod` and `maxReplicaCount` are omitted from the rendered output when not set (Helm chart defaults apply).

**ResourceConfig:**

```pkl
class ResourceConfig {
  requests: Mapping<String, String>
  limits: Mapping<String, String>
}
```

**VpaConfig:**

```pkl
class VpaConfig {
  enabled: Boolean = false
  updateMode: String? = null   // "Off" | "Initial" | "Recreate" | "Auto"
  minAllowed: Mapping<String, String>
  maxAllowed: Mapping<String, String>
}
```

`updateMode` is constrained to the four casings the Kubernetes VPA accepts, so a contract cannot emit the lowercase `off` that YAML 1.1 loaders coerce to boolean `false`.

Two chart behaviours to know when setting this on a `Pool`:

- A pool's VPA is gated on **its own** `enabled`. The chart does not fall back to an app-level VPA flag, so a pool that omits this block is never clamped.
- `maxAllowed` is swapped as a **whole dict** at each chart fallback step, not merged key-by-key. Declaring only `memory` leaves cpu on the chart default (`2000m`), not on any app-level value.

Example — two pools, hot always-on + cold scale-to-zero. `hot` is first, so it is the app's main worker; `cold` becomes a dedicated `workerPools[]` entry:

```pkl
deploy = new DeployConfig {
  pools {
    ["hot"] = new Pool {
      keda { minReplicaCount = 1; cooldownPeriod = 300 }
    }
    ["cold"] = new Pool {
      keda { minReplicaCount = 0; maxReplicaCount = 4; cooldownPeriod = 30 }
      vpa = new VpaConfig {
        enabled = true
        updateMode = "Auto"
        maxAllowed { ["cpu"] = "2"; ["memory"] = "4Gi" }
      }
    }
  }
}
```

Example — single pool with Dapr sidecars and a VPA:

```pkl
deploy = new DeployConfig {
  dapr { objectstore = true; secretstore = true }
  pools {
    ["default"] = new Pool {
      keda { enabled = true; minReplicaCount = 1; temporal { targetQueueSize = 10 } }
      resources = new ResourceConfig {
        requests { ["cpu"] = "500m"; ["memory"] = "1Gi" }
        limits { ["cpu"] = "2"; ["memory"] = "4Gi" }
      }
      vpa = new VpaConfig { enabled = true; updateMode = "Auto" }
      env { ["LOG_LEVEL"] = "INFO" }
    }
  }
}
```

Use the typed `vpa` field rather than `overrides`: the chart key is `vpa`, and an `overrides` entry naming anything else is silently ignored at render.

For the single-pool case use key `"default"`. See `examples/deploy/` for the full single-pool example and `examples/pools/` for the two-pool example.

### System Apps

A system app runs only inside a tenant and is started by other apps' DAG nodes (popularity, publish, query intelligence, ...). It has no marketplace card. Set `type = "system"`:

- `marketplaceCard` and `hasCredentialConfig` default to `false`.
- `atlan.yaml` keeps `type: system` but carries **no `entrypoints` block**. Downstream reads an entrypoint with no `marketplace_card` key as a card, so no block is the only shape that cannot surface one. This matches the hand-written `atlan.yaml` of existing system apps. Exception: a system bundle whose entrypoint contracts declare `schedules` or `events` renders the block, listing only those entrypoints, each with `marketplace_card: false`; see "System app triggers" under [Multi-Entrypoint Bundle](#multi-entrypoint-bundle).
- `marketplaceCard = true`, a `packageId` (app-level or on any `Entrypoint`), or `Entrypoint.marketplaceCard = true` fails at `pkl eval`: a system app never renders a card, so they would be dropped silently.

What does **not** change:

- `manifest.json` and the workflow configmap still follow `uiConfig`. A system app with a setup form keeps it; one without renders no manifest (a system bundle's trigger-only entrypoint renders one; see [Trigger-only contracts](#trigger-only-contracts-no-setup-form)).
- `_input.py` is rendered from `uiConfig`, from `inputs` (below), or both. A system app's input class extends the SDK's `Input` rather than `ExtractionInput`.
- `_e2e_base.py` extends `SystemAppE2ETest` and omits the `argo_*` names and `app_service_url`; see [E2E Test Harness](#e2e-test-harness).
- Hiding the app's own listing is the Global Marketplace App row's `is_system_app` flag. Only a GM admin sets it, so the toolkit does not emit it.

See `examples/system-app/`.

### System App Inputs

Every `_input.py` field is an `InputField` from `src/Inputs.pkl`, rendered by one renderer. A `uiConfig` widget derives its field: `TagsInput` becomes `ListField { items = new StringField {} }`, `NumericInput` becomes `IntField { default = 0 }`, and so on, so a type renders the same way wherever it was declared.

A system app's inputs are the args its callers' DAG nodes pass, so there is no `uiConfig` to derive them from. Declare them in `inputs`, keyed by the arg name callers send (snake_case, used as-is). The toolkit renders them into `app/generated/_input.py` as `AppInputContract(Input)`. The app imports that class, subclassing it to add validators or properties, instead of hand-maintaining its own model.

```pkl
inputs {
  ["connection_qualified_name"] = new StringField { required = true }
  ["window_days"] = new IntField { default = 30; min = 1 }
  ["lake_provider"] = new EnumField { values { "local"; "aws"; "gcp"; "azure" }; default = "local" }
  ["include_filter"] = new MapField { values = new ListField { items = new StringField {} } }
  ["column_mapping"] = new ObjectField {
    className = "ColumnMapping"
    fields { ["query_id"] = new StringField { default = "QUERY_ID" } }
  }
}
```

| Field class | Renders | Notes |
|---|---|---|
| `StringField` | `str` | |
| `IntField` / `FloatField` | `int` / `float` | `min` / `max` render `ge=` / `le=`. A `default` outside them fails at `pkl eval`: the generated model does not validate defaults, so it would reach the app unchecked. |
| `BoolField` | `bool` | |
| `EnumField` | `Literal[...]` | `default` must be one of `values`. |
| `ListField` | `Annotated[list[T], MaxItems(n)]` | `items` is a scalar field; `maxItems` defaults to 1000. Default elements are checked against `items`, bounds included. |
| `MapField` | `Annotated[dict[str, V], MaxItems(n)]` | `values` is a scalar field or a `ListField`. Its only default is `{}`. |
| `ObjectField` | its own model class | `className` must be unique. `extra="forbid"` by default; `allowExtra = true` renders `extra="ignore"`. |
| `ConnectionRefField` / `FileReferenceField` / `TreeSelectionField` | the SDK types of the same name | `FileReferenceField` is the way to hand over large or binary payloads. |
| `JsonObjectField` | `Annotated[dict[str, Any], MaxItems(n)]` | Opaque. Exists for widgets that post free-form JSON; `inputs` refuses it. |

Every field also takes `doc` (rendered as a docstring), `required`, `nullable` (renders `T | None`), `lifecycle` / `lifecycleMessage` (as on widgets) and `coerceJsonString` (also accept the value as a JSON-encoded string, via one generated `field_validator`).

**Defaults** resolve in one order for every field:

1. `required = true`: no default.
2. An explicit `default`.
3. `nullable = true`: `None`.
4. The type's natural empty value: `[]`, `{}`, or an object with every field at its default.

A scalar that reaches step 4 fails at `pkl eval`. It has no natural empty value, and inventing one (`""`, `0`) would hide a missing argument.

**What changes:** `_input.py` and `app/generated/__init__.py` are emitted when `inputs` is non-empty, even with no `uiConfig`.

**What does not:** `manifest.json` and the workflow configmap follow `uiConfig` (or `schedules` / `events`, for a [trigger-only contract](#trigger-only-contracts-no-setup-form)), so declaring inputs never creates a manifest. The publish-step scaffold fields (`output_dir`, ...) are added only for an app that renders a manifest.

**Refused at `pkl eval`:**

- `inputs` on a non-system app. No manifest arg would pass them, so every run would see only their defaults.
- `inputs` on a multi-entrypoint bundle root, which renders no `_input.py`.
- A key that is also a `uiConfig` field, or that the generated class already declares (base, credential, publish or streaming fields).
- Two different `ObjectField`s with the same `className`, or a `className` that would shadow a name `_input.py` declares or imports (`Input`, `AppInputContract`, `Field`, `ConnectionRef`, ...).
- A field name or `className` that is a Python keyword (`class`, `lambda`, `None`, ...).
- A `JsonObjectField`, at any depth. Declare the shape with an `ObjectField`, or a `MapField` of a known value type.

### System App Input Contract

A system app has no manifest of its own: each caller declares the app's DAG node. Hand-written node classes such as `PopularityNode` restate the app's args and drift from them. A system app with `inputs` therefore also renders `contract/generated/input.pkl`: the node class callers add to their `extraNodes`, with one typed property per input.

**Planned, not yet available:** the file's intended home is the toolkit, as `src/system/<name>.pkl`. Any connector, whether internal, public or partner-built, would then import it through the toolkit dependency it already has, and the toolkit version it pins would fix the contract version. `src/system/` and the sync that would fill it do not exist yet, so no published toolkit version contains a `system/` module and the import below does not resolve today. It shows the intended shape:

```pkl
// caller's contract/app.pkl
import "@app-contract-toolkit/system/popularity.pkl" as Popularity

extraNodes {
  ["popularity"] = new Popularity.PopularityNode {
    connectionQualifiedName = "$.extract.outputs.connection_qualified_name"
    windowDays = "{{popularity-window-days}}"
    includeFilter = "{{include-filter}}"
    dependsOn { "qi" }
  }
}
```

How each input becomes a property:

| Input | Property |
|---|---|
| Name | camelCase of the arg name (`window_days` → `windowDays`), rendered under the arg name. A Pkl keyword is quoted with backticks. |
| `required = true` | No default: a caller that does not set it fails to render. Adding a required input to the app fails every caller's render until the caller sets it. |
| Otherwise | Nullable, default `null`, and rendered only when set; the app applies its own default. |
| `nullable = true` | Also accepts `new App.ExplicitNull {}`, which sends the arg as `None`. An unset property cannot: it omits the arg. A required nullable input stays required. |
| `StringField` | `String` |
| `IntField` / `FloatField` | `Int` / `Number`, with `min` / `max` as a constraint |
| `BoolField` | `Boolean` |
| `EnumField` | A union of its string values |
| `ListField` / `MapField` | `Listing<T>` / `Mapping<String, V>`, length-bounded by `maxItems` |
| `ObjectField` | A generated class of the same `className`, rendered to its wire mapping |
| `ConnectionRefField` / `FileReferenceField` / `TreeSelectionField` | `DagRef` only: these values come from upstream nodes at run time |
| `lifecycle` not `active` | `@Deprecated`, with `lifecycleMessage` |

Every non-string property also accepts a `DagRef`: an upstream node's output (`$.extract.outputs.x`) or an exact workflow parameter placeholder (`{{window-days}}`). Because the property type is a union, a literal collection or object is written with `new` (`typesToIgnore = new Listing { "SHOW" }`), not amended in place.

The node takes `appName = name`, `workflowType` (or `name`), `taskQueue = "<taskQueuePrefix>-{deployment_name}"` and `displayName` from the app's contract. In a system bundle, `appName` and `taskQueue` come from the bundle root instead; see [Multi-Entrypoint Bundle](#multi-entrypoint-bundle). A caller may override any of them, and sets `dependsOn` / `dependsOnCondition` itself.

**Refused:**

- At the caller's render: a missing required input, an undeclared property, any `args` key the app does not declare, a raw `args` entry for one it does (set the property instead), and a value outside its input's type or bounds.
- At the system app's render: an input whose property name would override a node property (`depends_on` → `dependsOn`, or `inputArgs`), two inputs mapping to the same property, and an `ObjectField` whose `className` is the node class or a Pkl type the module uses (`String`, `Listing`, `App`, ...).

**Knobs:** `inputContractClassName` (default: `name` in PascalCase plus `Node`), `inputContractPath` (default `contract/generated/input.pkl`) and `inputContractToolkitImport` (default `../App.pkl`, written for the planned toolkit home `src/system/<name>.pkl`; only a contract that evaluates the file in place changes it). In a multi-entrypoint system app the bundle writes each entrypoint's caller node to `contract/generated/<entrypoint>/input.pkl`; see [Multi-Entrypoint Bundle](#multi-entrypoint-bundle).

**Syncing (planned).** Nothing syncs the file yet. The plan: the copy in the app's repo is the sync source, generated with the app's contract and not evaluated there; when the app releases, its `src/system/<name>.pkl` in the toolkit is replaced with that copy, never edited by hand, so the toolkit always carries a contract the app generated. Because a caller's toolkit version would fix the contract it renders against, while a tenant runs whatever app version is installed, a system app keeps its inputs backward compatible: no removed or retyped input and no new required input. The toolkit does not compare one release's inputs with the last. The app repo's `B005` conformance rule does, checking the generated `AppInputContract` against its `contract_schema.lock.json`, and it blocks only where that repo's conformance is enforced.

**What does not change:** the toolkit's hand-written nodes (`PopularityNode`, `QueryIntelligenceNode`, `PublishNode`, ...) stay as they are. Until `src/system/` exists and the app's contract is synced into it, callers keep using those hand-written nodes.

### Marketplace Tiles

Two properties control a tile, and each does one thing:

| Property | Decides | Default | Renders |
|---|---|---|---|
| `packageId` | The tile's stable ID | `"@atlan/{name}"` on a single-entrypoint app; null on an `Entrypoint` | `package_id` (omitted when null) |
| `marketplaceCard` | Whether the tile is shown | `true` (`false` on a system app); an `Entrypoint` left unset takes the app-level value | `marketplace_card`, always |

Neither affects the other: hiding a tile keeps its ID, and setting an ID does not show a tile. Both work the same way at app level (single-entrypoint) and on each `Entrypoint` (multi-entrypoint), where the app-level `marketplaceCard` is the default for every entrypoint.

`marketplace_card` is always rendered explicitly because Global and Local Marketplace read a missing key as `true`: an entrypoint without it is a visible tile.

Local Marketplace derives the tile ID from an `@atlan/` package ID (`@atlan/foo` → `atlan-foo`); with no `package_id`, or one outside `@atlan/`, from the app and entrypoint names. The frontend setup route and legacy Argo `app_id` references are keyed on that ID, so changing `packageId` on a published app moves them.

A hidden tile's app is still deployed, routable via `?entrypoint=`, and registered in the Automation Engine; its schedules and events still reconcile.

| To... | Set |
|---|---|
| Hide a single-entrypoint app's tile | `marketplaceCard = false` |
| Hide one entrypoint of a bundle | `marketplaceCard = false` on that `Entrypoint` |
| Hide a whole bundle, showing one entrypoint | app-level `marketplaceCard = false`, and `marketplaceCard = true` on that `Entrypoint` |
| Keep a legacy package ID that is not `@atlan/{name}` | `packageId = "@atlan/sap-hana"` |
| Render no `package_id` (an app that never had one, to keep its derived ID) | `packageId = null` |
| Set a single-entrypoint tile's categories | `categories { "database" }` |

Refused at `pkl eval`, so these properties are the only route:

- `Entrypoint.metadata["marketplace_card"]` or `["package_id"]`.
- `atlanYamlOverrides["entrypoints"]` or `metadata["entrypoints"]`: replacing the rendered block silently drifts from the typed fields.
- An app-level `packageId` or `categories` on a multi-entrypoint app, where it would be ignored.

See `examples/behind-the-scenes` (hidden single-entrypoint app) and `examples/card-split` (one tile shown, one hidden).

### Multi-Entrypoint Bundle

Set `entrypoints` to serve multiple marketplace tiles from one deployment. Per-entrypoint contracts are separate files that each `amend App.pkl`.

| Property | Type | Default | Description |
|---|---|---|---|
| `entrypoints` | Listing<Entrypoint> | `[]` | SDK routing endpoints and their marketplace tiles. When non-empty, enables bundle mode. All entrypoints are routable via `?entrypoint=`; each is a visible tile unless its `marketplaceCard` (or the app-level one) is `false`. See [Marketplace Tiles](#marketplace-tiles). |
| `marketplaceCard` | Boolean | `true` (`false` when `type = "system"`) | Whether the tile is shown; never changes `package_id`. Single-entrypoint: the implicit entrypoint's `marketplace_card`. Multi-entrypoint: the default for every `Entrypoint.marketplaceCard` left unset. See [Marketplace Tiles](#marketplace-tiles). |
| `packageId` | String? | `"@atlan/{name}"` (null for a multi-entrypoint or system app) | Single-entrypoint apps only: the tile's stable ID, rendered as `package_id`; never changes visibility. Set it to keep a legacy package ID; `null` renders none. Refused on a multi-entrypoint app (use `Entrypoint.packageId`) and on a system app. See [Marketplace Tiles](#marketplace-tiles). |
| `emitAtlanYaml` | Boolean | `true` | Emit `atlan.yaml`. |
| `emitGeneratedArtifacts` | Boolean | `true` | Re-export entrypoint contract files. When any entrypoint has a `contract`, also emit an empty `app/generated/__init__.py`, the package marker a single-entrypoint app gets, so `app.generated` is a regular package above the per-entrypoint packages. |
| `emitSnakeCaseInputPackages` | Boolean | `false` | Also emit each hyphenated entrypoint's `_input.py` under an importable `app/generated/<entrypoint_snake>/` package. See [Importable input models](#importable-input-models-for-hyphenated-entrypoints). |
| `extraFiles` | Mapping<String, String\|Resource> | `{}` | Files written verbatim under `app/generated/`. See [Verbatim Files](#verbatim-files-extrafiles). |

**Entrypoint class:**

| Property | Type | Default | Description |
|---|---|---|---|
| `name` | String | required | SDK entrypoint key and generated subfolder (`crawler`, `miner`). |
| `displayName` | String | `name.capitalize()` | Card display name. |
| `description` | String? | null | Card description. Falls back to the app-level `shortDescription` when null. |
| `iconUrl` | String? | null | Card icon URL. Falls back to the app-level `iconUrl` when null. |
| `type` | String | `"connector"` | Card type. |
| `source` | String? | null | Source slug. |
| `sourceCategory` | String? | null | Source category. |
| `categories` | Listing\<String\> | `[]` | Marketplace category tags for this entrypoint. |
| `docsUrl` | String? | null | Documentation URL. Falls back to the app-level `docsUrl` when null. |
| `packageId` | String? | null | The tile's stable ID (e.g. `"@atlan/qlik-sense"`), rendered as `package_id`; never changes visibility. Null renders none, and Local Marketplace derives the ID from the app and entrypoint names. Set it to keep a legacy Argo package's ID so setup routes and old `app_id` references keep resolving; setting it on an entrypoint that never had one moves its tile ID. |
| `marketplaceCard` | Boolean? | null (takes the app-level `marketplaceCard`) | Whether this entrypoint's tile is shown; never changes `package_id`. Always rendered as `marketplace_card`. Set `false` for a background entrypoint users should not open. A system app may not set `true`. |
| `e2eOverrides` | E2EOverrides | `{}` | E2E-harness-only overrides for a bundle entrypoint. Optional `connectorShortName`, `argoPackageName`, `argoTemplateName`, `connectorConfigName`, `connectionType` and `connectionCategory` replace the values generated into `app/generated/<entrypoint>/_e2e_base.py`; an unset field keeps the derived value. Changes no other generated file: not `atlan.yaml`, the manifests or the marketplace card. Use it when an entrypoint's e2e identity can't be derived, e.g. its name matches no `argoPackageNames` leaf and `packageId` would re-key the card. `requiredDagNodes` (default `null`) replaces the derived `required_dag_nodes`: see [Required DAG nodes](#required-dag-nodes). |
| `contract` | Typed? | null | The entrypoint's `App.pkl` contract whose `output.files` are emitted. |
| `extraFiles` | Mapping<String, String\|Resource> | `{}` | Files written verbatim under `app/generated/{name}/`, for example a tile with no `contract` whose forms and manifest are hand-maintained. Written whether or not `emitGeneratedArtifacts` is set. See [Verbatim Files](#verbatim-files-extrafiles). |

Bundle output layout:
```
atlan.yaml                              # bundle-level (entrypoints listed)
app.yaml
app/generated/
├── __init__.py                         # package marker (empty), as in single-entrypoint mode
├── atlan-connectors-{shared}.json      # hoisted from entrypoints, deduped by filename
├── {entrypoint1}/
│   ├── __init__.py
│   ├── {name}.json
│   ├── manifest.json
│   └── _input.py
└── {entrypoint2}/
    └── ...
```

Credential files are hoisted by matching `connectorConfigName`. If two entrypoints produce the same filename with different content, generation fails — use unique `connectorConfigName` values for genuinely different credentials.

**Per-entrypoint input class names:** in a bundle, each entrypoint's `_input.py` declares its class as `<PascalCase(entrypoint name)>AppInputContract` (`crawler` → `CrawlerAppInputContract`, `query-miner` → `QueryMinerAppInputContract`; `-` and `_` both split words) and ends with `AppInputContract = <that class>`, so existing `from app.generated.<entrypoint>._input import AppInputContract` imports keep working. Give each entrypoint a distinct class name so tools that key contracts by class name (the conformance contract ledger) do not conflate them; import the unique name in new code. Generation fails when two entrypoints map to the same class name (`foo-bar` and `foo_bar`) or a name does not start with a letter. Single-entrypoint contracts are unchanged: `app/generated/_input.py` still declares `class AppInputContract` and emits no alias.

**Per-entrypoint e2e expectations:** each entrypoint's `_e2e_base.py` sets `required_dag_nodes` to the nodes that must succeed for a run to pass: `"extract"` when the entrypoint runs an extract node, and `"publish"` when it publishes. Both are read from the DAG the contract generates, built-in step or `extraNodes` entry alike. An entrypoint that sets `pipeline { extract = null }` and declares its own `extraNodes["extract"]` (for example an `ActivityNode` calling `execute_workflow`) gets `("extract",)`, the same as the built-in step; before, it got `()`, so the suite required no node to succeed. `publish` already counted an `extraNodes["publish"]` override. Only `_e2e_base.py` changes: the manifest and every other file are the same. An entrypoint with neither node still gets `()`. Other node ids are never required, because Automation Engine may legitimately skip them.

#### Importable input models for hyphenated entrypoints

A bundle writes each entrypoint's files under its kebab-case wire name, for example `app/generated/policy-sync/`. A hyphen cannot appear in an `import` statement, so app code cannot import that `_input.py` with static typing (an `importlib` assignment is not a valid type annotation for pyright, and a subclass of an `importlib` base is `Any`). Set `emitSnakeCaseInputPackages = true` on the bundle root when the app's own code imports its generated input models.

Default: `false`, which leaves every generated file unchanged.

With `true`, for each entrypoint whose name contains a hyphen and whose contract renders an `_input.py`:

- `app/generated/<entrypoint_snake>/_input.py` is added, byte-identical to `app/generated/<entrypoint>/_input.py` (`policy-sync` → `policy_sync`), with an empty `app/generated/<entrypoint_snake>/__init__.py`. App code imports `from app.generated.policy_sync._input import PolicySyncAppInputContract`.
- `app/generated/<entrypoint>/__init__.py` is no longer emitted. It marked a package that no `import` statement can name, and ruff's default rules reject it (N999, invalid module name).

Unchanged: every other file in the kebab-case dir, including its `_input.py`, which conformance K004 checks, and the manifest and configmaps the SDK reads there by file name. The snake_case dir holds no `manifest.json`, so tools that list entrypoints by manifest (the SDK's generated-tree readers, conformance's entrypoint scans) do not count it.

Skipped: a name with no hyphen (already importable), an entrypoint with no `contract` or whose contract renders no `_input.py`, and a UI-less system entrypoint, whose dir is already snake_case.

Caveat: the SDK's input-contract resolvers (`_published_input_contract`, `_marketplace_entrypoint_contract`) try `app.generated.<entrypoint_snake>._input` first. An entrypoint that was served its runtime input type, because no generated module was importable, is served the generated `AppInputContract` once this is on. Compare `/workflows/v1/input-contract` before and after. The setting replaces a `contract/post-generate.sh` step that moves each `_input.py` into `app/<entrypoint_snake>/`.

Refused at `pkl eval`: on a single-entrypoint app, whose `app/generated/_input.py` already imports as `app.generated._input`, and with `emitGeneratedArtifacts = false`, which emits no entrypoint files.

See `examples/snake-input-packages`.

**System bundles (FND-3563):** a bundle entrypoint is a *UI-less system entrypoint* when its contract (or the bundle root) sets `type = "system"` and the contract declares no `uiConfig`. Only these entrypoints change layout; every other entrypoint renders byte-for-byte as before.

- Its files go to `app/generated/<entrypoint_snake>/` (`usage-analysis` → `usage_analysis`), so `from app.generated.usage_analysis._input import UsageAnalysisAppInputContract` imports. A hyphen-free name is unchanged. The SDK already imports `app.generated.<entrypoint_snake>._input`. The SDK's artifact-schema readers (`validation.sources.artifact_schema_paths` and the registration-time guard) look for `artifact_schemas.json` under the wire-name dir, then the snake_case dir. Conformance K016 does not check these entrypoints: it only sees entrypoint dirs that hold a `manifest.json`.
- Its caller node goes to `contract/generated/<entrypoint>/input.pkl` instead of `app/generated/<entrypoint>/contract/generated/input.pkl`. This also applies to a system sub-contract that has a `uiConfig`; that entrypoint otherwise keeps its wire-name dir, because the SDK reads its manifest and form under the wire name. Each sub-contract's `inputContractToolkitImport` default (`../App.pkl`) is written for its own planned toolkit home, `src/system/<contract name>.pkl`, as for a single-entrypoint system app.
- Its caller node takes `appName` from the bundle root's `name` and `taskQueue` from the root's `<taskQueuePrefix>-{deployment_name}` (default `atlan-<root name>-{deployment_name}`), not from the sub-contract. A system bundle is one App class, run by one worker on one queue for every entrypoint, so a node that names the sub-contract would route to an app and queue that nothing serves. `workflowType` still comes from the sub-contract: set `workflowType` there to keep a legacy name such as `KeifuWorkflow`. The file's header and planned toolkit home (`src/system/<contract name>.pkl`) still name the sub-contract.
- Any system entrypoint's `_e2e_base.py` (with or without a `uiConfig`) extends `SystemAppE2ETest` and names no `argo_*`, `app_service_url` or `connector_config_name`: `type` decides the base class, as for a single-entrypoint system app. A UI-less one also has no `manifest_path`, `required_dag_nodes` or `expect_*` lines (it has no manifest or extract/publish DAG), a comment telling the suite to set `manifest_path` and `required_dag_nodes`, and `entrypoint = "<entrypoint>"`.

See [`examples/system-bundle/`](examples/system-bundle/).

**System app triggers:** a system bundle whose entrypoint contracts declare `schedules` or `events` renders an `entrypoints` block in `atlan.yaml`. Local Marketplace learns an app's entrypoints only from that block, and reconciles a trigger only for an entrypoint it knows, so without the block those triggers would never be created. The block lists only the trigger-bearing entrypoints: the others are started by callers' DAG nodes (`?entrypoint=`) and may have no manifest for the reconciler to fetch. Each listed entrypoint renders `marketplace_card: false` and no `package_id`, so no card appears. Every entrypoint's `manifest.json` is rendered against the bundle's `taskQueuePrefix`, replacing the sub-contract's own: one worker on the bundle's queue serves every entrypoint, and the served-manifest stamp rewrites only the app's own `atlan-<name>-{deployment_name}` queue. A system app with no trigger-bearing entrypoint still renders no block, so existing system apps are unchanged. Refused at `pkl eval`:

- `schedules` / `events` on the system app's own root contract (single-entrypoint or bundle root): its `atlan.yaml` carries no root entrypoint, so they would never be reconciled. Declare them on an entrypoint's `contract`. Checked when `atlan.yaml` renders (or from `output` when `emitAtlanYaml = false`), so the same system sub-contract is accepted inside a bundle. A sub-contract that itself sets `emitAtlanYaml = false` and declares triggers is refused too.
- Triggers on an entrypoint whose contract renders no `manifest.json`: triggers render only into the manifest, so they would be dropped. A trigger-only contract (no `uiConfig`) renders one, so it is accepted.
- A trigger-bearing entrypoint whose `type` is `system` (GM and CI publish reject it) or `connector` (the default): set `type = "utility"` or another allowed non-connector type (`miner`, `orchestrator`, `custom`).
- `emitAtlanYaml = false` with trigger-bearing entrypoints: the block that carries them would be suppressed.
- `emitGeneratedArtifacts = false` with trigger-bearing entrypoints: their `manifest.json` files would not be emitted, so Local Marketplace could not fetch them.

See [`examples/system-triggers/`](examples/system-triggers/).

### Verbatim Files (`extraFiles`)

Two properties write hand-maintained files under `app/generated/` unchanged. They
replace a `contract/post-generate.sh` step that runs `cp contract/<file> app/generated/`.

| Property | Where the path is relative to |
|---|---|
| `extraFiles` (app level) | `app/generated/`. On an entrypoint's `contract` in a bundle, the file moves with the rest of that contract's files to `app/generated/<entrypoint>/`, and like them it is not written when the bundle sets `emitGeneratedArtifacts = false`. |
| `Entrypoint.extraFiles` | `app/generated/<entrypoint>/` (`<entrypoint_snake>/` for a UI-less system entrypoint). Use it for an entrypoint with no `contract`. |

**Default.** Empty. An empty mapping leaves the output byte-identical.

**Values.** `Mapping<String, String|Resource>`:

- a `Resource` from `read("path")`: its bytes are written unchanged. `read`
  resolves a relative path against the module that calls it, so a call in
  `contract/crawler.pkl` reads `contract/<path>`;
- a `String`: the file's content. A path string is content too, so
  `["x.json"] = "contract/x.json"` writes the text `contract/x.json`. Use `read`.

To copy a directory, iterate a glob read:

```pkl
extraFiles {
  for (path, resource in read*("tiles/airflow/*.json")) {
    [path.split("/").last] = resource
  }
}
```

**Use it for** files the toolkit cannot generate yet. Each case below is a migration pattern, not the target design. Prefer a typed property whenever one covers the file, and expect these to move to typed properties as the toolkit gains them:

- a hand-written credential form, with `hasCredentialConfig = false` so the
  toolkit generates none;
- a hand-maintained tile, an entrypoint with no `contract`, whose setup form,
  credential config and manifest are files under `contract/`;
- the `app/generated/__init__.py` of a bundle whose entrypoints have no
  `contract` (`["__init__.py"] = ""`). When any entrypoint has a `contract`, the
  toolkit emits it (see `emitGeneratedArtifacts`) and declaring it is refused as a
  collision.

**Add-only.** It cannot replace or delete a file the toolkit generates.

- A path that collides with one is refused.
- To ship a hand-written file in place of a generated one, stop the toolkit from
  generating it (for a credential config, `hasCredentialConfig = false`).
- Deleting a generated file is not supported. A hook step that runs `rm` on one
  stays until the toolkit can skip that file.
- Regeneration replaces `app/generated/` wholesale, so removing an entry removes
  its file at the next regeneration.

**Refused at generation:**

- a path that is not a plain relative path. Each segment must be non-empty, must
  not start with `.`, and may use only `A-Z a-z 0-9 . _ -`. That rules out a
  leading `/`, `..`, `.`, `\` and hidden files. For `Entrypoint.extraFiles` the
  entrypoint name, which is the directory, is checked too. So a file cannot be
  written outside its directory;
- a path that collides with a file the toolkit generates. That includes the
  hoisted credential configs and every entrypoint's relocated files. The comparison ignores case,
  since `Manifest.json` overwrites `manifest.json` on a case-insensitive filesystem;
- on an entrypoint's `contract` in a bundle, a file named `_input.py`,
  `_e2e_base.py`, `manifest.json` or the contract's credential config name. The
  bundle rewrites, drops or hoists these by name, so they would not land verbatim.
  Declare them on `Entrypoint.extraFiles` instead;
- the same output path declared twice, across app-level, entrypoint-level and
  entrypoint contract `extraFiles`. For example, app-level `extraFiles["tile/x.json"]`
  and the `tile` entrypoint's `extraFiles["x.json"]`.
- a `.json` file whose name (stem) another JSON file under `app/generated/`
  already uses, with different content. This is checked bundle-wide, entrypoint
  contracts' `extraFiles` included (`manifest.json` excepted). The SDK serves
  `/workflows/v1/configmap/{stem}` from the first `app/generated/**/<stem>.json`
  it finds, so two such files would make the served one depend on filesystem order.

**Caveat: a verbatim JSON file can be picked as a setup form.** The SDK treats
every `*.json` directly in `app/generated/` (single-entrypoint) or
`app/generated/<entrypoint>/` as a candidate setup form, except `manifest.json`,
`artifact_schemas.json` and the `atlan-connectors-` / `csa-connectors-` credential
stems. It serves the candidate named for the entrypoint, then the only candidate,
and otherwise the alphabetically first. So a JSON file that is not a form, written
beside a form whose name does not identify the entrypoint, can be served as the
setup form. Give such data files another extension, or put them in a
subdirectory (`queries/tables.sql`, `data/x.json`).

**Migrating a `cp` hook:**

| Hook step | Contract |
|---|---|
| `cp contract/atlan-connectors-x.json app/generated/` | `extraFiles { ["atlan-connectors-x.json"] = read("atlan-connectors-x.json") }` in `contract/app.pkl`, plus `hasCredentialConfig = false` on the contract that would generate it |
| `cp contract/tiles/t/*.json app/generated/t/` | `Entrypoint.extraFiles` on entrypoint `t`, with the glob read above |
| `touch app/generated/__init__.py` (bundle) | Nothing when an entrypoint has a `contract`: the toolkit emits it. Otherwise `extraFiles { ["__init__.py"] = "" }` on the bundle root |

Delete the step, regenerate, and check that `app/generated/` is unchanged. Before
this property, a contract could amend `output { files { ... } }` with `read()`
directly. That still works but is not supported. It checks nothing, so it can
silently replace a generated file or write outside `app/generated/`. It has no
per-entrypoint placement, and it breaks if the toolkit's `output` changes. Move
such amends to `extraFiles`.

Example: `examples/extra-files/`.

#### Required DAG nodes

Each bundle entrypoint's `_e2e_base.py` names `required_dag_nodes`: the DAG nodes that must genuinely succeed for an e2e run to pass. The harness's DAG gate tolerates a Skipped node everywhere else and refuses an empty tuple at setup, because a run whose nodes never started would otherwise pass. The value is chosen in this order:

1. `Entrypoint.e2eOverrides.requiredDagNodes`, when set, verbatim.
2. `extract` and/or `publish`, when the entrypoint's pipeline has them: `("extract", "publish")` for a crawler, `("extract",)` for a miner. `qi`, `popularity`, `lineage-*` and `notifications` are left out; AE may legitimately skip them.
3. With neither step, a DAG of exactly one node requires that node: `("compute",)`. The toolkit's own `notifications` node counts, so one custom node plus `notifications = true` falls through to 4.
4. Otherwise `()`, with a comment asking for `e2eOverrides.requiredDagNodes` or a suite override. No rule can tell which of several custom nodes must succeed: the last node is often a notification that may be skipped, and "every node" fails on fan-out nodes that legitimately skip.

`requiredDagNodes` defaults to `null`. Every name must be a node of the entrypoint's generated DAG (a key of its `manifest.json` `dag`), listed once, and the listing may not be empty; otherwise `pkl eval` fails and names the DAG's nodes. It is refused on a contract with no `uiConfig`, which generates no manifest to check it against; that suite sets `manifest_path` and `required_dag_nodes` itself (for a UI-less system entrypoint, to a caller's fixture DAG). All four refusals fire before any file is written. It changes only the `required_dag_nodes` line (and its comment), never the DAG, `expect_connection`, `require_nonempty_assets` or `expect_lineage`. A single-entrypoint root accepts it too (`App.e2eOverrides.requiredDagNodes`); unset, that base names no `required_dag_nodes` and the harness default `("extract", "publish")` applies.

Caveats:

- The harness reads `required_dag_nodes` only when `expect_lineage` is False. With lineage expected it requires every node to succeed, so the field cannot narrow a lineage-producing entrypoint's gate.
- The harness refuses an empty tuple from the SDK release that ships FND-6185. On an older SDK, `()` passes the gate without checking any node.

```pkl
new Entrypoint {
  name = "export"
  e2eOverrides { requiredDagNodes { "post_fetch" } }   // fetch → post_fetch → notify
  contract = Export
}
```

See [`examples/dag-required-nodes/`](examples/dag-required-nodes/).

### Other App.pkl Properties

| Property | Type | Default | Description |
|---|---|---|---|
| `workflowConfigName` | String | `name` | Workflow configmap name / output filename. |
| `workflowConfigAliases` | Listing<String> | `[]` | Extra file names for the workflow config: each writes a byte-identical copy to `app/generated/<alias>.json` (`app/generated/<entrypoint>/<alias>.json` in a bundle), so a legacy configmap name still resolves on the SDK's configmap route. The copy's `id` stays `workflowConfigName` (the route matches the file stem and serves only `config`). Each alias is one more setup form in the directory: when no single file names the entrypoint, the SDK serves the alphabetically first with a warning (the copies are identical). Refused on a bundle root, with no `uiConfig`, and for a name that is not lowercase kebab-case, starts with `atlan-connectors-` / `csa-connectors-`, is `manifest`, repeats, or collides with the workflow or a credential config. |
| `credentialFieldName` | String? | `"{name}_credential"` | Credential ref field in Input class. Null to omit. |
| `atlanYamlOverrides` | Mapping<String, Any> | `{}` | Deep overrides applied to the rendered `atlan.yaml` after typed fields and `metadata`. May not set `entrypoints`, and neither may `metadata` (both refused at `pkl eval`): the typed fields render that block. See [Marketplace Tiles](#marketplace-tiles). |
| `manifestTopLevelArgs` | Mapping<String, String> | `{"credential_guid": "credential-guid", "connection": "connection"}` | Explicit top-level extract args. |
| `publishTagPipelineEnabled` | Boolean\|String? | auto | Value for `PublishNode`'s `tag_pipeline_enabled`. Auto-wired when `enable-tags` or `enable-tag-sync` is in the form. |
| `publishTagAttachmentsPrefix` | String? | auto | Value for `PublishNode`'s `tag_attachments_prefix`. |
| `notifications` | Boolean | `false` | Top-level app on/off. When set to `true`, appends a run-level notification node (`NotificationNode`, key `notifications`) that fires when the workflow run reaches any terminal state (success or failure). The node depends on the reserved run-level `workflow_complete` tag (a `DependencyCondition` with no `nodeId`), so AE runs it once per run as a finalizer and dispatches the `notification-app`, which fans alerts to the tenant's enabled integrations and decides delivery per integration (`failureOnly`: failure-only vs. all runs). Also skipped when `extraNodes` defines a `notifications` key. See [NotificationNode](#notificationnode). |

---

### Notification Overview

```pkl
class NotificationNode extends DAGNode {
  displayName = "Notify on workflow completion"
  workflowType = "NotificationWorkflow"
  appName = "notification-app"
  dependsOnCondition = new DependencyCondition { tag = "workflow_complete" }
  args { ["metadata"] { /* run-level templated fields */ } }
}
```

Pre-built run-completion notification node. The toolkit appends it automatically
as `notifications` when an app opts in with `notifications = true`. It
renders `app_name = "notification-app"` and
`task_queue = "atlan-notification-app-{deployment_name}"`, and depends on the
reserved run-level `workflow_complete` tag.

That tag is the only `DependencyCondition` permitted without a `nodeId`: AE treats
a node-less `workflow_complete` condition as a finalizer that evaluates true once
the run reaches **any** terminal state — success or failure — so the node dispatches
once per run carrying the real `$.workflow.status`. The notification app then decides
delivery per integration (`alertsWorkflowChannel.failureOnly`: failure-only vs.
all runs). Any other tag without a `nodeId` is a contract error.

Its `args.metadata` is templated from the run-level context AE injects at
dispatch (`$.workflow.*` and `$.failure.*`): `notification_type`,
`workflow_name`, `workflow_qualified_name`, `workflow_slug`, `status`,
`started_at`, `completed_at`, `duration_ms`, `connector`, `schedule`,
`next_run_time`, `last_runs`, `creator_name`, `modified_by_name`,
`run_details_url`, `workflow_run_guid`, `error_message`, `error_category`,
`suggested_action`, `failed_node_id`, and `failed_activity`. AE provides every
`$.workflow.*` field as an empty default so templates always resolve; the
enrichment activity populates `connector`, `schedule`, `creator_name`, and
`modified_by_name` best-effort for the finalizer node (`next_run_time` /
`last_runs` are wired by a follow-up). On a successful run `$.failure.*` resolves
to empty strings.

To enable, set `notifications = true`. To retarget the alert (different
`appName`/`taskQueue`/args), define `extraNodes["notifications"]`. See
`tests/notifications_test.pkl` and `examples/full/app.pkl`.

### Per-node `app_name` in `inputs.args` (CNCT-93)

Every generated DAG node carries its own `app_name` inside `inputs.args`, equal
to that node's `app_name` (`node.appName`, or the contract `name` for the extract
node). The SDK reads it from the workflow input at runtime and stamps it on every
log line, so a multi-entrypoint bundle attributes its logs to the right
entrypoint (e.g. `powerbi-crawler` / `powerbi-miner`) instead of the connector-level
`ATLAN_APPLICATION_NAME`. This is the value the UI / heracles query a node's logs
by, and it also drives the node's `task_queue`.

**`app_name` is framework-owned — one rule, by surface.** An author may set it at
**contract time** — via `DAGNode.appName`, or `args["app_name"]` on a hand-written
node — and that value is honored. A **tenant-facing form field may never supply
it**: a `uiConfig` property whose Python name is `app_name` is a **generation
error**.

The two surfaces differ because of *when* the value is fixed. A contract-time value
is a constant the app author chose and can be reviewed in the diff. A `uiConfig`
property is substituted at dispatch from whatever the tenant typed into the setup
form, so it cannot be relied on to match the node's identity — and log attribution
does depend on that match (a mismatch strips failure logs from the Workflow Center;
HYP-1678). Rather than silently discard such a field and leave a dead widget on the
form, the toolkit refuses to generate and tells you to rename it.

*Contract-time (honored).* The stamp is **guarded** exactly like the feature-flag
keys (`tag_pipeline_enabled`, `tag_attachments_prefix`): if a node's `args` already
sets `app_name`, that author-supplied value is **respected** and the node-derived
value is not emitted. The guard also prevents a hard Pkl `Duplicate definition of
member` error that an unconditional stamp would raise on that collision. In the
common case (no author `app_name`) the node's own `app_name` is stamped. Prefer
setting `node.appName` over hand-writing `args["app_name"]`, so the args value and
the node's top-level `app_name` (and its `task_queue`) stay in agreement — a
mismatch misattributes the node's logs.

*Form field (rejected).* The extract node's `app_name` is the contract `name`, and
it is authoritative. A `uiConfig` property named `app-name` / `app_name` fails
generation with an explicit error naming the offending property. Rename the field
(e.g. `source-app-name`); if you meant to change the node's log identity, set
`name` or `node.appName` instead.

`app_name`, `correlation_id` and `workflow_slug` are also **framework-populated input
fields**: all are declared on the SDK's base `Input`, so — like `workflow_id` — they are
skipped by `_input.py` codegen and never redeclared from a `uiConfig` property.

> **`appName` must match `taskQueue`.** `appName` and `taskQueue` are independent
> properties; a raw `DAGNode` defaults `appName` to `"automation-engine"`. If you
> set `taskQueue` to run a node on a specific worker (e.g. the connector's own
> worker) you **must** set `appName` to match — otherwise the node stamps
> `app_name: "automation-engine"` while running elsewhere, and its logs
> misattribute to AE. When `taskQueue` is left unset it is derived from `appName`,
> so the two stay consistent automatically.

---

## FieldSpec — Credential Field Definition

Aligned with `application_sdk.credentials.types.FieldSpec`.

```pkl
class FieldSpec {
  name: String                           // Internal name (JSON key)
  displayName: String                    // UI label (auto from name)
  placeholder: String?                   // Placeholder text
  helpText: String?                      // Tooltip
  required: Boolean = true
  includeRequiredWhenFalse: Boolean = false
  sensitive: Boolean = false             // true → password widget unless fieldType is an upload widget
  fieldType: FieldType = "text"          // text|password|textarea|select|number|checkbox|url|email|inputRepeater|fileUpload|credentialFileInput
  options: Listing<String>?              // For select fields
  optionLabels: Mapping<String, String>? // Display labels for options
  fileTypes: Listing<String>?            // For upload widgets: accepted extensions or MIME types
  fileMetadata: Boolean = true           // For upload widgets: emit metadata JSON mode
  removeBeforeUpload: Boolean = false    // For upload widgets: emit legacy remove-before-upload flag
  defaultValue: String?                  // Pre-filled value; "" renders an explicit empty default
  validationRegex: String?               // Regex pattern
  width: Int = 8                         // Grid: 8=full, 4=half, 2=quarter
  rows: Int?                             // TextInput rows; set 1 for compact pasted-newline fields
  isHidden: Boolean = false              // true → hidden in UI (for fixed-value fields)
  feedback: Boolean?                     // Show validation feedback indicator
  message: String?                       // Inline validation message below field
  validationRules: Listing<Dynamic>?     // Validation rules (e.g., required, min, max)
  byocDisabled: Boolean?                 // Emit BYOCdisabled for frontend credential UIs
  byocDisabledAtRoot: Boolean?           // Emit BYOCdisabled at the property root, after ui (legacy shape)
  addonBefore: String?                   // Fixed text before the input (ui.addonBefore), e.g. "https://"
  uiDisabled: Boolean?                   // ui.disabled (after addonBefore): shown read-only
  conditions: Listing<Condition>?        // Render as "type": "conditional" with these conditions
  includeUiWidget: Boolean = true
  includeUiLabel: Boolean = true
  includeUiHidden: Boolean = true
  includeUiPlaceholder: Boolean = true
  includeUiGrid: Boolean = true
  uiClass: String?
  uiRequired: Boolean?
}
```

Use `isHidden = true` for fields with fixed values that users should never see or edit (e.g., a fixed API host):
```pkl
new FieldSpec { name = "host"; defaultValue = "https://api.example.com"; isHidden = true }
new FieldSpec { name = "port"; fieldType = "number"; defaultValue = "443"; isHidden = true }
```

`addonBefore` renders `ui.addonBefore` (just before `ui.rules`) when non-null:
fixed text shown before the input, such as `"https://"` on a host field that
takes a scheme-less host. It is display only — the submitted value does not
include it, so the app adds the prefix itself. Nothing else changes.

`defaultValue` is rendered whenever it is set, including `""`:
`defaultValue = ""` emits an explicit `"default": ""` on a text field, which
some legacy credential forms carry. Unset emits no `default` key. The value is
also the field's default in the generated `_e2e_credential.py` body.

The `rows` option is emitted under `ui.rows` when non-null. Use it with
`fieldType = "textarea"` for compact multiline-capable fields, for example
`rows = 1` for certificate or key inputs that should remain visually short while
still accepting pasted newlines.

The `includeUi*`, `uiClass`, `uiRequired`, and `includeRequiredWhenFalse`
controls are exact-parity escape hatches for existing hand-authored
configmaps. New apps should normally leave them at their defaults.

### FieldType → Widget Mapping

| FieldSpec Config | Generated Widget |
|---|---|
| `sensitive = true` | `password` |
| `fieldType = "number"` | `inputNumber` |
| `fieldType = "select"` (≤4 options) | `radio` |
| `fieldType = "select"` (>4 options) | `select` |
| `fieldType = "checkbox"` | `checkbox` |
| `fieldType = "textarea"` | `TextInput` |
| `fieldType = "inputRepeater"` | `inputRepeater` |
| `fieldType = "fileUpload"` | `fileUpload` |
| `fieldType = "credentialFileInput"` | `credentialFileInput` |
| Default | `input` |

## ConditionalFieldSpec — Conditional Credential Field

Use for credential fields whose label / placeholder / visibility depends on a compound boolean match over sibling form fields. Emits a `type: "conditional"` property with a `conditions` array (same shape used by sap-s4 / sap-ecc credential configmaps).

```pkl
class ConditionalFieldSpec {
  name: String                           // Internal field name (JSON property key)
  required: Boolean = false
  conditions: Listing<Condition>  // Per-condition overrides (filter or property/value)
  additionalProperties: Dynamic?         // Optional sub-schema for array-valued conditional fields
  defaultValue: Any?                     // Optional default (emitted verbatim)
}
```

Each `Condition` carries either `property` / `value` for a simple match (including booleans for switcher-driven fields) or `filter` for a compound `$and` / `$or` tree evaluated against sibling form fields, plus optional overrides for `ui`, `type`, enum values, required state, and default value. `AuthOption.fields`, `AuthOption.extraFields`, and `AuthOption.postExtraFields` accept `FieldSpec`, `ConditionalFieldSpec`, `NamedWidget`, or `NamedProperty` entries.

Example — port whose label/visibility depends on `connection-type` × `extraction-method`:

```pkl
new ConditionalFieldSpec {
  name = "sap-port"
  conditions {
    new Condition {
      filter = new Dynamic {
        `$or` {
          new Dynamic {
            `$and` {
              new Dynamic { ["connection-type"] = "application-server" }
              new Dynamic { ["extraction-method"] = "direct" }
            }
          }
        }
      }
      overrideUi = new Widget { widget = "input"; label = "Port"; `hidden` = false }
    }
  }
}
```

For an executable example, see `examples/full/app.pkl`, where
`token_audience` is a field-level `ConditionalFieldSpec` that appears only for
token auth. For connector-specific condition trees, add a focused example or Pkl
test that pins the generated credential JSON shape.

## AuthOption — Auth Type Definition

```pkl
open class AuthOption {
  label: String                                                   // Radio button label
  fields: Listing<CredentialFieldEntry>                            // FieldSpec, ConditionalFieldSpec, NamedWidget, or NamedProperty
  extraFields: Listing<CredentialFieldEntry> = []                  // Nested under "extra"
  postExtraFields: Listing<CredentialFieldEntry> = []              // Siblings emitted after "extra"
  anyOfRequiredFields: Listing<String> = []                        // Extra keys in this option's anyOf.required
  nestedLabel: String = ""                                        // Custom label for nested section wrapper
  nestedPlaceholder: String?                                      // Custom placeholder for nested section wrapper
  nestedHidden: Boolean = true                                    // Hide nested auth pane by default
  nestedHelp: String?                                             // `ui.help` on the nested pane; omitted when null
  nestedWidth: Int?                                               // `ui.grid` on the nested pane; omitted when null
  nestedRequired: Boolean?                                        // `required` on the nested pane, after `type`; omitted when null
  nestedExtraLabel: String = ""                                   // Label on the per-option `extra` nested section
  nestedExtraHeader: String? = "Advanced"                         // Header on `extra`; null omits it
}
```

`CredentialFieldEntry` is `FieldSpec | ConditionalFieldSpec | NamedWidget | NamedProperty`.
Use `NamedWidget` when a workflow-style `UIElement` needs a key inside
the credential form. `fields`, `extraFields`, and `postExtraFields` all preserve
declaration order.

**`nestedRequired`.** `required` on the option's nested pane, rendered right
after its `type`. Default `null` omits the key. Set `false` only to reproduce a
legacy credential form whose auth panes carried `required: false`. Only the
pane's own key changes: its fields, the auth-type radio and the `anyOf` rules
(which still require the option's key when its auth type is chosen) are the same.
It applies wherever the option renders as a nested pane, including the visible
panes of a `credentialUrlGroup` form; the top-level agent merge-target copies of a
JDBC option are not affected. See `examples/auth-type-aliases/`.

Use `fieldType = "fileUpload"` for credential fields that should render the
frontend upload-only credential widget. Use `fieldType = "credentialFileInput"`
for frontend's credential file-reference input: uploaded files are stored as JSON
upload references, while typed reference values (for example secret-store keys or
`objectstore://` paths) remain plain strings. The generated schema remains
`type = "string"` and emits the selected upload widget plus optional `ui.accept`
from `fileTypes`, `ui.fileMetadata`, and opt-in `ui.removeBeforeUpload` when the
widget is emitted.

Use `credentialSharedExtraFields` when the same `extra` metadata should be
available regardless of auth type instead of being duplicated in every option.
`nestedExtraHeader` defaults to `"Advanced"`; JDBC-URL consumers override per
option (`"Configuration"` for Azure AD, `"Domain Configuration"` for NTLM).
`AuthOption` is `open` — see `JDBCUrlAuthOption` below for the JDBC-URL subclass.

#### Credential rules (`credentialRules`)

`credentialRules` (`CredentialConfig.rules`) is the one conditional-required
rule list of a credential form. Each `UIRule` renders as `{"properties":
{<field>: {"const": <value>}}, "required": [...]}`, and lands where the
frontend can apply it:

- **A rule whose `required` names only shared extra fields** renders into the
  shared group's `extra.anyOf`, after `extra.properties`, with group-relative
  names. Name the fields bare (`private_link`) or as `extra.<name>`. Its
  `whenInputs` keys must name shared extra fields too: the frontend evaluates
  `extra.anyOf` inside the nested group.
- **Every other rule** is appended to `config.anyOf` after the auth-type
  branches (see [Revealed fields and form-wide rules](#revealed-fields-and-form-wide-rules)).

For example, a network-mode select makes a private-link list required only in
private mode:

```pkl
credentialRules {
  new UIRule {
    whenInputs { ["network_config"] = "public_endpoint" }
    required { "tenant_id" }
  }
  new UIRule {
    whenInputs { ["network_config"] = "private_link" }
    required { "tenant_id"; "private_link" }
  }
}
```

renders

```json
"extra": {
  "type": "object",
  "ui": {"widget": "nested", "label": "", "header": "Advanced", "hidden": false},
  "properties": { ... },
  "anyOf": [
    {"properties": {"network_config": {"const": "public_endpoint"}}, "required": ["tenant_id"]},
    {"properties": {"network_config": {"const": "private_link"}}, "required": ["tenant_id", "private_link"]}
  ]
}
```

Leave a mode-dependent field's own `required` off; the rules add the requirement
per mode.

**Readers:** the frontend applies both `config.anyOf` and `extra.anyOf`. The
SDK's credential validation (`credentials/requirements.py`) reads the top-level
`config.anyOf` only, so a rule routed into `extra.anyOf` is enforced by the
form, not by the SDK.

**What doesn't change:** the fields, the group's `ui`, the credential body,
`_input.py` and the e2e credential models. Without rules the group renders no
`anyOf`, as before.

**Refused at generation:**
* Any rule with `credentialUrlGroup`, whose form renders no `anyOf`.
* A rule that requires both shared extra fields and top-level properties: it
  can land in only one `anyOf`. Split it.
* An `extra` rule whose `whenInputs` names a top-level property: it could never
  match inside the group.
* A name the form does not render.

Example: `examples/credential-extra-group/`.

#### Revealed fields and form-wide rules

Legacy private-endpoint forms show a host only when another field picks a
private endpoint. Four knobs express that shape; each default reproduces
today's output.

| Knob (`CredentialConfig` mirror) | Default | Renders |
|---|---|---|
| `FieldSpec.conditions` | `null` | `"type": "conditional"` and `conditions` (before `ui`) on that field |
| `FieldSpec.uiDisabled` | `null` | `ui.disabled`, after `addonBefore`; `null` omits it |
| `credentialRules` (`rules`) | `[]` | extra `config.anyOf` entries after the auth-type branches (and `authTypeAliases`); a rule requiring only shared extra fields goes to `extra.anyOf` instead (see [Credential rules](#credential-rules-credentialrules)) |
| `credentialSharedExtraBefore` (`sharedExtraBefore`) | `null` | the shared `extra` group just before the named common field, instead of last |

```pkl
credentialCommonFields {
  new FieldSpec {
    name = "host"
    defaultValue = "https://api.example.com"
    required = false
    includeRequiredWhenFalse = true   // explicit "required": false
    isHidden = true                   // hidden until revealed
    conditions {
      new Condition {
        property = "extra.network_mode"
        value = "private"
        overrideRequired = true
        overrideUi = new Mapping { ["widget"] = ""; ["label"] = "Host"; ["hidden"] = false }
      }
    }
  }
}
credentialSharedExtraFields {
  new FieldSpec { name = "network_mode"; fieldType = "select"; options { "public"; "private" } }
}
credentialSharedExtraBefore = "host"   // the select renders above the host
credentialRules {
  new UIRule { whenInputs { ["extra.network_mode"] = "private" }; required { "host" } }
}
```

`FieldSpec.conditions` differs from `ConditionalFieldSpec`: the field keeps its
typed base `ui` (widget, label, placeholder, grid, rules), its typed `default`
(a `number` field stays numeric) and its line in the generated
`_e2e_credential.py` model, with the same type and default as without
`conditions`. A `ConditionalFieldSpec` renders no base `ui` and becomes
`str | None` in the e2e model. Each `Condition` renders as `{"property",
"value", "required", "ui"}` with the overrides you set.

Each `credentialRules` entry renders as `{"properties": {<property>:
{"const": <value>}}, "required": [...]}`, the shape of the auth-type branches.
The frontend reads `config.anyOf` for visibility too: it hides every property a
rule names in `required`, and shows it again while all of that rule's
`properties` match the form. A property named only in a rule is therefore
hidden outside that rule's mode, as an auth pane is outside its auth type.
The frontend lays the form out in `config.properties` order, so
`credentialSharedExtraBefore` puts a select that reveals a field above it.

What doesn't change: every other property, `_input.py` and the e2e credential
models. The frontend applies `config.anyOf`, and so does the SDK's credential
validation (`credentials/requirements.py`), which reads exactly this shape,
including a `whenInputs` key such as `extra.network_mode`.

Refused at generation:
* `conditions {}` (empty): the field would never be revealed.
* `credentialSharedExtraBefore` when no shared `extra` group renders (no
  shared extra fields, or `credentialUrlGroup`), or naming something other than
  a `credentialCommonFields` entry.
* `credentialRules` with `credentialUrlGroup`, whose form renders no
  `config.anyOf`.
* A rule whose `whenInputs` key is not a top-level property or
  `extra.<shared extra field>`, or whose `required` entry is not a top-level
  property (a rule requiring only shared extra fields goes to `extra.anyOf`).
  The form could never satisfy it.

Before these knobs, such a form was patched after generation. A
`NamedProperty` could render the conditional host, but it drops the field from
the e2e credential model.

Example: `examples/credential-reveal-field/`.

### NamedWidget — UIElement in credential forms

```pkl
class NamedWidget {
  name: String
  widget: UIElement
}
```

### NamedProperty — raw credential property

```pkl
class NamedProperty {
  name: String
  property: Mapping<String, Any>
}
```

Use `NamedProperty` sparingly when a legacy credential configmap must emit a
fully-rendered property verbatim, for example a presentational custom widget
with only a `ui` block and no schema `type`.

```pkl
new NamedProperty {
  name = "pre-requisites"
  property = new Mapping {
    ["ui"] = new Mapping {
      ["widget"] = "FivetranPrerequisites"
      ["hidden"] = false
    }
  }
}
```

`FieldSpec` and `ConditionalFieldSpec` carry their JSON property key in
`name`. `UIElement` subclasses normally get their key from
`uiConfig.tasks.*.inputs`; `NamedWidget` supplies the same key when embedding a
widget inside an auth-option credential form.

```pkl
credentialAuthOptions {
  ["platform_connector"] = new AuthOption {
    label = "Fivetran Platform Connector"
    extraFields {
      new FieldSpec { name = "selected_connector"; required = false; isHidden = true }
      new NamedWidget {
        name = "connection-qualified-name"
        widget = new ConnectionSelector {
          title = "Atlan Connection"
          connectorFilters { "snowflake"; "redshift"; "bigquery"; "postgres"; "databricks" }
          selectedConnectorName = "credential-guid.platform_connector.extra.selected_connector"
        }
      }
      new NamedWidget {
        name = "include-filter"
        widget = new SqlTree {
          title = "Fivetran Platform Schema"
          sqlQuery = "show atlan schemas"
          dependsOn = "credential-guid.platform_connector.extra.connection-qualified-name"
          additionalPropertiesToIncludeInCredentialBody {
            "auth-type"
            "credential-guid.platform_connector.extra.selected_connector"
          }
        }
      }
    }
    postExtraFields {
      new NamedProperty {
        name = "pre-requisites"
        property = new Mapping {
          ["ui"] = new Mapping { ["widget"] = "FivetranPrerequisites"; ["hidden"] = false }
        }
      }
    }
  }
}
```

---

## CredentialConfig — Additional Credential Configmaps

Each contract emits at most one primary credential configmap,
`<connectorConfigName>.json`, built from the top-level `credential*` properties.
List further configmaps in `additionalCredentialConfigs` when one entrypoint's
form selects more than one credential type (`CredentialInput { credType = "<name>" }`),
or selects one that is not its own connection credential, such as an
object-store delivery target.

```pkl
class CredentialConfig {
  name: String                                  // Configmap name = file stem = credType: (atlan|csa)-connectors-<kebab-case>
  wrapper: Boolean = true                       // false: no icon/helpdeskLink/logo/connector/defaultConnectorType
  identityProperties: Boolean = true            // false: no hidden name/connector/connectorType properties
  connector: String?                            // Envelope `connector`; defaults to the app's. Refused when !wrapper
  connectorType: String?                        // Envelope `defaultConnectorType` (default "rest"). Refused when !wrapper
  icon: String?; logo: String?; helpdeskLink: String?   // Wrapper keys; default to the app's
  authOptions: Mapping<String, AuthOption>      // Radio options + nested panes + anyOf rules
  commonFields: Listing<CredentialFieldEntry> = []
  sharedExtraFields: Listing<CredentialFieldEntry> = []
  authTitle: String = "Authentication"
  authDefault: String?                          // Defaults to the first authOptions key
  authRules: Listing<Dynamic>?; authPlaceholder: String?; authWidth: Int?
  authHiddenEnumListForCreating: Listing<String>?
  authHidden: Boolean?                          // Radio ui.hidden; null = hidden iff one authOption
  namePlaceholder: String?                      // Hidden `name` placeholder (default "Host Name"). Refused when !identityProperties
  connectorDefault: String?                     // Hidden `connector` default; refused when !identityProperties
  authTypeAliases: Mapping<String, String> = {} // Legacy auth type -> option whose pane it requires; one extra anyOf branch each
  connectorTypeDefault: String?                 // Hidden `connectorType` default, after its `ui`; refused when !identityProperties
}
```

Each entry renders through the same renderer as the primary config, so the
auth-type radio, panes and `anyOf` rules have the same shape. The knobs mirror the
top-level properties of the same name. `credentialUrlGroup` (JDBC Host↔URL) applies
only to the primary config.

**`authHidden`.** The auth-type radio's `ui.hidden`. Default `null`: auto-derived
as for the primary, hidden exactly when `authOptions` has a single entry. Set
`false` to keep a one-option radio visible, or `true` to hide a multi-option one,
only to reproduce a legacy credential form. Only `ui.hidden` changes: `enum`,
`default` and the `anyOf` rules are emitted either way, so the submitted
credential body is the same. The primary config has no such override.

**`authTypeAliases`.** Legacy auth-type values that validation still accepts,
each mapped to the `authOptions` key whose pane it requires. Default: none. Each
entry renders one more `config.anyOf` branch, after the options' own branches and
in declaration order:

```json
{"properties": {"auth-type": {"const": "<alias>"}}, "required": ["<option>", ...]}
```

`required` is the option's key plus its `anyOfRequiredFields`, the same as the
option's own branch. Use it only when credentials already saved against the form
carry an auth type the radio no longer offers, e.g. `token` and `pat` folded into
one `api` option: without the branch, those saved bodies match no `anyOf` rule.
The radio's `enum`, `enumNames` and `default` don't change, so a new credential
can't pick an alias, and the panes are the same. Generation is refused when an
alias is itself an `authOptions` key (it already has a branch) or maps to a key
`authOptions` doesn't have. The primary config has no such knob. See
`examples/auth-type-aliases/`.

**`wrapper` and `identityProperties`.** By default an entry carries what the
primary carries:

- the envelope: top-level `icon`, `helpdeskLink`, `logo`, `connector`,
  `defaultConnectorType`;
- hidden `name` / `connector` / `connectorType` form properties.

Turn either off only to reproduce a legacy credential type whose form never had
it. Neither is neutral for such a type:

- the SDK configmap route returns `defaultConnectorType` as
  `data.defaultConnectorType`;
- the hidden properties are submitted in every credential body the form creates.

| Legacy shape | `wrapper` | `identityProperties` |
|---|---|---|
| `@atlan/connectors` `csa-connectors-objectstore` (bare `{"config": ...}`) | `false` | `false` |
| Credential.pkl configs, e.g. generic-miner's object-store form (envelope, no identity properties) | `true` | `false` |

A field that a flag turns off is refused rather than ignored: `connector` /
`connectorType` / `icon` / `logo` / `helpdeskLink` with `wrapper = false`, and
`connectorDefault` / `connectorTypeDefault` / `namePlaceholder` with `identityProperties = false`.

**`extraTopLevel`.** Top-level keys the toolkit does not model, written after
`config`. The same escape hatch as `credentialExtraTopLevel`; see
[Extra top-level keys](#extra-top-level-keys-on-credential-and-workflow-configs).

**Output.** A single-entrypoint contract writes `app/generated/<name>.json` per
entry. A bundle hoists these files to `app/generated/` and dedupes them by name,
as it does the primary. Two entrypoints may declare the same name only if the
rendered content is identical; otherwise generation fails.

**Unchanged.** The primary config, `credentialFieldName`, `_input.py` and the e2e
credential codegen (`_e2e_credential.py`) describe only the primary credential.
`hasCredentialConfig = false` suppresses only the primary, so a contract whose only
credentials are additional ones still emits them.

**Refused at generation:**

- a multi-entrypoint bundle root, which emits no form or credential of its own:
  declare the entry on each entrypoint's `contract`;
- no `uiConfig`, since nothing could select the config;
- a name that is not `atlan-connectors-` / `csa-connectors-` plus lowercase
  kebab-case (the SDK treats only those stems as credential templates, so any other
  stem can be served as the setup form; `/` or `..` would write outside
  `app/generated/`);
- duplicate names, or a name that collides with the primary, workflow config or
  manifest;
- an entry with `wrapper = true` and no connector on the entry or the app;
- a field the entry's flags make unused (see above).

Example: `examples/credential-configs/` is a bundle. Its `export` entrypoint emits
a primary, a wrapped delivery config and a shared bare object-store config
(`wrapper = false`, `identityProperties = false`). Its
`report` entrypoint has no primary, only the shared object-store config, which the
bundle writes once.

---

## AdvancedJDBCUrlGroup — Host↔URL JDBC Credential Form

Toolkit primitive for SQL-family connectors whose credential form exposes a
Host↔URL toggle (mssql, cloud-sql-postgres, alloydb-postgres). Set at the
module level via `credentialUrlGroup` — switches the credential renderer from
the plain `auth-type` radio flow to the conditional `jdbcUrl` wrapper that
mirrors the argo marketplace configmaps.

### Generated structure

When `credentialUrlGroup != null`, the credential JSON emits:

1. A `connectBy` radio (Host / URL) at the root.
2. A `jdbcUrl: { type: "conditional" }` object containing:
   - **`conditions`** — N×M branches (auth-type × extraction-method) with the
     `AdvancedJDBCUrlGroup` widget config. `urlPartPropertyIdMapping` is
     resolved per-auth-type against the mode's namespace (`credential-guid.*`
     for direct, `agent-json.*` for agent).
   - **`properties.{host, port, extra.compiled_url}`** — conditional rows that
     toggle enabled/disabled based on `connectBy`.
   - **`properties.auth-type`** — conditional radio that may expose different
     enums for direct vs agent (e.g. `workload_identity_federation` agent-only
     on cloudsql).
   - **`properties.<authKey>`** — one nested pane per auth option (via the
     existing auth-pane renderer; labels / headers configurable).
   - **`properties.extra`** — shared section for fields that live outside any
     single auth type (`database`, `__enable_ssl`, `sqlalchemy_url`, …).
   - **`ui`** — default top-level `AdvancedJDBCUrlGroup` widget block pointing
     at `credential-guid.connectBy` / `credential-guid.extra.compiled_url`.
   - **`anyOf`** — enforces the selected auth-option pane is present.

The renderer also emits each auth pane at the credential root as a hidden merge
target for agent credential overrides. These root-level panes are not the
visible credential UI; the visible JDBC auth panes live under
`jdbcUrl.properties.<authKey>`. `authMergeTargets = false` leaves them out (see
[Reproducing a legacy credential config](#reproducing-a-legacy-credential-config)).

### Classes

```pkl
class AdvancedJDBCUrlGroup {
  protocol: String = ""                      // "" for mssql; "postgresql+asyncpg" for postgres-family
  urlAddonBefore: String                     // Prefix on the URL text input
  connectByDefault: "host"|"url" = "host"    // Initial radio value
  urlLabel: String = "SQLAlchemy Connection URL"
  isDelimitedBySemicolons: Boolean = false   // For `;`-delimited JDBC URLs (e.g. Hive `jdbc:hive2://host:port/db;k=v`); emits `ui.isDelimitedBySemicolons` on the base block + every condition. Omitted (not `false`) when unset.
  urlHelp: String?
  urlPlaceholder: String?
  hostField: FieldSpec                       // Shared host row (FieldSpec re-used across auth-types)
  portField: FieldSpec                       // Shared port row
  extraFields: Listing<FieldSpec|ConditionalFieldSpec> = []  // Shared `extra` block
  extraHeader: String = "Advanced"           // Header on the shared extra section
  connectByLabel: String = "Connect by"
  connectByRules: Listing<Dynamic>           // Defaults to [{required:true, message:"Please select..."}]
  authMergeTargets: Boolean = true           // false: no hidden top-level auth-pane copies
  baseUiProtocol: Boolean = true             // false: no `protocol` on the base jdbcUrl.ui
  urlOmitAddonBeforeFromValue: Boolean = false  // true: ui.shouldOmitAddOnBeforeFromValue on the compiled URL
  branchOrder: "mode"|"auth" = "mode"        // order of the jdbcUrl conditions
}

class UrlDerivedFieldSpec extends FieldSpec {}  // extraFields entry disabled in URL mode, like host/port

class JDBCUrlAuthOption extends AuthOption {
  urlPartMapping: UrlPartMapping             // Per-auth-type URL mapping
  extractionModes: Listing<"direct"|"agent"> = { "direct"; "agent" }
  nestedLabel: String                        // Required (no default) — distinct from `label`
  urlBranchGroup: String?                    // share one `$or` condition per mode with same-group options
}

class UrlPartMapping {
  hostname: String?                          // Path from credential-form root (e.g. "host")
  port: String?
  pathname: String?
  searchParams: Mapping<String, UrlValue> = new Mapping {}
}

abstract class UrlValue {}
class UrlLiteral extends UrlValue { value: String }  // emitted verbatim
class UrlRef extends UrlValue { field: String }      // resolved to <namespace>.<field>
```

### Example

Minimal skeleton:

```pkl
credentialUrlGroup = new AdvancedJDBCUrlGroup {
  urlAddonBefore = "mssql+pyodbc://"
  hostField = new FieldSpec { name = "host"; displayName = "Host"; width = 6 }
  portField = new FieldSpec { name = "port"; fieldType = "number"; defaultValue = "1433"; width = 2 }
  extraFields {
    new FieldSpec { name = "database" }
    new FieldSpec { name = "__enable_ssl"; fieldType = "select"; options { "yes"; "no" } }
  }
}

credentialAuthOptions {
  ["basic"] = new JDBCUrlAuthOption {
    label = "Basic"
    nestedLabel = "Basic Authentication"
    urlPartMapping = new UrlPartMapping {
      hostname = "host"; port = "port"; pathname = "extra.database"
      searchParams {
        ["Encrypt"] = new UrlRef { field = "extra.__enable_ssl" }
        ["TrustServerCertificate"] = new UrlLiteral { value = "yes" }
      }
    }
    fields {
      new FieldSpec { name = "username" }
      new FieldSpec { name = "password"; sensitive = true }
    }
  }
}
```

### Agent extraction wiring

JDBC-URL consumers must wire the `agent-json` field through the toolkit helper
`module.generatedAgentJsonEntries(...)` instead of authoring a duplicate
schema. This derives the agent override block (with `"Store Credential Path"`
placeholders + empty defaults) directly from `credentialAuthOptions`:

```pkl
["agent-json"] = new AgentSelector {
  title = ""
  placeholderText = "Agent JSON"
  agentConfigEntries = module.generatedAgentJsonEntries(
    module.credentialUrlGroup!!,
    module.credentialAuthOptions!!,
    module.connectorConfigName
  )
}
```

Only auth options with `"agent"` in `extractionModes` appear in the override
block.

### Invariants

Enforced at generation time; all throw with clear messages:

1. `credentialUrlGroup != null` → `credentialAuthOptions` must be non-null.
2. `credentialUrlGroup != null` → `credentialAuthOptions` must be non-empty.
3. `credentialUrlGroup != null` → every option must be a `JDBCUrlAuthOption`
   (not a plain `AuthOption`).
4. Options sharing a `urlBranchGroup` must have the same `urlPartMapping` and
   `extractionModes`.

### Reproducing a legacy credential config

A legacy hand-written JDBC credential config usually differs from the default render in a few fixed ways. Each knob below reproduces one of them. All default to today's output, so an existing contract is unchanged.

| Knob | Default | Changes |
|---|---|---|
| `credentialIcon` / `credentialLogo` / `credentialHelpdeskLink` (module) | `null` (the app's `icon` / `logo` / `helpdeskLink`) | The credential config's envelope only; the setup form, `atlan.yaml` and the card keep the app's values. |
| `credentialOmitDefaultConnectorType` (module) | `false` | `true` leaves `defaultConnectorType` out. The SDK configmap route surfaces it only when present. Refused with a non-default `credentialConnectorType`, which would be dropped. |
| `credentialTopLevelBeforeConfig` (module) | `{}` | Extra top-level keys between the envelope and `config`, in declaration order (legacy `appServiceURL`, `skipCredentialsTest`, `*Template` keys). Refused: a key the toolkit renders (`icon`, `helpdeskLink`, `logo`, `connector`, `defaultConnectorType`, `config`), and a key `credentialExtraTopLevel` also declares. |
| `AdvancedJDBCUrlGroup.authMergeTargets` | `true` | `false` drops the hidden top-level auth-pane copies. Only safe when every `agentConfigEntries` override targets `jdbcUrl.properties.<auth>` (as `generatedAgentJsonEntries` does). |
| `AdvancedJDBCUrlGroup.baseUiProtocol` | `true` | `false` leaves `protocol` off the base `jdbcUrl.ui`. Every condition still carries it, and the frontend applies a matching condition's `ui` over the base. |
| `AdvancedJDBCUrlGroup.urlOmitAddonBeforeFromValue` | `false` | `true` emits `ui.shouldOmitAddOnBeforeFromValue: true` on both compiled-URL conditions, so the stored URL has no `urlAddonBefore` prefix. |
| `AdvancedJDBCUrlGroup.branchOrder` | `"mode"` | `"auth"` orders the `jdbcUrl` conditions by auth option (or group) in declaration order, agent before direct, instead of all agent branches then all direct ones. |
| `JDBCUrlAuthOption.urlBranchGroup` | `null` | Options sharing a group render one condition per mode whose filter is an `$or` of their `$and` pairs; a group of one renders an `$or` with one member. Members must share `urlPartMapping` and `extractionModes` (refused otherwise). Which branch matches a given auth type is unchanged. |
| `UrlDerivedFieldSpec` (an `extraFields` entry) | — | A `FieldSpec` the URL fills in: rendered like `hostField` (required in Host mode, disabled in URL mode). A plain `FieldSpec` stays editable in both modes. |

The module-level knobs are refused on a multi-entrypoint bundle root and when the primary credential config is not generated. Keep `credentialFieldName = null` when migrating an app that shipped the form verbatim with `hasCredentialConfig = false`, so `_input.py` gains no credential field. The only other new file is `_e2e_credential.py`, the e2e credential body codegen every generated credential config gets.

See [`examples/jdbc-legacy-credential/`](../examples/jdbc-legacy-credential/).

### Parity testing

For connector-specific JDBC URL contracts, add a focused Pkl test that compares
the generated credential JSON against the authoritative marketplace shape.

---

## Widgets.pkl — Widget Types

Widget classes live in `Widgets.pkl` and are re-exported by `App.pkl`, so a contract writes them unqualified (`new TextInput { }`).

### UIConfig

```pkl
class UIConfig {
  hidden tasks: Mapping<String, UIStep>           // Wizard steps
  fixed properties: Map<String, UIElement>         // (Generated) all fields flattened
  hidden rules: Listing<UIRule> = []               // Conditional visibility
  hidden emitEmptyAnyOf: Boolean = false           // Emit anyOf: [] when rules is empty
  fixed anyOf: List<UIRule>?                       // (Generated) rules as list
  fixed steps: List<UIStep>                        // (Generated) steps from tasks
}
```

### UIStep

```pkl
class UIStep {
  title: String                                    // Step name (auto from task key)
  hidden titleOverride: String?                    // Optional display title override
  hidden idOverride: String?                       // Optional generated step id override
  description: String = ""
  hidden inputs: Mapping<String, UIElement>         // Form fields
  fixed id = idOverride ?? title.replaceAll(" ", "_").toLowerCase()
  fixed properties: List<String>                   // (Generated) field names
}
```

`titleOverride` and `idOverride` are for legacy configmaps whose displayed step
title and stable step id differ from the task map key.

All `UIElement` subclasses inherit exact-parity UI emission controls:
`emitUiLabel`, `emitUiHidden`, `emitUiHelp`, `emitUiGrid`, `uiClass`, and
`uiRequired`, plus `includeInManifest` and `includeInInput` for UI-only fields.
They default to the current generated shape and should only be changed when
matching an existing hand-authored configmap or intentionally rendering static
UI that should not become a runtime input.

A widget with `includeInInput = true` becomes an `_input.py` attribute named
after its `inputs` key, with dashes turned into underscores and leading
underscores dropped. That name must be a valid `FieldName` (start with a
letter, then lowercase letters, digits and underscores, and not a Python
keyword): evaluation fails naming a key such as `class` or `2fa`. Its
`helpText` becomes the attribute's docstring, escaped so it reads back as
written (backslashes and a trailing `"` included).

### Conditions on any widget — `conditions` and `hideWhen`

`conditions: Listing<Condition>?` on any `UIElement` changes the field while
another form value matches. It is the same `Condition` type, and the same
`"type": "conditional"` shape, that `FieldSpec.conditions` renders on a
credential field and `ConditionalInput` renders on the setup form: one
conditions API across widgets.

Default `null` changes nothing. When set, the workflow config renders the
property as `"type": "conditional"`, then `conditions`, then every key the
widget already renders (its own `type` is replaced). The frontend merges the
first matching condition's keys over the base, and that condition's `ui`
replaces the base `ui`; with no match it draws the widget as declared.

```pkl
// Hidden by default, revealed while source filtering is on.
["source-schema-pattern"] = new TextInput {
  title = "Source schema pattern"
  hide = true
  width = 4
  conditions {
    new Condition {
      property = "use-source-filtering"
      value = "true"
      overrideUi = new Mapping { ["widget"] = "input"; ["label"] = "Source schema pattern"; ["hidden"] = false; ["grid"] = 4 }
    }
  }
}
```

**`hideWhen`** is the shorthand for conditions that only hide. Each entry is a
`Condition` that sets `property` + `value`, or `filter` (for example a `$and`
of several values); the toolkit gives it `ui: {"widget": "", "hidden": true,
"grid": <width>}`. Hide conditions render first, so a hide wins over a reveal
that matches at the same time.

```pkl
["use-source-filtering"] = new Radio {
  title = "Use source schema filtering"
  possibleValues { ["false"] = "No"; ["true"] = "Yes" }
  default = "false"
  width = 4
  // Shown only for jdbc + custom.
  hideWhen {
    new Condition { property = "extract-strategy"; value = "system-tables" }
    new Condition { property = "extract-strategy"; value = "rest-api" }
    new Condition {
      filter = new Dynamic {
        `$and` {
          new Dynamic { ["extract-strategy"] = "jdbc" }
          new Dynamic { ["advanced-config-strategy"] = "default" }
        }
      }
    }
  }
}
```

**What changes:** only that property in the workflow config.

**What does not:** the manifest arg, the `_input.py` field (a `BooleanInput`
stays `bool`, and keeps its `ui.flag`) and the e2e substitutions. A
`ConditionalInput` renders its own `conditions` exactly as before (after
`default`); use it when a condition must swap the widget itself, which changes
the `_input.py` type. `ConditionalFieldSpec` and `ConditionalInput.baseWidgetType`
remain; prefer `FieldSpec.conditions` and `UIElement.conditions` for new forms.

Generation fails, naming the field, when:

- `hideWhen` is set together with `hide = true` (the field would never show);
- `hideWhen` is set on a `ConditionalInput` (add the conditions to its own
  `conditions`);
- a `hideWhen` entry sets both `property` and `filter`, or neither, or
  `property` with no `value`, or sets an override (`overrideUi`,
  `overrideRequired`, ...): put a condition that changes the field in
  `conditions`;
- a condition's `property` is not a top-level input of the form;
- either listing is empty.

The checks run on top-level inputs; on an input nested in a composer the
conditions render but are not checked. See
[`examples/hide-when/`](../examples/hide-when/).

### Field Lifecycle — `lifecycle` and `lifecycleMessage`

Every `UIElement` carries two lifecycle properties that control backwards-compatible
field retirement:

| Property | Type | Default | Description |
|---|---|---|---|
| `lifecycle` | `"active"\|"deprecated"\|"sunset"` | `"active"` | Lifecycle state of this field (see below). |
| `lifecycleMessage` | `String?` | null | Optional human-readable note shown alongside the deprecation warning. Ignored when `lifecycle = "active"`. |

**Lifecycle states:**

- **`active`** — field is in active use. Generated Python is unchanged.
- **`deprecated`** — field is still accepted but consumers should migrate away.
  Generated Python: `field: T = Field(default=..., deprecated=True)`. Pydantic v2 emits a
  runtime `DeprecationWarning` when the field is set.
- **`sunset`** — field is retained only for backwards-compatibility and is no longer consumed
  by the app. A stronger form of deprecated.
  Generated Python: `field: T = Field(default=..., deprecated=True, json_schema_extra={"x-lifecycle": "sunset"})`.

**Invariants:**
- A field's lifecycle may only *advance* (`active → deprecated → sunset`).
- A field is **never removed** and its **type never changes** — these are breaking contract
  changes caught by the `B005 NonAdditiveContractChange` conformance rule.
- A "rename" is achieved by deprecating/sunsetting the old field and adding a new field
  with the new name and a default value.

```pkl
// Deprecate an old field:
["legacy_timeout"] = new NumericInput {
  title = "Legacy timeout"
  default = 60
  lifecycle = "deprecated"
  lifecycleMessage = "Use the standard pipeline timeout instead."
}

// Sunset an old field (no longer consumed):
["old_batch_mode"] = new BooleanInput {
  title = "Old batch mode"
  default = false
  lifecycle = "sunset"
}
```

### UIRule — Conditional Visibility

```pkl
class UIRule {
  hidden whenInputs: Mapping<String, String>       // condition: field → value
  required: Listing<String>                        // fields to show when condition matches
}
```

### Widget Types

#### Text & Input

| Class | Widget | Python Type | Notes |
|---|---|---|---|
| `TextInput` | `input` | `str` | `placeholderText`, `defaultValue`, `validationRules`, `validation` |
| `TextBoxInput` | `TextInput` | `str` | Multi-line. `validation` |
| `PasswordInput` | `password` | `str` | Masked input |
| `NumericInput` | `inputNumber` | `int` | `default`, `placeholderValue` |
| `InputRepeater` | `inputRepeater` | `list[str]` | Repeatable text inputs. `placeholderText`, `validationRules` |
| `Repeater` | `Repeater` | `list[dict]` | Repeatable rows of typed child `inputs` compiled into a list of row objects. `defaultRowCount`, `minRows`, `maxRows`, `emitArray`, `allowJsonImport`. Nest in credential `extraFields` via `NamedWidget` |

##### `validation` (WidgetValidation)

`TextInput` and `TextBoxInput` accept an optional `validation` block for opt-in
JSON or regex validation. It renders into the widget's `ui.validation` object,
which the frontend reads directly to build an Ant Design validation rule.

| Field | Type | Default | Notes |
|---|---|---|---|
| `type` | `"json"` \| `"regex"` | (required) | `"json"` rejects values that do not parse as JSON; `"regex"` rejects values that do not match `pattern`. |
| `pattern` | `String?` | null | Required when `type = "regex"`; must be null for `"json"` (rejected otherwise). |
| `message` | `String?` | null | Custom error message. When unset the frontend shows a generic message. |
| `formatOnBlur` | `Boolean?` | null | Only meaningful for `"json"`. Frontend defaults to pretty-printing on blur; set `false` to disable while keeping validation. |

```pkl
["custom_attributes"] = new TextBoxInput {
  title = "Custom attributes"
  validation = new { type = "json"; formatOnBlur = true }
}
["table_prefix"] = new TextInput {
  title = "Table prefix"
  validation = new {
    type = "regex"
    pattern = "^[a-z0-9_]+$"
    message = "Only lowercase alphanumeric and underscores allowed."
  }
}
```

This is separate from `validationRules` / `rules` (the Ant Design `RuleObject`
array) — both can be set independently. `validation` is UI-only: it does not
change the field's value type, the generated manifest arg, or the `_input.py`
field. When unset, no `validation` key is emitted and output is unchanged. See
the [`full`](../examples/full/) example.

#### Selection

| Class | Widget | Python Type | Notes |
|---|---|---|---|
| `Radio` | `radio` | `str` | `possibleValues` (required), `default` (required) |
| `DropDown` | `select` | `str` or `list[str]` | `possibleValues`, `multiSelect`, `default` |
| `TagsInput` | `select` (mode=tags) | `list[str]` | Free-form tags. Settings below. |
| `BooleanInput` | `boolean` | `bool` | `defaultSelection` |

`TagsInput` settings. Each one is optional; unset emits no key, so output only
changes for the settings an app sets.

| Setting | Renders | Effect |
|---|---|---|
| `placeholderText` | `ui.placeholder` | Example text shown while no tags are entered. Never submitted. |
| `tokenSeparators` | `ui.tokenSeparators` | Splits typed or pasted text into tags. Parts are not trimmed, so use `{ ", "; "," }` for comma lists. Empty separators are rejected. |
| `enabled` | `ui.disabled` | `false` disables the field. |
| `byocDisabled` | `ui.BYOCdisabled` | `true` disables the field only in BYOC mode. |
| `allowClear` | `ui.allowClear` | Shows a button that clears every tag; clearing submits `[]`. |
| `maxTagCount` | `ui.maxTagCount` | Collapses tags past this count into `+N`; `"responsive"` fits the width. A number must be at least 1. Display only. |
| `maxTagTextLength` | `ui.maxTagTextLength` | Truncates each chip's text. Must be at least 1. Display only. |
| `openByDefault` | `ui.open` | Opens the dropdown. |

Not supported yet: default tags and suggested values. Both need a frontend
change first (the `select` widget does not parse a JSON value in tags mode, and
`ui.open` is always emitted, which keeps a suggestion list closed). Per-tag
format checks are app-side validation; the `select` widget has no setting for
them.

#### Connection & Credential

| Class | Widget | Python Type | Notes |
|---|---|---|---|
| `ConnectionCreator` | `connection` | `Connection \| None` | `placeholderText` |
| `ConnectionSelector` | `connectionSelector` | `str`, or `Annotated[list[str], MaxItems(1000)]` with `multiSelect` | `multiSelect`, `connectorFilter` (single), `connectorFilters` (multi — emits `connectorName` as list), `connectionCategories`, `selectedConnectorName`, `selectedCredentialGuid`, `emitMode`, `emitStart` |
| `ConnectionRefInput` | `connectionSelector` | `ConnectionRef \| None` or `list[ConnectionRef]` | Emits `ui.shouldIncludeConnectionInfo = true`. Use when the workflow needs both `attributes.qualifiedName` and `attributes.defaultCredentialGuid` from the selected connection. Supports `multiSelect`, `connectorFilter`, `connectorFilters`, `connectionCategories`, `selectedConnectorName`, `selectedCredentialGuid`, `displayOnlyMultiConnections`, `emitMode`, `emitStart` |
| `ConnectionTreeSelector` | `ConnectionTreeSelector` | `str` | Pick connections from a tree grouped by connector. `connectorNames`, `restrictToSingleConnector`, `placeholderText`. Settings below. |
| `CredentialInput` | `credential` | `str` | `credType` (required), `placeholderText`, `authTypeVsLabel`, `hiddenFields`, `additionalDisplayFields` — triggers credential form fetch |
| `APITokenSelector` | `apiTokenSelect` | `str` | Select existing API token. `placeholderText` |

**Multi-select `ConnectionSelector`.** With `multiSelect = true` the widget
renders `ui.mode = "multiple"` and submits a list of connection qualified
names. The `_input.py` field is `Annotated[list[str], MaxItems(1000)]` with
`default_factory=list`, the same type a multi-select `DropDown` gets.
Single-select keeps `str = ""`, and so does `multiSelect = true` with
`emitMode = false`, which renders no `ui.mode` and so a single-select picker.
The workflow config, the manifest arg (`"{{key}}"`) and the e2e substitutions
are unchanged.

Earlier versions typed a multi-select field `str`, which the SDK's strict
input validation rejected for every list value. Migration for an app that
works around that: if it subclasses the generated `AppInputContract` and
coerces the field back to a string (a `field_validator` that joins the list,
a `model_validator` that JSON-dumps it), drop the coercion and read a list, or
redeclare the field in the subclass with the type the app wants. Left as is,
the coercion's string fails the inherited `list[str]` with "Input should be a
valid list". An app that already redeclares the field, or never imports the
generated class, is unaffected at runtime; the input-contract schema the SDK
serves from the generated class changes from `string` to `array` either way.

`ConnectionRefInput` uses the same frontend widget as `ConnectionSelector`, but
sets `ui.shouldIncludeConnectionInfo = true`. The submitted form value is the
selected connection object (or list of connection objects), not only the
qualified-name string.

```pkl
["connection"] = new ConnectionRefInput {
  title = "Connection"
  connectorFilter = "teradata"
  placeholderText = "Select a connection"
  required = true
}
```

Generated `_input.py`:

```python
connection: ConnectionRef | None = None
```

For multi-select:

```pkl
["connections"] = new ConnectionRefInput {
  title = "Connections"
  connectorFilters { "teradata"; "snowflake" }
  multiSelect = true
}
```

Generated `_input.py`:

```python
connections: Annotated[list[ConnectionRef], MaxItems(1000)] = Field(default_factory=list)
```

##### `ConnectionTreeSelector`

`ConnectionTreeSelector` renders the frontend `ConnectionTreeSelector`
widget: a tree with one parent node per connector and that connector's existing
connections as checkable leaves. Use it when a workflow runs over several
existing connections, possibly across connectors, and a flat
`ConnectionSelector` list is too long to scan.

The submitted value is a JSON-encoded array of the checked connections'
qualified names, for example `["default/bigquery/1700000000"]`. The property is
`type: "string"`, so the generated `_input.py` field is `str = ""` (the same as
`ConnectionSelector`) and the app decodes the array. The manifest passes it as
`{{<key>}}` like any other field. Like the other connection pickers, it is not
written to `_e2e_substitutions.py`.

Settings. Each one is optional; unset emits no key, so output only changes for
the settings an app sets.

| Setting | Renders | Effect |
|---|---|---|
| `connectorNames` | `ui.connectorNames` | The connectors the tree shows, matched ignoring case. Unset shows every connector. An empty listing, an empty name and a repeated name (compared ignoring case) are refused at eval time. |
| `restrictToSingleConnector` | `ui.shouldRestrictToSingleConnector` | `true`: once a connection is checked, every other connector's connections become uncheckable until the selection is cleared. |
| `placeholderText` | `ui.placeholder` | Migration parity only. The current component shows its own fixed text ("Select connections") and does not read `ui.placeholder`. |

```pkl
["cross-connection-qualified-names"] = new ConnectionTreeSelector {
  title = "Connections"
  required = true
  connectorNames { "bigquery" }
  restrictToSingleConnector = true
}
```

renders:

```json
"cross-connection-qualified-names": {
  "type": "string",
  "required": true,
  "ui": {
    "widget": "ConnectionTreeSelector",
    "label": "Connections",
    "hidden": false,
    "help": "",
    "grid": 8,
    "connectorNames": ["bigquery"],
    "shouldRestrictToSingleConnector": true
  }
}
```

Not supported: the component's `shouldIncludeConnectionInfo` setting, which
submits full connection objects instead of qualified names. It would need a
`ConnectionRef`-typed input field; use `ConnectionRefInput` when the workflow
needs connection objects.

#### Users & Groups

| Class | Widget | Python Type | Notes |
|---|---|---|---|
| `MultipleUsers` | `userMultiple` | `str` | Pick several users. `placeholderText` (frontend default: "Users") |
| `SingleUser` | `users` | `str` | Pick one user. `placeholderText` |
| `MultipleGroups` | `groupMultiple` | `str` | Pick several groups. `placeholderText` (frontend default: "Groups") |
| `SingleGroup` | `groups` | `str` | Pick one group. `placeholderText` |

##### `placeholderText` on pickers

`MultipleUsers`, `SingleUser`, `MultipleGroups`, `SingleGroup`,
`APITokenSelector`, `KeygenInput`, `ApiTreeSelect`, `SqlTree` and `DsnTreeMap`
take an optional `placeholderText: String?`. It renders as `ui.placeholder`:
text the frontend shows while the field is empty. It is display only, so the
submitted value, manifest args and `_input.py` do not change.

Unset (the default) emits no `ui.placeholder` key, so generated output is
byte-identical to before and the frontend shows its own default text. Set it
when migrating a legacy form that had a custom placeholder, so the migrated
form looks the same:

```pkl
["owner_users"] = new MultipleUsers {
  title = "Owner users"
  placeholderText = "Select an owner user"
}
```

`APITree`, `DateInput`, `ConnectorTypeSelector` and `SQLExecutor` have no
`placeholderText`: their frontend components ignore or override
`ui.placeholder`, so the value would never be shown.

#### Trees & Filters

| Class | Widget | Python Type | Notes |
|---|---|---|---|
| `SqlTree` | `sqltree` | `dict[str, Any]` | `sqlQuery`, `cred`, `excludePatterns`, `databaseExcludePatterns`, `desc`, `multiSelect` (emits `ui.multiple`), `dependsOn` (scope to sibling field), `databasesUnselectable` (lock DB-level selection), `additionalPropertiesToIncludeInCredentialBody`, `validationRules`, `includeDefault`, `placeholderText` |
| `APITree` | `apitree` | `dict[str, Any]`, or `TreeSelection` with `treeSelection = true` | Legacy API tree. Emits the string `"{}"` as the config default (see [SageV2.cred and the APITree default](#sagev2cred-and-the-apitree-default)); generated input also accepts JSON object strings such as `"{}"` and coerces them to dicts. `credentialType`, `metadataTemplate`, `desc`, `treeSelection` (see [Payload-safe tree selections](#payload-safe-tree-selections-treeselection)), `listOrMap` (see [List-or-map selections](#list-or-map-selections-listormap)) |
| `ApiTreeSelect` | `apiTreeSelect` | `dict[str, Any]` | Workflows-v2 API tree selector used by Power BI-style metadata pickers. Emits `{}` as the config default; generated input also accepts JSON object strings. `credentialType`, `cred`, `metadataTemplate`, `metadataTransformer`, `strict`, `multiSelect`, `desc`, `placeholderText` |
| `DsnTreeMap` | `dsnTreeMap` | `dict[str, Any]` | Maps DSN names to connection qualified names. `mapConfig` carries heading/content/input/connection labels. `placeholderText` applies to the input on every DSN row. |
| `GlossarySelector` | `GlossarySelector` | `str` | Glossary picker. `selectorMode = "multiple"`, `showGlossaryIcon`, `showGlossaryCount`, `placeholderText` |

#### Complex

| Class | Widget | Python Type | Notes |
|---|---|---|---|
| `NestedInput` | `nested` | `dict[str, Any]` | `inputs` — sub-element map |
| `Sage` / `SageV2` | `sage` / `sageV2` | `str` | `checks` — preflight definitions. `connectorConfig` + `selectedCredentialGuid` route per-dialect checks to a selected connection's configmap. `SageV2` only: `warmup` (default `false`), see [SageV2 warmup](#sagev2-warmup); `cred`, see [SageV2.cred and the APITree default](#sagev2cred-and-the-apitree-default). |
| `FileUploader` | `fileUpload` | `FileReference \| None` | `fileTypes`, optional `removeBeforeUpload` |
| `AgentSelector` | `agent` | `dict[str, Any]` | `agentConfigEntries` — use `Listing<Any>` with `Mapping` for nested objects needing `"default"` keys |
| `InfoBanner` | `infoBanner` | omitted by default | Static markdown banner with `bannerType`, `content`, optional `iconName`, `hideBannerIcon`, and `linkConfig`. Defaults to `includeInManifest=false` and `includeInInput=false`. Use `widgetName = "InfoBanner"` for credential banners that need that casing. |
| `Switcher` | `switcher` | `bool` | Boolean switch with `switchTitle`, `defaultSelection`, optional `begin`, and `toastConfig`. Can be used in credential configs through `NamedWidget`. |
| `ConditionalInput` | configurable | `str` or `dict` | `baseWidgetType` (default `"radio"`), `conditions`, sqltree/connection/credential-specific properties, generic InfoBanner props, `outputValueType` for object-returning branches, and `stringMap` (see [String-map conditionals](#string-map-conditionals-stringmap)) |
| `CustomWidget` | `<widgetName>` | `str` | Escape hatch for bespoke frontend components. `widgetName` picks the component; `props` pass through verbatim into the `ui` object; optional `defaultValue` renders a top-level `default`. Use sparingly — prefer typed widgets. |
| `AssetSelection` | `AssetSelection` | omitted | Composer that draws other inputs, per case. `cases` (`AssetSelectionCase`: `property`, `value`, `inputs`), `fieldMappings`. See [Composer widgets](#composer-widgets-assetselection-and-criteriabuilder). |
| `CriteriaBuilder` | `CriteriaBuilder` | omitted | Composer whose rows each edit one nested input. `inputs`, `criteria` (`CriteriaGroup` / `CriteriaOption`). See [Composer widgets](#composer-widgets-assetselection-and-criteriabuilder). |

##### SageV2 warmup

`warmup: Boolean = false` on `SageV2` (`Widgets.SageV2`) tells the setup UI, before it calls anything, that the app
has a warmup:

- `warmup = true`: the UI runs the warmup flow. It polls
  `POST /workflows/v1/warmup` until it answers `ready`, then calls `/check`
  with `tiers=["warmup"]`.
- `warmup = false` (default): the UI calls `/check` as before.

```pkl
["preflight-check"] = new SageV2 {
  title = ""
  warmup = true
}
```

Generated output: `true` adds `"warmup": true` to the widget's `ui` block in
the workflow config (`app/generated/{name}.json`). The default renders
nothing, so contracts that do not set it generate byte-identical output. The
generated `_input.py`, `manifest.json` and credential config do not change.

Set it if and only if the app's handler overrides `Handler.warmup`. The flag
is a declaration for the UI; the preflight gate decides from the handler
itself. When the two disagree:

- Flag set, no override: `/warmup` always answers `ready`, so the UI makes one
  wasted round trip.
- Override, flag not set: setup never runs the warmup-tier checks, so missing
  grants on those checks are not caught at setup. The gate still runs them on
  a real run.

##### `SageV2.cred` and the `APITree` default

**`SageV2.cred: String?`** (default unset, no key) renders `ui.credential`,
after every other `ui` key: the form property Heracles reads the credential
GUID from, in the live form. That makes the checks work during first-time
setup. `selectedCredentialGuid` (`ui.selectedConnectionCredentialGuidProperty`)
resolves only from a saved connection. The name matches `APITree.cred`, which
renders the same `ui.credential` key. The toolkit does not check that the
named property exists in the form. Only `ui` changes.

```pkl
["include-filter"] = new APITree {
  title = "Include Metadata"
  cred = "api-credential-guid"
  credentialType = "atlan-connectors-example"
}
["preflight-check-api"] = new SageV2 {
  title = ""
  checks { new Dynamic { id = 1; name = "accountCheck" } }
  cred = "api-credential-guid"
}
```

**The `APITree` / `ApiTreeSelect` default** is the string `"{}"`, for every
tree. It is fixed; there is no knob.

- **Why:** the frontend seeds an empty form value from the property's
  `default`, and for every type but boolean and number it calls
  `default.toString()`. The object default `{}` therefore became the string
  `"[object Object]"`, which the tree widget cannot parse; the config-tab save
  path keeps it, so a workflow saved with an untouched tree could store
  `"[object Object]"` as its filter. `"{}"` parses cleanly and matches the
  widget's own prop default. `DsnTreeMap` already renders `"{}"`.
- **What changes:** one line in the workflow config of every app with an
  `APITree` or `ApiTreeSelect`: `"default": {}` becomes `"default": "{}"`. This
  is a fleet-wide output change, picked up on each app's next regeneration.
- **What does not change:** `_input.py` (the field still defaults to an empty
  dict, or `TreeSelection`, and its JSON-string coercion accepts `"{}"`), the
  manifest, the credential config, the e2e codegen, and a `ConditionalInput`
  with `baseWidgetType = "apitree"`, whose `default` is whatever it sets.
  Stored workflows keep their saved values: the frontend applies `default`
  only to an empty field.
- **Caveat:** an app that already wrote `default = "{}"` through a
  post-generation step can drop that step; assigning `default` on an `APITree`
  is refused at `pkl eval`.

See [`examples/legacy-widget-keys/`](../examples/legacy-widget-keys/).

The flag lives in the contract, not in the handler service, because the
served form must match the committed contract. The v1 `Sage` widget does not
take the flag: the warmup flow is built on the `sageV2` component only.

#### Computed

| Function | Widget | Python Type | Notes |
|---|---|---|---|
| `evaluateWidget(val)` | `evaluate` | `str` | Factory function returning a `Widget` for `Condition.overrideUi`. Derives value from other form selections (hidden, no UI) |

`InfoBannerType` is the banner style union accepted by `InfoBanner.bannerType`:
`"info"`, `"warning"`, `"error"`, `"prerequisites"`, or `"side-note"`.
`WidgetLink` is the reusable link object for banner links: `label`, `url`, and
optional `icon`.

When adding workflows-v2 widgets, add a focused example or Pkl test that pins
the frontend renderer shape.

#### Other

| Class | Widget | Python Type | Notes |
|---|---|---|---|
| `DateInput` | `date` | `int` | Epoch seconds. `past`, `future`, `defaultDay`, `default` (see below) |
| `KeygenInput` | `keygen` | `str` | Generates unique key. `placeholderText` |
| `Schedule` | `schedule` | `str` | Cron schedule picker |
| `CloudProvider` | `CloudProvider` | `str` | AWS/GCP/Azure |

##### DateInput top-level default

`DateInput` has two defaults:

- `defaultDay` (default `0`) renders `ui.default`, the day the picker opens on.
- `default` (optional `Int`, unset by default) renders the property's top-level
  `default`, next to `ui`.

Leave `default` unset unless you are reproducing a legacy workflow configmap
that carries a top-level default on each date property:

```pkl
["create-date-after-filter"] = new DateInput {
  title = "Object create date (after)"
  past = -11000
  future = 1000
  defaultDay = -11000
  default = 0
}
```

renders

```json
"create-date-after-filter": {
  "type": "number",
  "required": false,
  "ui": { "widget": "date", "...": "...", "default": -11000 },
  "default": 0
}
```

What changes when it is set:

- The workflow config gains `"default": <n>` at the property root, after `ui`.
- The generated `_input.py` field becomes `int = <n>`, and the
  `_e2e_substitutions.py` field `Field(default=<n>, ...)`. Unset, both stay `0`.

What does not change: `ui.default`, the manifest, and every other key of the
property. Unset, the property renders exactly as before the property existed.
See [`examples/date-default/`](../examples/date-default/).

---

## Connectors.pkl — Connector Registry

163 connector constants. Each has `value` (string identifier) and `category`.

The registry is a hand copy of pyatlan's `AtlanConnectorType`. In CI,
`scripts/test-sdk-import.py` compares it with the pyatlan the SDK locks: every
pyatlan connector must have a constant of the same name, value and category,
and the `AtlanConnectionCategory` typealias must accept exactly pyatlan's
`AtlanConnectionCategory` values. When pyatlan adds a connector type or
category, add it here. Two constants have no pyatlan member: `UNKNOWN_CUSTOM`
(a placeholder) and `QLIKSENSE_ENTERPRISE_WINDOWS`. One category differs on
purpose: `SAP_ECC` is `warehouse` here and `erp` in pyatlan. The category picks
the generated e2e base class (`warehouse`, `database`, `lake` and `queryengine`
generate `SQLAppE2ETest`; any other generates `BaseE2ETest`) and is emitted as
`connection_category`, so correcting it would change the generated e2e code of
every contract that uses `SAP_ECC`.

```pkl
class Type {
  value: String
  category: AtlanConnectionCategory
}

typealias AtlanConnectionCategory =
  "warehouse"|"bi"|"custom"|"ObjectStore"|"SaaS"|"lake"|
  "queryengine"|"elt"|"database"|"API"|"eventbus"|
  "data-quality"|"schema-registry"|"app"|
  "ai"|"erp"|"data-processing"
```

Common connectors:

| Constant | Value | Category |
|---|---|---|
| `SNOWFLAKE` | `"snowflake"` | warehouse |
| `REDSHIFT` | `"redshift"` | warehouse |
| `POSTGRES` | `"postgres"` | database |
| `BIGQUERY` | `"bigquery"` | warehouse |
| `DATABRICKS` | `"databricks"` | lake |
| `TRINO` | `"trino"` | database |
| `TABLEAU` | `"tableau"` | bi |
| `SALESFORCE` | `"salesforce"` | SaaS |
| `S3` | `"s3"` | ObjectStore |
| `KAFKA` | `"kafka"` | eventbus |
| `DBT` | `"dbt"` | elt |
| `AIRFLOW` | `"airflow"` | elt |
| `MONGODB` | `"mongodb"` | database |
| `MSSQL` | `"mssql"` | warehouse |
| `MYSQL` | `"mysql"` | warehouse |
| `ORACLE` | `"oracle"` | warehouse |
| `SAP_S4_HANA` | `"sap-s4-hana"` | warehouse |
| `SAP_ECC` | `"sap-ecc"` | warehouse |
| `SAP_S4` | `"sap-s4"` | erp |
| `GENERIC_OPENLINEAGE` | `"generic-openlineage"` | data-processing |
| `AI` | `"ai"` | ai |

---

## DAG Nodes — Manifest Customization

### Default Pipeline

`extract → publish` (auto-generated, no configuration needed).

### DAGNode

```pkl
open class DAGNode {
  nodeType: "activity"|"workflow" = "workflow"  // Discriminator — gates heartbeatTimeoutSeconds
  displayName: String
  workflowType: String
  appName: String = "automation-engine"
  taskQueue: String?                            // Default: "atlan-{appName}-{deployment_name}"
  args: Mapping<String, Any>
  dependsOn: Listing<String>?
  dependsOnCondition: DependencyCondition?      // Explicit AE condition, mutually exclusive with dependsOn
  errorHandling: ErrorHandlingConfig? = new ErrorHandlingConfig {
    startToCloseTimeoutSeconds = 86400          // 1-day default; PublishNode raises it to 3 days
  }
}
```

`nodeType` is PKL-side only (not emitted to JSON). AE auto-infers `"workflow"` when
`activity_name == "execute_workflow"`, which this toolkit always emits. The field
exists so PKL can reject `heartbeatTimeoutSeconds` (activity-only) at `pkl eval`
time instead of at AE parse time.

`dependsOn` emits two shapes based on list length:

- 1 entry → `"depends_on": {"node_id": "...", "tag": "success"}`
  (node is scheduled only when the parent reaches SUCCESS)
- 2+ entries → `"depends_on": {"and_conditions": [{"node_id": "...", "tag": "success"}, ...]}`
  (strict AND-fan-in: node is scheduled only when every listed parent reaches SUCCESS)

Both shapes carry `tag: "success"`. AE's condition evaluator
(`automation_engine/workflows/graph.py`) honors it by gating on
`WorkflowRunNodeStatus.SUCCESS`, so a failed or skipped parent leaves the dependent
node Skipped rather than scheduling it. Adding an entry to an existing `dependsOn` is
therefore purely additive: it widens the set of parents that must succeed without
changing the gate itself. See `examples/fanin/` for a minimal example.

**Opting out of the success gate (ordering-only dependencies).** `dependsOn` is
deliberately fail-fast, because that is what almost every connector pipeline wants. When
a node must run purely for *sequencing* — after the parent settles, whatever its outcome
— omit the tag and spell the dependency out with `dependsOnCondition`:

```pkl
// Single parent, ordering only → "depends_on": {"node_id": "extract"}
dependsOnCondition = new DependencyCondition { nodeId = "extract" }

// Several parents, ordering only
dependsOnCondition = new DependencyCondition {
  andConditions {
    new DependencyCondition { nodeId = "extract" }
    new DependencyCondition { nodeId = "publish" }
  }
}

// Mixed: extract must succeed, publish only has to settle
dependsOnCondition = new DependencyCondition {
  andConditions {
    new DependencyCondition { nodeId = "extract"; tag = "success" }
    new DependencyCondition { nodeId = "publish" }
  }
}
```

An untagged node condition is ready once that parent's status is SUCCESS *or* FAILURE —
the pre-fix `dependsOn` behavior, now opt-in per dependency instead of implicit. Two
caveats:

- It is failure-tolerant but **not** skip-tolerant. A *skipped* parent has neither status,
  so the dependent node is skipped too and skips cascade down the branch. For a node that
  must run even when upstream never executed, use the run-level `workflow_complete` tag
  (see `NotificationNode`) rather than an untagged node condition.
- On pre-built nodes that ship a default `dependsOn` (`PublishNode`,
  `QueryIntelligenceNode`, `LineageNode`), set `dependsOn = null` first — the two
  properties are mutually exclusive and `pkl eval` rejects setting both.

Pkl listing amendment matters for pre-built nodes. Nodes such as `PublishNode`,
`QueryIntelligenceNode`, and `LineageNode` define defaults like
`dependsOn { upstream }`. If you write `dependsOn { "qi"; "publish" }` inside
one of those nodes, Pkl appends to the default instead of replacing it; a
default `LineageNode` would render dependencies on `extract`, `qi`, and
`publish`. Use `dependsOn = new Listing { "qi"; "publish" }` for a clean
replacement. Use `dependsOn = null` plus `dependsOnCondition = new
DependencyCondition { ... }` when replacing the default with explicit tagged or
nested AE logic.

Use `dependsOnCondition` when you need AE's full dependency condition contract:
direct node conditions with tags, `andConditions`, `orConditions`, and nested
condition trees. It is mutually exclusive with `dependsOn`. For pre-built nodes
that define a default `dependsOn`, set `dependsOn = null` before setting
`dependsOnCondition`.

The reserved `workflow_complete` tag is the only node-less tag condition the
toolkit permits. It is run-level, not node-level: Automation Engine evaluates it
for finalizer nodes once the run settles, on any terminal state (success or
failure). `NotificationNode` uses it; every other tag still requires `nodeId`.

```pkl
class DependencyCondition {
  nodeId: String?
  tag: String?
  andConditions: Listing<DependencyCondition>?
  orConditions: Listing<DependencyCondition>?
}
```

Direct condition:

```pkl
dependsOnCondition = new DependencyCondition {
  nodeId = "extract"
  tag = "success"
}
```

Run-level completion finalizer condition (runs on success or failure):

```pkl
dependsOnCondition = new DependencyCondition {
  tag = "workflow_complete"
}
```

OR condition with built-in failure tags:

```pkl
dependsOnCondition = new DependencyCondition {
  orConditions {
    new DependencyCondition { nodeId = "left"; tag = "failure" }
    new DependencyCondition { nodeId = "right"; tag = "failure" }
  }
}
```

Nested condition:

```pkl
dependsOnCondition = new DependencyCondition {
  andConditions {
    new DependencyCondition { nodeId = "prepare"; tag = "success" }
    new DependencyCondition {
      orConditions {
        new DependencyCondition { nodeId = "primary"; tag = "success" }
        new DependencyCondition { nodeId = "fallback"; tag = "success" }
      }
    }
  }
}
```

Renderer output uses AE's snake_case shape: `node_id`, `tag`, `and_conditions`,
and `or_conditions`. Tags `success` and `failure` are built into AE; other tag
values match custom tags emitted by the upstream node. AE extracts every
referenced `node_id` as a graph predecessor, so `or_conditions` are evaluated
after all referenced predecessors finish or skip. They do not short-circuit
execution as soon as one parent succeeds.

### ErrorHandlingConfig

Maps 1:1 to AE's `ErrorHandlingConfig` (`automation_engine/registry/workflows/models.py`).
All fields are optional; omit the ones you don't need.

```pkl
class ErrorHandlingConfig {
  initialInterval: Int(this >= 1)?                 // Retry initial interval (seconds)
  backoffCoefficient: Int?                          // Retry backoff multiplier
  maximumInterval: Int(this >= 1)?                  // Retry max interval (seconds)
  maximumAttempts: Int?                             // Retry cap
  nonRetryableErrorTypes: Listing<String>?          // Exact error types to skip retry on
  startToCloseTimeoutSeconds: Int(isBetween(1, 864000))?  // Total node time budget, up to 10 days
  heartbeatTimeoutSeconds: Int(isBetween(1, 3600))?       // Activity-only
}
```

Enforced at `pkl eval` time:
- `heartbeatTimeoutSeconds < startToCloseTimeoutSeconds` (when both set)
- `heartbeatTimeoutSeconds` is rejected on nodes with `nodeType = "workflow"`

AE remaps `startToCloseTimeoutSeconds` server-side: it becomes `execution_timeout`
for workflow nodes (default 2h) and `start_to_close_timeout` for activity nodes
(default 30m).

**Node defaults.** The toolkit does not leave `startToCloseTimeoutSeconds` unset.
Every node defaults to **1 day (86400s)** via the base `DAGNode`, except
`publish` and `lineage-publish`, which default to **3 days (259200s)** — both
write to Atlas and can be heavy on large tenants. This keeps non-trivial
extraction, lineage, and publish work from silently inheriting AE's tight 2h
workflow default. Any per-node `errorHandling` you set overrides the default;
set `errorHandling = null` to fall back to AE's own default.

Example — override the default publish node with a 4-hour timeout and retry policy:

```pkl
extraNodes {
  ["publish"] = new PublishNode {
    errorHandling = new ErrorHandlingConfig {
      startToCloseTimeoutSeconds = 14400
      maximumAttempts = 3
      initialInterval = 2
      backoffCoefficient = 2
      maximumInterval = 60
    }
  }
}
```

For toolkit-managed built-in extract and default publish nodes, use app-level
fields:

```pkl
extractNodeErrorHandling = new ErrorHandlingConfig {
  startToCloseTimeoutSeconds = 14400
}
publishNodeErrorHandling = new ErrorHandlingConfig {
  startToCloseTimeoutSeconds = 14400
}
```

These built-in nodes render `activity_name = "execute_workflow"`, so AE treats
them as workflow nodes. The toolkit rejects `heartbeatTimeoutSeconds` on these
fields at `pkl eval` time. If an app replaces publish via
`extraNodes["publish"]`, configure `errorHandling` on that `PublishNode` instead
of using `publishNodeErrorHandling`.

### PublishNode

Pre-built publish node. Usually specify only `upstream`, plus `executorEnabled`
when dry-run or extract-only control is needed:

```pkl
class PublishNode extends DAGNode {
  hidden upstream: String = "extract"
  executorEnabled: Boolean|String = true
  tagPipelineEnabled: Boolean|String? = null
  tagAttachmentsPrefix: String? = null
  connectionEntity: String? = "{{connection}}"
  connectionCreationEnabled: Boolean = connectionEntity != null
  transformedNonDataPrefix: String? = null
  zeroOutConfig: ZeroOutSpec? = null
  displayName = "Publish to Atlas"
  workflowType = "PublishWorkflow"
  appName = "publish"
  args {
    ["connection_qualified_name"] = "$.<upstream>.outputs.connection_qualified_name"
    ["transformed_data_prefix"] = "$.<upstream>.outputs.transformed_data_prefix"
    ["publish_state_prefix"] = "$.<upstream>.outputs.publish_state_prefix"
    ["current_state_prefix"] = "$.<upstream>.outputs.current_state_prefix"
    ["connection_creation_enabled"] = connectionCreationEnabled
    ["executor_enabled"] = executorEnabled
    when (connectionEntity != null) { ["connection_entity"] = connectionEntity }
    when (transformedNonDataPrefix != null) {
      ["transformed_nondata_prefix"] = transformedNonDataPrefix
    }
    when (zeroOutConfig != null) {
      ["zero_out_config"] = <RenderDirective serializing the spec>
    }
  }
  dependsOn { upstream }
}
```

`executorEnabled` can be a Boolean literal or an exact workflow placeholder string.

`connectionEntity` is the full connection entity JSON (typeName + attributes) used
for connection creation. It defaults to the `"{{connection}}"` form placeholder.
Set it to `null` (on the node, or via `pipeline.publish.connectionEntity`) to omit
`connection_entity` from the args entirely. `connectionEntity` is **linked** to
`connectionCreationEnabled`, which defaults to `connectionEntity != null`: a `null`
entity therefore also sets `connection_creation_enabled = false` (publish targets an
existing connection and creates nothing), while a present entity sets it `true`.
Override `connectionCreationEnabled` explicitly to disable creation even when an
entity is present. For the auto-generated default publish node, set the app-level
`publishExecutorEnabled`; for `extraNodes["publish"] = new PublishNode { ... }`,
set `executorEnabled` on that node.

`transformedNonDataPrefix` is the object-store prefix holding the run's
transformed **non-data** payloads — what the app emits alongside the asset rows
that publish reads from `transformed_data_prefix`. It is opt-in: the default
`null` omits `transformed_nondata_prefix` from the args entirely, so apps that
never set it generate byte-identical manifests. Set it on the node
(`extraNodes["publish"]`) or via `pipeline.publish.transformedNonDataPrefix`,
normally to an output reference:

```pkl
pipeline {
  publish {
    transformedNonDataPrefix = "$.extract.outputs.transformed_nondata_prefix"
  }
}
```

The value is passed through verbatim, so a literal prefix or a form placeholder
works too. Set it only when the upstream node actually emits non-data payloads —
pointing it at an output key the extract workflow never populates leaves publish
resolving a prefix that does not exist. It does not affect
`transformed_data_prefix`, the publish state / current-state args, or any other
node. See [`examples/publish-controls/`](../examples/publish-controls/).

#### `ZeroOutSpec` — zero-out for cross-connection enrichers

A **cross-connection enricher** (Coalesce, dbt, Monte Carlo) writes its own
namespaced attributes onto assets another connector owns. When one of those
assets falls out of the enricher's run, publish's default is a hard Atlas
DELETE — which destroys a still-live asset the enricher only enriches, taking
its downstream lineage and its user-curated tags and descriptions with it. A
zero-out spec replaces that DELETE with an UPSERT that clears just the
enricher's own attributes:

```pkl
class ZeroOutSpec {
  exclude: Listing<AtlasIdentifier>?             // required; `exclude {}` = zero out every type
  attrs: Mapping<AtlasIdentifier, Any> = new Mapping {}      // -> entity.attributes
  rootAttrs: Mapping<AtlasIdentifier, Any> = new Mapping {}  // -> entity root, emitted as root_attrs
}

typealias AtlasIdentifier = String(matches(Regex("[A-Za-z_][A-Za-z0-9_]*")))
```

Set it via `PublishNode.zeroOutConfig` or, on the typed pipeline,
`PublishStep.zeroOutConfig`:

```pkl
pipeline {
  publish {
    zeroOutConfig = new ZeroOutSpec {
      // Types this app owns outright — these keep being hard-deleted.
      exclude { "Process"; "ColumnProcess" }
      attrs {
        ["sqlCoalesceNodeStatus"] = null
        ["sqlCoalesceProjectId"] = null
      }
      rootAttrs { ["classifications"] = new Listing {} }
    }
  }
}
```

which generates:

```json
"zero_out_config": {"exclude":["Process","ColumnProcess"],"attrs":{"sqlCoalesceNodeStatus":null,"sqlCoalesceProjectId":null},"root_attrs":{"classifications":[]}},
```

`exclude` names the types that still receive a hard DELETE — the enricher's own
native types, which it owns outright. Every other type in the stale diff gets
the zero-out UPSERT.

`attrs` is `attribute -> value`, **never a list of attribute names**: publish
writes each value as-is, so a connector's natural zero can be `null` for a
scalar, an empty listing for a list-valued attribute such as
`sqlCoalesceTags`, or `""` — publish uses `is not None` rather than truthiness
precisely so that falsy-but-valid Atlas values survive. `rootAttrs` is the same
shape for entity-root fields (`classifications` being the usual one) and renders
under the publish app's wire name, `root_attrs`.

The default `null` **omits the arg entirely**, and an absent `zero_out_config`
is exactly how zero-out stays off in publish — so apps that never set it
generate byte-identical manifests. Do not construct an empty spec to disable it.

`exclude` is required, and is declared nullable only because Pkl gives every
`Listing`-typed property an implicit empty default. An empty `exclude` carries
real meaning — "zero out every type", correct for an enricher whose cache only
ever holds types it enriches — so it has to stay distinguishable from unset.
Write `exclude {}` to opt into it; leaving `exclude` unset fails generation.

Keys publish reserves are rejected rather than silently discarded: `attrs`
cannot set `qualifiedName` or `isPartial` (publish assigns both after applying
`attrs`), and `rootAttrs` cannot set `typeName` or `attributes`.

**Why a typed class and not a plain `Mapping`.** Inside one publish args block,
`null` is used with two opposite meanings, and no single renderer setting serves
both:

* The connection-cache / current-state flags are nulled out by some enricher
  contracts to make the keys **absent**. Publish defaults an absent
  `current_state_enabled` to `true`, and their mere presence morphs `Process`
  entities into rejected `PartialObject`s. That relies on the manifest's stock
  `JsonRenderer` **stripping** nulls.
* `zero_out_config.attrs` needs its nulls **preserved** — they are the zero
  values being written, splatted verbatim into the synthesized entity.

Flipping `omitNullProperties = false` on `manifestOutput` is therefore not the
fix: it would emit the four flags as `null` and break publish. Instead the
toolkit serializes the spec through a `RenderDirective` whose `text` is emitted
verbatim, using a null-preserving, single-line `JsonRenderer` scoped to that one
value. Both behaviours then hold in the same args block. Setting `zeroOutConfig`
changes nothing else — the prefixes, connection args and state flags are
untouched.

A raw `ZeroOutSpec` dropped straight into an `args` mapping would render with
Pkl property names (`rootAttrs`, not `root_attrs`) and with its zero values
stripped — a manifest that generates cleanly and then misbehaves in publish — so
generation fails with a pointer to `zeroOutConfig` instead. Apps that previously
hand-wrote this JSON as a raw Pkl string plus a post-generate merge script should
delete both and set the typed property; a hand-written string is spliced
unparsed, so a typo produces a broken manifest with no error at eval time.

Not offered on `LineagePublishNode`: its stale diff is the connector's own
`Process` / `ColumnProcess` entities, precisely the types an enricher
hard-deletes, so a spec there would exclude everything it saw. If a lineage
publish ever genuinely needs one, add the property rather than routing a raw
JSON string through `LineagePublishNode.extraArgs`.

See [`examples/publish-controls/`](../examples/publish-controls/).

If the workflow form contains `enable-tags`, `PublishNode` also emits
`tag_pipeline_enabled = "{{enable-tags}}"` and
`tag_attachments_prefix = "$.extract.outputs.tag_attachments_prefix"` by
default. This is inherited by both the toolkit-generated publish node and custom
`extraNodes["publish"] = new PublishNode { ... }` nodes. The extract workflow must return
`tag_attachments_prefix`; native Databricks uses that output to point publish-app
at connector-emitted `{output_path}/transformed/tag_attachments` payloads for
typedef resolution and classification enrichment. Without `tag_pipeline_enabled`,
publish-app can receive TagAttachment entities while still stripping
classifications from Atlas payloads. Set app-level `publishTagPipelineEnabled` or
`publishTagAttachmentsPrefix` only when an app uses a different form field or
extract output key.

If both `enable-tags` and legacy `enable-tag-sync` exist, the toolkit prefers
`enable-tags`. Apps that only expose `enable-tag-sync` still get
`tag_pipeline_enabled = "{{enable-tag-sync}}"`.

For compact Automation Engine step labels, set app-level
`extractActivityDisplayName` or `publishActivityDisplayName`. The extract default
is `"Extract {displayName} Metadata"` and the default publish label is
`"Publish to Atlas"`, so existing manifests do not change unless an app opts in.
These fields only change manifest `activity_display_name`; they do not change
node ids, workflow types, task queues, app names, dependencies, or args. For a
custom `extraNodes["publish"]`, set `displayName` directly on that `PublishNode`
because app-level `publishActivityDisplayName` only applies to the
toolkit-generated default publish node.

For built-in extract/default publish retry and timeout policy, use
`extractNodeErrorHandling` and `publishNodeErrorHandling`. These fields emit
manifest `error_handling` without replacing the generated nodes, and only accept
workflow-safe `ErrorHandlingConfig` values. See `examples/publish-controls/`.

### NotificationNode

Pre-built run-completion notification system node. The toolkit appends it
automatically as `notifications` when `notifications = true`:

```pkl
class NotificationNode extends DAGNode {
  displayName = "Notify on workflow completion"
  workflowType = "NotificationWorkflow"
  appName = "notification-app"
  dependsOnCondition = new DependencyCondition { tag = "workflow_complete" }
  args {
    ["metadata"] {
      ["notification_type"] = "workflow_completion_alert"
      ["workflow_name"] = "$.workflow.name"
      ["workflow_qualified_name"] = "$.workflow.qualified_name"
      ["workflow_slug"] = "$.workflow.slug"
      ["status"] = "$.workflow.status"
      ["run_details_url"] = "$.workflow.run_url"
      ["workflow_run_guid"] = "$.workflow.run_id"
      ["error_message"] = "$.failure.message"
      ["error_category"] = "$.failure.category"
      ["suggested_action"] = "$.failure.suggested_action"
      ["failed_node_id"] = "$.failure.node_id"
      ["failed_activity"] = "$.failure.activity"
    }
  }
}
```

It renders `app_name = "notification-app"` and
`task_queue = "atlan-notification-app-{deployment_name}"`. Automation Engine
resolves the `$.workflow.*` and `$.failure.*` placeholders when the finalizer
runs, then the notification app fans the alert out to the tenant's enabled
integrations and decides delivery per integration (`failureOnly`). The finalizer
uses `$.workflow.status`; AE exposes the real terminal status for this run-level
completion node (`Succeeded` or `Failed`), and `$.failure.*` resolves to empty
strings on a successful run. (`notification_type` keeps the
`workflow_completion_alert` value for routing back-compat.)

Set `notifications = true` for apps that should self-notify on workflow-run
completion. To replace the default target or payload, define
`extraNodes["notifications"]`.

### QueryIntelligenceNode

Pre-built Query Intelligence workflow node. Defaults:
- `upstream = "extract"`
- `displayName = "Parse SQL Queries"`
- `workflowType = "QueryIntelligenceWorkflow"`
- `appName = "automation-engine"`
- `taskQueue = "atlan-query-intelligence-{deployment_name}"`

Required:
- `sqlKey`
- one of `vendorName` or `vendorKey`

The default `inputPrefix` / `outputPrefix` assume the extract node emits
`qi_input_prefix` and `qi_output_prefix`. Override them for connectors that
use different path names such as `transformed_data_prefix` or
`view_lineage_output_prefix`.

```pkl
class QueryIntelligenceNode extends DAGNode {
  hidden upstream: String = "extract"
  connectionQualifiedName: String = "$.<upstream>.outputs.connection_qualified_name"
  inputPrefix: String = "$.<upstream>.outputs.qi_input_prefix"
  outputPrefix: String = "$.<upstream>.outputs.qi_output_prefix"
  vendorName: String?
  vendorKey: String?
  sqlKey: String
  catalogKey: String = "DATABASE_NAME"
  schemaKey: String = "SCHEMA_NAME"
  @Deprecated timestampKey: String = "START_TIME"
  mineOutputType: "parquet"|"json" = "json"
  @Deprecated parsingMode: "fast"|"fallback"|"schema-aware"|"competitive"|"lorien-only" = "fallback"
  @Deprecated extraFilter: String?
  indirectLineage: Boolean|String? = null
  ignoreOrphans: Boolean|String? = null
  @Deprecated columnsToPreserve: String?
  relatedAssetsOutputPrefix: String?
  @Deprecated parserArtifactsKey: String?
  @Deprecated connectionCacheKey: String?
  currentStatePrefix: String?
  @Deprecated instanceName: String?
}
```

Validation enforced at `pkl eval` time:
- `vendorName` or `vendorKey` must be set

Cloud bucket and backend are resolved from the QI app's pod environment, not
per-workflow args. Configure storage at the QI app deployment, not on this node.

**Deprecated fields (kept for back-compat, ignored by the QI app):**

| Field | Reason |
|---|---|
| `timestampKey` | QI no longer filters records by timestamp. |
| `parsingMode` | Parsing strategy is now tuned internally by QI per workload. |
| `columnsToPreserve` | All columns/fields are preserved in JSON mode (now the default). |
| `parserArtifactsKey` | No longer consumed by QI. |
| `instanceName` | Instance name is read from QI app environment variables, not workflow args. |
| `extraFilter` | QI no longer filters input records; the arg is dropped by its input model. |
| `connectionCacheKey` | QI resolves the connection cache internally, not from a per-workflow key. |

These fields still emit their corresponding args into `manifest.json` when set,
but the QI app discards them. New contracts should not set them.

**`mineOutputType` default flipped to `"json"`.** New integrations get JSON
automatically. `"parquet"` remains valid for legacy miner-style inputs but
should not be used by new contracts.

Typical crawler-style example:

```pkl
extraNodes {
  ["qi"] = new QueryIntelligenceNode {
    vendorName = "athena"
    sqlKey = "attributes.definition"
    catalogKey = "attributes.databaseName"
    schemaKey = "attributes.schemaName"
    inputPrefix = "$.extract.outputs.transformed_data_prefix"
    outputPrefix = "$.extract.outputs.view_lineage_output_prefix"
  }
}
```

`indirectLineage` and `ignoreOrphans` are `Boolean|String?` (HYP-793 pattern).
Use a Boolean literal for static values, or an exact template placeholder
string when the value must be wired from a workflow form field:

```pkl
extraNodes {
  ["qi"] = new QueryIntelligenceNode {
    vendorName = "snowflake"
    sqlKey = "QUERY_TEXT"
    ignoreOrphans = true                          // static
    indirectLineage = "{{indirect-lineage}}"      // templated form field
  }
}
```

Heracles substitutes exact workflow parameter names only. Dotted placeholders
such as `"{{control_config.indirect_lineage}}"` are not resolved — they are
stripped from the DAG inputs before the workflow starts, so QI silently runs
with its default. The placeholder must match a workflow form input key.

The QI app coerces resolved string values (`"true"`, `"false"`, `"1"`, `"0"`,
`"yes"`/`"no"`, `"on"`/`"off"`, case-insensitive) to bool via Pydantic. Empty
strings and unrecognised values fail Pydantic validation at workflow start —
omit the field instead of emitting `""` to mean "use default".

### PopularityMineColumnMapping

Typed source-specific query-history column mapping for `PopularityNode`.
Defaults mirror `atlan-popularity-app`'s built-in `MineColumnMapping`
(Snowflake-shaped). Override only fields that use different source column
names. The class is purely additive: existing connectors that don't set
`mineColumnMapping` still emit no `mine_column_mapping` block.

```pkl
class PopularityMineColumnMapping {
  queryId: String = "QUERY_ID"
  userName: String = "USER_NAME"
  warehouseName: String = "WAREHOUSE_NAME"
  roleName: String = "ROLE_NAME"
  totalElapsedTime: String = "TOTAL_ELAPSED_TIME"
  creditsCloudServices: String = "CREDITS_USED_CLOUD_SERVICES"
  creditsCompute: String = "CREDITS_USED_COMPUTE"
  queryType: String = "QUERY_TYPE"
  startTime: String = "START_TIME"
  queryHash: String = "md5(QUERY_TEXT)"
  queryText: String = "QUERY_TEXT"
  queryTag: String = "NULL"
  queryTagsSql: String = "NULL"
  sourceQueryTypeQi: String = "SOURCE_QUERY_TYPE"
  parsedDataKeepFilter: String = "(OUTPUT_FLAGS & (33554432 | 67108864)) != 0"
  caseInsensitiveMatch: Boolean = true
  hasNativeInputs: String?
  nativeInputsPayload: String?
}
```

Per-source guidance for the source-shape fields:

- `queryHash` / `queryText`:
  Pop-app pins `query_hash = md5(<text-column>)` across all sources — see
  `tests/test_query_hash_convention.py` in `atlan-popularity-app`. Native
  source hash columns (Snowflake `QUERY_HASH`, Redshift `HASH`) are
  intentionally NOT used: Snowflake's hash is version-bumped/undocumented and
  breaks cross-tenant and cross-source comparability. The toolkit default
  matches pop-app's Snowflake default; non-Snowflake connectors override the
  text-column name.
  - Snowflake: `md5(QUERY_TEXT)` / `QUERY_TEXT` (default).
  - BigQuery: `md5(CLEANED_QUERY)` / `CLEANED_QUERY`.
  - Databricks: `md5(statement_text)` / `statement_text`.
  - Redshift: `md5(QUERYTXT)` / `QUERYTXT`.
  Both are required even on sources where the values are not consumed
  downstream — popularity's canonical `v_mined` projection references both
  unconditionally.
- `sourceQueryTypeQi`: SQL expression projected as `SOURCE_QUERY_TYPE` on the
  parsed-data view (`v_qi`). Snowflake / BigQuery parsed_data carry this
  column natively; Databricks parsed_data does NOT, so set
  `"NULL::VARCHAR"` there. Set `"NULL::VARCHAR"` for any source whose
  parsed_data does not natively expose `SOURCE_QUERY_TYPE`.
- `parsedDataKeepFilter`: SQL predicate applied at `v_qi` build time to keep
  only popularity-relevant parsed rows. Default is QI's `OUTPUT_FLAGS`
  bitmask — bit 25 (Gudusoft, `33554432`) plus bit 26 (sqlglot,
  `67108864`). Sources still pre-dating `OUTPUT_FLAGS` can override to
  `"COALESCE(HAS_ERROR, FALSE) = FALSE"`.
- `caseInsensitiveMatch`: case-folding for asset matching. Default `true`
  matches the miner YAMLs in marketplace-packages
  (Snowflake / BigQuery / Redshift / Databricks).

The rendered manifest uses the snake_case keys expected by
`PopularityParameters.mine_column_mapping`, for example `query_id`,
`credits_cloud_services`, `query_hash`, `query_text`, `source_query_type_qi`,
`parsed_data_keep_filter`, `case_insensitive_match`, and
`native_inputs_payload`.

### PopularityNode

Pre-built Popularity app workflow node. Defaults:
- `displayName = "Compute Popularity"`
- `workflowType = "PopularityWorkflow"`
- `appName = "popularity"`
- `taskQueue = "atlan-popularity-{deployment_name}"`
- waits for `queryIntelligenceNode = "qi"` and `assetPublishNode = "publish"` to succeed
- omits `lake_provider` unless `lakeProvider` is explicitly set
- omits `window_days`, `top_n_queries`, `top_n_users`, `dry_run`, `parsed_data_filter_has_error`, and `relationships_output_attribution` unless explicitly set

Required:
- `tenantId`
- `parsedDataPrefix`
- `minedDataPrefix`
- `connectionCachePath`
- `outputPrefix`

`tenantId` should come from a trusted runtime/session source, not from a
user-editable form value. `connectionCachePath` must be the exact SQLite cache
object key or local file path. For cloud runs the popularity app downloads this
single object; a directory prefix such as `connection-cache` is not sufficient.
By default the node omits `lake_provider` so the Popularity app can use its own
trigger defaults and deployment environment. Set `lakeProvider` only as an
explicit storage override.

The Popularity app owns the runtime defaults for `windowDays`, `topNQueries`,
`topNUsers`, `dryRun`, `parsedDataFilterHasError`, and
`relationshipsOutputAttribution` (`30`, `5`, `10`, `false`, `false`, and
`false`). The toolkit omits these args by default; set them only when the
connector intentionally needs a fixed non-default value or exposes a workflow
setup control for the value. Use literals for fixed non-defaults, for example
`windowDays = 60`.

When a connector exposes Popularity scalar controls, set exact workflow
placeholders such as `"{{popularity-window-days}}"`. The renderer validates
these placeholders against `uiConfig.properties`: numeric properties must
reference an existing `NumericInput`; Boolean properties must reference
an existing `BooleanInput` or `Switcher`. Malformed placeholders,
missing fields, or mismatched widget types fail PKL generation instead of
silently relying on Heracles placeholder stripping.

```pkl
uiConfig {
  tasks {
    ["Popularity"] {
      inputs {
        ["popularity-window-days"] = new NumericInput {
          title = "Window Days"
          default = 60
          validationRules {
            new Dynamic { type = "number"; required = false; min = 1; message = "Window days must be at least 1." }
          }
        }
      }
    }
  }
}

extraNodes {
  ["popularity"] = new PopularityNode {
    // required prefixes omitted for brevity
    windowDays = "{{popularity-window-days}}"
  }
}
```

`extraArgs` is only for new Popularity app args that the toolkit does not model
yet. It cannot set first-class arg keys such as `window_days`; use the typed
`PopularityNode` property instead.

```pkl
class PopularityNode extends DAGNode {
  queryIntelligenceNode: String? = "qi"
  assetPublishNode: String? = "publish"
  waitForQueryIntelligence: Boolean = true
  waitForAssetPublish: Boolean = true
  connectionQualifiedName: String = "$.extract.outputs.connection_qualified_name"
  tenantId: String
  parsedDataPrefix: String
  minedDataPrefix: String
  connectionCachePath: String
  outputPrefix: String
  accessHistoryDataPrefix: String?
  windowDays: (Int(this >= 1)|String)?
  topNQueries: (Int(this >= 1)|String)?
  topNUsers: (Int(this >= 1)|String)?
  lakeProvider: ("local"|"aws"|"gcp"|"azure")? = null
  mineColumnMapping: PopularityMineColumnMapping?
  includeFilter: Mapping<String, Listing<String>>?
  excludeFilter: Mapping<String, Listing<String>>?
  parsedDataFilterHasError: (Boolean|String)?
  relationshipsOutputAttribution: (Boolean|String)?
  queryTypesToIgnore: Listing<String>?
  dryRun: (Boolean|String)?
  extraArgs: Mapping<String, Any> = new Mapping {}
}
```

Rendered args:

```json
{
  "connection_qualified_name": "$.extract.outputs.connection_qualified_name",
  "tenant_id": "$.extract.outputs.tenant_id",
  "parsed_data_prefix": "$.extract.outputs.qi_output_prefix",
  "mined_data_prefix": "$.extract.outputs.query_history_prefix",
  "connection_cache_path": "$.extract.outputs.connection_cache_path",
  "output_prefix": "$.extract.outputs.popularity_output_prefix"
}
```

Typical query-history DAG shape:

```pkl
extraNodes {
  ["qi"] = new QueryIntelligenceNode {
    vendorName = "snowflake"
    sqlKey = "QUERY_TEXT"
    inputPrefix = "$.extract.outputs.query_history_prefix"
    outputPrefix = "$.extract.outputs.qi_output_prefix"
  }
  ["publish"] = new PublishNode {
    args {
      ["connection_cache_enabled"] = true
      ["connection_cache_via_app_enabled"] = true
    }
  }
  ["popularity"] = new PopularityNode {
    tenantId = "$.extract.outputs.tenant_id"
    parsedDataPrefix = "$.extract.outputs.qi_output_prefix"
    minedDataPrefix = "$.extract.outputs.query_history_prefix"
    connectionCachePath = "$.extract.outputs.connection_cache_path"
    outputPrefix = "$.extract.outputs.popularity_output_prefix"
  }
}
```

Set `waitForQueryIntelligence = false` when `parsedDataPrefix` already points
to parsed QI output. Set `waitForAssetPublish = false` when
`connectionCachePath` points to a pre-existing cache. If either wait flag is
true, the corresponding node id must be non-null.

`queryTypesToIgnore` is omitted by default so the popularity app uses its own
default ignored query types. Set `queryTypesToIgnore {}` only when you
intentionally want no ignored query types.

### LineageNode

Pre-built Lineage app workflow node. Defaults:
- `upstream = "extract"`
- `displayName = "Build Lineage Entities"`
- `workflowType = "LineageWorkflow"`
- `appName = "automation-engine"`
- `taskQueue = "atlan-lineage-{deployment_name}"`
- JSON/view-lineage input: `fileType = "json"`, `inputPath = ""`, `parsedViewsPath = "$.extract.outputs.view_lineage_output_prefix"`
- Native crawler output paths: `lineageOutputPath = "$.extract.outputs.lineage_stage_prefix"`, `cachePath = "connection-cache"`
- Storage settings: `lake_provider` and `cloud_storage_bucket` are omitted by default so the Lineage app can resolve tenant object-store settings from deployment environment. Set `lakeProvider` and `cloudStorageBucket` only as explicit transitional or non-default storage overrides.

Required:
- `connectorName`
- `sqlUnquotedCase` (`"upper"`, `"lower"`, or `"preserve"`)
- `ignoreAllCase`

```pkl
class LineageNode extends DAGNode {
  hidden upstream: String = "extract"
  connectionQualifiedName: String = "$.<upstream>.outputs.connection_qualified_name"
  connectorName: String
  sessionKey: String = "view-lineage"
  sqlUnquotedCase: "upper"|"lower"|"preserve"
  ignoreAllCase: Boolean
  inputPath: String = ""
  parsedViewsPath: String? = "$.<upstream>.outputs.view_lineage_output_prefix"
  lineageOutputPath: String = "$.<upstream>.outputs.lineage_stage_prefix"
  cachePath: String = "connection-cache"
  stagePath: String?
  lakeProvider: ("local"|"aws"|"gcp"|"azure")?
  cloudStorageBucket: String?
  localOutputPrefix: String?
  fileType: "parquet"|"json" = "json"
  azureBlob: Boolean?
  isTestEnv: Boolean?
  excludeFilePattern: String?
  includeFilePattern: String?
  enableSharded: Boolean?
  enableParentJobScoping: Boolean?
  enableFallbackMatch: Boolean?
  includeIndirectColumnRelations: Boolean?
  parsedViewsCurrentState: String?
  processRoutines: Boolean?
  routineMappingsPath: String?
  columnMapping: Mapping<String, String>?
  jsonKeyMapping: Mapping<String, String>?
  sortColumns: String?
  lineageCurrentState: String?
  workflowName: String?
  runName: String?
  tenantId: String?
  packageName: String?
  gudusoftVersion: String?
  startTimeEpoch: Int?
  endTimeEpoch: Int?
  maxParallelChunks: Int?
  maxRowsPerChunk: Int?
  ingestGroupSize: Int?
  maxParallelIngestGroups: Int?
  enableAccuracyTest: Boolean?
  traceDir: String?
  checkpointDir: String?
  resumeFromStage: Int?
  extraArgs: Mapping<String, Any> = new Mapping {}
}
```

Athena-style view lineage example:

```pkl
extraNodes {
  ["qi"] = new QueryIntelligenceNode {
    vendorName = "athena"
    sqlKey = "attributes.definition"
    catalogKey = "attributes.databaseName"
    schemaKey = "attributes.schemaName"
    inputPrefix = "$.extract.outputs.transformed_data_prefix"
    outputPrefix = "$.extract.outputs.view_lineage_output_prefix"
  }
  ["publish"] = new PublishNode {
    args {
      ...super.args
      ["connection_cache_enabled"] = true
      ["connection_cache_via_app_enabled"] = true
      ["current_state_via_app_enabled"] = true
    }
  }
  ["lineage-app"] = new LineageNode {
    connectorName = "athena"
    sqlUnquotedCase = "lower"
    ignoreAllCase = false
    dependsOn = null
    dependsOnCondition = new DependencyCondition {
      andConditions {
        new DependencyCondition { nodeId = "qi"; tag = "success" }
        new DependencyCondition { nodeId = "publish"; tag = "success" }
      }
    }
  }
  ["lineage-publish"] = new LineagePublishNode {}
}
```

Use `dependsOn = new Listing { ... }` for shorthand success fan-in. Use
`dependsOn = null` plus `dependsOnCondition` when the dependency should be
documented as an explicit AE condition. The amendment form `dependsOn { ... }`
appends to the class default.

### LineagePublishNode

Pre-built lineage publish node. It emits the same lineage-specific publish
arguments Athena needs after Lineage app processing:
- `displayName = "Publish Lineage to Atlas"`
- `workflowType = "PublishWorkflow"`
- `appName = "publish"`
- `taskQueue = "atlan-publish-{deployment_name}"`
- `transformedDataPrefix = "$.extract.outputs.lineage_stage_prefix"`
- `publishStatePrefix = "$.extract.outputs.lineage_publish_state_prefix"`
- `currentStatePrefix = "$.extract.outputs.lineage_current_state_prefix"`
- `connection_creation_enabled = false`
- `executor_enabled = true`
- `cacheNamespace = "lineage"` rendered as `cache_namespace`
- connection cache and current-state app-cache flags enabled

The default dependency is a strict success fan-in expressed as
`dependsOnCondition`: `lineage-app` AND `publish`, both tagged `success`. This
ensures lineage publish waits for both the Lineage app and the main asset
publish to complete successfully.

Set `waitForAssetPublish = false` when the Lineage app node already waits for
asset publish. In that shape, `LineagePublishNode` emits a direct
`dependsOn { "lineage-app" }` dependency instead of a redundant fan-in.
Set `cacheNamespace = "miner-lineage"` or another unique namespace when a
multi-entrypoint app needs lineage publish state/cache isolation between
crawler, miner, or other lineage-producing workflows.

```pkl
class LineagePublishNode extends DAGNode {
  hidden upstream: String = "lineage-app"
  assetPublishNode: String = "publish"
  waitForAssetPublish: Boolean = true
  hidden extractNode: String = "extract"
  connectionQualifiedName: String = "$.<extractNode>.outputs.connection_qualified_name"
  transformedDataPrefix: String = "$.<extractNode>.outputs.lineage_stage_prefix"
  publishStatePrefix: String = "$.<extractNode>.outputs.lineage_publish_state_prefix"
  currentStatePrefix: String = "$.<extractNode>.outputs.lineage_current_state_prefix"
  connectionEntity: String = "{{connection}}"
  connectionCacheEnabled: Boolean = true
  connectionCacheViaAppEnabled: Boolean = true
  currentStateViaAppEnabled: Boolean = true
  cacheNamespace: String = "lineage"
  extraArgs: Mapping<String, Any> = new Mapping {}
}
```

Use `upstream`, `assetPublishNode`, and `extractNode` only when your DAG uses
non-standard node ids. Use `waitForAssetPublish = false` when the Lineage app
node already depends on asset publish. Use `dependsOn = new Listing { ... }`
when replacing the default fan-in entirely.

### extractFormArgs

`extractFormArgs: Mapping<String, Any>` (read-only). The form args the built-in
`extract` node renders into `inputs.args`, in the same order.

Use it when a `DAGNode` in `extraNodes` runs another workflow of this app with
the same setup form, for example a second root that reads a different part of
the source in parallel with `extract`. The node's args then follow the form as
it changes; a `DAGNode` listing every `{{placeholder}}` by hand can drift.

```pkl
extraNodes {
  ["history-extract"] = new DAGNode {
    displayName = "Extract Query History"
    workflowType = "my-app:history"
    appName = name
    taskQueue = "\(module.taskQueuePrefix)-{deployment_name}"
    args { ...module.extractFormArgs }
  }
}
```

Inside a `new DAGNode { }` body, write `module.extractFormArgs`: an unqualified
name there resolves against the node first.

**What it holds:** `app_name` (the contract `name`, the log identity),
`credential`, the SDR routing pair (`agent_json`, `extraction_method`) unless the
form models those fields itself, the `manifestTopLevelArgs`, and every uiConfig
property with `includeInManifest`. It does not hold a streaming entrypoint's
`batch` / `batch_key`, which only the extract node reads.

**What does not change:** the `extract` node renders exactly as before. The
`DAGNode` still renders its own `app_name`, `task_queue`, `depends_on` and
`error_handling`. `appName` and `taskQueue` default to Automation Engine's, so
set both when the workflow runs on this app's worker.

**Caveats:**

- The routing pair is copied as is. Heracles stamps an SDR agent's task queue
  only on the node named `extract`, so whether another node carrying the pair
  runs on the agent depends on the app's own routing. Filter the pair out for a
  step that needs nothing from the customer's network.
- A follow-on step that only reads extract's output needs no form args: give it
  a `DAGNode` with narrow `$.extract.outputs.*` hand-off args instead.
- Assigning `extractFormArgs` is refused at `pkl eval` (it is `fixed`).

See [`examples/extract-form-args/`](../examples/extract-form-args/).

### AE Activity Nodes (`FetchEntitiesNode`, `MergeNode`, `ActivityNode`)

A `DAGNode` always renders `activity_name = "execute_workflow"` and starts a child
workflow. To call an Automation Engine activity directly, such as `fetch_entities` or
`merge`, add an `AEActivityNode` to `extraNodes` instead. `extraNodes` is typed
`Mapping<String, DAGNode|AEActivityNode>`, so both kinds mix in one DAG.

```pkl
abstract class AEActivityNode {
  displayName: String
  appName: String = "automation-engine"     // the app that registers the activity
  dependsOn: Listing<String>?               // same as DAGNode.dependsOn
  dependsOnCondition: DependencyCondition?  // same as DAGNode.dependsOnCondition
  errorHandling: ErrorHandlingConfig?       // default null → AE's per-activity defaults
}

class FetchEntitiesNode extends AEActivityNode {   // activity_name = "fetch_entities"
  sqlInput: String?                    // exactly one of sqlInput / sqlInputFile
  sqlInputFile: String?
  engine: ("daft"|"duckdb")?           // AE default: "daft"
  extraInput: Mapping<String, Any>     // other FetchEntitiesInput fields (sql_config, incremental)
}

class MergeNode extends AEActivityNode {           // activity_name = "merge"
  inputPrefixes: Listing<String>(!isEmpty)  // input_0, input_1, … in the SQL
  sql: String?                         // exactly one of sql / sqlFile
  sqlFile: String?
  declaredTier: ("s"|"m"|"l")?
  extraInputs: Mapping<String, Any>    // other MergeInput fields
}

class ActivityNode extends AEActivityNode {        // any other AE activity
  activityName: String
  inputs: Mapping<String, Any>         // rendered verbatim; not checked by the toolkit
}
```

Rendered shape (`FetchEntitiesNode { displayName = "Fetch Assets"; sqlInputFile = ""; engine = "duckdb" }`):

```json
{
  "node_type": "activity",
  "activity_name": "fetch_entities",
  "activity_display_name": "Fetch Assets",
  "app_name": "automation-engine",
  "inputs": { "input": { "sql_input_file": "", "engine": "duckdb" } }
}
```

What changes compared with a `DAGNode`:

- `node_type: "activity"` is rendered. `DAGNode` output does not change and still omits it.
- `inputs` is the activity's own shape. There is no `workflow_type`, `task_queue` or `args`
  envelope, and the toolkit stamps no `app_name` arg (CNCT-93 applies to `args` only).
- `errorHandling` defaults to `null`, not the 1-day `DAGNode` default, so AE applies the
  activity's registered timeouts. `heartbeatTimeoutSeconds` is allowed. It must still be
  less than `startToCloseTimeoutSeconds`.
- `depends_on` renders exactly as on a `DAGNode`.

Caveats:

- The SQL-source checks treat an empty string as set. An app that fills `sql_input_file` or
  `sql` in at submission time can render `""`. AE rejects an empty value at run time, so
  something must fill it.
- `extraInput` / `extraInputs` cannot set a typed field. Use the typed property.
- `ActivityNode.inputs` is not validated by the toolkit. AE validates it on submission.
- Downstream nodes read a fetch or merge result from `$.<node>.outputs.output_path`.

See `examples/ae-activities/` for three fetch → merge branches fanning in to an app
workflow.

### Custom Pipeline Example

Insert QI and enrichment nodes between extract and publish:

```pkl
extraNodes {
  ["qi"] = new QueryIntelligenceNode {
    vendorKey = "datasource/vendor"
    sqlKey = "rendered_source"
    catalogKey = "datasource/database"
    schemaKey = ""
    inputPrefix = "$.extract.outputs.transformed_data_prefix"
    outputPrefix = "$.extract.outputs.qi_output_prefix"
  }
  ["transform"] = new DAGNode {
    displayName = "Transform & Enrich"
    workflowType = "TransformWorkflow"
    taskQueue = "atlan-redshift-{deployment_name}"
    // Set appName to match the worker this node runs on. Because taskQueue is set
    // explicitly, appName does NOT default from it — leaving it at the DAGNode
    // default "automation-engine" would stamp app_name: "automation-engine" on a
    // node that runs on the redshift worker, misattributing its logs.
    appName = "redshift"
    args {
      ["qi_output"] = "$.extract.outputs.qi_output_prefix"
    }
    dependsOn { "qi" }
  }
  ["publish"] = new PublishNode {
    upstream = "transform"
  }
}
```

Result: `extract → qi → transform → publish`

### DAG Value Types

| Type | Example | Resolved By |
|---|---|---|
| `{{param}}` | `"{{credential}}"` | Heracles (at submission) |
| `$.node.outputs.*` | `"$.extract.outputs.connection_qualified_name"` | AE (at runtime) |
| Static | `true`, `"jdbc"` | Passed through |

---

## ConditionalInput — Conditional Widget Switching

Renders a `type: "conditional"` property whose base widget can be any type (not just radio). Used when a form field needs to switch between widget types based on other form values — e.g., sqltree in direct mode, text input in agent mode.

### Properties

| Property | Type | Default | Description |
|---|---|---|---|
| `baseWidgetType` | String | `"radio"` | Base widget type (`"sqltree"`, `"apitree"`, `"connection"`, `"radio"`, etc.) |
| `baseEnum` | Listing<String>? | null | Base enum values (for radio/select base widgets) |
| `baseEnumNames` | Listing<String>? | null | Base enum display names |
| `default` | Any? | null | Default value |
| `conditions` | Listing<Condition>? | null | Conditions that override the base rendering |
| `additionalProperties` | Dynamic? | null | Extra properties (e.g., `{ type = "array" }` for sqltree) |
| `outputValueType` | String | inferred | Generated `_input.py` value type. Inferred as `"object"` for object base widgets; set to `"object"` when a conditional branch renders `dsnTreeMap` or another object-returning widget. |
| `uiType` / `content` / `iconName` / `hideWidgetIcon` / `linkConfig` | mixed | null | Generic base UI props used by widgets such as `InfoBanner`. |
| `widgetConfig` | Any? | null | Generic base UI config object used by widgets such as `dsnTreeMap`. |
| `sqlQuery` | String? | null | SQL query (when `baseWidgetType = "sqltree"`) |
| `credentialRef` | String? | null | Credential variable name; emits `credential` (when sqltree or apitree) |
| `connectorConfig` | String? | null | Connector config name; emits `connectorConfigName` (when sqltree or apitree) |
| `schemaExcludePatterns` | List<String>? | null | Schema exclude patterns (when sqltree) |
| `databaseExcludePatterns` | List<String>? | null | Database exclude patterns (when sqltree) |
| `desc` | String? | null | Description text (when sqltree) |
| `multiSelect` | Boolean? | null | Multi-select. Emits `isMultiple` when `baseWidgetType = "apitree"`, `multiple` otherwise |
| `dependsOn` | String? | null | Sibling form field whose value scopes the sqltree branch; emits `dependentConnectionField` |
| `databasesUnselectable` | Boolean? | null | Lock database-level selection in sqltree branch; emits `areDatabasesUnselectable` |
| `metadataTemplateKey` | String? | null | Routing key sent with the apitree's metadata request, e.g. `"folders"` — a short name, not a template body. Native SDK apps receive it as `MetadataInput.metadata_template_key` and the metadata handler picks what to list from it. Legacy REST connectors use it to select an entry in the credential configmap's `restMetadataTemplate`. Emitted as `metadataTemplateKey` (when apitree). |
| `metadataTransformerTemplateKey` | String? | null | Routing key for the output transformer. Only legacy REST connectors use it (selects an entry in `restMetadataOutputTransformerTemplate`); native SDK apps ignore it. Emitted as `metadataTransformerTemplateKey` (when apitree). |
| `flatten` | Boolean? | null | Flatten values retrieved via API; emits `flattenValue` (when apitree) |
| `strict` | Boolean? | null | Strictly check the tree returned via API; emits `treeCheckStrictly` (when apitree) |
| `connOptions` | Boolean? | null | Show connection options (when `baseWidgetType = "connection"`) |

### Condition

Each `Condition` in a `conditions` listing (used by `ConditionalInput` and `ConditionalFieldSpec`) carries one match source plus per-condition overrides.

| Property | Type | Description |
|---|---|---|
| `property` | String? | Simple match: form property name to check. Pair with `value`. |
| `value` | Any? | Simple match: value that triggers this condition. Booleans are supported for widgets such as `switcher`. |
| `labFlag` | String? | Match when a lab flag is set. |
| `featureFlag` | String? | Match when a feature flag is set. |
| `filter` | Dynamic? | Compound `$and` / `$or` tree evaluated against sibling form fields. Emitted verbatim alongside `ui`; `property`/`value` are typically left null. Use for multi-property combos like SAP's `connection-type` × `extraction-method`. |
| `overrideUi` | Widget \| Mapping<String, Any>? | Widget override applied when the match succeeds. Use `Widget` for reusable frontend props, or a mapping for fully custom UI props. |
| `overrideType` | String? | Override property `type` when the match succeeds. Useful when a conditional base wrapper renders as a scalar widget such as `credential`. |
| `overrideEnum` / `overrideEnumNames` | Listing<String>? | Override enum values / display names when the match succeeds. |
| `overrideRequired` | Boolean? | Override `required` when the match succeeds. |
| `overrideDefault` | Any? | Override default value when the match succeeds. |

### Example: SqlTree with Agent Mode Fallback

```pkl
["include-filter"] = new ConditionalInput {
  title = "Include Metadata"
  helpText = "Only selected databases and schemas will be extracted."
  baseWidgetType = "sqltree"
  sqlQuery = "show atlan schemas"
  credentialRef = "credential-guid"
  schemaExcludePatterns = List("pg_*", "information_*")
  width = 4
  additionalProperties = new Dynamic { type = "array" }
  conditions {
    new Condition {
      property = "extraction-method"
      value = "agent"
      overrideUi = new Widget {
        widget = "input"
        label = "Include Filter"
        help = "Enter filter as JSON"
        placeholder = "{\"^DB1$\": [\"^SCHEMA1$\"]}"
        grid = 8
      }
    }
  }
}
```

Generates `type: "conditional"` with `ui.widget: "sqltree"` as the base, and a condition that switches to a plain text input when `extraction-method = "agent"`.

### Example: APITree with Agent Mode Fallback

In agent (SDR) mode the Atlan UI cannot reach the source credentials, so an
API-backed tree cannot load. Wrap the apitree in a `ConditionalInput` and swap in
a text input when `extraction-method = "agent"`:

```pkl
["include-folders"] = new ConditionalInput {
  title = "Include Folders"
  helpText = "Only selected folders will be crawled."
  baseWidgetType = "apitree"
  connectorConfig = "atlan-connectors-example"
  credentialRef = "credential-guid"
  metadataTemplateKey = "folders"
  width = 4
  default = new Mapping {}
  additionalProperties = new Dynamic { type = "array" }
  conditions {
    new Condition {
      property = "extraction-method"
      value = "agent"
      overrideUi = new Mapping<String, Any> {
        ["widget"] = "input"
        ["label"] = "Include Folders"
        ["placeholder"] = #"{"^folder1$": [], "^folder2$": []}"#
        ["grid"] = 4
      }
    }
  }
}
```

The base (direct-mode) `ui` carries the same keys a plain `APITree` emits:
`widget: "apitree"`, `connectorConfigName`, `credential`, and
`metadataTemplateKey`. `metadataTransformerTemplateKey`, `flatten`,
`strict`, and `multiSelect` emit `metadataTransformerTemplateKey`,
`flattenValue`, `treeCheckStrictly`, and `isMultiple` only when set.

`metadataTemplateKey` is a routing key, not a template. The frontend sends it
with the tree's metadata request. A native SDK app receives it as
`MetadataInput.metadata_template_key` (also mirrored onto `object_filter`), and
its metadata handler decides what to list, e.g. folders vs. projects. The key
names here match the emitted `ui` keys; `APITree` keeps its older
`metadataTemplate` / `metadataTransformer` names. Unlike `APITree`,
`ConditionalInput` does not default `credentialRef`, `default`, or
`additionalProperties`; set them as shown. Other base widget types are
unchanged: a sqltree `multiSelect` still emits `multiple`. Both
`Widgets.ConditionalInput` (re-exported by App.pkl) supports these properties.

---

## AgentSelector — PKL Reserved Keywords

`AgentSelector.agentConfigEntries` accepts `Listing<Any>` to support nested objects that need `"default"` or `"hidden"` as JSON keys.

**`hidden` keyword** — use backtick escaping (idiomatic PKL):
```pkl
new Dynamic {
  ui = new Dynamic {
    `hidden` = true    // renders as "hidden": true
  }
}
```

**`default` keyword** — backtick escaping does NOT work (PKL silently drops it). Use `Mapping` instead:
```pkl
new Mapping {
  ["default"] = ""     // renders as "default": ""
  ["ui"] = new Mapping {
    ["placeholder"] = "Store Credential Path"
  }
}
```

### Example: Agent Config with Credential Overrides

```pkl
["agent-json"] = new AgentSelector {
  title = ""
  placeholderText = "Agent JSON"
  agentConfigEntries {
    new Listing {
      "atlan-connectors-teradata"
      new Mapping {
        ["properties"] = new Mapping {
          ["agent-type"] = new Mapping {
            ["type"] = "string"
            ["ui"] = new Mapping { ["hidden"] = true }
          }
          ["basic"] = new Mapping {
            ["properties"] = new Mapping {
              ["username"] = new Mapping {
                ["default"] = ""
                ["ui"] = new Mapping { ["placeholder"] = "Store Credential Path" }
              }
            }
          }
        }
      }
    }
    new Listing { "atlan-connectors-agent" }
  }
}
```

When combining `ConditionalInput` and `AgentSelector`, add a targeted example or
Pkl test for the generated workflow JSON.

The `atlan-connectors-agent` entry above is a reference to the shared secure-agent configmap. It does not cause app contract generation to emit `atlan-connectors-agent.json`; the toolkit does not generate that shared configmap.

---

## CustomWidget — Bespoke Frontend Components

Escape hatch for connector-specific frontend components that don't fit any typed widget (e.g., `FivetranDeprecationWarning`, `FivetranPrerequisites`, `FivetranNoSupportedConnections`). The `widgetName` picks the frontend component; `props` pass through verbatim into the `ui` object.

### Properties

| Property | Type | Default | Description |
|---|---|---|---|
| `widgetName` | String | — (required) | Frontend component name emitted as the `widget` field. |
| `props` | `Mapping<String, Any>?` | null | Arbitrary key/value pairs merged into the `ui` object verbatim. |
| `valueType` | String | `"string"` | JSON-schema `type` for the property. Keep as `"string"` for presentational widgets. |
| `required` | Boolean | `false` | Whether a value must be set to proceed. |

### Example

```pkl
["deprecation-warning"] = new CustomWidget {
  title = ""
  widgetName = "FivetranDeprecationWarning"
  props {
    ["link"] = "https://ask.atlan.com/hc/en-us/articles/8427117425297-How-to-set-up-Fivetran"
    ["endDate"] = 1714521600000
    ["style"] = new Dynamic { marginBottom = "1rem" }
  }
}
```

Emits:

```json
"deprecation-warning": {
  "type": "string",
  "required": false,
  "ui": {
    "widget": "FivetranDeprecationWarning",
    "link": "https://ask.atlan.com/hc/en-us/articles/8427117425297-How-to-set-up-Fivetran",
    "endDate": 1714521600000,
    "style": { "marginBottom": "1rem" }
  }
}
```

### When to use

- Connector-specific frontend components that won't be reused elsewhere.
- Prefer adding a typed widget class to `Widgets.pkl` if the component is reusable across connectors.
- Presentational widgets (banners, warnings) still emit a Python field on `AppInputContract` (defaulting to `str = ""`). The value is whatever the frontend posts back — usually empty — so the app code can ignore it.

### `defaultValue`

`defaultValue: (String|Boolean|Int)?` renders a top-level `default` next to
`ui`. Unset (the default) emits no key, so existing output is unchanged. Use it
to reproduce a hand-authored form that carries one, such as `""` on a text row
inside a `CriteriaBuilder`. The generated `_input.py` field stays `str = ""`.

### Section header

A section header is a `CustomWidget` with no value:

```pkl
["audit-trail"] = new CustomWidget {
  title = ""
  required = null          // no `required` key
  widgetName = "header"
  includeInManifest = false
  includeInInput = false
  props {
    ["label"] = "Audit Trail"
    ["class"] = "text-sm font-bold mb-2"
  }
}
```

renders `{"type": "string", "ui": {"widget": "header", "label": "Audit Trail", "class": "text-sm font-bold mb-2"}}`
and no manifest arg or `_input.py` field.

---

## Composer widgets: AssetSelection and CriteriaBuilder

A composer is one widget that draws several other inputs. It holds no value of
its own. Each key it draws is a view onto a **top-level input of the same form**,
which you declare as usual, usually with `hide = true`. That top-level input
owns the value:

- the frontend's form-key set is built from top-level properties, so only a
  top-level key is saved;
- Heracles substitutes its `{{key}}` manifest arg;
- `_input.py` types it.

So a composer is never a manifest arg, an `_input.py` field or an e2e
substitution (`includeInManifest` and `includeInInput` are fixed to `false`;
setting either to `true` fails a type constraint). Both composers render no
`required`, `ui.hidden` or `ui.grid` key by default. Place a composer in its
step like any input, and list it in a `UIRule`'s `required` to show it only in
some states.

### `AssetSelection`

The asset-selection composer (frontend `AssetSelection`) draws the include and
exclude trees and the regex inputs of a SQL connector, with a different set per
extraction strategy or method.

| Property | Type | Default | Description |
|---|---|---|---|
| `title` / `helpText` | String | — / `""` | `ui.label` / `ui.help`. |
| `cases` | `Listing<AssetSelectionCase>` | — (at least one) | One condition per case. |
| `fieldMappings` | `Mapping<String, String>?` | null | `ui.fieldMappings`: the composer's own regex slot names (e.g. `include-database-regex`) to the form keys that hold them here (e.g. `catalog-include-regex`). Unset emits no key. |

`AssetSelectionCase`:

| Property | Type | Description |
|---|---|---|
| `property` | String | Form key whose value selects the case. Must be a top-level input. |
| `value` | String | Value of `property` that selects the case. |
| `inputs` | `Mapping<String, UIElement>` (non-empty) | The inputs drawn for this case, rendered as the condition's `properties`. Each key must be a top-level input. |

```pkl
["asset-selection"] = new AssetSelection {
  title = "Asset selection"
  helpText = "Select the assets you want to crawl."
  fieldMappings { ["include-database-regex"] = "catalog-include-regex" }
  cases {
    new AssetSelectionCase {
      property = "extract-strategy"
      value = "system-tables"
      inputs {
        ["catalog-include-regex"] = new TextInput {
          title = ""
          emitUiLabel = false; emitUiHidden = false; emitUiHelp = false
          defaultValue = ""
          validationRules { new { type = "regexp" } }
        }
        ["include-filter"] = new SqlTree { /* ... */ }
      }
    }
  }
}
["catalog-include-regex"] = new TextInput { title = "Catalog include regex"; hide = true; defaultValue = "" }
["include-filter"] = new TextInput { title = "Include filter"; hide = true; defaultValue = "{}" }
```

renders

```json
"asset-selection": {
  "type": "conditional",
  "ui": {"widget": "AssetSelection", "label": "Asset selection", "help": "...",
         "fieldMappings": {"include-database-regex": "catalog-include-regex"}},
  "conditions": [
    {"property": "extract-strategy", "value": "system-tables",
     "properties": {"catalog-include-regex": {"type": "string", "required": false,
                    "ui": {"widget": "input", "grid": 8, "rules": [{"type": "regexp"}]},
                    "default": ""}, "include-filter": {"...": "..."}}}
  ]
}
```

### `CriteriaBuilder`

A criteria-builder block (frontend `CriteriaBuilder`): the user adds rows, each a
criterion and an operator, and each row edits one nested input.

| Property | Type | Default | Description |
|---|---|---|---|
| `title` / `helpText` | String | — / `""` | `ui.label` / `ui.help`. |
| `inputs` | `Mapping<String, UIElement>` | — (non-empty) | The inputs the rows edit, rendered as `properties`. Each key must be a top-level input. |
| `criteria` | `Listing<CriteriaGroup>` | — (non-empty) | `ui.criteria`. `CriteriaGroup { label; options }`, `CriteriaOption { label; field }`. |

Every `inputs` key must be the `field` of some option, and every option's
`field` must be an `inputs` key.

### Nested-input knobs

Inputs drawn inside a composer usually carry fewer `ui` keys than a top-level
input. These knobs exist for them; each default leaves existing output
unchanged.

| Knob | On | Effect |
|---|---|---|
| `emitUiLabel` / `emitUiHidden` / `emitUiHelp` / `emitUiGrid = false` | any `UIElement` | Drop that `ui` key. |
| `required = null` | any `UIElement` | Drop the `required` key. |
| `keepSelectionOnExtraChange` | `SqlTree` | `ui.shouldKeepSelectionOnExtraChange`. Unset emits no key. |
| `includeDefault = false` | `SqlTree` | Drop `"default": "{}"`. |
| `defaultValue` | `CustomWidget` | Top-level `default`. |

### Refusals

Generation fails, naming the composer and key, when:

- a nested key is not a top-level input of the form (the frontend would drop
  its value on save);
- a composer draws its own key;
- an `AssetSelectionCase.property` is not a top-level input (the case could
  never be selected);
- a `fieldMappings` value names a key no case draws;
- a `CriteriaBuilder` input is named by no option, or an option names a key
  that is not one of its `inputs`;
- `cases`, a case's `inputs`, `CriteriaBuilder.inputs` or `criteria` is empty.

See [`examples/asset-selection/`](../examples/asset-selection/).

---

## Multi-Entrypoint Apps

For apps serving multiple marketplace tiles from one deployment (e.g., crawler + miner),
set `entrypoints` on `App.pkl`; see [Multi-Entrypoint Bundle](#multi-entrypoint-bundle)
and [`examples/bundle/`](../examples/bundle/).

The SDK repo keeps the public example set intentionally small. Add a focused
multi-entrypoint example or Pkl test in the same PR when changing bundle
behavior.

---

## Generated Output Shapes

### Workflow Config (`{name}.json`)

```json
{
  "id": "redshift",
  "name": "Redshift",
  "logo": "https://assets.atlan.com/assets/redshift.svg",
  "config": {
    "properties": {
      "extraction-method": {
        "type": "string",
        "required": true,
        "ui": {
          "widget": "radio",
          "label": "Extraction method",
          "hidden": false,
          "help": "...",
          "grid": 8
        },
        "default": "direct",
        "enum": ["direct", "s3"],
        "enumNames": ["Direct", "Offline"]
      },
      "credential-guid": {
        "type": "string",
        "ui": {
          "widget": "credential",
          "credentialType": "atlan-connectors-redshift"
        }
      },
      "connection": {
        "type": "string",
        "ui": { "widget": "connection" }
      },
      "include-filter": {
        "type": "object",
        "ui": {
          "widget": "sqltree",
          "credential": "credential-guid",
          "sql": "show atlan schemas",
          "schemaExcludePattern": ["pg_*", "information_*"]
        }
      }
    },
    "steps": [
      { "title": "Credential", "id": "credential", "properties": ["extraction-method", "credential-guid"] },
      { "title": "Connection", "id": "connection", "properties": ["connection"] },
      { "title": "Metadata", "id": "metadata", "properties": ["include-filter", "exclude-filter", "..."] }
    ],
    "anyOf": [
      {
        "properties": { "extraction-method": { "const": "direct" } },
        "required": ["credential-guid", "include-filter"]
      }
    ]
  }
}
```

`workflowConfigExtraTopLevel` keys follow `config` at the top level; see [Extra top-level keys](#extra-top-level-keys-on-credential-and-workflow-configs).

### Credential Config (`atlan-connectors-{name}.json`)

```json
{
  "icon": "https://assets.atlan.com/assets/redshift.svg",
  "helpdeskLink": "https://...",
  "logo": "https://...",
  "connector": "redshift",
  "defaultConnectorType": "jdbc",
  "config": {
    "properties": {
      "name": { "type": "string", "ui": { "hidden": true } },
      "connector": { "type": "string", "ui": { "hidden": true } },
      "connectorType": { "type": "string", "ui": { "hidden": true } },
      "host": { "type": "string", "ui": { "widget": "input", "label": "Host Name" } },
      "port": { "type": "number", "default": 5439 },
      "auth-type": {
        "type": "string",
        "enum": ["basic", "iam", "role"],
        "enumNames": ["Basic", "IAM User", "IAM Role"],
        "ui": { "widget": "radio", "label": "Authentication" }
      },
      "basic": {
        "type": "object",
        "ui": { "widget": "nested", "hidden": true, "nestedValue": false },
        "properties": {
          "username": { "ui": { "widget": "input" } },
          "password": { "ui": { "widget": "password" } },
          "extra": {
            "type": "object",
            "ui": { "widget": "nested", "header": "Advanced" },
            "properties": { "database": {}, "deployment_type": {} }
          }
        }
      }
    },
    "anyOf": [
      { "properties": { "auth-type": { "const": "basic" } }, "required": ["basic"] },
      { "properties": { "auth-type": { "const": "iam" } }, "required": ["iam"] }
    ]
  }
}
```

`credentialExtraTopLevel` keys follow `config` at the top level; see [Extra top-level keys](#extra-top-level-keys-on-credential-and-workflow-configs).

### Manifest (`manifest.json`)

```json
{
  "execution_mode": "automation-engine",
  "dag": {
    "extract": {
      "activity_name": "execute_workflow",
      "activity_display_name": "Extract Redshift Metadata",
      "app_name": "automation-engine",
      "inputs": {
        "workflow_type": "RedshiftMetadataExtractionWorkflow",
        "task_queue": "atlan-redshift-{deployment_name}",
        "args": {
          "credential": "{{credential}}",
          "credential_guid": "{{credential-guid}}",
          "connection": "{{connection}}",
          "extraction_method": "{{extraction-method}}",
          "include_filter": "{{include-filter}}"
        }
      }
    },
    "publish": {
      "activity_name": "execute_workflow",
      "activity_display_name": "Publish to Atlas",
      "app_name": "publish",
      "inputs": {
        "workflow_type": "PublishWorkflow",
        "task_queue": "atlan-publish-{deployment_name}",
        "args": {
          "connection_qualified_name": "$.extract.outputs.connection_qualified_name",
          "transformed_data_prefix": "$.extract.outputs.transformed_data_prefix",
          "connection_creation_enabled": true,
          "connection_entity": "{{connection}}"
        }
      },
      "depends_on": { "node_id": "extract", "tag": "success" }
    }
  }
}
```

### Input Contract (`app/generated/_input.py`)

Generated as a Pydantic model extending
`application_sdk.templates.contracts.ExtractionInput`. The parent class supplies
`allow_unbounded_fields=True` (so object-valued UI fields validate without
writing the escape hatch into connector-owned code), AE-payload normalization
(`metadata.{...}` to top level, hyphenated keys to underscores), and typed SDK
fields. UI properties whose Python names collide with parent fields are skipped
so the SDK declarations and validators remain in effect. The parent's field
names, and the class-shaped names `_input.py` imports (which a nested
`ObjectField` class may not reuse), are copied from the SDK into
`src/SdkNames.pkl`; `scripts/test-sdk-import.py` fails CI when a field set no
longer equals the installed SDK's fields, or a generated example imports a
class-shaped name that is not reserved. When a skipped UI field is one the SDK
added recently (`SdkNames.fieldMinSdk`: `workflow_slug` from 3.32.0,
`exclude_table_regex` from 3.39.1), the module checks at import that the
installed base class declares it and raises `ImportError` naming the required
SDK release otherwise, because an older base class would drop the form value.

```python
# AUTO-GENERATED from app.pkl — DO NOT EDIT MANUALLY.
# To regenerate: make generate
from __future__ import annotations
from typing import Annotated, Any, ClassVar
from pydantic import Field
from application_sdk.contracts.types import ConnectionRef, FileReference, MaxItems
from application_sdk.credentials.ref import CredentialRef
from application_sdk.templates.contracts import ExtractionInput


class AppInputContract(ExtractionInput):
    _config_hash_exclude: ClassVar[set[str]] = {
        "output_dir",
        "checkpoint_dir",
        "load_to_atlan",
        "publish_dry_run",
    }

    # UI fields (from uiConfig.properties, hyphens to underscores).
    # workflow_id / connection / credential_guid / credential_ref /
    # extraction_method / agent_json / output_prefix / output_path /
    # include_filter / exclude_filter / temp_table_regex / source_tag_prefix
    # are provided by ExtractionInput and intentionally not re-emitted here.
    # ...

    # Credential ref (when hasCredentialConfig)
    redshift_credential: CredentialRef | None = None

    # Publish fields (when hasPublishStep=True and hasPublishInputFields=True)
    output_dir: str = ""
    checkpoint_dir: str = ""
    load_to_atlan: bool = True
    publish_dry_run: bool = False
```

**Key differences from earlier versions:**
- Base class: `application_sdk.templates.contracts.ExtractionInput` (carries the
  unbounded-fields opt out, AE payload normalization, and SDK-owned typed fields)
- Connection type: `ConnectionRef` (not `pyatlan.models.connection.Connection`)
- Credential type: `application_sdk.credentials.ref.CredentialRef`
- Dict fields: `Annotated[dict[str, Any], MaxItems(1000)]` with `Field(default_factory=dict)`.
  Object-widget fields also parse JSON object strings such as `"{}"` before
  validation so workflow defaults passed through as strings remain compatible.
- `allow_unbounded_fields=True` is inherited from `ExtractionInput`, never written
  into generated connector contracts.
- SDK-owned fields are skipped in the generated subclass so parent validators
  continue to apply. This includes `include_filter`, `exclude_filter`, and
  `temp_table_regex`. When `include-filter` or `exclude-filter` are object
  widgets such as `APITree`, the SDK normalizes tree selections like
  `{"catalog": {"db": {}}}` to the existing filter map shape
  `{"catalog": ["db"]}` before validation.
- Publish fields simplified: `publish_dry_run` replaces the loader-specific fields

---

### Artifact Schemas (`app/generated/artifact_schemas.json`)

Emitted **only** when the contract declares a non-empty `artifactSchemas` block — an
app that declares nothing produces no such file. Independent of `uiConfig`. In a
multi-entrypoint app each entrypoint's copy lands at
`app/generated/{entrypoint}/artifact_schemas.json`.

```json
{
  "version": 1,
  "schemas": {
    "raw_queries": {
      "format": "parquet",
      "description": "Query-history rows written for the downstream parser.",
      "fields": [
        { "name": "QUERY_ID", "type": "string", "required": true, "description": "Warehouse-assigned query id. The parser's join key." },
        { "name": "START_TIME", "type": "timestamp", "required": true, "description": "When the query began executing." },
        { "name": "CREDITS_USED", "type": "float", "required": false, "description": "Compute credits billed. Absent on warehouses that do not meter per query." }
      ]
    }
  }
}
```

- `version` — envelope version of the file shape, read by the SDK loader. Bumped only
  on a breaking structural change, never when an app edits its own declarations.
- `schemas` keys — contract field names (a `FileReference` field on the entrypoint's
  input/output model), never storage paths.
- `description` — required and non-empty on every field, so always present. The
  schema-level `description` is optional and omitted when unset.
- `required` — always emitted, defaulting to `true`.

See [Artifact Schemas (data hand-off declarations)](#artifact-schemas-data-hand-off-declarations)
for the type vocabulary and the per-format mapping.

---

## Payload-safe tree selections (`treeSelection`)

`treeSelection: Boolean = false` on `APITree`, and on a `ConditionalInput` with `baseWidgetType = "apitree"`.

**Why.** Tree widgets render their Python field as `Annotated[dict[str, Any], MaxItems(1000)]`. The SDK refuses `Any` even inside a bound (`PayloadSafetyError [AAF-CTR-002]`), so a contract with such a field does not import. `treeSelection = true` types the field as the SDK's `TreeSelection` instead: bounded at every level (`MaxItems(1000)` children per node), every leaf a dict.

**What changes.** Only the field line in `_input.py`, plus its import:

```python
from application_sdk.contracts.types import TreeSelection
...
    component_include_filter: TreeSelection = Field(default_factory=dict)
```

**What does not change.** The value: it is the same plain nested dict the widget emits (`{"SAP": {"MM": {"MM-SRV": {}}}}`), in the app and on the wire, so stored configs validate unchanged and app code reading the dict needs no change. The JSON-string coercion the toolkit already generates for tree widgets still applies. The workflow config, credential config, manifest and widget UI are byte-identical.

**Caveats.**

- Default `false` keeps `dict[str, Any]`, so existing apps are unaffected until they opt in.
- A value with a non-dict leaf (`{"SAP": true}`, `{"SAP": ["MM"]}`) is a validation error. Tree widgets emit dict leaves; check any hand-written test payloads.
- On a `ConditionalInput`, evaluation fails unless `baseWidgetType = "apitree"`.
- **Minimum SDK: the first release after 3.43.0.** The generated `_input.py` imports `application_sdk.contracts.types.TreeSelection`, which 3.43.0 and earlier do not have, so an app pinned to `atlan-application-sdk<=3.43.0` generates the file and then fails to import it. Raise the app's SDK floor (e.g. `atlan-application-sdk>3.43.0`) in the same change that sets `treeSelection = true`. The toolkit's own SDK-import check runs against SDK HEAD, so it does not catch an older pin.
- For flat database/schema filters use the SDK's `FilterMap`, which `ExtractionInput`'s `include_filter` already uses.
- **`include-filter` / `exclude-filter` on an extraction app.** `ExtractionInput` declares `include_filter` / `exclude_filter` as `FilterMap | str` and collapses a tree selection to two levels, so these widgets generate no field. With `treeSelection = true` on them, the generated class extends the SDK's `TreeSelectionExtractionInput` instead:

  ```python
  from application_sdk.templates.contracts import TreeSelectionExtractionInput

  class AppInputContract(TreeSelectionExtractionInput):
  ```

  Its filters are `TreeSelection | str` and keep every level of the tree. A JSON-object string, the form the Automation Engine sends, is decoded into the tree, so `'{"cat": {"ns": {"t": {}}}}'` arrives as a dict. `None`, regex strings and legacy quoted-CSV strings are handled as in `ExtractionInput`. The SQL-injection check still applies, including its nesting-depth limit (trees deeper than 5 levels are refused). A `FilterMap`-shaped value (`{"db": ["schema"]}`, its JSON string, or a list) is refused: its values are regex patterns, not selected nodes. In this mode every filter widget must be a tree widget that sets `treeSelection`, or a `TextInput` (a regex fills the `str` arm); any other filter widget fails evaluation. The class is for apps that read the filters themselves: `SqlMetadataExtractor` and `SqlApp` refuse it with `SqlTreeFilterInputUnsupportedError`, because their task inputs keep two levels. Setting the flag on these widgets was ignored before, so a contract that already sets it changes base class on upgrade. See [`examples/tree-filters/`](../examples/tree-filters/).
- **Minimum versions for the filter case:** the first contract-toolkit release after 0.33.0 (on 0.33.0 and earlier the flag is ignored on these two widgets, with no error), and the first SDK release that includes `TreeSelectionExtractionInput` (3.47.0 and earlier do not; on those the generated `_input.py` fails at import with `ImportError`). Raise the SDK floor to that release in the same change that sets the flag.


---

## List-or-map selections (`listOrMap`)

`listOrMap: Boolean = false` on `APITree`, and on a `ConditionalInput` with
`baseWidgetType = "apitree"`. `ListOrMapField` is the same type for
`App.inputs`.

**Why.** Some filters take their value in two shapes. In direct mode the tree
picker posts a map keyed by ID (`{"id-1": {}}`). In agent mode the user types
either a JSON list of IDs (`["id-1"]`) or a JSON object (`{"id-1": []}`).
`dict[str, Any]` fits all of them but is refused by the SDK's payload-safety
check (`PayloadSafetyError [AAF-CTR-002]`). `TreeSelection` refuses the list
and the list-valued map. The only way out was an `allow_unbounded_fields=True`
opt-out spliced in after generation, or a hand-maintained `_input.py`.
`listOrMap = true` types the field so that every one of those shapes
validates, with no opt-out:

```python
from application_sdk.contracts.types import MaxItems, TreeSelection
...
    include_workspaces: (
        Annotated[list[str], MaxItems(1000)]
        | Annotated[
            dict[str, Annotated[list[str], MaxItems(1000)] | TreeSelection],
            MaxItems(1000),
        ]
    ) = Field(default_factory=dict)
```

Every level is bounded and every leaf is a string or an empty map, so the
payload-safety check accepts it. There is deliberately no knob that turns the
check off.

**What changes.** Only `_input.py`:

- the field type above, plus the `TreeSelection` import;
- the field gets its own `mode="before"` validator, `_coerce_list_or_map`,
  instead of the shared `_coerce_json_object_strings`:
  - `None` and a blank string become `{}` (no restriction);
  - a string holding a JSON list or object is decoded;
  - any other string, either not JSON (`"ws-1"`, an unrendered
    `"{{include-workspaces}}"`) or JSON of another shape (`"5"`, `"true"`), is
    passed through unchanged. It then fails validation instead of widening the
    selection, and an app subclass's own `mode="before"` validator still sees
    what the form posted.

**What does not change.**

- The value: `{"id": {}}`, `{"id": {"child": {}}}`, `{"id": []}`,
  `{"id": ["x"]}` and `["id"]` all reach the app exactly as posted.
- A list is never turned into a map. What a list means (IDs, regex patterns) is
  the app's decision. The SDK's `ExtractionInput` reads a list as
  `{".*": list}`, while an ID filter reads it as IDs.
- The workflow config, credential config, manifest and widget UI are
  byte-identical to the `listOrMap = false` output.

**Caveats.**

- Default `false` keeps `dict[str, Any]`, so existing apps are unaffected until
  they opt in.
- A map value that is neither a list of strings nor a tree (`{"id": 5}`,
  `{"id": [1]}`) is a validation error.
- Minimum SDK: the first release after 3.43.0, as for `treeSelection`, because
  the module imports `TreeSelection`.
- Refused at evaluation:
  - on a `ConditionalInput` whose `baseWidgetType` is not `"apitree"`;
  - together with `treeSelection` or `stringMap`;
  - on a field the SDK base class already declares, such as `include-filter` /
    `exclude-filter` on an extraction app. The toolkit does not emit that
    field, so the flag would do nothing. Use `treeSelection` there.
- `App.inputs` can declare `new ListOrMapField {}` for a system app's caller
  arg. It renders the same type with no coercion validator, because callers
  pass real JSON.

See [`examples/list-or-map/`](../examples/list-or-map/).

---

## String-map conditionals (`stringMap`)

`stringMap: Boolean = false` on `ConditionalInput` (`Widgets.ConditionalInput`, re-exported by `App.pkl`), for a field with `outputValueType = "object"`.

**Why.** An object-valued conditional renders `Annotated[dict[str, Any], MaxItems(1000)]`. The SDK refuses `Any` (`PayloadSafetyError [AAF-CTR-002]`), so the generated `_input.py` does not import. When the widget behind the conditional stores a flat string-to-string map, `stringMap = true` types the field as `Annotated[dict[str, str], MaxItems(1000)]` instead.

**When to use it.** The conditional's value is a single-level map whose values are strings. The typical case is a `div` base whose condition swaps in the `dsnTreeMap` widget, which stores `{"<dsn name>": "<connection qualified name>"}`:

```pkl
["odbc-dsn-config-mapping"] = new ConditionalInput {
  title = ""
  baseWidgetType = "div"
  outputValueType = "object"
  stringMap = true
  default = "{}"
  conditions {
    new Condition {
      property = "enable-odbc-connectivity-mapping"
      value = "true"
      overrideUi = new Mapping { ["widget"] = "dsnTreeMap" }
    }
  }
}
```

Do not use it for nested selections; use `treeSelection` on an apitree for those.

**What changes in generated output.**

- The field type becomes `Annotated[dict[str, str], MaxItems(1000)]`.
- The field leaves the shared `_coerce_json_object_strings` validator and gets its own `mode="before"` validator, `_coerce_string_maps`:
  - a dict passes through unchanged (and is then type-checked);
  - a JSON-object string is decoded into a dict;
  - `None`, a blank string, a string that is not valid JSON, or valid JSON that is not an object (`"false"`, `"[]"`, `"1"`) becomes `{}`. The last two log at DEBUG, and the log never includes the value; a string that is not valid JSON logs the decode error with `exc_info=True`, so the generated code passes conformance E009.

  Saved configs where a stray scalar ended up in the map field keep validating, as an empty map.
- A map with a non-string value (`{"dsn": {"host": "h"}}`, `{"dsn": 1}`) fails validation.

**What does not change.** The workflow config JSON (`{name}.json`), the manifest, and the wire format. The flag affects only the Python input model.

**Caveats.**

- Evaluation fails if `stringMap = true` is set on a conditional whose `outputValueType` is not `"object"`, including a field with `includeInInput = false`.
- Evaluation fails if `stringMap = true` and `treeSelection = true` are both set (`Widgets.ConditionalInput`): they declare conflicting types (`dict[str, str]` vs `TreeSelection`).
- The default (`false`) keeps the existing `dict[str, Any]` type and the shared coercion, so existing contracts generate byte-identical output.
---

## Post-processing generated output (`contract/post-generate.sh`)

CI regenerates an app's contract artifacts on several paths — before the
integration tests, before the **image build** (so the manifest baked into the
image comes from the current contract, not a stale committed copy), on a
Renovate toolkit bump, and in the generated-freshness gate. Every one of those
**replaces `app/generated/` with raw `pkl eval` output**.

If your app transforms that output — a merge step, a hand-maintained artifact
installed over the toolkit's version, anything at all — the transformation must
live in **`contract/post-generate.sh`**. That path is a convention, not a
per-workflow input, so every regeneration entry point picks it up and they
cannot disagree about what "freshly generated" means:

```sh
# contract/post-generate.sh — run from the repo root, with `sh`, after
# regeneration has placed fresh pkl eval output.
python contract/templates/merge.py
```

Have your `generate` task call the same script, so local and CI agree:

```toml
[tool.poe.tasks]
generate.shell = "pkl project resolve contract && pkl eval --project-dir contract -m . contract/app.pkl && sh contract/post-generate.sh"
```

Wiring the step **only** into a `poe`/`make` task is the trap: it works
perfectly locally and is silently dropped by every CI regeneration, so the
image that ships to a tenant carries the untransformed artifact. Regeneration
warns when it sees the signature of this (a `contract/templates/*.py`, or a
command after the `pkl eval` line in a `generate` task, with no
`post-generate.sh` beside it), but the warning is a heuristic — the
`post-generate.sh` is the fix.

Notes:

- It runs with `sh` from the repo root, so no executable bit is needed and its
  paths are the same ones you would use locally.
- It runs **after** placement and is best-effort: a non-zero exit warns and
  leaves fresh toolkit output in the tree rather than failing the job.
- On a Renovate toolkit bump, a generated file whose committed content differs
  from what the *previous* pin emitted is detected as app-maintained and
  preserved, so an override survives even before you add the script. That
  detection needs a baseline pin and therefore does not apply on the test and
  image-build paths — `post-generate.sh` is what covers those.

---

## Migration Notes

### Marketplace tiles: `packageId` and `marketplaceCard` are independent

**What changed:** `packageId` is only a tile's ID and `marketplaceCard` only whether it is shown (see [Marketplace Tiles](#marketplace-tiles)). Before, a single-entrypoint app's `marketplaceCard = false` also dropped `package_id`, `Entrypoint.packageId` also forced `marketplace_card: true`, and an entrypoint without one rendered no `marketplace_card` key, which Global and Local Marketplace read as a visible tile.

**Output changes on regenerate:**

- Every entrypoint renders `marketplace_card` explicitly. Entrypoints that had no key gain `marketplace_card: true`: the same tile as before.
- A single-entrypoint app with `marketplaceCard = false` gains `package_id: '@atlan/{name}'` and `marketplace_card: false`. Its tile was visible before (no key); it is now hidden. Its tile ID moves from `<name>-<name>` to `atlan-<name>`: set `packageId = null` to keep the old one.
- A multi-entrypoint app with app-level `marketplaceCard = false` hides every entrypoint that does not set its own. Before, the property had no effect on a bundle.

**Refused at `pkl eval`, with the replacement in the error:**

| Before | After |
|---|---|
| `metadata { ["marketplace_card"] = false }` on an `Entrypoint` | `marketplaceCard = false` |
| `metadata { ["package_id"] = "..." }` on an `Entrypoint` | `packageId = "..."` |
| `atlanYamlOverrides { ["entrypoints"] = ... }` to pin a single-entrypoint app's package ID | `packageId = "..."`, plus `categories` / `shortDescription` / `docsUrl` / `iconUrl` for anything else the override restated |
| `marketplaceCard = false` plus `packageId` to hide a published tile | `marketplaceCard = false` (the default `packageId` already keeps the ID) |

### v0.17.0 — nested `deploy`/`pools` API; `deployOverrides` renamed to `overrides`

**What changed:** The v0.16.x `deploy` and `deployOverrides` properties are **removed**.
In v0.16.x, `deploy: DeployConfig` was always non-null and unconditionally emitted the
`deploy:` block in `atlan.yaml`; `keda`, `resources`, `env`, and `envOverrides` were flat
fields directly on `DeployConfig`. Deployment is now configured via a single nullable
`deploy: DeployConfig? = null` — leaving it unset (the default) means no `deploy:` block
is emitted and Heracles applies platform defaults. Per-pool scaling (`keda`, `resources`,
`env`) now lives inside `deploy.pools`. The `deploy:` block is synthesised automatically
from the first pool when `pools` is non-empty.

The app-level `deployOverrides` escape hatch is renamed to `overrides` and is available
at both the `DeployConfig` level and the per-`Pool` level.

**Who is affected:** apps that set `deploy { ... }` or `deployOverrides { ... }` in their
contract.

**Migration — keda/resources/env → `deploy.pools`:**

```pkl
// Before (v0.16.x — keda/resources/env were flat fields on DeployConfig):
deploy {
  keda { enabled = true; minReplicaCount = 0 }
  resources = new ResourceConfig {
    requests { ["cpu"] = "500m"; ["memory"] = "1Gi" }
  }
  env { ["LOG_LEVEL"] = "INFO" }
}

// After (v0.17.0+ — per-pool config nested under deploy):
deploy = new DeployConfig {
  pools {
    ["default"] = new Pool {
      keda { enabled = true; minReplicaCount = 0 }
      resources = new ResourceConfig {
        requests { ["cpu"] = "500m"; ["memory"] = "1Gi" }
      }
      env { ["LOG_LEVEL"] = "INFO" }
    }
  }
}
```

The `deploy:` YAML block is synthesised from the first pool. Apps with no deployment
configuration at all are unaffected.

**Migration — Dapr:**

`dapr` was already a typed field on `DeployConfig` in v0.16.x — the syntax is unchanged.
The key difference is that `deploy` is now nullable: omit it entirely when no Dapr
components are needed and Heracles will apply platform defaults. Set it only when you
need to enable specific components.

```pkl
// Before (v0.16.x — deploy always non-null; dapr set inline):
deploy {
  dapr { objectstore = true; secretstore = true }
  keda { enabled = true }
}

// After (v0.17.0+ — dapr on DeployConfig, keda/resources/env moved to pools):
deploy = new DeployConfig {
  dapr { objectstore = true; secretstore = true }
  pools {
    ["default"] = new Pool {
      keda { enabled = true }
    }
  }
}
```

**Migration — `deployOverrides` → `overrides`:**

```pkl
// Before (v0.16.x — app-level deployOverrides escape hatch):
deployOverrides {
  ["verticalPodAutoscaler"] = new Mapping { ["enabled"] = true; ["updateMode"] = "Auto" }
}

// After (v0.17.0+ — per-pool overrides on Pool, or deploy-level overrides on DeployConfig):
deploy = new DeployConfig {
  pools {
    ["default"] = new Pool {
      overrides {
        ["verticalPodAutoscaler"] = new Mapping { ["enabled"] = true; ["updateMode"] = "Auto" }
      }
    }
  }
}
```
