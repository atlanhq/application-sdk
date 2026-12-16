# ADR-0026: Every App Name Is Derived from the Marketplace Name

## Status
**Accepted.** Supersedes [ADR-0025](0025-log-app-name-is-the-run-read-identity.md).
Keeps ADR-0025's rule that the framework stamps a log record's `app_name`, and
widens it to every name an app has. Tracked as FND-6316, the first milestone of the
"One app identity" project.

Amended under FND-6324: rule 4 says a tile named after its app does not repeat
the name, and the fleet counts are re-measured with the rule as built (P074).

Amended under FND-6379, which settles three cases the P074 fleet run found:
popularity's `PopularityWorkflow` becomes rule 5's seventh exemption, lineage's
card step `standard-lineage` is renamed to `lineage` (rule 4), and bridge's
partner extracts (`altr`, `bigid`) are apps of their own (rule 5).

Amended under FND-6322, which builds rule 2 into the contract toolkit: rule 6a
says where an outlier declares its current names (one `legacy` block on the root
contract) and how a hand-set name is phased out (a deprecation warning now, a
refusal in a later major release). Rule 6.3's previous names are generated from
that block, not declared. Rule 2 adds the streaming workflow type.

## Context

Nothing written says what an app is called. Most apps picked the same names anyway,
but a few made up their own. Each reader then kept its own hand-written map from one
spelling to another, and when one of those maps fell behind, something broke without
an error:

