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
  it is in an app repo, so it shares a block with `pydantic` and `msgspec`.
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
| `name` | String | required on a root; derived on a bundle entrypoint's `contract` | The app's marketplace name (e.g. `"snowflake"`). Every other name derives from it: see [Names and `legacy`](#names-and-legacy). A bundle entrypoint's `contract` derives its `name` (its step name) from the bundle; a tile that hand-sets a different one is deprecated: it keeps the names it gave the tile, with a warning. |
| `displayName` | String | `name.capitalize()` | UI display name. |
| `connector` | Connectors.Type? | null | Connector from the registry. Required when `hasCredentialConfig = true`. |
| `icon` | String | required | Icon URL. |
| `docsUrl` | String | `""` | Documentation link. Emitted as top-level `docs_url` in `atlan.yaml` (omitted when empty). |
| `logo` | String | `icon` | Logo URL. |
| `helpdeskLink` | String | `""` | Helpdesk link for credential form. |
| `type` | String | `"connector"` | Marketplace type, emitted as top-level `type`. `"system"` switches on system-app mode; see [System Apps](#system-apps). |
| `runtime` | `"workflow"` \| `"handler"` | `"workflow"` | What the app runs. `"handler"` declares an HTTP-only app with no workflows; see [HTTP-Only Apps](#http-only-apps). |
| `visibility` | String | `"public"` | Marketplace visibility. |
| `argoPackageNames` | Listing\<String\> | `[]` | Deprecated: declare `legacy.argoPackageNames` on the root contract (same output). Refused when both lists are non-empty and differ. |
| `buildTag` | String | `"v1"` | Emitted as `build_tag`. |
| `selfDeployedRuntime` | Boolean | `true` | Emitted as `self_deployed_runtime`. |
| `shortDescription` | String | `""` | One-line marketplace card description. Emitted as top-level `short_description` (omitted when empty). |
| `longDescription` | String | `""` | Long-form marketplace detail-page description (markdown). Emitted as top-level `long_description` (omitted when empty); multi-line strings render as YAML literal blocks. |
| `tags` | Listing\<String\> | `[]` | Marketplace search tags. Emitted as top-level `tags` (omitted when empty). Build & Publish syncs them to the marketplace after each publish, which serves them as the app's keywords on every card; marketplace search matches on them. Tags are app-level: there is no per-entrypoint override. |
| `categories` | Listing\<String\> | `[]` | Single-entrypoint apps only: the tile's marketplace categories (e.g. `"database"`, `"miner"`), rendered as the implicit entrypoint's `categories`. Distinct from `tags`, which describe the app row. A multi-entrypoint app sets `Entrypoint.categories`; setting the app-level one there fails at `pkl eval`. |

### Workflow & Manifest

| Property | Type | Default | Description |
|---|---|---|---|
| `workflowType` | String? | null | Derived: `{app}`, or `{app}:{entrypoint}` on a bundle tile. Leave it unset. A hand-set value equal to the derived one (or to an exempt system type the app owns) is accepted. Any other is deprecated: it still applies, and `pkl eval` warns with the `legacy` entry that keeps it. One that differs from a `legacy` entry is refused. |
| `taskQueuePrefix` | String | `"atlan-{app}"` | Derived; every entrypoint of a bundle shares the root's. A hand-set value that differs is deprecated: it still applies, with a warning; declare a legacy one as `legacy { taskQueuePrefix = "…" }`. On a bundle entrypoint's `contract` a differing value applies to that entrypoint only, with a warning naming `legacy { entrypoints { ["<ep>"] { taskQueuePrefix = "…" } } }`; a system bundle's sub-contract ignores it. |
| `legacy` | LegacyNames? | null | The one place an outlier declares a non-derived name, on the root contract only. See [Names and `legacy`](#names-and-legacy). |

### Names and `legacy`

ADR-0026 derives every name an app runs on from its marketplace name (`app`, which
is `name` unless `legacy.marketplaceName` sets it) and its tile (entrypoint) names.
A tile is an entrypoint whose contract has a `uiConfig`, so it renders a manifest.

| Name | One-tile app | Bundle entrypoint `<ep>` |
|---|---|---|
| Registered App name | `{app}` | `{app}` |
| Workflow type (extract node) | `{app}` | `{app}:{ep}` |
| Step name: extract node `app_name`, form id (`{step}.json`), caller-node `appName` | `{app}` | a tile of 2+ tiles: `{app}-{ep}` (`{app}` when `ep` is `{app}`); otherwise `{app}`. A bundle sub-contract's generated caller node uses the bundle's `{app}`, not this |
| Task queue prefix | `atlan-{app}` | `atlan-{app}` |
| Credential configmap | `atlan-connectors-{app}` | `atlan-connectors-{app}` |
| Persistent name | `{app}` | `{app}` |

The seven system workflow types (`PublishWorkflow`, `QueryIntelligenceWorkflow`,
`KeifuWorkflow`, `LineageWorkflow`, `NotificationWorkflow`, `PowerQueryParserApp`,
`PopularityWorkflow`) are exempt for the app that owns each (ADR-0026 rule 5): that
app's `workflowType` keeps it. A `DAGNode` on a system app's queue derives that
app's step name as its `app_name`.

**Hand-set names.** A contract that sets `workflowType`, `taskQueuePrefix`,
`connectorConfigName`, a node's `appName`, or a tile contract's `name`, to its derived
value generates the same output as one that does not. A value that differs is
deprecated: it still applies, so the output is what it was before ADR-0026, and
`pkl eval` prints a warning naming the `legacy` entry that keeps it. A later major
version refuses it. A tile's hand-set `name` also keeps the workflow type, queue and
configmap it gave the tile, where those are unset.

```
pkl: TRACE: warning = "App.pkl: deprecated (ADR-0026): `workflowType = "MinimalWorkflow"` differs from the derived "minimal" (ADR-0026).
Remove `workflowType` to take the derived name. If the app runs on "MinimalWorkflow" today,
declare it once instead, as `legacy { workflowType = "MinimalWorkflow" }`, which keeps it
until the app's switch-over release (ADR-0026 rule 6).
```

**`names-deprecations.yaml`.** While a contract has a deprecated name, generation
also writes `app/generated/names-deprecations.yaml` (single-entrypoint app or bundle
root; a bundle's entrypoints are included), for conformance (FND-6423) to report and
fix:

```yaml
schema_version: 1
adr: ADR-0026
deprecations:
- entrypoint: crawler        # bundle only
  legacy_paths:              # the entries that keep it: a stable finding identity
  - entrypoints.crawler.stepName
  - entrypoints.crawler.workflowType
  message: '`name = "crawler"` differs from the derived "teradata-crawler" (ADR-0026). …'
legacy_declared: false       # true: merge `legacy` into the contract's existing block
legacy: |
  legacy {
    entrypoints {
      ["crawler"] {
        stepName = "crawler"
        workflowType = "crawler"
      }
    }
  }
```

`legacy` keeps every deprecated name, so pasting it into `contract/app.pkl` leaves the
generated output the same and stops the warnings; the file is then no longer
generated. A hand-set value equal to its new `legacy` entry is accepted, so the
hand-set lines can be deleted afterwards rather than in the same edit. Where every
manifest-bearing contract hand-sets a workflow type `{X}:{entrypoint}` for one `X`, the
block declares `registeredAppName = "X"` instead of each type; keep those hand-set
types, which are then derived (an explicit `@entrypoint`). The deprecated top-level
`argoPackageNames`, `argoTemplateName` and `legacyWorkflowTypes` are reported and moved
the same way. The file is YAML because the SDK serves every `app/generated/**/*.json`
as a configmap.

**`legacy`.** An outlier declares each non-derived name once, in the root
contract's `legacy` block. The generated files carry only the resolved names, so the
root contract is the one place a divergence is visible, and so the one place a P074
suppression can live (FND-6423 makes P074 read it; today P074 checks only the generated
output).

| `LegacyNames` field | Replaces | Scope |
|---|---|---|
| `marketplaceName` | the marketplace name, for an app whose contract `name` must differ from its listing (`name = "auth"`, `marketplaceName = "atlan-auth"`). It then becomes `{app}`: `atlan.yaml`'s `name` and every derived name use it, not `name`. | app |
| `registeredAppName` | the registered App name; every derived workflow type uses it | app |
| `workflowType` | the extract node's workflow type | single-entrypoint app |
| `stepName` | the step name | single-entrypoint app |
| `streamingWorkflowType` | the streaming workflow type, when it is not of the derived form `{registered}:{entrypoint}` (or `{registered}`); it is then the default of the contract's `streamingWorkflowType` | single-entrypoint app |
| `nodeAppNames` | `app_name` of DAG nodes, by node id (a node on this app's queue, or on a system app's queue, that runs under another name today) | single-entrypoint app |
| `taskQueuePrefix`, `connectorConfigName`, `persistentName` | those names | app |
| `workflowTypeAliases`, `workflowTypeAliasesRemovalVersion` | `legacyWorkflowTypes` / `legacyWorkflowTypesRemovalVersion`; rendered into every entrypoint's manifest | app |
| `argoPackageNames`, `argoTemplateName` | the deprecated top-level properties of the same names. Argo names are legacy by definition: nothing derives them, and the output is byte-identical (`argo_package_names` in `atlan.yaml`; the e2e harness's package and template). With none declared, the harness uses `@atlan/{app}` / `atlan-{app}` (`{app}` is `legacy.marketplaceName` when set, else `name`). A `legacy.argoTemplateName` equal to `atlan-{app}` is refused as redundant. | app |
| `switchOver` | the app's switch-over release; see below | app |
| `entrypoints { ["<ep>"] { … } }` | per-entrypoint `registeredAppName` (a tile with its own App class: its workflow type becomes that App's name), `workflowType`, `stepName`, `streamingWorkflowType`, `nodeAppNames`; and `taskQueuePrefix` / `connectorConfigName` for an entrypoint that runs on its own queue or reads its own configmap today (each must differ from the bundle's) | bundle |

Refused at `pkl eval`:

- an entry equal to its derived value (`` `legacy.workflowType = "minimal"` equals its derived value ``), a per-entrypoint `taskQueuePrefix` / `connectorConfigName` equal to the bundle's, and a `streamingWorkflowType` of the derived form;
- `legacy` on a bundle entrypoint's `contract`;
- `workflowType` / `stepName` / `streamingWorkflowType` / `nodeAppNames` at the top level of a bundle's block, `entrypoints` on a single-entrypoint app's, or an `entrypoints` key that is not an entrypoint;
- a `nodeAppNames` key that is not a node of the DAG;
- `legacyWorkflowTypes` together with `legacy.workflowTypeAliases`, and `argoPackageNames` together with `legacy.argoPackageNames`;
- `switchOver = true` on a block that declares no name to switch over from;
- a hand-set name that differs from the value its `legacy` entry declares (`` `workflowType = "Other"` differs from "MinimalWorkflow", which `legacy` declares for it ``).

**Output.** Every `manifest.json` gets a `names` block with the resolved names, the
names the SDK is to read once FND-6319 ships (no SDK release reads them yet); the SDK's manifest model ignores keys it does
not know, so older SDKs are unaffected:

```json
"names": {
  "app": "bundle", "registered_app_name": "bundle", "entrypoint": "crawler",
  "step_name": "bundle-crawler", "workflow_type": "bundle:crawler",
  "task_queue_prefix": "atlan-bundle", "connector_config_name": "atlan-connectors-bundle",
  "persistent_name": "bundle"
}
```

A streaming entrypoint's `names` also carries `streaming_workflow_type`, the type its
extract node dispatches. `atlan.yaml` gets `names` with the app-level names, plus
`by_entrypoint` on a bundle: `registered_app_name`, `step_name`, `workflow_type` and
`streaming_workflow_type` per entrypoint, and `task_queue_prefix` /
`connector_config_name` for an entrypoint that runs on its own.

**Switch-over (ADR-0026 rule 6, FND-6317).** In the app's switch-over release, set
`legacy { switchOver = true }` and change nothing else. The app then runs on its
derived names, and the toolkit generates `previous_names` into `manifest.json` and
`atlan.yaml`: every resolved name that the `legacy` block changed, including names
derived from an entry (a `registeredAppName` entry changes each tile's workflow
type too), plus `node_app_names`. `atlan.yaml` carries the app-level ones and
`by_entrypoint` on a bundle. Hand-set names the app ran on (a tile `name`, a node
`appName`, a `workflowType`) are still accepted that release. `marketplaceName`,
the Argo names and `workflowTypeAliases` stay in effect. In the following release,
delete the renamed entries. `previous_names` is only ever generated: there is no
property to declare it.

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
| `minIntervalSeconds` | `Int?` (≥ 30) | `null` | Push-fire rate limit for the batch path: AE starts a fresh run for this trigger at most once every N seconds. Rendered as `trigger_config.min_interval_seconds` only when set; unset, AE applies its 600 s default. **Refused together with `streaming.enabled`** — see [Push-fire rate limit](#push-fire-rate-limit-minintervalseconds). |
| `ackPaths` | `Listing<String>` | `new Listing {}` | JSONPaths to the ack parquet. Empty renders AE's fire-and-forget `[""]`, never `[]` — and `[""]` is still rendered under streaming, because AE rejects a workflow whose event trigger has no `ack_paths` at all. **Declaring a real path alongside `streaming.enabled` is refused at eval time** — see Caveats. |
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
// Required whenever any trigger below streams. Derived form: `{registered}:{entrypoint}`,
// the `@entrypoint` that handles the stream (ADR-0026).
streamingWorkflowType = "streaming:cdc-stream"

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

- **`minIntervalSeconds` together with `streaming.enabled` is refused at eval time.**
  AE splits streaming batches off before its push-fire debounce runs, so the rate limit
  would be a declared value AE never reads. Unlike `maxRetries` (which has a default and
  is therefore suppressed), it is only ever there because the author wrote it.
- The streaming keys are emitted **only** when `streaming.enabled` is true, so a trigger
  that does not opt in renders byte-identically to before this feature existed.
- **`ackPaths` together with `streaming.enabled` is refused at eval time.** Declaring an
  ack path is an explicit at-least-once durability assertion, and the streaming path
  writes no acks and has no watchdog backstop — so the contract would read as "acked once
  the DAG produced its output" and behave as fire-and-forget. That costs events, not
  latency, so it is refused rather than silently voided. Drop `ackPaths`, or drop
  `streaming`.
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


### Push-fire rate limit (`minIntervalSeconds`)

`EventTriggerConfig.minIntervalSeconds` sets AE's per-trigger push-fire rate limit,
`trigger_config.min_interval_seconds`. After an ingest batch commits, AE push-fires the
trigger's workflow, but at most once every N seconds; a fire the limit blocks is
deferred to the end of the interval. AE reads it as
`TriggerConfig.min_interval_seconds: int = 600, ge=30`.

```pkl
events {
  new EventTriggerSpec {
    name = "tag-changes"
    source = new EventSource { name = "atlan-kafka"; topic = "ATLAS_ENTITIES" }
    triggerConfig = new EventTriggerConfig {
      minIntervalSeconds = 30   // near-real-time; AE's floor
      ackPaths { "$.extract.outputs.ack_path" }
    }
  }
}
```

renders

```json
"trigger_config": {
  "max_retries": 3,
  "ack_paths": ["$.extract.outputs.ack_path"],
  "min_interval_seconds": 30
}
```

- **Default `null`:** the key is not rendered and AE applies 600 s, so every existing
  manifest is unchanged.
- **When to use it:** a trigger that must react within a minute or so of the event, for
  example a reverse-sync. AE suggests raising `maxRetries` alongside a short interval,
  because the retry runway shrinks with it.
- **Refused:** a value below 30 (AE rejects it at registration), and any value together
  with `streaming.enabled = true` (AE routes streaming batches around the debounce).
- **What it does not change:** only push-fire reads it. AE's watchdog backstop has no
  rate limit, and nothing else in the manifest changes.
- **Caveat, changing it on a deployed workflow:** the Local Marketplace reconciler sends
  the whole `trigger_config` when it creates or republishes a workflow, but its
  "triggers drifted" check compares only `name`, `source`, `max_retries`, `ack_paths`,
  `filter_rules` and `status`. A release that changes nothing but
  `minIntervalSeconds` on an already-published workflow is therefore not republished;
  the new value reaches AE with the next republish that another trigger change causes.

### Legacy Workflow Type Aliases

A migration renames an app's Temporal workflow type, but external callers keep
dispatching the old one. `legacy.workflowTypeAliases` (or the older top-level
`legacyWorkflowTypes`, refused together with it) declares those old types as **inbound-only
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
| `argoTemplateName` | String | `legacy.argoTemplateName`, else `"atlan-{name}"` | Deprecated: declare a non-default template name as `legacy.argoTemplateName` (same output). A hand-set value that differs from `legacy.argoTemplateName` is refused. |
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

> **DateInput and FileUploader:** `_e2e_substitutions.py` types a `DateInput` as `int` (default `0`) and a `FileUploader` as `dict[str, Any] | None` (default `None`), matching the `int` and `FileReference | None` fields `_input.py` declares for them. The harness substitutes the dumped default into the DAG arg, so a `str` default of `""` would fail the app's own input validation on a default e2e submission.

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
| `extraNodes` | Mapping<String, DAGNode> | `{}` | Custom nodes outside the typed pipeline. An `"extract"` or `"publish"` key replaces the auto-generated node and keeps its position in the DAG. |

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
| `connectorConfigName` | String | `"atlan-connectors-{app}"` | Credential configmap name; every bundle entrypoint shares the root's. Derived: a hand-set value that differs is deprecated: it still applies, with a warning; declare a legacy one as `legacy { connectorConfigName = "…" }`, or, for one entrypoint's own, `legacy { entrypoints { ["<ep>"] { connectorConfigName = "…" } } }`. |
| `credentialConnectorType` | String | `"rest"` | Default connector type (`"jdbc"`, `"rest"`). |
| `credentialCommonFields` | Listing<CredentialFieldEntry> | `[]` | Fields shared across all auth types. |
| `credentialSharedExtraFields` | Listing<CredentialFieldEntry> | `[]` | Fields under shared top-level `extra`. |
| `credentialRules` | Listing<UIRule> | `[]` | Show-when rules: show the `required` names only while every `whenInputs` field has its value. Rendered as `anyOf` branches on the level that holds the shown fields. See [Credential show-when rules](#credential-show-when-rules-and-shared-extra-position). |
| `credentialSharedExtraPosition` | `"afterAuthOptions"`\|`"beforeCommonFields"` | `"afterAuthOptions"` | Where the shared `extra` section sits in `config.properties`. See [Credential show-when rules](#credential-show-when-rules-and-shared-extra-position). |
| `credentialEventRouting` | EventRouting? | null | Hidden `extra.events` group that routes events posted to a tenant URL to a Kafka topic. See [Event routing](#credentialeventrouting--credentialconfigeventrouting). |
| `credentialAuthOptions` | Mapping<String, AuthOption>? | null | Auth type options. |
| `credentialAuthTitle` | String | `"Authentication"` | Auth radio label. |
| `credentialAuthDefault` | String? | null | Default auth type (defaults to first key). |
| `credentialAuthRules` | Listing<ValidationRule>? | null | Validation rules for auth-type radio. |
| `credentialAuthPlaceholder` | String? | null | Placeholder for auth-type radio. |
| `credentialAuthHelp` | String? | null | Auth-type radio help text, rendered as `ui.help` (the frontend's info tooltip next to the radio's label), on the plain radio and on the `credentialUrlGroup` JDBC radio. Earlier releases dropped it from the plain radio (fixed; see below). |
| `credentialAuthWidth` | Int? | null | Grid width for auth-type radio. |
| `credentialAuthHiddenEnumListForCreating` | Listing<String>? | null | Auth-type enum values hidden during credential creation. |
| `credentialNamePlaceholder` | String | `"Host Name"` | Placeholder for hidden credential `name` field. |
| `credentialConnectorDefault` | String? | null | Default for the hidden credential `connector` property (`config.properties.connector.default`). |
| `credentialConnectorTypeDefault` | String? (non-empty) | null | Default for the hidden credential `connectorType` property (`config.properties.connectorType.default`). See below. |
| `credentialLogo` | String? | null (uses `logo`) | Top-level `logo` of the primary credential config, when it must differ from the app's `logo`. See below. |
| `credentialUrlGroup` | AdvancedJDBCUrlGroup? | null | Opt-in JDBC Host↔URL credential form. Requires all `credentialAuthOptions` to be `JDBCUrlAuthOption`. |
| `additionalCredentialConfigs` | Listing<CredentialConfig> | `[]` | Extra credential configmaps beyond `<connectorConfigName>.json`; `wrapper` / `identityProperties` reproduce legacy shapes. See [CredentialConfig](#credentialconfig--additional-credential-configmaps). |

**`credentialConnectorTypeDefault`.** Adds `default` to the hidden `connectorType`
form property, nothing else. The frontend copies a property's `default` into the form
state, so every credential the form creates submits `connectorType: "<value>"`, and
Heracles stores the submitted value (it maps `dual` to `jdbc` for its own test path).
Without it the hidden property submits nothing, and a native app's credential is stored
with whatever Heracles's credential context resolves, which can be empty. Set it to the
same value as `credentialConnectorType`, e.g. `"dual"` for a JDBC+REST connector or
`"event"` for an event-ingest credential. It is not `credentialConnectorType` (which
sets only the envelope's `defaultConnectorType`) and not `credentialConnectorDefault`
(the hidden `connector` property). Caveat: the frontend fills a default only when the
form value is unset, so a credential already stored with an empty `connectorType` keeps
it on edit. `CredentialConfig.connectorTypeDefault` is the same knob for an
additional config.

**`credentialLogo`.** By default the primary credential config's top-level `logo` is
the app's `logo`. Set `credentialLogo` when a tile's setup form needs its own `logo`
but its credential config must keep another one: on a bundle whose tiles share one
credential config, every tile sets its own `logo` and the same `credentialLogo`, so
the shared `atlan-connectors-<app>.json` stays identical across tiles, as the bundle's
credential-conflict check requires. Only the primary credential config's `logo`
changes: its `icon`, the workflow config, `atlan.yaml` and any
`additionalCredentialConfigs` entry (which has its own `logo`, defaulting to the app's
`logo`) are unchanged.

**`credentialAuthHelp` on the plain radio (bug fix).** The property was documented as
the auth-type radio's tooltip but rendered only on the `credentialUrlGroup` JDBC
radio; the plain `auth-type` radio silently dropped it. It now renders as
`auth-type.ui.help` there too. A contract that sets `credentialAuthHelp` without
`credentialUrlGroup` gains that one key on regeneration; nothing else changes.
`CredentialConfig.authHelp` is the same knob for an additional config.

The auth-type radio's `ui.hidden` is auto-derived from `credentialAuthOptions.length == 1` — when the connector declares a single auth option, the radio is hidden and the default value is still emitted. No manual flag is required. An additional `CredentialConfig` can override this per config with `authHidden` (see [CredentialConfig](#credentialconfig--additional-credential-configmaps)).

### Workflow Config

| Property | Type | Description |
|---|---|---|
| `uiConfig` | UIConfig | Setup form definition with tasks, rules. |
| `inputs` | Mapping<FieldName, InputField> | Typed inputs with no setup-form widget. System apps only; see [System App Inputs](#system-app-inputs). |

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

- `manifest.json` and the workflow configmap still follow `uiConfig`. A system app with a setup form keeps it; one without renders no manifest.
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
| `StringOrListField` | `str \| Annotated[list[str], MaxItems(n)]` | One string or a bounded list of strings; `maxItems` defaults to 1000, `default` is a string. The type a multi-select `ConnectionSelector` generates. |
| `JsonObjectField` | `Annotated[dict[str, Any], MaxItems(n)]` | Opaque. Exists for widgets that post free-form JSON; `inputs` refuses it. |

Every field also takes `doc` (rendered as a docstring), `required`, `nullable` (renders `T | None`), `lifecycle` / `lifecycleMessage` (as on widgets) and `coerceJsonString` (also accept the value as a JSON-encoded string, via one generated `field_validator`).

**Defaults** resolve in one order for every field:

1. `required = true`: no default.
2. An explicit `default`.
3. `nullable = true`: `None`.
4. The type's natural empty value: `[]`, `{}`, or an object with every field at its default.

A scalar that reaches step 4 fails at `pkl eval`. It has no natural empty value, and inventing one (`""`, `0`) would hide a missing argument.

**What changes:** `_input.py` and `app/generated/__init__.py` are emitted when `inputs` is non-empty, even with no `uiConfig`.

**What does not:** `manifest.json` and the workflow configmap follow `uiConfig` only, so declaring inputs never creates a manifest. The publish-step scaffold fields (`output_dir`, ...) are added only for an app that renders a manifest.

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
| `StringOrListField` | `String\|Listing<String>`, the listing length-bounded by `maxItems` |
| `ObjectField` | A generated class of the same `className`, rendered to its wire mapping |
| `ConnectionRefField` / `FileReferenceField` / `TreeSelectionField` | `DagRef` only: these values come from upstream nodes at run time |
| `lifecycle` not `active` | `@Deprecated`, with `lifecycleMessage` |

Every non-string property also accepts a `DagRef`: an upstream node's output (`$.extract.outputs.x`) or an exact workflow parameter placeholder (`{{window-days}}`). Because the property type is a union, a literal collection or object is written with `new` (`typesToIgnore = new Listing { "SHOW" }`), not amended in place.

The node takes `appName` (the contract's step name), `workflowType` (its resolved workflow type), `taskQueue = "<taskQueuePrefix>-{deployment_name}"` and `displayName` from the app's contract; see [Names and `legacy`](#names-and-legacy). In a system bundle, they are the bundle's names for that entrypoint; see [Multi-Entrypoint Bundle](#multi-entrypoint-bundle). A caller may override any of them, and sets `dependsOn` / `dependsOnCondition` itself.

**Refused:**

- At the caller's render: a missing required input, an undeclared property, any `args` key the app does not declare, a raw `args` entry for one it does (set the property instead), and a value outside its input's type or bounds.
- At the system app's render: an input whose property name would override a node property (`depends_on` → `dependsOn`, or `inputArgs`), two inputs mapping to the same property, and an `ObjectField` whose `className` is the node class or a Pkl type the module uses (`String`, `Listing`, `App`, ...).

**Knobs:** `inputContractClassName` (default: `name` in PascalCase plus `Node`), `inputContractPath` (default `contract/generated/input.pkl`) and `inputContractToolkitImport` (default `../App.pkl`, written for the planned toolkit home `src/system/<name>.pkl`; only a contract that evaluates the file in place changes it). In a multi-entrypoint system app the bundle writes each entrypoint's caller node to `contract/generated/<entrypoint>/input.pkl`; see [Multi-Entrypoint Bundle](#multi-entrypoint-bundle).

**Syncing (planned).** Nothing syncs the file yet. The plan: the copy in the app's repo is the sync source, generated with the app's contract and not evaluated there; when the app releases, its `src/system/<name>.pkl` in the toolkit is replaced with that copy, never edited by hand, so the toolkit always carries a contract the app generated. Because a caller's toolkit version would fix the contract it renders against, while a tenant runs whatever app version is installed, a system app keeps its inputs backward compatible: no removed or retyped input and no new required input. The toolkit does not compare one release's inputs with the last. The app repo's `B005` conformance rule does, checking the generated `AppInputContract` against its `contract_schema.lock.json`, and it blocks only where that repo's conformance is enforced.

**What does not change:** the toolkit's hand-written nodes (`PopularityNode`, `QueryIntelligenceNode`, `PublishNode`, ...) stay as they are. Until `src/system/` exists and the app's contract is synced into it, callers keep using those hand-written nodes.

### HTTP-Only Apps

Set `runtime = "handler"` for an app that runs no Temporal workflows: an HTTP-only service, such as an ingress endpoint other systems call. Its input is the request body its handler parses, so it has no workflow input model to generate. The default, `"workflow"`, changes nothing.

```pkl
type = "system"
runtime = "handler"

deploy = new DeployConfig {
  splitDeployment = false
}
```

What changes with `"handler"`:

- `atlan.yaml` carries `ATLAN_APP_MODE: handler` in `deploy.env`, deep-merged with any env in `deploy.overrides["env"]`. The platform chart renders a non-split app as one pod and sets no run mode itself, so without it the SDK falls back to `combined`: it also starts a Temporal worker and serves the unauthenticated `POST /workflows/v1/start` route.
- `pkl eval` fails on anything that describes workflow runs, or a second source for the run mode: a `uiConfig`, non-empty `inputs`, an `entrypoints` block, no `deploy` block, a split deployment (`splitDeployment` defaults to `true`, so set it to `false`), worker `deploy.pools`, or `ATLAN_APP_MODE` set by hand in `deploy.overrides["env"]`, `metadata`, `atlanYamlOverrides` or a per-channel or per-tenant `deploy.env_overrides`. The split, run-mode and pools checks read the final `atlan.yaml`, so an overlay can't turn a split deployment or worker pools back on, or drop the run mode.
- No `_input.py`, `manifest.json` or workflow configmap is generated, and conformance K004 stops requiring them. The exemption rests on this declaration: a system app that just omits `inputs` still needs `_input.py`.

What does not change: `type`, the marketplace card, and the e2e scaffolding (`_e2e_base.py` is still generated). Don't bake `ATLAN_APP_MODE` into the Dockerfile either (conformance I004): the deployment supplies it.

See `examples/system-handler/`.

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
| `emitGeneratedArtifacts` | Boolean | `true` | Re-export entrypoint contract files. |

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

Bundle output layout:
```
atlan.yaml                              # bundle-level (entrypoints listed)
app.yaml
app/generated/
├── atlan-connectors-{shared}.json      # hoisted from entrypoints, deduped by filename
├── {entrypoint1}/
│   ├── __init__.py
│   ├── {name}.json
│   ├── manifest.json
│   └── _input.py
├── {entrypoint2}/
│   └── ...
├── {hyphenated-entrypoint}/            # a name with a hyphen: wire-name dir
│   ├── {name}.json
│   └── manifest.json
└── {hyphenated_entrypoint}/            # and its importable input package
    ├── __init__.py
    └── _input.py
```

**Importable input package:** an entrypoint's `_input.py` and its `__init__.py` are written to `app/generated/<entrypoint_snake>/` (`usage-stats` → `usage_stats`), so `from app.generated.usage_stats._input import UsageStatsAppInputContract` imports. Every other file (`manifest.json`, the setup form, `_e2e_base.py`) stays under `app/generated/<entrypoint>/`, the wire name the SDK reads them under. For a name with no hyphen the two directories are the same one, so nothing changes. Do not copy or move `_input.py` to another package: the SDK serves the published input contract from `app.generated.<entrypoint_snake>._input`.

Credential files are hoisted by matching `connectorConfigName`, which every entrypoint shares: the bundle's `atlan-connectors-{app}`. If two entrypoints produce the same filename with different content, generation fails; declare a genuinely different credential with `additionalCredentialConfigs`.

**Per-entrypoint input class names:** in a bundle, each entrypoint's `_input.py` declares its class as `<PascalCase(entrypoint name)>AppInputContract` (`crawler` → `CrawlerAppInputContract`, `query-miner` → `QueryMinerAppInputContract`; `-` and `_` both split words) and ends with `AppInputContract = <that class>`, so existing `from app.generated.<entrypoint_snake>._input import AppInputContract` imports keep working (`<entrypoint_snake>` is the name with `-` replaced by `_`, the input package directory above; for a hyphen-free name it is the name itself). Give each entrypoint a distinct class name so tools that key contracts by class name (the conformance contract ledger) do not conflate them; import the unique name in new code. Generation fails when two entrypoints map to the same class name (`foo-bar` and `foo_bar`) or a name does not start with a letter. Single-entrypoint contracts are unchanged: `app/generated/_input.py` still declares `class AppInputContract` and emits no alias.

**System bundles (FND-3563):** a bundle entrypoint is a *UI-less system entrypoint* when its contract (or the bundle root) sets `type = "system"` and the contract declares no `uiConfig`. Only these entrypoints change layout; every other entrypoint renders byte-for-byte as before.

- Its files go to `app/generated/<entrypoint_snake>/` (`usage-analysis` → `usage_analysis`), so `from app.generated.usage_analysis._input import UsageAnalysisAppInputContract` imports. A hyphen-free name is unchanged. The SDK already imports `app.generated.<entrypoint_snake>._input`. The SDK's artifact-schema readers (`validation.sources.artifact_schema_paths` and the registration-time guard) look for `artifact_schemas.json` under the wire-name dir, then the snake_case dir. Conformance K016 does not check these entrypoints: it only sees entrypoint dirs that hold a `manifest.json`.
- Its caller node goes to `contract/generated/<entrypoint>/input.pkl` instead of `app/generated/<entrypoint>/contract/generated/input.pkl`. This also applies to a system sub-contract that has a `uiConfig`; that entrypoint otherwise keeps its wire-name dir, because the SDK reads its manifest and form under the wire name. Each sub-contract's `inputContractToolkitImport` default (`../App.pkl`) is written for its own planned toolkit home, `src/system/<contract name>.pkl`, as for a single-entrypoint system app.
- Its caller node takes `appName` from the bundle's `{app}` (for every sub-contract, with or without a `uiConfig`; not the tile's `{app}-{ep}` step name) and `taskQueue` from the root's `<taskQueuePrefix>-{deployment_name}` (default `atlan-<root name>-{deployment_name}`), not from the sub-contract. A system bundle is one App class, run by one worker on one queue for every entrypoint, so a node that names the sub-contract would route to an app and queue that nothing serves. `workflowType` is the entrypoint's `{app}:{entrypoint}`; declare a legacy one on the root, as `legacy { entrypoints { ["<ep>"] { workflowType = "…" } } }`. The file's header and planned toolkit home (`src/system/<contract name>.pkl`) still name the sub-contract.
- Any system entrypoint's `_e2e_base.py` (with or without a `uiConfig`) extends `SystemAppE2ETest` and names no `argo_*`, `app_service_url` or `connector_config_name`: `type` decides the base class, as for a single-entrypoint system app. A UI-less one also has no `manifest_path`, `required_dag_nodes` or `expect_*` lines (it has no manifest or extract/publish DAG), a comment telling the suite to set `manifest_path` and `required_dag_nodes`, and `entrypoint = "<entrypoint>"`.

See [`examples/system-bundle/`](examples/system-bundle/).

**System app triggers:** a system bundle whose entrypoint contracts declare `schedules` or `events` renders an `entrypoints` block in `atlan.yaml`. Local Marketplace learns an app's entrypoints only from that block, and reconciles a trigger only for an entrypoint it knows, so without the block those triggers would never be created. The block lists only the trigger-bearing entrypoints: the others are started by callers' DAG nodes (`?entrypoint=`) and may have no manifest for the reconciler to fetch. Each listed entrypoint renders `marketplace_card: false` and no `package_id`, so no card appears. Every entrypoint's `manifest.json` is rendered against the bundle's `taskQueuePrefix`, replacing the sub-contract's own: one worker on the bundle's queue serves every entrypoint, and the served-manifest stamp rewrites only the app's own `atlan-<name>-{deployment_name}` queue. A system app with no trigger-bearing entrypoint still renders no block, so existing system apps are unchanged. Refused at `pkl eval`:

- `schedules` / `events` on the system app's own root contract (single-entrypoint or bundle root): its `atlan.yaml` carries no root entrypoint, so they would never be reconciled. Declare them on an entrypoint's `contract`. Checked when `atlan.yaml` renders (or from `output` when `emitAtlanYaml = false`), so the same system sub-contract is accepted inside a bundle. A sub-contract that itself sets `emitAtlanYaml = false` and declares triggers is refused too.
- Triggers on an entrypoint whose contract renders no `manifest.json` (no `uiConfig`): triggers render only into the manifest, so they would be dropped.
- A trigger-bearing entrypoint whose `type` is `system` (GM and CI publish reject it) or `connector` (the default): set `type = "utility"` or another allowed non-connector type (`miner`, `orchestrator`, `custom`).
- `emitAtlanYaml = false` with trigger-bearing entrypoints: the block that carries them would be suppressed.
- `emitGeneratedArtifacts = false` with trigger-bearing entrypoints: their `manifest.json` files would not be emitted, so Local Marketplace could not fetch them.

See [`examples/system-triggers/`](examples/system-triggers/).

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
to that node's `app_name` (the step name for the extract node and any node on the
app's own queue; `node.appName` otherwise; see [Names and `legacy`](#names-and-legacy)). The SDK reads it from the workflow input at runtime and stamps it on every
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

> **`appName` follows `taskQueue`.** A node on the app's own queue, or on a system
> app's queue (`atlan-publish-…`, `atlan-lineage-…`, …), derives `appName` from it:
> the app's step name, or the system app's. A node with neither `appName` nor
> `taskQueue` is `"automation-engine"`. When `taskQueue` is left unset it is derived
> from `appName`, so the two stay consistent. A hand-set `appName` that differs from
> the derived one is deprecated: it still applies, with a warning. A node that runs
> under another name today declares it in `legacy`'s `nodeAppNames`.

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
  defaultValue: String?                  // Pre-filled value
  validationRegex: String?               // Regex pattern
  width: Int = 8                         // Grid: 8=full, 4=half, 2=quarter
  rows: Int?                             // TextInput rows; set 1 for compact pasted-newline fields
  isHidden: Boolean = false              // true → hidden in UI (for fixed-value fields)
  feedback: Boolean?                     // Show validation feedback indicator
  message: String?                       // Inline validation message below field
  validationRules: Listing<Dynamic>?     // Validation rules (e.g., required, min, max)
  byocDisabled: Boolean?                 // Emit BYOCdisabled for frontend credential UIs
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
  nestedExtraLabel: String = ""                                   // Label on the per-option `extra` nested section
  nestedExtraHeader: String? = "Advanced"                         // Header on `extra`; null omits it
}
```

`CredentialFieldEntry` is `FieldSpec | ConditionalFieldSpec | NamedWidget | NamedProperty`.
Use `NamedWidget` when a workflow-style `UIElement` needs a key inside
the credential form. `fields`, `extraFields`, and `postExtraFields` all preserve
declaration order.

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

## Credential show-when rules and shared extra position

Three opt-in credential-form properties. Each defaults to today's output.

### `credentialRules` / `CredentialConfig.rules`

Show a field only while other fields have given values: a private-link field
only for a private network, `host` only for a private endpoint, or a pane for a
legacy auth type that saved credentials still carry.

```pkl
credentialSharedExtraFields {
  new FieldSpec { name = "network_config"; fieldType = "select"; options { "public_endpoint"; "private_link" }; defaultValue = "public_endpoint" }
  new FieldSpec { name = "private_link"; required = false; validationRules { new { required = true; message = "Enter a private link" } } }
}
credentialRules {
  // Section rule: every path is a shared extra field
  new UIRule { whenInputs { ["extra.network_config"] = "private_link" }; required { "extra.private_link" } }
  // Top-level rule: shows a common field, tested on a shared extra field
  new UIRule { whenInputs { ["extra.connect_type"] = "private" }; required { "host" } }
}

additionalCredentialConfigs {
  new CredentialConfig {
    name = "atlan-connectors-example-api"
    authOptions { ["api"] = new AuthOption { label = "API"; fields { … } } }
    // Saved credentials of the retired `token` auth type still open the `api` pane
    rules { new UIRule { whenInputs { ["auth-type"] = "token" }; required { "api" } } }
  }
}
```

Each rule is the same [`UIRule`](#uirule--conditional-visibility) the setup form uses, with paths in the
credential body: `"auth-type"`, a common field name, an auth option key, or
`"extra.<name>"` for a shared extra field. It renders as one `anyOf` branch,
`{"properties": {<path>: {"const": <value>}}, "required": [<names>]}`.

**What the frontend does with it.** `formBlock.vue` (`isImplied`) reads a
credential form's `anyOf` as visibility, not validation: it hides every property
any branch names, then shows the names of each branch whose `const`s all match
the form state. It works on one level at a time: the shared `extra` section is
rendered by its own form block, which reads only the section's own `anyOf` and
can hide only the section's fields. A hidden field is not rendered, so its own
`required` flag and `ui.rules` do not run.

**Where a rule goes.**

| Rule paths | Rendered on | Paths in the output |
|---|---|---|
| every `whenInputs` key and `required` name is `extra.<name>` of a shared extra field | the `extra` section's `anyOf` (added only when non-empty) | without `extra.` |
| anything else | top-level `config.anyOf`, after the auth-type branches | as written |

**Refused at evaluation** (each names the config): a `required` name that is not
a property at that level (the frontend would ignore it); a `whenInputs` key that
is not `"auth-type"`, a common field or a shared extra field; a rule that shows
an `extra.<name>` field but tests a field outside the section (split it); a rule
with no condition or no names; a `ConditionalFieldSpec` (or a `NamedProperty`
without `ui`) in `required`, which renders no `ui` for the frontend to write
`ui.hidden` to; any rule together with `credentialUrlGroup`; top-level
`credentialRules` on a contract that emits no primary credential config (a
bundle root, or no `uiConfig` / `credentialAuthOptions`). A `whenInputs`
value is not checked against the field's options, on purpose: a legacy auth type
the radio no longer offers is a valid condition.

**What does not change.** Field definitions, the stored credential body (a
hidden field keeps its value and `default`) and `_e2e_credential.py`.

**Caveat: the SDK's `/validate` check.** `application_sdk.credentials.requirements`
demands every `required = true` field with no non-empty default, shown or not,
and applies only top-level rules. Declare such a field that a rule shows
`required = false` and put the requirement in its `validationRules`, which the
frontend runs only while the field is shown.

**Starting hidden.** A field a rule shows may also set `isHidden = true`. The
frontend still shows it whenever a branch matches (`isImplied` rewrites
`ui.hidden` at run time), while readers of the static JSON keep treating it as
hidden. One such reader is the private-link workflow
(`workflowLink.ts` `hasVisibleHost`), which offers a private-link picker only
for a form whose static JSON shows a `host`.

### `credentialSharedExtraPosition` / `CredentialConfig.sharedExtraPosition`

The frontend renders `config.properties` in declaration order.
`"afterAuthOptions"` (default) keeps the shared `extra` section after the auth
radio and its panes. `"beforeCommonFields"` places it right after the hidden
`name` / `connector` / `connectorType` properties, before the common fields, so
a shared extra toggle sits above the common field a rule reveals. Only the key
order changes: the section, its stored `extra.*` paths and `_e2e_credential.py`
are unchanged. Refused with no shared `extra` section to place, with `credentialUrlGroup`
(whose `extra` section lives inside `jdbcUrl`), and on a contract that emits no
primary credential config.

The shared section's `ui.label`, `ui.header` and `ui.nestedValue` have no knob:
the frontend's `nested` widget renders a bare form block and reads none of them.

### `credentialEventRouting` / `CredentialConfig.eventRouting`

For a connection whose source pushes events to Atlan (an OpenLineage producer, for
example) instead of being crawled. The tenant's event proxy builds its
URL-to-topic routes from credentials whose connector type is `event`, reading
`events.enabled`, `events.urlPath` and `events.topic` from the credential's
`extra`; the event processors read `events.enable-partial-assets`.

```pkl
credentialConnectorType = "event"
credentialConnectorTypeDefault = "event"
credentialEventRouting = new EventRouting {
  urlPath = "/events/openlineage/spark/api/v1/lineage"
  topic = "openlineage_spark"
}
```

| `EventRouting` property | Type | Default | Description |
|---|---|---|---|
| `urlPath` | String | required | Path the source posts to, starting with `/`. The proxy matches it exactly. |
| `topic` | String | required | Kafka topic the proxy writes the events to. |
| `enablePartialAssets` | Boolean | `true` | Whether lineage may point at assets Atlan has not cataloged. |

- **Default:** `null`. Nothing is added and output is unchanged.
- **Output:** a hidden `events` group with four defaulted fields (`enabled`, always
  `true`; `enable-partial-assets`; `topic`; `urlPath`) at the end of the shared
  `extra` section, which is created if there are no `credentialSharedExtraFields`.
- **Unchanged:** the visible form, `_input.py`, the manifest and
  `_e2e_credential.py`, whose body has no event fields.
- **Refused:** `credentialConnectorTypeDefault` other than `"event"`, because that
  default is what the form stores (`credentialConnectorType` alone sets only the
  envelope); a shared extra field named `events`; `credentialUrlGroup`; a contract
  that emits no primary credential config.
- **Caveats:** a credential keeps the values it was created with, so changing
  `topic` or `urlPath` does not move existing connections. This neither creates the
  topic nor subscribes the app to it; that is `events`.

### `AdvancedJDBCUrlGroup.urlAddonBeforeInValue`

Renders `ui.shouldOmitAddOnBeforeFromValue: true` on both conditions of
`jdbcUrl.properties["extra.compiled_url"]`. Despite the key's name, the
frontend's `input.vue` uses it to *add* the prefix to the stored value: in URL
mode it saves `urlAddonBefore` + what the user typed (a prefix the user also
typed is not doubled) and shows the stored value without the prefix. Without it,
`extra.compiled_url` holds exactly what was typed. Use it when the app parses
`extra.compiled_url` as a URL that starts with the driver prefix. In Host mode
the widget builds the URL from `protocol` either way; the flag only hides the
prefix in the disabled URL box. Nothing else in the form changes.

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
  rules: Listing<UIRule> = []                   // Show-when rules; see credentialRules
  sharedExtraPosition: "afterAuthOptions"|"beforeCommonFields" = "afterAuthOptions"
  eventRouting: EventRouting?
  authTitle: String = "Authentication"
  authDefault: String?                          // Defaults to the first authOptions key
  authRules: Listing<Dynamic>?; authPlaceholder: String?; authWidth: Int?
  authHelp: String?                             // Radio ui.help (label tooltip)
  authHiddenEnumListForCreating: Listing<String>?
  authHidden: Boolean?                          // Radio ui.hidden; null = hidden iff one authOption
  namePlaceholder: String?                      // Hidden `name` placeholder (default "Host Name"). Refused when !identityProperties
  connectorDefault: String?                     // Hidden `connector` default; refused when !identityProperties
  connectorTypeDefault: String?                 // Hidden `connectorType` default (non-empty); refused when !identityProperties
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
`connectorDefault` / `connectorTypeDefault` / `namePlaceholder` with
`identityProperties = false`.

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
`jdbcUrl.properties.<authKey>`.

### Classes

```pkl
class AdvancedJDBCUrlGroup {
  protocol: String = ""                      // "" for mssql; "postgresql+asyncpg" for postgres-family
  urlAddonBefore: String                     // Prefix on the URL text input
  connectByDefault: "host"|"url" = "host"    // Initial radio value
  urlLabel: String = "SQLAlchemy Connection URL"
  isDelimitedBySemicolons: Boolean = false   // For `;`-delimited JDBC URLs (e.g. Hive `jdbc:hive2://host:port/db;k=v`); emits `ui.isDelimitedBySemicolons` on the base block + every condition. Omitted (not `false`) when unset.
  urlAddonBeforeInValue: Boolean = false     // Save the URL typed in URL mode as urlAddonBefore + input; emits `ui.shouldOmitAddOnBeforeFromValue: true` on both `extra.compiled_url` conditions. Omitted when unset. See below.
  urlHelp: String?
  urlPlaceholder: String?
  hostField: FieldSpec                       // Shared host row (FieldSpec re-used across auth-types)
  portField: FieldSpec                       // Shared port row
  extraFields: Listing<FieldSpec|ConditionalFieldSpec> = []  // Shared `extra` block
  extraHeader: String = "Advanced"           // Header on the shared extra section
  connectByLabel: String = "Connect by"
  connectByRules: Listing<Dynamic>           // Defaults to [{required:true, message:"Please select..."}]
}

class JDBCUrlAuthOption extends AuthOption {
  urlPartMapping: UrlPartMapping             // Per-auth-type URL mapping
  extractionModes: Listing<"direct"|"agent"> = { "direct"; "agent" }
  nestedLabel: String                        // Required (no default) — distinct from `label`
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
| `TextBoxInput` | `TextInput` | `str` | Multi-line. `validation`, `autoSize` (`TextAreaAutoSize { minRows; maxRows }`, each at least 1, renders `ui.autoSize`; display only), `defaultValue` (renders `default`, and is the default of the `_input.py` and `_e2e_substitutions.py` fields, as for `TextInput`). Both unset by default, emitting no key. |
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
| `acceptString` | `_input.py` only | `true` types the field `Annotated[list[str], MaxItems(1000)] \| str` instead of `list[str]`, for an app whose own model also takes a single string (for example a value older runs saved JSON-encoded). The SDK serves `_input.py` as the input contract that Heracles' `/v1/app` API validates caller inputs against, so a `list[str]`-only field there refuses a string the app would take. The widget, manifest arg and `_e2e_substitutions.py` (still `list[str]`) do not change, and nothing parses the string into a list. Default `false`. |

Not supported yet: default tags and suggested values. Both need a frontend
change first (the `select` widget does not parse a JSON value in tags mode, and
`ui.open` is always emitted, which keeps a suggestion list closed). Per-tag
format checks are app-side validation; the `select` widget has no setting for
them.

#### Connection & Credential

| Class | Widget | Python Type | Notes |
|---|---|---|---|
| `ConnectionCreator` | `connection` | `Connection \| None` | `placeholderText` |
| `ConnectionSelector` | `connectionSelector` | `str`; `str \| Annotated[list[str], MaxItems(1000)]` with `multiSelect` (and `emitMode`, the default) | `multiSelect`, `connectorFilter` (single), `connectorFilters` (multi — emits `connectorName` as list), `connectionCategories`, `selectedConnectorName`, `selectedCredentialGuid`, `emitMode`, `emitStart` |
| `ConnectionRefInput` | `connectionSelector` | `ConnectionRef \| None` or `list[ConnectionRef]` | Emits `ui.shouldIncludeConnectionInfo = true`. Use when the workflow needs both `attributes.qualifiedName` and `attributes.defaultCredentialGuid` from the selected connection. Supports `multiSelect`, `connectorFilter`, `connectorFilters`, `connectionCategories`, `selectedConnectorName`, `selectedCredentialGuid`, `displayOnlyMultiConnections`, `emitMode`, `emitStart` |
| `ConnectionTreeSelector` | `ConnectionTreeSelector` | `str` | Pick connections from a tree grouped by connector. `connectorNames`, `restrictToSingleConnector`, `placeholderText`. Settings below. |
| `CredentialInput` | `credential` | `str` | `credType` (required), `placeholderText`, `authTypeVsLabel`, `hiddenFields`, `additionalDisplayFields` — triggers credential form fetch |
| `APITokenSelector` | `apiTokenSelect` | `str` | Select existing API token. `placeholderText` |

A multi-select `ConnectionSelector` (`multiSelect = true`, which renders
`ui.mode: "multiple"`) generates
`str | Annotated[list[str], MaxItems(1000)] = ""`. Single select, and a
`multiSelect` with `emitMode = false` (no `mode` key, so the frontend renders a
single select), stay `str = ""`.

Why the union: the form holds the picked qualified names as an array and posts
it JSON-encoded. Heracles decodes any parameter that starts with `[` or `{` back
into JSON before it substitutes the manifest, and Automation Engine passes the
value through unchanged, so the app receives a real `list[str]` (`[]` when
nothing is picked). A plain `str` field fails that value. The `str` arm stays
because Heracles' `/v1/app` API validates the raw inputs against the served
input-contract schema before it decodes them, so a caller that sends the
JSON-encoded string must still pass validation. Pydantic keeps whichever arm
matches: nothing parses a string into a list. What changes is the `_input.py`
field (and the served input-contract schema, now `anyOf` string or array of
strings); the workflow config and the manifest arg are unchanged. An app that
subclasses the generated class and narrows the field (for example to
`list[str]`, or to `str` with its own list-to-string validator) keeps working:
its declaration wins. This changed in FND-6512 for every contract with a
multi-select `ConnectionSelector`; before it, the field was `str` and each app
widened or converted the value in its own code.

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
a single-select `ConnectionSelector`) and the app decodes the array. The manifest passes it as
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
| `SqlTree` | `sqltree` | `dict[str, Any]` | `sqlQuery`, `cred`, `excludePatterns`, `databaseExcludePatterns`, `desc`, `multiSelect` (emits `ui.multiple`), `dependsOn` (scope to sibling field), `databasesUnselectable` (lock DB-level selection), `additionalPropertiesToIncludeInCredentialBody`, `validationRules`, `includeDefault`, `placeholderText`, `keepSelectionOnExtraChange` (renders `ui.shouldKeepSelectionOnExtraChange`: `true` keeps the selected tree when a value copied into the credential body changes; unset, the frontend clears it) |
| `APITree` | `apitree` | `dict[str, Any]`, or `TreeSelection` with `treeSelection = true` | Legacy API tree. Emits `{}` as the config default; generated input also accepts JSON object strings such as `"{}"` and coerces them to dicts. `credentialType`, `metadataTemplate`, `desc`, `treeSelection` (see [Payload-safe tree selections](#payload-safe-tree-selections-treeselection)), `stringDefault` (see [APITree stringDefault](#apitree-stringdefault)) |
| `ApiTreeSelect` | `apiTreeSelect` | `dict[str, Any]` | Workflows-v2 API tree selector used by Power BI-style metadata pickers. Emits `{}` as the config default; generated input also accepts JSON object strings. `credentialType`, `cred`, `metadataTemplate`, `metadataTransformer`, `strict`, `multiSelect`, `desc`, `placeholderText` |
| `DsnTreeMap` | `dsnTreeMap` | `dict[str, Any]` | Maps DSN names to connection qualified names. `mapConfig` carries heading/content/input/connection labels. `placeholderText` applies to the input on every DSN row. |
| `GlossarySelector` | `GlossarySelector` | `str` | Glossary picker. `selectorMode = "multiple"`, `showGlossaryIcon`, `showGlossaryCount`, `placeholderText` |

#### Complex

| Class | Widget | Python Type | Notes |
|---|---|---|---|
| `NestedInput` | `nested` | `dict[str, Any]` | `inputs` — sub-element map |
| `Sage` / `SageV2` | `sage` / `sageV2` | `str` | `checks` — preflight definitions. `connectorConfig` + `selectedCredentialGuid` route per-dialect checks to a selected connection's configmap. `SageV2` only: `warmup` (default `false`), see [SageV2 warmup](#sagev2-warmup); `cred`, see [SageV2 cred](#sagev2-cred). |
| `FileUploader` | `fileUpload` | `FileReference \| None` | `fileTypes`, optional `removeBeforeUpload` |
| `AgentSelector` | `agent` | `dict[str, Any]` | `agentConfigEntries` — use `Listing<Any>` with `Mapping` for nested objects needing `"default"` keys |
| `InfoBanner` | `infoBanner` | omitted by default | Static markdown banner with `bannerType`, `content`, optional `iconName`, `hideBannerIcon`, and `linkConfig`. Defaults to `includeInManifest=false` and `includeInInput=false`. Use `widgetName = "InfoBanner"` for credential banners that need that casing. |
| `Switcher` | `switcher` | `bool` | Boolean switch with `switchTitle`, `defaultSelection`, optional `begin`, and `toastConfig`. Can be used in credential configs through `NamedWidget`. |
| `ConditionalInput` | configurable | `str` or `dict` | `baseWidgetType` (default `"radio"`), `conditions`, sqltree/connection/credential-specific properties, generic InfoBanner props, `outputValueType` for object-returning branches, and `stringMap` (see [String-map conditionals](#string-map-conditionals-stringmap)) |
| `CustomWidget` | `<widgetName>` | `str` | Escape hatch for bespoke frontend components. `widgetName` picks the component; `props` pass through verbatim into the `ui` object. Use sparingly — prefer typed widgets. |
| `AssetSelection` | `AssetSelection` | omitted | Include/exclude criteria builder drawing nested `inputs`, or per-branch `conditions` (`AssetSelectionCondition`), with optional `fieldMappings`. See [Nested-input widgets](#nested-input-widgets-assetselection-and-criteriabuilder). |
| `CriteriaBuilder` | `CriteriaBuilder` | omitted | Filter rows: nested `inputs` plus `criteria` (`CriteriaGroup { label; options }`, `CriteriaOption { label; field }`). See [Nested-input widgets](#nested-input-widgets-assetselection-and-criteriabuilder). |
| `Header` | `header` | omitted | Section heading: the form draws `title` as an `<h5>` styled by `uiClass`. `includeInManifest` / `includeInInput` default to `false`. |
| `Banner` | `Banner` | omitted | Notice with a docs link: `text` (HTML), required `link`, optional `category`. See [Instruction widgets](#instruction-widgets-banner-instructionlist-and-codesnippet). |
| `InstructionList` | `nestedList` | omitted | Numbered `steps` (`InstructionStep`), each with optional link, code box and bullets (`InstructionItem`). See [Instruction widgets](#instruction-widgets-banner-instructionlist-and-codesnippet). |
| `CodeSnippet` | `CodeBlock` | omitted | One code box with a copy button. See [Instruction widgets](#instruction-widgets-banner-instructionlist-and-codesnippet). |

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

The flag lives in the contract, not in the handler service, because the
served form must match the committed contract. The v1 `Sage` widget does not
take the flag: the warmup flow is built on the `sageV2` component only.

##### SageV2 cred

`cred: String?` on `SageV2` names the form property the checks read the
credential GUID from, rendered as `ui.credential`. The widget reads the
credential from that property of the live form and falls back to
`credential-guid` when the key is absent, so set it when the credential widget
has another key (for example a form with `api-credential-guid` and
`object-store-credential-guid`). `selectedCredentialGuid` is different: it is
read from a saved connection, so it is empty on first-time setup.

```pkl
["preflight-check-api"] = new SageV2 {
  title = ""
  cred = "api-credential-guid"
}
```

Unset (the default) emits no key, so output is unchanged. Only the widget's
`ui` changes. Evaluation fails if `cred` names a property the form does not
declare:

```
SageV2 'preflight-check-api' sets cred = "api-credential-guid", which is not a property of the form; ...
```

##### APITree stringDefault

`stringDefault: Boolean = false` on `APITree` renders the widget's empty
default as the string `"{}"` instead of the object `{}`. The setup form seeds
every field that is not a boolean or a number with `default.toString()`, so the
object default becomes the string `"[object Object]"`. The tree cannot parse
that value, and a run whose filter is left untouched submits it. With `"{}"`
the seeded value is an empty JSON object, which the tree and the app both read
as "no filter".

Only the widget's `default` key changes: `type` stays `object`, and the
manifest arg and `_input.py` field are unchanged (the generated field already
accepts a JSON-encoded string). The default `false` keeps `{}`, so contracts
that do not set it generate byte-identical output. A hidden top-level copy of a
filter still seeds the form value, so set it there too when the copy is an
`APITree`.

#### Nested-input widgets: AssetSelection and CriteriaBuilder

Both widgets draw nested inputs inside rows the user adds, and save the value
of each under the nested input's own form key. Neither holds a value itself:
`includeInManifest` and `includeInInput` default to `false`.

`AssetSelection` is the include/exclude criteria builder: rows such as
"Include by hierarchy", "Include by regex > Schemas" or "Exclude by regex >
Tables & Views". Declare its nested inputs once in `inputs` (renders
`type: "object"` and `properties`) or per branch in `conditions` (renders
`type: "conditional"`; each `AssetSelectionCondition { property; value; inputs }`
renders `property`, `value` and `properties`, and the form draws the first
branch whose `property` equals `value`). Exactly one of the two must be set.
The widget looks up these slots: `include-filter`, `exclude-filter`,
`include-database-regex`, `include-schema-regex`, `include-table-regex`,
`exclude-database-regex`, `exclude-schema-regex`, `temp-table-regex` (the
"exclude tables" slot), and the row names `include-regex` / `exclude-regex`.
`fieldMappings: Mapping<AssetSelectionSlot, String>?` renames a slot to the
app's key and renders `ui.fieldMappings`; a key outside those slots is a type
error, since the widget never reads it.

`CriteriaBuilder` renders `type: "object"`, its `inputs` as `properties`, and
`ui.criteria`: each `CriteriaGroup` is an attribute (`label`) with its
operators (`options`, each a `CriteriaOption { label; field }` whose `field`
names the `inputs` entry it draws). With no rows, nothing is filtered. Both
`criteria` and each group's `options` must be non-empty.

```pkl
["sync-scope"] = new CriteriaBuilder {
  title = "Sync scope"
  inputs {
    ["sync-guid-is-one-of"] = new TextBoxInput {
      title = ""
      emitUiLabel = false
      autoSize { minRows = 1; maxRows = 8 }
      defaultValue = ""
    }
  }
  criteria {
    new { label = "GUID"; options { new { label = "Is one of"; field = "sync-guid-is-one-of" } } }
  }
}
// The saved copy: becomes the manifest arg and the _input.py field (`str`, as
// the nested TextBoxInput's).
["sync-guid-is-one-of"] = new TextInput { title = "GUID is one of"; hide = true; defaultValue = "" }
```

Rules, each checked at eval time:

- Every nested key must also be a top-level form property, usually hidden. The
  form saves keys it finds at the top level or under a `properties` block, not
  inside conditional branches, and the toolkit emits a manifest arg and an
  `_input.py` field only for top-level properties.
- A nested input must not be hidden, in any branch: the row draws a nested
  input only when it is not. Keep the top-level copy hidden and the nested one
  visible; the nested one usually sets `emitUiLabel = false`, as the row
  already names it.
- The `_input.py` type the top-level copy generates must accept every value the
  nested input submits, because that value is validated against the top-level
  copy's field. The types are compared arm by arm (an arm is one member of an
  `A | B` union): every arm of the nested type must be accepted by some arm of
  the top-level type, where an arm accepts another when they are identical,
  when it is the same type with `Any` where the other has a concrete type
  (`Annotated[dict[str, Any], ...]` accepts `Annotated[dict[str, str], ...]`), or
  when it is `str` and the other is a string `Literal[...]`. So a hidden
  `APITree` copy of a nested `SqlTree` is accepted, and a hidden `TextInput`
  (`str`) copy of a nested multi-select `DropDown` (`list[str] | Literal[""]`)
  is refused: make that copy a hidden multi-select `DropDown`. Nothing is
  compared when either copy generates no field (`includeInInput = false`, or a
  base-provided field such as `include-filter`).
- `AssetSelection`, `CriteriaBuilder` and a `SageV2` that sets `cred` may only
  be declared at the top level of `uiConfig` (a step's `inputs`), not inside a
  `NestedInput`, `Repeater` or another nested-input widget: these checks read
  the top-level form, and nested keys live under a nested form state.
- Listing the widget's own key in a `UIRule.required` is how it is shown only
  when the rule matches: the frontend uses `anyOf` only to show and hide fields
  (`formBlock.vue` `isImplied`), never to validate them, and the widget's own
  `required` stays `false`, so a valueless widget there blocks nothing.
- An `AssetSelection` condition's `property` must be a top-level form property,
  or start with `labFlag` / `featureFlag` (the form then reads `value` as a flag
  name). A branch keyed on anything else never matches.
- An `AssetSelection` nested key must be a slot the widget draws, after
  `fieldMappings`. With `["temp-table-regex"] = "table-exclude-regex"`, for
  example, the widget draws `table-exclude-regex` and never `temp-table-regex`.
- A `CriteriaBuilder` option's `field` must name one of its `inputs`.

A removed row's field is reset to the nested input's `default`, or `null` when
it has none, so give each nested input the empty default the app expects. On a
multi-select `DropDown` that is `default = ""` (the one hand-set default a
multi-select accepts), not `defaultSelection {}`, which renders `"[]"` and
reads as a filled row. Because the form then submits `""` for an untouched or
cleared field, `default = ""` types the `_input.py` field
`Annotated[list[str], MaxItems(1000)] | Literal[""]` (on the nested and the
top-level copy alike, so the two still match); `_e2e_substitutions.py` keeps
`list[str]`. See the [`setup-form-widgets`](../examples/setup-form-widgets/)
example.

#### Instruction widgets: Banner, InstructionList and CodeSnippet

For a form that has to tell the user what to change in the source system (install a
package, set environment variables) because the app cannot do it. All three only
display something: `includeInManifest` and `includeInInput` default to `false`, so
they add no manifest arg and no `_input.py` field. A `NestedInput` that holds nothing
else should set both to `false` too.

```pkl
["airflow-version"] = new Radio {
  title = "Airflow version"
  possibleValues { [">=2.5.0 and <2.7.0"] = "2.5.0 to 2.6.x"; [">=2.7.0"] = "2.7.0 or later" }
  default = ">=2.7.0"
}
["steps-from-2-7"] = new NestedInput {
  title = ""
  includeInManifest = false
  includeInInput = false
  inputs {
    ["steps"] = new InstructionList {
      title = "Configure Airflow"
      steps {
        new { text = "Install the provider"; code = "apache-airflow-providers-openlineage"; language = "plaintext" }
        new { text = "Set the tenant URL"; items { new { text = "Variable"; copyText = "OPENLINEAGE_URL" } } }
      }
    }
  }
}
// in uiConfig.rules
new UIRule { whenInputs { ["airflow-version"] = ">=2.7.0" }; required { "steps-from-2-7" } }
```

A pane's key does not have to repeat the radio value that shows it: the rule matches
the value, which may be any string, while the key is only a name and stays
lowercase with digits, `-` and `_`.

| Class | Property | Renders | Notes |
|---|---|---|---|
| `Banner` | `text` | `ui.prefixText` | Required. |
| | `link` | `ui.link` | Required `WidgetLink`: the frontend always draws the link row. |
| | `category` | `ui.category` | `"info"`, `"warning"` or `"error"`: the icon. Unset: the announcement icon. |
| | `title` | `ui.label` | Default empty: no label. |
| `InstructionList` | `title` | `ui.title` | Heading over the list. |
| | `steps` | `ui.orderedList` | Required, at least one `InstructionStep`. |
| `InstructionStep`, `InstructionItem` | `text` | `text` | Required. |
| | `link`, `code`, `language` | same name | Optional link and code box. |
| | `showTestConnectionCode` | same name | Shows the built-in DAG (below) instead of `code`. |
| `InstructionStep` | `items` | `unorderedList` | Bullets (`InstructionItem`). |
| `InstructionItem` | `copyText` | `copyText` | Short value with its own copy button. |
| `CodeSnippet` | `title`, `description` | `ui.title`, `ui.desc` | Heading and text over the box. |
| | `code`, `language` | same name | The code and its highlighting. |
| | `showTestConnectionCode` | no `ui.code` key | Shows the built-in DAG (below). |
| | `link`, `footer`, `connectorType` | same name | Link beside the text, text under the box, and the `<connector_type>` fallback. |

- `text` and `footer` are sanitized HTML, not Markdown. For Markdown and coloured
  styles use `InfoBanner`.
- In `code`, the frontend replaces `<host>` (the tenant's hostname),
  `<connection-name>` and `<connector_type>` (the connection the form is creating).
- `language` is one of a closed set of highlight.js names (`CodeLanguage`), because
  the frontend fails on a name highlight.js does not know. Unset means `python`.
- **Built-in DAG:** with no code, the frontend's code box shows its own Airflow DAG
  that sends an OpenLineage test event. The app neither ships nor versions it. Setting
  neither `code` nor `showTestConnectionCode` on a `CodeSnippet`, or both, is refused.
- `helpText` is not shown on `InstructionList` and `CodeSnippet`: the tooltip hangs off
  a field label, which they do not have. `WidgetLink.icon` is not read by any of them.

See the [`event-tile`](../examples/event-tile/) example.

#### Computed

| Function | Widget | Python Type | Notes |
|---|---|---|---|
| `evaluateWidget(val)` | `evaluate` | `str` | Factory function returning a `Widget` for `Condition.overrideUi`. Derives value from other form selections (hidden, no UI) |

`InfoBannerType` is the banner style union accepted by `InfoBanner.bannerType`:
`"info"`, `"warning"`, `"error"`, `"prerequisites"`, or `"side-note"`.
`WidgetLink` is the reusable link object for banner and instruction links: `label`,
`url`, and optional `icon` (read by `InfoBanner` only).

When adding workflows-v2 widgets, add a focused example or Pkl test that pins
the frontend renderer shape.

#### Other

| Class | Widget | Python Type | Notes |
|---|---|---|---|
| `DateInput` | `date` | `int` | Epoch seconds. `past`, `future`, `defaultDay` |
| `KeygenInput` | `keygen` | `str` | Generates unique key. `placeholderText` |
| `Schedule` | `schedule` | `str` | Cron schedule picker |
| `CloudProvider` | `CloudProvider` | `str` | AWS/GCP/Azure |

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
  appName: String?                              // Derived from taskQueue; else "automation-engine"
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
  mineOutputType: "parquet"|"json" = "json"
  indirectLineage: Boolean|String? = null
  ignoreOrphans: Boolean|String? = null
  relatedAssetsOutputPrefix: String?
  currentStatePrefix: String?
}
```

Validation enforced at `pkl eval` time:
- `vendorName` or `vendorKey` must be set

Cloud bucket and backend are resolved from the QI app's pod environment, not
per-workflow args. Configure storage at the QI app deployment, not on this node.

**Removed in 1.4.0** (the QI app ignored them): `timestampKey`, `parsingMode`,
`extraFilter`, `columnsToPreserve`, `parserArtifactsKey`, `connectionCacheKey`,
`instanceName`. A contract that still sets one fails `pkl eval`; delete the line.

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
- Native crawler output paths: `lineageOutputPath = "$.extract.outputs.lineage_stage_prefix"`
- No `cache_path` arg: the Lineage app picks the connection caches from the run's catalog scope through JoeStar. `cachePath` was removed in 1.4.0; a contract that still sets it fails `pkl eval`.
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
  appendOnlyConfig: AppendOnlySpec? = null   // -> append_only_config; null omits it
  extraArgs: Mapping<String, Any> = new Mapping {}
}

class AppendOnlySpec {
  types: Listing<AtlasIdentifier>(!isEmpty, isDistinct)   // -> {"types": [...]}
}
```

`appendOnlyConfig` renders the publish app's `append_only_config`
(`AppendOnlySpec.types: List[str]`). Publish normally deletes an entity of a
type the run did not see again; for each listed type, a missing entity is kept
instead (its stale row is marked synced). Publish applies it before the
zero-out spec and before `skip_deletes`, so it wins for those types. Use it for
entity types one run sees only in part, such as usage entities read from a
query-history window. Default `null` omits the arg and publish keeps its normal
delete behaviour, so a node that does not set it renders as before. It changes
only that arg. `types` must be non-empty (publish accepts an empty list, but it
does nothing), distinct, and Atlas identifiers (publish itself refuses anything
but `[A-Za-z0-9_]+`, because the names go into its diff query). Setting
`append_only_config` in `extraArgs` as well is refused at eval time.
`LineagePublishStep` inherits the property.

Use `upstream`, `assetPublishNode`, and `extractNode` only when your DAG uses
non-standard node ids. Use `waitForAssetPublish = false` when the Lineage app
node already depends on asset publish. Use `dependsOn = new Listing { ... }`
when replacing the default fan-in entirely.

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
    // On the app's own queue, appName derives from it: the step name, "redshift".
    taskQueue = "atlan-redshift-{deployment_name}"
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
`application_sdk.templates.contracts.ExtractionInput`. The parent class does
**not** opt out of the SDK's payload-safety check (`allow_unbounded_fields`;
`ExtractionInput` has not set it since SDK 3.8.0), so the check runs on the
generated class at import. Every field type the toolkit generates is bounded
(collections carry `MaxItems`), so the generated class passes it. A
hand-written subclass that adds an unbounded field (for example a plain
`dict[str, Any]`) fails at import unless it bounds the field or passes
`allow_unbounded_fields=True` itself. The parent supplies AE-payload normalization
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
- Base class: `application_sdk.templates.contracts.ExtractionInput` (AE payload
  normalization and SDK-owned typed fields; it does not opt out of payload safety)
- Connection type: `ConnectionRef` (not `pyatlan.models.connection.Connection`)
- Credential type: `application_sdk.credentials.ref.CredentialRef`
- Dict fields: `Annotated[dict[str, Any], MaxItems(1000)]` with `Field(default_factory=dict)`.
  Object-widget fields also parse JSON object strings such as `"{}"` before
  validation so workflow defaults passed through as strings remain compatible.
- `allow_unbounded_fields=True` is neither inherited from `ExtractionInput` nor
  written into generated connector contracts: generated fields are bounded, so
  they pass the payload-safety check. An app subclass that declares an unbounded
  field must bound it or opt out itself.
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

### 1.2.0: names derive from the marketplace name (ADR-0026)

**What changed:** every name an app runs on is derived from `name` and the tile names (see [Names and `legacy`](#names-and-legacy)). A name that differs is declared once, in the root contract's `legacy` block. Every contract that generated on 1.1.0 still generates, with the same output apart from the two changes below.

**Deprecated, with a warning that names the `legacy` entry to use** (`pkl: TRACE: warning = "App.pkl: deprecated (ADR-0026): …"`). Each still applies; a later major version refuses it:

- a bundle tile contract that sets `name` (`name = "crawler"` under bundle `teradata` derives `teradata-crawler`). On a deployed app, declare `legacy { entrypoints { ["crawler"] { stepName = "crawler" } } }` on the root (plus the workflow type, queue and configmap entries the warning names) and delete the line; deleting it alone renames the tile. Even a `name` equal to the derived step name warns, because it also keeps the workflow type, queue and configmap it gave the tile on 1.1.0;
- a hand-set `streamingWorkflowType` not of the derived form `{registered}:<entrypoint>`. Declare it as `legacy { streamingWorkflowType = "…" }`, or on a bundle `legacy { entrypoints { ["<ep>"] { streamingWorkflowType = "…" } } }`;
- a hand-set `workflowType`, `taskQueuePrefix` or `connectorConfigName` that differs from its derived value (on a bundle, a tile's `connectorConfigName = "atlan-connectors-<bundle>"` is now the derived value and can be deleted);
- a `DAGNode.appName` on the app's own queue, or a system app's, that differs from the derived step name. Use `legacy`'s `nodeAppNames`;
- the top-level `argoPackageNames` and `argoTemplateName` (declare them as `legacy.argoPackageNames` / `legacy.argoTemplateName`), and `legacyWorkflowTypes` / `legacyWorkflowTypesRemovalVersion` (use `legacy.workflowTypeAliases` / `legacy.workflowTypeAliasesRemovalVersion`, which render the same `legacy_workflow_types`).

**Refused at `pkl eval`** (each needs the new `legacy` block, so no 1.1.0 contract hits it): `legacy` on a bundle entrypoint's `contract`; a hand-set name that differs from its `legacy` entry; `argoPackageNames` and `legacy.argoPackageNames` (or `legacyWorkflowTypes` and `legacy.workflowTypeAliases`) set to non-empty, different lists. Equal lists are accepted, so the generated block can be pasted before the old property is deleted.

**Output changes on regenerate:**

- Every `manifest.json` gains `names`, and `atlan.yaml` gains `names` (plus `by_entrypoint` on a bundle).
- A `DAGNode` that sets `taskQueue` to the app's own queue (or a system app's) and leaves `appName` unset now gets the derived step name as `app_name`. It used to get `"automation-engine"`, which misattributed the node's logs; Automation Engine routes the node by `task_queue`, which is unchanged.

When an app adopts the derived names (it deletes a deprecated name instead of moving it into `legacy`), its output changes: a bundle tile that drops its entrypoint-named `name` runs on `{app}-{ep}` as its step name (the extract node's `app_name`, the form file `app/generated/<ep>/<app>-<ep>.json`, was `<ep>.json`, and the `_e2e_*` class names), with workflow type `{app}:{ep}` and queue `atlan-{app}`.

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