- **CNCT-129 (application-sdk #2951).** Bundle apps' logs were missing from the run
  page. Logs were filed under `powerbi`; the page asked for `powerbi-crawler`.
- **FND-6315 (ADR-0025).** Blocked Power BI runs showed "No error logs available".
  The gate's ERROR row was filed under the class-derived name `power-bi-app`; the
  page asked for the step name `powerbi-crawler`.
- **FND-4921.** The run's object-store prefix was built at five sites from three
  different name sources.

ADR-0025 fixed one of these names, the log `app_name`. The others are still written
by hand in several places, and today one Power BI build uses `powerbi` (marketplace,
`ATLAN_APPLICATION_NAME`), `power-bi-app` (registered App, workflow and activity
types, run prefix) and `powerbi-crawler` / `powerbi-miner` (step names).

### What the fleet already does

A scan of 98 `atlan-*-app` repos on 2026-12-13 read each repo's `atlan.yaml`,
contract, generated manifests, App classes, `.env.example` and Dockerfile on its
default branch. Most apps already follow one convention:

| Name | Convention | Follows it |
| --- | --- | --- |
| Marketplace name | plain lowercase-hyphenated, no `atlan-` prefix, no `-app` suffix | 95 / 98 |
| Workflow-type prefix (= registered App name) | equals the marketplace name | 74 / 90 |
| Workflow-type shape | `{app}` or `{app}:{entrypoint}` | 88 / 90 |
| DAG-node `app_name` (step name) | `{app}`, or `{app}-{tile}` in a multi-tile app | 70 / 89 |
| `ATLAN_APPLICATION_NAME` | equals the marketplace name, where set | 60 / 64 |
| Repo | `atlan-{app}-app` | 89 / 98 |

The step-name count was re-measured on 2026-12-14 by running the rule as built
(P074) over the same repos. The first scan counted 84 / 89 because it accepted any
`{app}-*` step name, including a one-tile app's `hive-crawler` and a multi-tile
app's `bigquery-clean`. The same run found **59 of 98 repos follow every row**;
with popularity exempt under rule 5 (FND-6379), **60 of 98** do.

So this ADR **writes down what the fleet already does** and fixes the outliers. It
does not ask the apps that already behave to change anything.

The biggest single cause of divergence is an SDK default: an App class without a
`name` registers under its kebab-cased class name (`_pascal_to_kebab`, so
`PowerBIApp` → `power-bi-app`). That default produced 9 of the 14 workflow-type
outliers (anomalo, csa-uber, domo, oracle, powerbi, redshift, sigma,
system-workflows, thoughtspot).

## Decision

### 1. `app` is the marketplace name

`app` is the app's marketplace name: the contract's `name` and `atlan.yaml`'s
`name`. It is plain lowercase-hyphenated (`[a-z0-9]+(-[a-z0-9]+)*`), with no `atlan-`
prefix and no `-app` suffix.

Every other name in the table below is derived from `app` (and, where shown, the
tile, task or deployment). None of them is written by hand.

### 2. The derivation table

| Name | Formula | Example (`powerbi`, tiles `crawler`, `miner`) | Fleet today | Derived by |
| --- | --- | --- | --- | --- |
| Registered App name | `{app}` | `powerbi` | 74 / 90 | SDK App registration |
| Workflow type, one implicit entrypoint | `{app}` | `mysql` | 88 / 90 follow one of the two shapes | SDK (`app/entrypoint.py`) |
| Workflow type, explicit `@entrypoint` | `{app}:{entrypoint}` | `powerbi:crawler` | (as above) | SDK (`app/entrypoint.py`) |
| Streaming workflow type (an entrypoint whose event triggers stream) | `{app}:{entrypoint}`, the `@entrypoint` that takes the stream | `example:cdc-stream` | not scanned | Contract (`streamingWorkflowType`, checked against this form) |
| Activity type | `{app}:{task}` | `powerbi:preflight` | follows the registered name (74 / 90) | SDK (`get_activity_name`) |
| Step name (DAG-node `app_name`, and the log `app_name`) | `{app}` for a one-tile app; `{app}-{tile}` for a multi-tile app, except `{app}` for a tile named after the app | `powerbi-crawler` | 70 / 89 | Contract toolkit |
| Task queue | `atlan-{app}-{deployment}`; bare `{app}` when no deployment name is set (local runs) | `atlan-powerbi-production`; `powerbi` | not scanned; the SDK derives it | SDK (`derive_task_queue`) |
| Credential configmap | `atlan-connectors-{app}` | `atlan-connectors-powerbi` | not scanned | Contract toolkit |
| Run object-store prefix | `artifacts/apps/{app}/…` | `artifacts/apps/powerbi/workflows/…` | not scanned; the SDK builds it | SDK (`constants.py`) |
| Persistent object-store prefix | `persistent-artifacts/apps/{app}/…` | `persistent-artifacts/apps/powerbi/connection/…` | not scanned; the SDK builds it | SDK (`constants.py`) |
| Kubernetes namespace / Service | `{app}-app` / `{app}` | `powerbi-app` / `powerbi` | not scanned | Platform deployment |
| Repo and image | `atlan-{app}-app` | `atlan-powerbi-app` | 89 / 98 (repo) | Repo convention |
| Argo package | `@atlan/{app}` | `@atlan/powerbi` | not scanned | Marketplace |

"Not scanned" means the 2026-12-13 scan didn't read that name, so this ADR claims no
fleet count for it. Those names are already built from one of the counted names by
the SDK, the toolkit or the platform. The conformance rule (below) is what measures
them.

Display names, the connector type (`connectorName`, qualifiedNames) and renaming a
repo whose slug differs from its marketplace name (adf, bw, governance, memory,
qlik-sense, sapase) are out of scope. For those repos the derived image name changes;
renaming the repo is a separate decision.

### 3. The framework stamps names; callers never do

The framework stamps two values on every log record, metric, span, the OTel
Resource, event, preflight and validation outcome row, failure payload and sizing
row: `app` (the marketplace name) and the step name. The keys they go under
depend on the signal, because the existing keys already mean different things:

- **Log records and outcome rows:** `app` is the marketplace name, and `app_name`
  is the step name. That `app_name` is the same log attribute as today, with the
  same values for every app that already follows the convention. The run page keeps
  finding a step's logs by equality on it.
- **Metrics and the OTel Resource:** the existing `app_name` label and the
  Resource's `app.name` stay connector-level, as
  [Metrics Standards](../standards/metrics.md) defines them today. Their value
  becomes `app`. The step name goes under its own new key, not under `app_name`.
  FND-6321 names that key.

No call site can set or override either one: not with an `app_name=` keyword, not in
`extra=`, not with `bind()`. This keeps ADR-0025's rule 1 and its tests.

What changes from ADR-0025:

- **ADR-0025 rule 3 is dropped.** It said a record that names a different app puts
  that name under its own key (such as `preflight_app_name`). Every record now
  carries `app` from the framework, so a caller never has to name an app at all. The
  explicit `app_name=` arguments that the preflight gate, validation, App lifecycle
  and failure-wire code pass today are removed (FND-6321), not moved to a new key.
- **ADR-0025 rule 4 becomes unnecessary.** Consumers no longer have to parse the
  registered app out of an `{app}:` activity or workflow type; they read `app`.
- **Metrics and the OTel Resource keep their existing series.** #2951 left them
  connector-level on purpose, to keep dashboards' series stable. They keep every
  label they have today, with the same connector-level meaning. The step name is
  added under a new key; no existing label changes meaning or is renamed or
  removed. For an app whose `ATLAN_APPLICATION_NAME` is wrong today (the four
  outliers in the fleet table), the metric `app_name` value changes to `app` when
  it switches over, in its pinned release.

### 4. Tile vs entrypoint

- **In a multi-tile app, each tile equals its `@entrypoint`.** The tile `crawler` is
  the entrypoint `crawler`, giving workflow type `powerbi:crawler` and step name
  `powerbi-crawler`. A tile named differently from its method (Power BI's tile
  `crawler` on method `extract` today) is an outlier.
- **A tile named after its app does not repeat the name.** anomalo's tile
  `anomalo` is step `anomalo`, not `anomalo-anomalo`. Its other tiles keep
  `{app}-{tile}` (`anomalo-check-run-sync`).
- **A one-tile app may have several `@entrypoint` workflows under one step name.**
  metabase's `extract-metadata` and `extract-lineage` are two workflow types
  (`metabase:extract-metadata`, `metabase:extract-lineage`) that both run under the
  step `metabase`. The step name identifies the tile on the run page, not the
  workflow.
- **Only a marketplace card is a tile.** lineage has two entrypoints, but only
  `standard-lineage` is a card. `lineage` is a system sub-contract with no UI,
  which other apps' `LineageNode`s start. So lineage is a one-tile app, and its
  card's step is `lineage`, not `standard-lineage` (FND-6379). The entrypoint
  stays `standard-lineage`, and the workflow type stays `LineageWorkflow`
  (rule 5). See "Lineage's card step" below for what the rename touches.

### 5. System apps keep their declared workflow types

These workflow types stay as they are:

| Workflow type | Scanned apps whose manifests start it |
| --- | --- |
| `PublishWorkflow` | 80 |
| `QueryIntelligenceWorkflow` | 34 |
| `LineageWorkflow` | 25 |
| `KeifuWorkflow` | 8 |
| `NotificationWorkflow` | 1 |
| `PowerQueryParserApp` | 2 |
| `PopularityWorkflow` | 1, popularity's own; no other app's manifest starts it (the Argo popularity template does; see below) |

Each is declared once, on the system app and on its toolkit node class, and the
apps' names already follow the convention (`publish`, `query-intelligence`,
`popularity`, `lineage`). Only the workflow type is fixed. A system app that
registers its exempt type as its App `name` (publish, lineage and popularity do)
passes too, and only that app: no other app may register or declare the type.

**Why:** a workflow type is what a saved DAG uses to start a run. Renaming
`PublishWorkflow` would mean migrating the saved DAGs of 80 apps on every tenant, in
step with the publish release, for no gain: the name is already declared in one
place and never diverges. These seven are the only fixed exemptions from rule 2. A
new system app follows the convention.

#### Popularity is exempt (FND-6379)

popularity registers `PopularityWorkflow` the same way publish registers
`PublishWorkflow`: an explicit App `name`, kept because its starters hard-code the
type. Renaming it to `popularity` would touch:

- **The Argo popularity template** in marketplace-packages
  (`packages/atlan/crossover-apps/templates/atlan-crossover-popularity-app.yaml`).
  It starts `PopularityWorkflow` on `atlan-popularity-production` and is called
  from the `source-insights` helper template, so every tenant whose v2 miners run
  source insights starts it. The template would have to ship in step with the
  popularity release.
- **The toolkit's `PopularityNode`**, whose `workflowType` defaults to
  `PopularityWorkflow`. It is one line, but every app that adopts the node inherits
  it.
- **popularity itself:** its App name, its activity types (`PopularityWorkflow:*`),
  its run prefix and the queries that find its runs by type.

No committed manifest in the 98 scanned repos starts `PopularityWorkflow` except
popularity's own. The connectors that used it are moving their popularity into
query-intelligence, and five (Snowflake, Databricks, BigQuery, Redshift, Athena)
already have. Renaming an app that is losing its callers costs a coordinated Argo
release and buys nothing, so popularity keeps the type, the same way and for the
same reason as publish.

#### Lineage's card step (FND-6379)

lineage is a one-tile app (rule 4), so its card's DAG node moves from step
`standard-lineage` to `lineage`, in one switch-over release under rule 6. It is
not exempted, because no rule exempts a step name, and adding the first such
exemption to save one rename would give every reader of step names one more
special case. The rename touches:

- **Saved DAGs of the Standard Lineage card**, on each tenant that installed it.
  Their `extract` node's step is rewritten at promotion (FND-6327).
- **connector-pulse**, which selects that node by `app_name = 'standard-lineage'`
  because its node id, `extract`, is too generic to select on
  (`src/db/system_apps_store.py`, `src/db/system_app_runtime_store.py`,
  `src/db/runtime_baseline_store.py`). Each selector must accept `lineage` as well
  before the release, since rows written before it keep `standard-lineage`.
- **Triage skills** in agent-sdk that name the step in prose.

It does not touch the workflow type (`LineageWorkflow`, exempt above), the
entrypoint name `standard-lineage` (atlan.yaml, pyatlan's typed app), the
`run_role="standard-lineage"` argument, the `standard-lineage-marker` object-store
key, or the card's package id. None of those is a step name, and the run itself is
unaffected: in-flight runs keep the step their saved DAG recorded.

#### Bridge's partner extracts are apps of their own (FND-6379)

bridge ingests extracts that partners produce (ALTR, BigID). Each partner
integration is an app of its own, not a tile of bridge: it has its own marketplace
name (`altr`, `bigid`), app id, Argo package, workflow type and task queue. Its
DAG runs a `bridge:bridge` node on bridge's queue with step `bridge`, the way an
app's DAG runs a publish node. So bridge is a system app that runs nodes in other
apps' DAGs, and P074 treats a node on an `atlan-bridge-…` queue as bridge's.

This is what bridge's reference contracts (`docs/v1/providers/`) already do, so it
renames nothing. Making the partners tiles of bridge (step `bridge-altr`) would
rename each partner's marketplace name, app id, package, workflow type, queue and
saved DAGs. It would also put partner code inside bridge, which by design never
talks to a partner system.

### 6. Switching an app over

An outlier switches to its canonical names in **one pinned release**. There is no
alias registry: no standing map from old names to new ones, in the SDK or on the
platform.

1. **The release is pinned.** Workers default to `PINNED` versioning, so a run
   already in flight finishes on the build that started it, which still registers the
   old names. Nothing in flight needs an alias.
2. **Log rows are append-only.** A row written before the switch keeps its old
   `app_name`. A run from before the switch is read by the step name its own saved
   DAG recorded, so old runs stay readable without rewriting a row.
3. **Previous names are published for that release only.** In the release that
   changes them, the contract sets `legacy { switchOver = true }` (rule 6a), and the
   toolkit generates `previous_names` into the manifest and `atlan.yaml` from the
   `legacy` block: the app's previous app name, workflow types and step names, for
   the platform's migration jobs to read (FND-6317). No contract declares previous
   names by hand. Activity types are `{registered}:{task}`, so `registered_app_name`
   carries their prefix; an App that overrides its activity names is not covered
   (FND-6438). A
   contract that still carries `switchOver` in the following release is to fail
   conformance (FND-6423); the toolkit cannot tell one release from the next.
4. **Owned starters are migrated when the new build is promoted.** Whatever we own
   that starts a run or looks something up under the old name is rewritten at
   promotion: saved automation-engine DAGs and schedules (FND-6327), configmaps
   (FND-6328), and persistent object-store prefixes (FND-6323).
5. **`AUTO_UPGRADE` apps get a one-release overlap.** An app that runs
   `AUTO_UPGRADE` versioning (publish, playbook) moves in-flight runs onto the new
   build, so for that one release the new build also registers its previous
   workflow and activity types. The existing `App.legacy_workflow_types` covers
   workflow types only, not activity types, so an `AUTO_UPGRADE` app doesn't switch
   over until FND-6317 can register both. Any `legacy_workflow_types` entry a rename
   adds carries a `legacy_workflow_types_removal_version` one release out; a rename
   never declares an alias with no removal version. With rule 5 in place, publish has nothing to
   rename except its hard-coded `atlan-publish-app` state prefix.

`App.legacy_workflow_types` is retired once its current users have switched over
(FND-6333).

### 6a. An outlier declares its current names once, in `legacy`

Until its switch-over release, an outlier keeps running on the names it has. It
declares each name that differs from rule 2, and only those, in one `legacy` block
on its root contract (`contract/app.pkl`). The block changes nothing at runtime:
the generated files carry the names the app runs on, so the root contract is the
only place a divergence is visible. The block's entries are the registered App
name, the workflow, streaming workflow and step names, DAG nodes' `app_name`, the
task queue prefix, credential configmap and persistent name, the Argo package and
template names (legacy by definition: nothing derives them), and the workflow-type
aliases that replace `App.legacy_workflow_types`. A bundle declares per-tile
entries under `entrypoints`, including a tile's own queue or configmap where it
does not run on the bundle's.

A contract that hand-sets one of these names outside `legacy` is phased out in two
steps, so that no app's generated output changes when the toolkit adopts this rule:

1. **Deprecated now.** A hand-set name that differs from rule 2 still applies.
   Generating the contract prints a deprecation warning naming the `legacy` entry
   that keeps it, and writes `app/generated/names-deprecations.yaml`: every
   warning, and the `legacy` block that keeps them all. Conformance reads that file
   (FND-6423): the warnings are its findings, and the block is its automatic fix.
   Pasting the block makes the warnings stop and leaves the output the same. A
   hand-set name that differs from a `legacy` entry is refused now, since no
   existing contract can have both.
2. **Refused in a later major release** of the toolkit, once every outlier has its
   block (FND-6380). A hand-set name is then allowed only where it equals its
   derived value.

### 7. Enforcement

- **One blocking conformance rule**, P074 `AppNameNotDerived` (FND-6324), checks every name an app writes
  (contract and generated manifests, `atlan.yaml`, `.env.example`, Dockerfile,
  `tests.yaml`, App classes, code and tests) against the table in rule 2. A name
  passes if it is the derived value, one of rule 5's exemptions, or a previous name
  published for the current switch-over release. It also fails a log call that passes
  `app_name`, and an `ATLAN_APPLICATION_NAME` that is set to anything but `app`.
  It folds in the rules that each checked one pair of names today (P025, K013, K009,
  O005), and points T016, T017, T024 and T025 at this table.
- **Suppression policy.** An existing outlier may suppress the rule only on its
  `legacy` block (rule 6a; FND-6423), with a reason that names its M5 issue: FND-6331
  for Power BI, FND-6332 for every other outlier. A suppression with no issue, or naming any other issue, is not accepted
  in review. The suppression is removed in the release that switches the app over.
  A new app or a new divergent name never gets a suppression.
- **ADR-0025's logger tests stay.** The tests listed in ADR-0025's Enforcement
  section pin rule 3's "callers never override". Before changing how `app` or
  `app_name` is stamped, read this ADR and update those tests; don't mark them
  `xfail`.

## Alternatives considered

- **A new naming scheme.** Rejected. Most of the fleet already follows one
  convention: each name in the table above is right in 79–98% of the apps that
  have it, and 59 of 98 repos get every one right. Imposing a different one would rename the apps that behave, to fix the
  ones that don't.
- **A standing alias registry** (each app lists its old names; global-marketplace
  resolves any old name to `(app, entrypoint)`). Rejected (FND-6318 was cancelled).
  `PINNED` versioning already drains in-flight runs and log rows are append-only, so
  the only things that need an old name are starters we own and can migrate at
  promotion. A registry would keep every old name alive forever and give each reader
  one more lookup to get wrong.
- **Have the run page read logs by `(app, entrypoint)`** instead of the step name.
  Rejected (FND-6325 was cancelled). 70 of 89 apps' step names already follow the
  convention exactly (84 are at least `{app}` or `{app}-*`), so the existing lookup works once the framework is the only writer.
- **Keep ADR-0025 rule 3** (a separate key for another app's name). Rejected. With
  `app` stamped on every record, a caller-written app name has no job left, and each
  such key is one more spelling for a consumer to map.
- **Rename the system apps' workflow types.** Rejected; see rule 5.

## Consequences

**Positive:**
- One name per app. Every other name can be computed from it, so the frontend,
  Heracles, the automation engine, connector-pulse and global-marketplace can delete
  their hand-written maps (M4).
- A new app gets every name right by declaring one, and conformance blocks a new
  divergent name before it merges.
- Every signal carries both `app` and the step name, so a query can join logs,
  metrics, traces and outcome rows without parsing activity types.

**Negative:**
- About 20 outlier apps each need a pinned switch-over release, with migrations of
  saved DAGs, schedules, configmaps and persistent prefixes at promotion.
- The SDK's kebab-cased class-name default goes away; an App with no contract name
  must declare one.
- Metrics gain a step-name label next to `app`, which adds series for multi-tile
  apps.

## References

- [ADR-0025](0025-log-app-name-is-the-run-read-identity.md): the log `app_name`
  rule, superseded by this ADR. Its logger tests stay.
- [Monitoring](../concepts/monitoring.md): the `app_name` note.
- [Cross-repo contracts](../standards/cross-repo-contracts.md): names other repos
  read.
- application-sdk #2951 (CNCT-129): why the log `app_name` is the step name.
- FND-6315: the regression that ADR-0025 fixed.
- FND-6317: the switch-over procedure and `previous_names`.
- FND-6322: the toolkit derives every name, and the `legacy` block (rule 6a).
- FND-6380: every outlier declares its `legacy` block.
- FND-6423: P074 reads `legacy` and `names-deprecations.yaml`.
- FND-6319, FND-6320, FND-6321, FND-6322, FND-6323: the SDK and toolkit derive every
  name (M3).
- FND-6324: the conformance rule (M2).
- FND-6331, FND-6332: the outliers switch over (M5).
- FND-6333: removing `ATLAN_APPLICATION_NAME` as an input and
  `App.legacy_workflow_types` (M6).
