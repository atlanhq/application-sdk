# app-contract-toolkit

PKL toolkit for defining Atlan app contracts. One `app.pkl` file generates every artifact needed to deploy a native app — workflow config, credential config, Automation Engine manifest, typed Python input model, `atlan.yaml`, and `app.yaml`.

## Quick Start

`contract/PklProject`:

```pkl
amends "pkl:Project"

dependencies {
  ["app-contract-toolkit"] {
    uri = "package://atlanhq.github.io/application-sdk/contracts/app-contract-toolkit@<LATEST_VERSION>"
  }
}
```

```pkl
// contract/app.pkl
amends "@app-contract-toolkit/App.pkl"

import "@app-contract-toolkit/Connectors.pkl"

name = "snowflake"
displayName = "Snowflake"
connector = Connectors.SNOWFLAKE
icon = "https://assets.atlan.com/assets/snowflake.svg"
credentialConnectorType = "jdbc"

credentialCommonFields {
  new FieldSpec { name = "host"; displayName = "Host"; width = 6 }
}

credentialAuthOptions {
  ["basic"] = new AuthOption {
    label = "Basic"
    fields {
      new FieldSpec { name = "username" }
      new FieldSpec { name = "password"; sensitive = true }
    }
  }
}

uiConfig = new UIConfig {
  tasks {
    ["Credential"] {
      inputs {
        ["credential-guid"] = new Widgets.CredentialInput { credType = "atlan-connectors-snowflake" }
      }
    }
    ["Connection"] {
      inputs {
        ["connection"] = new Widgets.ConnectionCreator { placeholderText = "Connection Name" }
      }
    }
    ["Metadata"] {
      inputs {
        ["include-filter"] = new Widgets.SqlTree {
          title = "Include schemas"
          sqlQuery = "show atlan schemas"
          credentialType = "atlan-connectors-snowflake"
          cred = "credential-guid"
        }
      }
    }
  }
}
```

Generate (run from the **app repo root** — not from inside `contract/`):

```bash
pkl project resolve contract
pkl eval --project-dir contract -m . contract/app.pkl
```

`--project-dir contract` is required: pkl looks for `PklProject` in the current
directory, not next to the module, so without it the eval fails with "no project
found" on the `@app-contract-toolkit` amend. Use the pkl version the SDK pins
(`python -m application_sdk.dev.pkl check`).

Output (emitted at the repo root):

```
atlan.yaml                               # Marketplace manifest (DO NOT EDIT — generated)
app.yaml                                 # SDR CI shim (DO NOT EDIT — generated)
app/generated/
├── __init__.py
├── snowflake.json                       # Workflow config (UI form)
├── atlan-connectors-snowflake.json      # Credential config (auth form)
├── manifest.json                        # AE DAG template
└── _input.py                            # Python AppInputContract
```

The SDK auto-serves these from `ATLAN_CONTRACT_GENERATED_DIR`, defaulting to `app/generated`.

## Curated Examples

The `examples/` directory contains executable contracts that teach stable toolkit patterns.

- [`examples/minimal/`](examples/minimal/) — smallest possible contract; uses all defaults. Start here.
- [`examples/tree-filters/`](examples/tree-filters/) — extraction app whose include/exclude filters are tree pickers with `treeSelection = true`; `AppInputContract` extends `TreeSelectionExtractionInput`.
- [`examples/legacy-widget-keys/`](examples/legacy-widget-keys/) — `SageV2.cred` (`ui.credential`) for a credential selected in a property other than `credential-guid`, with `APITree`s that render the string default `"{}"`.
- [`examples/list-or-map/`](examples/list-or-map/) — filters typed with `listOrMap = true` (an apitree `ConditionalInput` and an `APITree`): a bounded list of IDs or a bounded map keyed by them, payload-safe with no opt-out.
- [`examples/date-default/`](examples/date-default/) — `DateInput.default`: a top-level `default` next to `ui` on a date property (legacy configmap shape), set to 0, set non-zero, and unset; the `_input.py` and e2e defaults follow it.
- [`examples/full/`](examples/full/) — every overridable feature: JDBC URL auth, all pipeline steps, diverse widgets, UIRules, extraNodes.
- [`examples/bundle/`](examples/bundle/) — multi-entrypoint app (crawler + miner); shared credential configmap; per-entrypoint artifact subfolders; a `workflowConfigAliases` copy of the crawler's form and `FieldSpec.addonBefore` on the shared host field.
- [`examples/credential-extra-group/`](examples/credential-extra-group/) — `credentialRules` that require only shared extra fields render into the group's `extra.anyOf`: a private-link list required only in private-link mode.
- [`examples/credential-reveal-field/`](examples/credential-reveal-field/) — a host and port revealed by a network-mode select in the shared `extra` group: `FieldSpec.conditions` and `uiDisabled`, a form-wide `credentialRules` entry in `config.anyOf`, and `credentialSharedExtraBefore` to render the group above the host.
- [`examples/credential-configs/`](examples/credential-configs/) — `additionalCredentialConfigs`: an entrypoint that emits more than one credential configmap (primary + wrapped delivery + bare object-store), and one whose only credential is the shared bare config. The bundle hoists and dedupes them. See [CredentialConfig](docs/reference.md#credentialconfig--additional-credential-configmaps).
- [`examples/auth-type-aliases/`](examples/auth-type-aliases/) — reproducing a legacy credential form: `AuthOption.nestedRequired = false` renders `required: false` on an auth pane, and `CredentialConfig.authTypeAliases` adds `anyOf` branches for legacy auth types the radio no longer offers. See [CredentialConfig](docs/reference.md#credentialconfig--additional-credential-configmaps).
- [`examples/connector-type-default/`](examples/connector-type-default/) — `credentialConnectorTypeDefault` and `CredentialConfig.connectorTypeDefault`: a `default` on the credential form's hidden `connectorType` property.
- [`examples/extra-files/`](examples/extra-files/) — `extraFiles` and `Entrypoint.extraFiles`: hand-maintained files written verbatim under `app/generated/` (a hand-written credential form, a contract-less tile's forms and manifest via a glob read), declared in the contract instead of copied by `contract/post-generate.sh`. See [Verbatim Files](docs/reference.md#verbatim-files-extrafiles).
- [`examples/extra-top-level/`](examples/extra-top-level/) — `credentialExtraTopLevel`, `CredentialConfig.extraTopLevel` and `workflowConfigExtraTopLevel`: top-level configmap keys the platform reads but the toolkit does not model (a Jinja2 JDBC template read from a file, a parsed JSON preflight template, parallelism keys), declared in the contract instead of added by `contract/post-generate.sh`. See [Extra top-level keys](docs/reference.md#extra-top-level-keys-on-credential-and-workflow-configs).
- [`examples/card-split/`](examples/card-split/) — two entrypoints where only one is a visible tile: `extract` pins its ID with `packageId`, `extract-lineage` sets `marketplaceCard = false` and stays routable.
- [`examples/behind-the-scenes/`](examples/behind-the-scenes/) — single-entrypoint app with `marketplaceCard = false`: routable, no visible tile, and it keeps its default `package_id`. Also sets root `e2eOverrides` (`connectionType` / `connectionCategory`) for an app with no `connector`.
- [`examples/dag-required-nodes/`](examples/dag-required-nodes/) — bundle entrypoints with no `extract` or `publish` step: a single-node DAG whose node is required, a multi-node DAG naming its required node in `e2eOverrides.requiredDagNodes`, and one declaring nothing (`()` plus a comment).
- [`examples/system-app/`](examples/system-app/) — `type = "system"`: an in-tenant app started by other apps' DAG nodes. No `entrypoints` block, no card, no credential config, no manifest. Typed `inputs` (string, number, enum, bounded list/map, nested object) render `_input.py` without a `uiConfig`. They also render `contract/generated/input.pkl`, the typed DAG node for callers. Its planned toolkit home, `src/system/<name>.pkl`, does not exist yet, so callers cannot import it through the toolkit today.
- [`examples/snake-input-packages/`](examples/snake-input-packages/) — `emitSnakeCaseInputPackages`: a hyphenated bundle entrypoint's `_input.py` also renders under an importable `app/generated/<entrypoint_snake>/` package.
- [`examples/system-bundle/`](examples/system-bundle/) — `type = "system"` with two entrypoints, each a UI-less system sub-contract with its own `inputs`. Each renders `app/generated/<entrypoint_snake>/` (importable), `contract/generated/<entrypoint>/input.pkl`, and an `_e2e_base.py` extending `SystemAppE2ETest`.
- [`examples/system-triggers/`](examples/system-triggers/) — `type = "system"` bundle whose entrypoints declare `schedules` and streaming `events`. `atlan.yaml` renders an `entrypoints` block listing those entrypoints (`type: utility`, `marketplace_card: false`), so Local Marketplace reconciles the triggers and no card appears.
- [`examples/deploy/`](examples/deploy/) — single-pool deployment: KEDA, resources, env, and per-pool `overrides` under `deploy.pools["default"]`.
- [`examples/pools/`](examples/pools/) — `pools` map (preferred): named hot/cold worker pools with per-pool KEDA `cooldownPeriod` and resources.
- [`examples/connection-ref/`](examples/connection-ref/) — `ConnectionRefInput` widget next to the qualified-name `ConnectionSelector` (single-select `str`, multi-select `list[str]`), `pipeline.publish = null`.
- [`examples/connection-tree/`](examples/connection-tree/) — `ConnectionTreeSelector` widget: connections picked from a tree grouped by connector, with and without its optional settings.
- [`examples/hide-when/`](examples/hide-when/) — `UIElement.conditions`: a field revealed per condition, and the `hideWhen` shorthand hiding fields per extraction strategy (`property` / `value`, and a `$and` filter); the `_input.py` types and manifest args are unchanged.
- [`examples/asset-selection/`](examples/asset-selection/) — composer widgets: an `AssetSelection` with per-strategy nested inputs and `fieldMappings`, a `CriteriaBuilder` with typed criteria, and a `CustomWidget` section header. The nested keys are also hidden top-level inputs, which own the values.
- [`examples/publish-controls/`](examples/publish-controls/) — publish toggles, `includeInputFields`, `errorHandling`, `zeroOutConfig`.
- [`examples/fanin/`](examples/fanin/) — multi-parent fan-in via `dependsOn`, explicit `DependencyCondition`.
- [`examples/extract-form-args/`](examples/extract-form-args/) — a `DAGNode` that runs a second workflow of the app with the extract node's form args (`extractFormArgs`), next to a narrow hand-off `DAGNode`.
- [`examples/ae-activities/`](examples/ae-activities/) — Automation Engine activity nodes in `extraNodes`: `FetchEntitiesNode` → `MergeNode` branches fanning in to an app workflow, plus a generic `ActivityNode`.
- [`examples/config-replacement/`](examples/config-replacement/) — `workflowConfigReplacement` / `credentialConfigReplacement`: hand-maintained setup and credential forms shipped verbatim in place of the generated ones.
- [`examples/jdbc-legacy-credential/`](examples/jdbc-legacy-credential/) — a `credentialUrlGroup` credential config reproducing a legacy hand-written shape: envelope overrides, no `defaultConnectorType`, keys before `config`, no merge targets, grouped `$or` branches, a URL-derived extra field.
- [`examples/own-extract-node/`](examples/own-extract-node/) — a bundle entrypoint that declares its own `extraNodes["extract"]` (`pipeline { extract = null }`); its `_e2e_base.py` still requires `extract`.
- [`examples/legacy-form-keys/`](examples/legacy-form-keys/) — legacy configmap parity without a post-generate hook: `FieldSpec.byocDisabledAtRoot`, a hidden single-mode `extraction-method` radio via `hiddenExtractionMethod`, and `anyOf: []` via `UIConfig.emitEmptyAnyOf`.
- [`examples/agent-e2e/`](examples/agent-e2e/) — agent/SDR e2e codegen: `_e2e_credential.py` emits both `<Name>CredentialBody` (direct) and `<Name>AgentCredentialBody` (lightweight), plus an `extraction-method` ConditionalInput whose `overrideEnum` widens the substitutions `Literal` to `["direct", "agent"]`.
- [`examples/trigger-only/`](examples/trigger-only/) — an event-triggered job with no `uiConfig`: `manifest.json` still renders (the triggers live there) and the extract args are only `app_name`; no setup form, workflow or credential config, and no placeholder field. See [Trigger-only contracts](docs/reference.md#trigger-only-contracts-no-setup-form).
- [`examples/scheduled/`](examples/scheduled/) — cron background job via `schedules`; renders `triggers.schedules` into `manifest.json` (multiple schedules, non-UTC timezone, a `PAUSED` one). See [Schedules](docs/reference.md#schedules-background-jobs).
- [`examples/streaming/`](examples/streaming/) — streaming dispatch via `streaming.enabled`: AE starts one short run per Kafka micro-batch and hands it the batch (the generated input model reads it from `batch_key`), instead of a per-batch run that reads the Iceberg events table. Two streaming triggers and `streamingWorkflowType` on the entrypoint. Its own app because a streaming entrypoint cannot also carry schedules or batch triggers — one extract node cannot serve both shells. See [Streaming Dispatch](docs/reference.md#streaming-dispatch-on-event-triggers).
- [`examples/artifact-schemas/`](examples/artifact-schemas/) — data hand-off declarations via `artifactSchemas`; renders `app/generated/artifact_schemas.json` (parquet + NDJSON, nested paths, arrays of structs via the `[]` element step, an input artifact). See [Artifact Schemas](docs/reference.md#artifact-schemas-data-hand-off-declarations).

## What Gets Generated

### `atlan.yaml` (repo root)

Marketplace deployment manifest. Contains app identity, marketplace metadata (`short_description`, `long_description`, `docs_url`, `tags`), the `entrypoints` list, and (when `deploy` is configured) a typed `deploy:` block — app-level `dapr` and `overrides` plus a `pools:` map carrying per-pool keda/resources/env/overrides. The top-level `deploy:` block is synthesised from the first pool for backward compatibility. Emitted with a DO-NOT-EDIT header — edit `contract/app.pkl` instead.

### `app.yaml` (repo root)

Three-line SDR CI shim (`app_name`, `app_image`, `app_port`). Derived entirely from `name`. Emitted with a DO-NOT-EDIT header.

### Workflow Config (`app/generated/{name}.json`)

UI form schema fetched by the frontend during "Setup Workflow". Contains `properties` (form fields with widget types), `steps` (wizard progression), and `anyOf` (conditional visibility rules).

A legacy form the widget catalog cannot express can be shipped verbatim with `workflowConfigReplacement = read("<file>.json")` instead of copying it over the generated one in `post-generate.sh`. `uiConfig` still drives the manifest and `_input.py`. See [Replacing a generated form](docs/reference.md#replacing-a-generated-form-with-a-hand-maintained-file).

`workflowConfigAliases { "legacy-name" }` also writes the file as
`app/generated/legacy-name.json` (byte-identical) so a legacy configmap name
keeps resolving. See
[`docs/reference.md`](docs/reference.md#other-apppkl-properties).

Top-level keys: `id`, `name`, `logo`, `config`, then any `workflowConfigExtraTopLevel` keys in declaration order (for example legacy parallelism keys). See [Extra top-level keys](docs/reference.md#extra-top-level-keys-on-credential-and-workflow-configs).

Legacy configmap parity, all off by default: `hiddenExtractionMethod` adds a hidden single-option `extraction-method` radio (workflow config only; the manifest and `_input.py` do not change), `UIConfig.emitEmptyAnyOf` renders `anyOf: []` when there are no rules, and `FieldSpec.byocDisabledAtRoot` renders a credential field's `BYOCdisabled` at the property root, after `ui`. See [docs/reference.md](docs/reference.md#legacy-workflow-and-credential-form-keys) and [`examples/legacy-form-keys/`](examples/legacy-form-keys/).

### Credential Config (`app/generated/atlan-connectors-{name}.json`)

Auth form schema. Contains common fields (host, port), auth-type radio, and nested input panes per auth type. Auth panes are hidden by default and revealed via `anyOf` rules when the corresponding auth type is selected.

Credentials are shared — a user creates credentials once and reuses them across crawler and miner workflows.

`credentialConfigReplacement = read("<file>.json")` ships a hand-maintained credential config verbatim instead of the generated one, for a legacy form the `credential*` properties cannot express. The typed properties stay declared: they drive `_input.py` and the e2e credential codegen. It is refused when no primary credential config is generated; keep `hasCredentialConfig = false` for a form with no typed counterpart. See [Replacing a generated form](docs/reference.md#replacing-a-generated-form-with-a-hand-maintained-file).

Top-level keys: `icon`, `helpdeskLink`, `logo`, `connector`, `defaultConnectorType`, `config`, then any `credentialExtraTopLevel` keys (`CredentialConfig.extraTopLevel` on an additional config) in declaration order. Use them for keys the platform reads but the toolkit does not model, such as `jdbcCredentialTemplate` or `sageTemplate`, instead of a `contract/post-generate.sh` step. A key the toolkit renders is refused. See [Extra top-level keys](docs/reference.md#extra-top-level-keys-on-credential-and-workflow-configs).

Credential `FieldSpec` values render to frontend widget schemas. For boolean
credential checkboxes, use `fieldType = "checkbox"`; the generated JSON keeps
`type = "boolean"` and emits `ui.widget = "checkbox"`. For credential file
uploads, use `fieldType = "fileUpload"` with `fileTypes { ".crt"; ".pem" }`.
For frontend's credential file-reference input, use
`fieldType = "credentialFileInput"`; uploaded files are stored as JSON upload
references, while typed reference values (for example secret-store keys or
`objectstore://` paths) remain plain strings. The generated JSON emits the
selected upload widget plus `ui.accept`, `ui.fileMetadata`, and opt-in
`ui.removeBeforeUpload` when the widget is emitted. `addonBefore = "https://"`
shows fixed text before the input (`ui.addonBefore`; display only), and
`defaultValue = ""` emits an explicit empty `default`. When
`credentialAuthOptions` has a single entry, the auth-type radio is auto-hidden —
the generated default is still emitted, so no form input is required.
For `credentialUrlGroup` forms, the visible auth panes live inside
`jdbcUrl.properties`; root-level auth panes are hidden merge targets for agent
credential overrides. For sources whose JDBC URL separates its parameters with
`;` rather than the `?a=&b=` query-string form (Hive, for example, connects
with `jdbc:hive2://host:port/db;k=v;k2=v2`), set
`isDelimitedBySemicolons = true` on the `credentialUrlGroup`. The generated
config then emits `ui.isDelimitedBySemicolons` on the base `jdbcUrl.ui` block
and every per-mode/per-auth condition, and the frontend's
`AdvancedJDBCUrlGroup.vue` rewrites the separators before parsing the URL. The
flag is opt-in, defaults to `false`, and is omitted (not emitted as `false`)
when unset, so existing generated output is unchanged.

A legacy hand-written JDBC credential config can usually be generated instead of
shipped verbatim. Opt-in knobs reproduce its shape: `credentialIcon` /
`credentialLogo` / `credentialHelpdeskLink` (a credential envelope that differs
from the setup form's), `credentialOmitDefaultConnectorType`,
`credentialTopLevelBeforeConfig` (legacy keys ahead of `config`), and on the
group `authMergeTargets = false`, `baseUiProtocol = false`,
`urlOmitAddonBeforeFromValue`, `branchOrder = "auth"` with
`JDBCUrlAuthOption.urlBranchGroup`, and `UrlDerivedFieldSpec` extra fields. Each
defaults to today's output. See [Reproducing a legacy credential config](docs/reference.md#reproducing-a-legacy-credential-config).

A common field can be revealed by another field's value, for example a host shown only when a network-mode select in the shared `extra` group picks a private endpoint. All default to today's output:

- `FieldSpec.conditions` (default `null`) is a listing of `Condition`. When set, the field renders as `"type": "conditional"` with `conditions` before `ui`. Unlike `ConditionalFieldSpec`, it keeps its typed base `ui`, its `default` and its line in the e2e credential model. An empty listing is refused.
- `FieldSpec.uiDisabled` (default `null`, omitted) renders `ui.disabled`, for a field shown read-only.
- `credentialRules` (default empty) is the one listing of `UIRule` per credential form. A rule whose `required` names only shared extra fields (bare or `extra.<field>`) renders into the group's `extra.anyOf` with group-relative names, and its `whenInputs` must name shared extra fields too. Every other rule is appended to `config.anyOf` after the auth-type branches: a `whenInputs` key names a top-level property or `extra.<field>`, a `required` entry a top-level property. The frontend applies both; the SDK's credential validation (`credentials/requirements.py`) reads `config.anyOf` only. Refused with `credentialUrlGroup`, for a name the form doesn't render, for a rule requiring both kinds of field, and for an `extra` rule comparing a top-level property. See [`examples/credential-extra-group/`](examples/credential-extra-group/).
- `credentialSharedExtraBefore` (default `null`: last) renders the shared `extra` group just before the named common field. Refused when no group renders or the name isn't a common field.

Only the credential config changes; `_input.py` and the e2e credential models are unchanged. `CredentialConfig` mirrors the last two as `rules` / `sharedExtraBefore`. See [Revealed fields and form-wide rules](docs/reference.md#revealed-fields-and-form-wide-rules) and [`examples/credential-reveal-field/`](examples/credential-reveal-field/).

### Manifest (`app/generated/manifest.json`)

Automation Engine DAG template. Auto-derived from the declared workflow params and the typed `pipeline` block. Heracles substitutes `{{param}}` placeholders with form values before sending to AE.

Default pipeline: `extract → publish`. Opt out of publish with
`pipeline.publish = null`. Add parseQueries, popularity, or lineage steps by
setting the corresponding `pipeline.*` field. Opt in to notifications
with `notifications = true`.

A run-level **notification node** (`notifications`) is appended when `notifications = true`. It depends on the reserved run-level `workflow_complete` tag — Automation Engine runs it once when the workflow run reaches any terminal state (success or failure) — and dispatches the `notification-app`, which fans alerts out to the tenant's enabled integrations (Teams, etc.) and decides delivery per integration (`failureOnly`: failure-only vs. all runs). By default the node is not emitted.

Every DAG node also carries its own `app_name` inside `inputs.args` — the value the
SDK stamps on that node's logs (CNCT-93; metric labels stay connector-level).
**`app_name` is framework-owned:**
set it at contract time via `name` or `DAGNode.appName`, never as a form field. A
`uiConfig` property named `app_name` (or `app-name`) is a **generation error**, because
the extract node bakes the contract `name` so failure logs stay attributable — a
tenant-typed value would render a widget that reaches nothing. See
[`docs/reference.md`](docs/reference.md) → *Per-node `app_name` in `inputs.args`*.

A `legacy_workflow_types` block is emitted when the contract declares
`legacyWorkflowTypes` — inbound-only Temporal workflow type aliases that keep the worker
answering a pre-migration type while every SDK-initiated dispatch still emits the
canonical one. The block is the contracted declaration site: the SDK's
`App.legacy_workflow_types` class attribute must declare the same pairs, and conformance
`K015` fails the app on any disagreement. Nothing is emitted when no alias is declared.
See [`docs/reference.md`](docs/reference.md) → *Legacy Workflow Type Aliases*.

### `_input.py` (`app/generated/_input.py`)

Typed Python `AppInputContract` dataclass. SDK-owned fields inherited from `ExtractionInput`; app-specific fields generated from `uiConfig.properties`. Inherited `include_filter` and `exclude_filter` fields accept APITree object selections by normalizing them to the SDK filter-map shape before validation.

Framework-populated fields (`workflow_id`, `correlation_id`, `app_name`) are declared by
the SDK's base `Input` and are never regenerated from a `uiConfig` property — redeclaring
one would shadow the base field with the author's type and fail only at workflow dispatch.

### Artifact Schemas (`app/generated/artifact_schemas.json`)

Declared shapes for the files this app hands off, keyed by the contract `FileReference`
field the runtime materialises — never by a storage path. The SDK checks the real
artifact against the declaration at the hand-off, so a column that has quietly become a
string where the consumer expects a timestamp is reported instead of flowing on.

The toolkit is transport, not owner: it fixes the logical type vocabulary
(`string`/`int`/`float`/`bool`/`timestamp`/`date`/`json`/`any`, plus the additive
`decimal`/`binary`/`time`/`array`/`struct`/`map`) and the file shape; every field is
authored by the app. Nested payloads are paths plus a container type, not a recursive
grammar: `.name` descends into a container's named member and `[]` descends into an
array's element, so an array of structs is `columns` (`array`) → `columns[]` (`struct`)
→ `columns[].name` (`string`). Every path prefix must be declared, with a type that can
hold what the path descends into — otherwise a producer that flattened the container
away would still pass on the leaf assertion alone.

Every field must carry a non-empty `description`. A declaration is read by whoever is
debugging the hand-off that just failed, and a bare `name` + `type` pair states the
assertion without stating why it holds.

**Opt-in and emitted only when declared.** An app with no `artifactSchemas` block
generates byte-identical output to before the block existed — no new file. Unlike the
workflow config and manifest, this file does not depend on `uiConfig`. Multi-entrypoint
apps declare it per entrypoint and each copy lands under
`app/generated/{entrypoint}/`. See
[`docs/reference.md`](docs/reference.md#artifact-schemas-data-hand-off-declarations).

### Verbatim files (`extraFiles`)

Files the app maintains by hand, written unchanged under `app/generated/` (or `app/generated/<entrypoint>/` for `Entrypoint.extraFiles`) from `read("path")` or a string. They replace `cp contract/<file> app/generated/` steps in `contract/post-generate.sh`. Add-only: a path that collides with a generated file, or that is not a plain relative path, is refused. See [Verbatim Files](docs/reference.md#verbatim-files-extrafiles) for the migration table.

## Modules

### `App.pkl` — Canonical Template

The single entry point for all new native app contracts. Amend this module and declare:

- App metadata: `name`, `displayName`, `connector`, `icon`
- Marketplace metadata: `shortDescription`, `longDescription`, `tags` (emitted top-level into `atlan.yaml`; Build & Publish syncs `tags` to the Global Marketplace App row after each publish, where marketplace search reads them as keywords; `atlan app register` sends all three when it creates the app); `docsUrl` (emitted top-level into `atlan.yaml`)
- Credential config: `credentialCommonFields`, `credentialAuthOptions`, `credentialConnectorType`, `credentialConnectorTypeDefault` (a `default` on the hidden `connectorType` field); extra or bare (wrapper-less) credential configmaps via `additionalCredentialConfigs`; unmodelled top-level keys via `credentialExtraTopLevel`
- Workflow config: `uiConfig` (form steps and fields using `Widgets.*` types); unmodelled top-level keys via `workflowConfigExtraTopLevel`
- Verbatim files: `extraFiles` (and `Entrypoint.extraFiles`) write hand-maintained files under `app/generated/` unchanged, replacing `cp` steps in `contract/post-generate.sh`; add-only, so a path that collides with a generated file or escapes the directory is refused
- Pipeline: typed `pipeline` block (extract → parseQueries → popularity → lineage → publish)
- Deployment: `deploy` (typed `DeployConfig?` — app-level `dapr` / `overrides` plus a named `pools` map; pool keys must match `@task(pool="…")` strings) — see `Deployment.pkl`. `dapr.objectstore` defaults to `true` and must stay on: the SDK requires the deployment object store and fails at startup without it (conformance rule K029 flags `false`)

All domain classes (`FieldSpec`, `AuthOption`, `UIConfig`, `UIRule`, `Entrypoint`, pipeline step classes, `Pool`, `DeployConfig`, `DaprComponents`, `KedaConfig`, `ResourceConfig`, `ErrorHandlingConfig`, `DependencyCondition`, `DAGNode`, etc.) are available directly in amending modules without additional imports. Deployment classes (`Pool`, `DeployConfig`, `DaprComponents`, `KedaConfig`, `KedaTemporalConfig`, `ResourceConfig`) are defined in `Deployment.pkl` and re-exported by `App.pkl`.

Widget types are re-exported via `Widgets` (itself re-exported from `App.pkl`). Amending modules use `Widgets.TextInput`, `Widgets.SqlTree`, etc.

`Connectors.pkl` must still be imported explicitly by consuming contracts.

### `Widgets.pkl` — Widget Catalog

Hand-picked set of workflow widget classes. Re-exported from `App.pkl` so consuming apps write:

```pkl
amends "@app-contract-toolkit/App.pkl"
// Widgets available as Widgets.TextInput, Widgets.SqlTree, etc.
```

See the [Widget Types](#widget-types) reference below.

### `Connectors.pkl` — Connector Registry

163 connector type constants, copied from pyatlan's `AtlanConnectorType`. CI (`scripts/test-sdk-import.py`) fails when pyatlan has a connector type or category this module lacks, or when a shared constant's value or category differs. When pyatlan adds one, add it here. `SAP_ECC` stays `warehouse` (pyatlan says `erp`) so contracts using it keep their generated e2e base class.

```pkl
import "@app-contract-toolkit/Connectors.pkl"
connector = Connectors.SNOWFLAKE  // { value = "snowflake"; category = "warehouse" }
```

### `SdkNames.pkl` — SDK Names Copied Into the Toolkit

The SDK names `App.pkl` needs to render `_input.py` without shadowing the SDK: the fields `Input` and `ExtractionInput` declare (a form field of one of these names generates no field, so the SDK's type and validators win), and the class-shaped names `_input.py` imports (a nested `ObjectField` class of one of these names is refused). In CI, `scripts/test-sdk-import.py` checks that the field sets equal the installed SDK models' fields, and that every class-shaped name a generated example's `_input.py` imports is reserved. The class-name check runs one way only: a reserved name that nothing imports any more is not flagged. When the SDK adds or renames a base-class field, update this module. If the new field is newer than some app's SDK pin, also add it to `fieldMinSdk` with the release that added it. When a generated `_input.py` skips such a field, it raises `ImportError` at import on an older SDK, instead of the base class silently dropping the form value.

The module also holds the e2e and artifact names `App.pkl` copies from the SDK. `mustacheSubstitutionFields` and `sqlMustacheSubstitutionFields` are the fields of the SDK's two substitution parents, which a generated `_e2e_substitutions.py` never redeclares; CI checks they equal the SDK models' fields. `e2eBaseAttributes` are the class attributes a generated `_e2e_base.py` may assign: `App.pkl` refuses to emit any other, CI checks each is declared on `BaseE2ETest`, and it checks every name a generated base assigns is declared on its SDK base class. `e2eConnectionCategoryDefault` is `BaseE2ETest.connection_category`'s default, which the base leaves out. `artifactFieldTypes`, `artifactFieldTypesExtended` and `artifactFormats` must equal the SDK's `ARTIFACT_FIELD_TYPES`, `ARTIFACT_FIELD_TYPES_EXTENDED` and `ARTIFACT_FORMATS`, and `tests/artifact_schemas_test.pkl` checks the `ArtifactFieldType`, `ArtifactFieldTypeExtended` and `ArtifactFormat` typealiases accept exactly these.

### Removed in 1.0.0

app-contract-toolkit 1.0.0 removes the five legacy modules (`NativeApp.pkl`, `NativeAppBundle.pkl`, `Config.pkl`, `Credential.pkl`, `Renderers.pkl`) and `App.pkl`'s `emitEntrypoints` property. On 1.0.0:

- A contract that amends or imports a legacy module fails `pkl eval` with `Cannot find module …/NativeApp.pkl` (or the module it names). Move it to `App.pkl` with the `baseline-app` skill; conformance rules K001 and K002 flag every app still on a legacy module.
- A contract that sets `emitEntrypoints` fails `pkl eval` because the property no longer exists. Delete the line. On a non-system app, or a system bundle with trigger-bearing entrypoints, the toolkit then renders the `entrypoints:` block, controlled by `packageId` and `marketplaceCard` (see "Marketplace Tiles" in `docs/reference.md`). A `type = "system"` app with no trigger-bearing entrypoint renders no block either way.

The 0.x releases still ship the legacy modules. They print a `pkl: WARN:` deprecation line when a contract evaluates `NativeApp.pkl`, `NativeAppBundle.pkl`, `Config.pkl` or `Credential.pkl`, or sets `emitEntrypoints`. `Renderers.pkl` has no output of its own, so it prints nothing.

## Pipeline Block

The `pipeline` block replaces per-flag properties (`hasPublishStep`, `extraNodes["qi"]`, etc.) with a typed 5-step sequence. Each step is nullable to opt out.

```pkl
pipeline {
  // extract: default-on. Override name/displayName for non-extract apps.
  // e.g. for model-caster: pipeline.extract.name = "apply"
  extract = new ExtractStep {
    displayName = "Discover"
    errorHandling = new ErrorHandlingConfig { startToCloseTimeoutSeconds = 14400 }
  }

  // default-off steps — set to opt in:
  parseQueries = new ParseQueriesStep {
    vendorName = "snowflake"
    sqlKey = "QUERY_TEXT"
  }
  popularity = new PopularityStep {
    tenantId = "$.extract.outputs.tenant_id"
    parsedDataPrefix = "$.extract.outputs.qi_output_prefix"
    minedDataPrefix  = "$.extract.outputs.query_history_prefix"
    connectionCachePath = "$.extract.outputs.connection_cache_path"
    outputPrefix = "$.extract.outputs.popularity_output_prefix"
  }
  lineage = new LineageStep {
    connectorName = "snowflake"
    sqlUnquotedCase = "lower"
    ignoreAllCase = false
  }

  // publish: default-on. Set null to opt out (utility apps).
  publish = new PublishStep {
    executorEnabled = "{{load-to-atlan}}"
    includeInputFields = true
    errorHandling = new ErrorHandlingConfig { startToCloseTimeoutSeconds = 14400 }
    // connectionEntity: default "{{connection}}". Set null to omit
    // connection_entity AND disable connection creation (see below).
    connectionEntity = null
    // transformedNonDataPrefix: default null (arg omitted). Set it when the
    // extract workflow emits non-data payloads (see below).
    transformedNonDataPrefix = "$.extract.outputs.transformed_nondata_prefix"
    // zeroOutConfig: default null (arg omitted, zero-out off in publish).
    // Set it on a cross-connection enricher (see below).
    zeroOutConfig = new ZeroOutSpec {
      exclude { "Process"; "ColumnProcess" }
      attrs { ["sqlCoalesceNodeStatus"] = null }
      rootAttrs { ["classifications"] = new Listing {} }
    }
  }
}
```

Dependencies between pipeline steps are **auto-wired** based on position — you do not write `dependsOn` for pipeline steps. Use `extraNodes` for custom nodes outside the typed pipeline.

Every node ships with a default `errorHandling.startToCloseTimeoutSeconds`: **1 day (86400s)** for every node, except `publish` and `lineage-publish` at **3 days (259200s)** (both write to Atlas and can be heavy on large tenants). This keeps non-trivial extract/lineage/publish work from silently inheriting Automation Engine's tight 2h workflow default. The `errorHandling` overrides shown above win over the default; set `errorHandling = null` on a node to fall back to AE's own default.

`PublishStep.connectionEntity` (also settable directly on `PublishNode`) controls the publish node's `connection_entity` arg — the full connection entity JSON used for connection creation. It defaults to the `"{{connection}}"` form placeholder. Setting it to `null` omits `connection_entity` from the generated args entirely, and because the field is **linked** to `connection_creation_enabled` (which defaults to `connectionEntity != null`), a `null` entity also disables connection creation — publish then targets an already-existing connection and creates nothing. Override `connectionCreationEnabled` explicitly on the node to disable creation even when an entity is present.

`PublishStep.transformedNonDataPrefix` (also settable directly on `PublishNode`) controls the publish node's optional `transformed_nondata_prefix` arg — the object-store prefix holding the run's transformed **non-data** payloads, alongside the asset rows publish reads from `transformed_data_prefix`. It defaults to `null`, which omits the arg entirely, so apps that do not set it generate byte-identical manifests. Set it — normally to an output reference such as `"$.extract.outputs.transformed_nondata_prefix"`, though a literal prefix or form placeholder is passed through verbatim — only when the upstream node actually emits non-data payloads. It leaves `transformed_data_prefix` and every other publish arg untouched.

### Zero-out for cross-connection enrichers

`PublishStep.zeroOutConfig` (also settable directly on `PublishNode`) controls the publish node's optional `zero_out_config` arg. It defaults to `null`, which omits the arg entirely — and an absent `zero_out_config` is exactly how zero-out stays off in publish, so apps that do not set it generate byte-identical manifests.

A **cross-connection enricher** (Coalesce, dbt, Monte Carlo) writes its own namespaced attributes onto assets another connector owns. When one of those assets falls out of the enricher's run, publish's default is a hard Atlas DELETE — which destroys a still-live asset the enricher only enriches, taking its downstream lineage and its user-curated tags and descriptions with it. A zero-out spec replaces that DELETE with an UPSERT that clears just the enricher's own attributes:

```pkl
zeroOutConfig = new ZeroOutSpec {
  // Types this app owns outright — these keep being hard-deleted.
  exclude { "Process"; "ColumnProcess" }
  // attribute -> zero value, written inside entity.attributes as-is.
  attrs {
    ["sqlCoalesceNodeStatus"] = null
    ["sqlCoalesceProjectId"] = null
  }
  // Same shape, for entity-root fields.
  rootAttrs { ["classifications"] = new Listing {} }
}
```

`attrs` is a value map, never a list of attribute names: publish writes each value as-is, so a connector's natural zero can be `null` for a scalar, an empty listing for a list-valued attribute, or `""` (publish deliberately keeps falsy-but-valid values). `rootAttrs` is the same shape for entity-root fields and renders under the publish app's wire name, `root_attrs`.

`exclude` is required. It is declared nullable only because Pkl gives every `Listing`-typed property an implicit empty default, and an empty `exclude` carries real meaning — "zero out every type", correct for an enricher whose cache only ever holds types it enriches. Write `exclude {}` to opt into that; leaving `exclude` unset fails generation rather than silently becoming it. Do not construct an empty spec to *disable* zero-out either — leave `zeroOutConfig` unset.

Attribute and type names are charset-checked (`[A-Za-z_][A-Za-z0-9_]*`), and the keys publish reserves are rejected outright rather than silently discarded: `attrs` cannot set `qualifiedName` or `isPartial` (publish assigns both after applying `attrs`), and `rootAttrs` cannot set `typeName` or `attributes`.

**Why this is a typed class rather than a raw mapping.** Inside a single publish args block, `null` is used with two opposite meanings. The connection-cache / current-state flags are nulled out by some enricher contracts to make the keys **absent** — publish defaults an absent `current_state_enabled` to `true`, and their mere presence morphs `Process` entities into rejected `PartialObject`s — which relies on the manifest's stock `JsonRenderer` stripping nulls. `zero_out_config.attrs`, by contrast, needs its nulls **preserved**: they are the zero values being written. Flipping `omitNullProperties` on the manifest output would emit the flags as `null` and break publish, so the toolkit serializes the spec through a `RenderDirective` with its own null-preserving renderer, scoped to that one value. Both behaviours then hold in the same args block. Setting `zeroOutConfig` changes nothing else — the prefixes, the connection args and the state flags are untouched.

Because a raw `ZeroOutSpec` dropped straight into an `args` mapping would render with Pkl property names and with its zero values stripped — a manifest that generates cleanly and then misbehaves in publish — generation fails with a pointer to `zeroOutConfig` instead. Apps that previously hand-wrote this JSON as a raw Pkl string plus a post-generate merge script should delete both and set the typed property. See [`examples/publish-controls/`](examples/publish-controls/).

The toolkit can append a run-level notification node when an app opts in:

```pkl
notifications = true
```

When enabled, the generated manifest includes `notifications`, a
`NotificationNode` that dispatches `NotificationWorkflow` in `notification-app`.
It depends on the reserved run-level `workflow_complete` tag, so Automation
Engine runs it once after the workflow run reaches any terminal state (success
or failure) and resolves the payload from `$.workflow.*` and `$.failure.*`
context (carrying the real status). The notification app then fans the alert out
to the tenant's enabled integrations and decides delivery per integration
(`failureOnly`: failure-only vs. all runs).

To replace the generated node, define `extraNodes["notifications"]`.

**Mapping from old API:**

| Old | New |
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

`extraNodes` is still available as an escape hatch for nodes that fall outside the canonical pipeline (e.g. custom fan-in steps).

**Reusing the extract node's form args.** `extractFormArgs` is the read-only mapping of form args the built-in `extract` node renders (`app_name`, `credential`, the SDR routing pair, `manifestTopLevelArgs` and every `includeInManifest` form field). A `DAGNode` that runs another workflow of this app with the same form spreads it into its `args` (`args { ...module.extractFormArgs }`), so its args follow the form instead of listing every `{{placeholder}}` by hand. Set the node's `appName` and `taskQueue` when it runs on the app's own worker. Nothing else in the DAG changes. See [extractFormArgs](docs/reference.md#extractformargs) and [`examples/extract-form-args/`](examples/extract-form-args/).

**AE activity nodes.** A `DAGNode` always starts a child workflow (`execute_workflow`). To call an Automation Engine activity directly, put a `FetchEntitiesNode`, a `MergeNode`, or the generic `ActivityNode` in `extraNodes`. These render `node_type: "activity"` with the activity's own `inputs`, and allow `errorHandling.heartbeatTimeoutSeconds`. Their `errorHandling` defaults to `null`, so AE's per-activity timeouts apply. See [AE Activity Nodes](docs/reference.md#ae-activity-nodes-fetchentitiesnode-mergenode-activitynode) and [`examples/ae-activities/`](examples/ae-activities/).

```pkl
extraNodes {
  ["fetch_assets"] = new FetchEntitiesNode {
    displayName = "Fetch Assets"
    sqlInputFile = "artifacts/queries/assets.sql"
    engine = "duckdb"
  }
  ["merge"] = new MergeNode {
    displayName = "Aggregate Assets"
    inputPrefixes { "$.fetch_assets.outputs.output_path" }
    sql = "SELECT * FROM input_0"
    dependsOn { "fetch_assets" }
  }
}
```

## Pools Map

The `pools` map declares named worker pools. It is **fully optional and explicit-overrides-only** — an empty map (the default) emits nothing. Declare named pools to configure per-pool KEDA, resources, or env.

The pool key must exactly match the string passed to `@task(pool="…")` in Python. Order matters: the first key in insertion order drives the synthesised top-level `deploy:` block — put the primary always-on pool first.

```pkl
deploy = new DeployConfig {
  pools {
    ["hot"] = new Pool {
      keda {
        minReplicaCount = 1        // always-on
        cooldownPeriod = 300       // lenient cooldown — don't kill warm workers between bursts
        temporal { targetQueueSize = 10 }
      }
    }
    ["cold"] = new Pool {
      keda {
        minReplicaCount = 0        // scale-to-zero
        cooldownPeriod = 30        // aggressive cooldown — reclaim resources fast
      }
    }
  }
}
```

For the single-pool case, use the key `"default"`. See `examples/pools/` for a full two-pool example.

> **Migrating from v0.16.x?** The old `deploy { keda/resources/env }` flat fields and `deployOverrides` escape hatch are removed. See `docs/reference.md` § Migration Notes → v0.17.0.

## Multi-Entrypoint Bundle

Multi-entrypoint apps set `entrypoints` at the root `app.pkl` and keep per-entrypoint contracts as separate files that each `amend App.pkl`.

All entrypoints are always routable via `?entrypoint=`, and each is a visible marketplace tile unless it sets `marketplaceCard = false` (e.g. a lineage workflow invoked downstream by a DAG node rather than directly by a user). The app-level `marketplaceCard` is the default for every entrypoint.

`packageId` is a tile's stable ID and nothing else (e.g. `"@atlan/qlik-sense"`): set it so legacy Argo workflows that reference the app by their old `app_id` continue to resolve, and existing connection references in the UI do not go blank after migration. See [Marketplace Tiles](docs/reference.md#marketplace-tiles).

The generated e2e harness derives each bundle entrypoint's identity from the contract. When it can't (for example, the entrypoint's name matches no `argoPackageNames` leaf, and setting `packageId` would re-key the card), state the values in `e2eOverrides` instead of hand-pinning them in the test module. It changes only that entrypoint's `_e2e_base.py`:

```pkl
new Entrypoint {
  name = "onprem"
  e2eOverrides {
    connectorShortName = "mongo"
    argoPackageName = "@atlan/mongo"
    argoTemplateName = "atlan-mongo"
    connectorConfigName = "atlan-connectors-mongo"
  }
}
```

A bundle root, or an entrypoint's own `contract`, refuses `e2eOverrides`; declare it on the `Entrypoint`. For a single-entrypoint app, see [E2E harness overrides](#e2e-harness-overrides).

```pkl
// app.pkl
amends "@app-contract-toolkit/App.pkl"
import "crawler.pkl" as Crawler
import "miner.pkl"   as Miner

name = "teradata"
displayName = "Teradata"
icon = "https://assets.atlan.com/assets/Teradata.svg"
hasCredentialConfig = false

entrypoints {
  new Entrypoint {
    name = "crawler"
    displayName = "Teradata Assets"
    source = "teradata"
    sourceCategory = "database"
    contract = Crawler
  }
  new Entrypoint {
    name = "miner"
    displayName = "Teradata Miner"
    source = "teradata"
    sourceCategory = "database"
    contract = Miner
  }
}
```

Output layout:

```
atlan.yaml                                   # bundle-level (entrypoints listed)
app.yaml
app/generated/
├── __init__.py                              # package marker, as in single-entrypoint mode
├── atlan-connectors-teradata.json           # hoisted from crawler, deduped
├── crawler/
│   ├── __init__.py
│   ├── teradata-crawler.json
│   ├── manifest.json
│   └── _input.py
└── miner/
    ├── __init__.py
    ├── teradata-miner.json
    ├── manifest.json
    └── _input.py
```

**Shared credentials:** Set `connectorConfigName = "atlan-connectors-teradata"` in each entrypoint contract. The bundle hoists the credential config to `app/generated/` root and deduplicates by filename. Duplicate names with different content fail generation.

**Per-entrypoint input classes:** each `{entrypoint}/_input.py` declares `<PascalCase(entrypoint)>AppInputContract` (`crawler` → `CrawlerAppInputContract`, `miner` → `MinerAppInputContract`) and keeps `AppInputContract = <that class>` as an alias, so existing imports still work. Single-entrypoint apps still get `class AppInputContract`. See [docs/reference.md](docs/reference.md#multi-entrypoint-bundle).

**Per-entrypoint e2e expectations:** each `{entrypoint}/_e2e_base.py` sets `required_dag_nodes` from the generated DAG: `"extract"` when the entrypoint runs an extract node (the built-in step, or its own `extraNodes["extract"]` with `pipeline { extract = null }`), and `"publish"` when it publishes (the built-in step or an `extraNodes["publish"]` override). See [docs/reference.md](docs/reference.md#multi-entrypoint-bundle).

See [`examples/bundle/`](examples/bundle/) for a runnable example.

**Importable input models for hyphenated entrypoints (FND-6070):** a bundle writes each entrypoint's files under its kebab-case wire name (`app/generated/policy-sync/`). A hyphen cannot appear in an `import` statement, so app code cannot import that `_input.py` with static typing. Set `emitSnakeCaseInputPackages = true` on the bundle root when the app's own code imports its generated input models. Default `false`: no generated file changes.

- For each entrypoint whose name has a hyphen and whose contract renders an `_input.py`, the bundle also writes `app/generated/<entrypoint_snake>/_input.py` (byte-identical to the kebab copy) and an empty `app/generated/<entrypoint_snake>/__init__.py`. App code imports `from app.generated.policy_sync._input import PolicySyncAppInputContract`.
- That entrypoint's kebab-case dir no longer gets an `__init__.py`: it marked a package no `import` can name, and ruff's default rules reject it (N999). Every other kebab-case file stays, including `_input.py` (conformance K004 checks it) and the manifest and configmaps the SDK serves by file name.
- A name with no hyphen, an entrypoint with no `contract` or no `_input.py`, and a UI-less system entrypoint (already snake_case) are skipped.
- The SDK's input-contract resolvers already try `app.generated.<entrypoint_snake>._input` first. An entrypoint that was served its runtime input type, because no generated module was importable, is served the generated `AppInputContract` instead. Compare `/workflows/v1/input-contract` before and after.
- This replaces a `contract/post-generate.sh` step that moves each `_input.py` into `app/<entrypoint_snake>/`.
- Refused on a single-entrypoint app (its `app/generated/_input.py` already imports) and with `emitGeneratedArtifacts = false`.

See [`examples/snake-input-packages/`](examples/snake-input-packages/).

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

### Required DAG nodes

`required_dag_nodes` (the nodes that must succeed for an e2e run to pass; the harness refuses an empty tuple) is derived as `extract` and/or `publish` when the pipeline has them. With neither, a single-node DAG requires its one node (`notifications = true` adds a node). With neither and several nodes, nothing can be derived: the base keeps `()` with a comment, and the suite fails at setup until you name the nodes, either in the suite or, preferably, in the contract:

```pkl
new Entrypoint {
  name = "asset-export"
  e2eOverrides {
    // fetch → post_fetch → notify; notify may legitimately be Skipped.
    requiredDagNodes { "post_fetch" }
  }
  contract = AssetExport
}
```

Every name must be a node of that entrypoint's generated DAG (a key of its `manifest.json` `dag`), listed once, and the listing may not be empty; otherwise eval fails. It replaces the derived value, so it can also narrow or change a crawler's `("extract", "publish")`. Refused on a contract with no `uiConfig`, which generates no manifest. The harness reads it only when `expect_lineage` is False (with lineage it requires every node), and refuses `()` only from the SDK release that ships FND-6185. See [`examples/dag-required-nodes/`](examples/dag-required-nodes/).

## E2E Harness Overrides

`app/generated/_e2e_base.py` derives the e2e harness identity from the contract. When an app enriches a connection of a source it does not declare as its `connector` (a query-history miner whose user picks any database connection), name that connection in `e2eOverrides` instead of pinning it in the test module:

```pkl
e2eOverrides {
  connectionType = "postgres"
  connectionCategory = "database"
}
```

At a single-entrypoint root only `connectorShortName`, `connectionType`, `connectionCategory` and `requiredDagNodes` apply; it changes only `_e2e_base.py`. The Argo names come from the root `argoPackageNames` and `argoTemplateName`. `connector_config_name` is emitted only for a `connectorShortName` alias on an app that generates a primary credential config; an alias on an app whose only credential configs are `additionalCredentialConfigs` is refused. Bundles declare `e2eOverrides` per `Entrypoint` (see above).

A single-entrypoint base names no `required_dag_nodes` unless `e2eOverrides.requiredDagNodes` is set, so the harness default `("extract", "publish")` applies. Set it when the DAG lacks `extract` or `publish`; every name must be a node of the generated DAG. It is refused on a contract with no `uiConfig` (no manifest, so nothing to check it against).

## Widget Types

Used inside `uiConfig.tasks` — reference them as `Widgets.*`:

### Text & Input

| Class | Widget | Python Type |
|---|---|---|
| `Widgets.TextInput` | `input` | `str` |
| `Widgets.TextBoxInput` | `TextInput` | `str` |
| `Widgets.PasswordInput` | `password` | `str` |
| `Widgets.NumericInput` | `inputNumber` | `int` |
| `Widgets.DateInput` | `date` | `int` (epoch seconds) |
| `Widgets.InputRepeater` | `inputRepeater` | `list[str]` |
| `Widgets.Repeater` | `Repeater` | `list[dict]` |

`TextInput` and `TextBoxInput` support an optional `validation` block for opt-in
JSON or regex validation (`new { type = "json"; formatOnBlur = true }` or
`new { type = "regex"; pattern = "^[a-z0-9_]+$" }`). It renders into `ui.validation`
and is UI-only — separate from `validationRules`. See `docs/reference.md` and the
[`full`](examples/full/) example.

`DateInput.default` (optional `Int`) adds a top-level `"default": <n>` next to
`ui`, the shape some legacy workflow configmaps carry on each date property. It
also becomes the default of the generated `_input.py` and `_e2e_substitutions.py`
`int` fields (`0` when unset). Unset, no key is emitted. `ui.default`, the date
the picker opens on, still comes from `defaultDay`. See
[DateInput](docs/reference.md#dateinput-top-level-default) and
[`examples/date-default/`](examples/date-default/).

### Selection

| Class | Widget | Python Type |
|---|---|---|
| `Widgets.Radio` | `radio` | `str` |
| `Widgets.DropDown` | `select` | `str` or `list[str]` |
| `Widgets.TagsInput` | `select` (mode=tags) | `list[str]` |
| `Widgets.BooleanInput` | `boolean` | `bool` |
| `Widgets.Switcher` | `switcher` | `bool` |

A `DropDown` with `multiSelect = true` is `list[str]` in both `_input.py` and
`_e2e_substitutions.py`. Declare its pre-selection structurally with
`defaultSelection { "S3Bucket"; "S3Object" }` — the widget needs `default` as a
JSON-stringified array, and the toolkit generates that string, so assigning
`default` by hand on a multi-select is rejected. See `docs/reference.md` and the
[`full`](examples/full/) example.

`TagsInput` takes optional `placeholderText`, `tokenSeparators`, `enabled`, `byocDisabled`,
`allowClear`, `maxTagCount` and `maxTagTextLength`; each renders into `ui` only
when set. `tokenSeparators { ", "; "," }` splits a pasted comma list into tags
(the frontend does not trim the parts). See `docs/reference.md` for each
setting and for what is not supported yet.

The user and group pickers (`MultipleUsers`, `SingleUser`, `MultipleGroups`,
`SingleGroup`), `APITokenSelector`, `KeygenInput`, `ApiTreeSelect`, `SqlTree`
and `DsnTreeMap` take an optional `placeholderText`, rendered as
`ui.placeholder`. Unset emits no key, so output is unchanged and the frontend
shows its own default (for example "Users"). Use it to keep a legacy form's
placeholders when migrating it. See `docs/reference.md`.

### Connection & Credential

| Class | Widget | Python Type |
|---|---|---|
| `Widgets.ConnectionCreator` | `connection` | `Connection \| None` |
| `Widgets.ConnectionSelector` | `connectionSelector` | `str`; `Annotated[list[str], MaxItems(1000)]` with `multiSelect` |
| `Widgets.ConnectionRefInput` | `connectionSelector` | `ConnectionRef \| None` |
| `Widgets.ConnectionTreeSelector` | `ConnectionTreeSelector` | `str` |
| `Widgets.CredentialInput` | `credential` | `str` |
| `Widgets.APITokenSelector` | `apiTokenSelect` | `str` |

A multi-select `ConnectionSelector` (`multiSelect = true`, `ui.mode =
"multiple"`) submits a list of connection qualified names, so its `_input.py`
field is a bounded `list[str]` defaulting to `[]`. Earlier versions typed it
`str`, which rejected every multi-select value. An app that subclasses the
generated `AppInputContract` and coerces this field back to a string (a
`field_validator` or `model_validator` that joins or JSON-dumps the list) must
drop that coercion or redeclare the field itself; otherwise its input fails
validation with "Input should be a valid list". See `docs/reference.md`.

`ConnectionTreeSelector` picks existing connections from a tree with one parent
node per connector. It takes optional `connectorNames` (which connectors the
tree shows), `restrictToSingleConnector` (once a connection is checked, other
connectors' connections become uncheckable) and `placeholderText`; each renders
into `ui` only when set. The value is a JSON-encoded array of qualified names,
typed `str` in `_input.py`. See `docs/reference.md` and the
[`connection-tree`](examples/connection-tree/) example.

### Trees & Filters

| Class | Widget | Python Type |
|---|---|---|
| `Widgets.SqlTree` | `sqltree` | `dict[str, str]` |
| `Widgets.APITree` | `apitree` | `dict[str, Any]`; `TreeSelection` with `treeSelection = true` |
| `Widgets.ApiTreeSelect` | `apiTreeSelect` | `dict[str, Any]` |
| `Widgets.DsnTreeMap` | `dsnTreeMap` | `dict[str, Any]` |
| `Widgets.GlossarySelector` | `GlossarySelector` | `str` |

`dict[str, Any]` fails the SDK's payload-safety check at import (`AAF-CTR-002`). For a tree selection, set `treeSelection = true` on `APITree` or an apitree `ConditionalInput`: the field is generated as the SDK's payload-safe `TreeSelection`, which keeps the widget's nested-dict value (`{"SAP": {"MM": {}}}`) unchanged in the app and on the wire. Only the Python type changes; the workflow config and manifest do not. Requires the first SDK release after 3.43.0 (which adds `TreeSelection`), so raise the app's SDK floor in the same change. On an extraction app's `include-filter` / `exclude-filter`, the flag makes the generated class extend the SDK's `TreeSelectionExtractionInput`, whose filters are `TreeSelection | str` (see the reference).

For a filter whose value can be a list of IDs or a map keyed by them (a tree picker in direct mode, a typed JSON list or object in agent mode), set `listOrMap = true` instead. The field is generated as `Annotated[list[str], MaxItems(1000)] | Annotated[dict[str, Annotated[list[str], MaxItems(1000)] | TreeSelection], MaxItems(1000)]`, which is payload-safe with no `allow_unbounded_fields` opt-out, and gets a `_coerce_list_or_map` validator that decodes a JSON list or object string. The posted value reaches the app unchanged, and a list is never turned into a map. Same SDK floor as `treeSelection`. See [List-or-map selections](docs/reference.md#list-or-map-selections-listormap) and [`examples/list-or-map/`](examples/list-or-map/).

For an object-valued `ConditionalInput` whose widget stores a flat string map — such as a `div` base that a condition swaps to `dsnTreeMap` (DSN name → connection qualified name) — set `stringMap = true`: the field is generated as `Annotated[dict[str, str], MaxItems(1000)]`, which passes the payload-safety check. Its own `mode="before"` validator decodes a JSON-object string and turns a blank or any non-object string (e.g. `"false"`) into `{}`; non-string map values are refused. Only the Python type changes; the workflow config and manifest do not. See [String-map conditionals](docs/reference.md#string-map-conditionals-stringmap).

### Complex & Utility

| Class | Widget | Python Type |
|---|---|---|
| `Widgets.NestedInput` | `nested` | `dict[str, Any]` |
| `Widgets.InfoBanner` | `infoBanner` | omitted |
| `Widgets.ConditionalInput` | configurable | `str` or `dict`; `dict[str, str]` with `stringMap = true` |
| `Widgets.AgentSelector` | `agent` | `dict[str, Any]` |
| `Widgets.CloudProvider` | `CloudProvider` | `str` |
| `Widgets.CustomWidget` | `<widgetName>` | `str` |
| `Widgets.Sage` / `Widgets.SageV2` | `sage`/`sageV2` | `str` |
| `Widgets.AssetSelection` | `AssetSelection` | omitted |
| `Widgets.CriteriaBuilder` | `CriteriaBuilder` | omitted |

`AssetSelection` and `CriteriaBuilder` are composers: one widget that draws
several other inputs. `AssetSelection` renders a `type: "conditional"` property
with one condition per `AssetSelectionCase` (`property`, `value`, `inputs`), each
carrying its own nested `properties`, plus optional `fieldMappings`.
`CriteriaBuilder` renders a `type: "object"` property with nested `inputs` and
typed `criteria` (`CriteriaGroup` / `CriteriaOption`). A composer holds no value:
each nested key must also be a top-level input of the form (usually
`hide = true`), which owns the value, its manifest arg and its `_input.py`
field, so the composer itself is never a manifest arg or `_input.py` field.
Generation fails when a nested key has no top-level input, when a case's
`property` is not an input, when a `fieldMappings` value names no nested key,
or when a criteria option and the builder's `inputs` disagree. Nested inputs
usually turn off `emitUiLabel` / `emitUiHidden` / `emitUiHelp`; `SqlTree` takes
`keepSelectionOnExtraChange` and `CustomWidget` takes `defaultValue`. A section header is a `CustomWidget { widgetName = "header";
required = null; includeInManifest = false; includeInInput = false }`. See
[Composer widgets](docs/reference.md#composer-widgets-assetselection-and-criteriabuilder)
and the [`asset-selection`](examples/asset-selection/) example.

`SageV2.warmup` (default `false`) declares that the app's handler overrides
`Handler.warmup`, so the setup UI runs the warmup flow (poll `/warmup`, then
`/check` with `tiers=["warmup"]`). `true` adds `"warmup": true` to the
widget's `ui` block; the default leaves generated output unchanged. Keep it in
step with the handler. See
[docs/reference.md](docs/reference.md#sagev2-warmup).

`SageV2.cred` (unset by default, output unchanged) renders `ui.credential`,
the form property Heracles reads the credential GUID from during first-time
setup. Every `APITree` and `ApiTreeSelect` renders the string default `"{}"`
instead of the object `{}`: the frontend seeds an empty value with
`default.toString()`, which turned the object into `"[object Object]"`. This
changes one line in every workflow config that has a tree; `_input.py` and the
manifest do not change. See
[docs/reference.md](docs/reference.md#sagev2cred-and-the-apitree-default)
and [`examples/legacy-widget-keys/`](examples/legacy-widget-keys/).

`ConditionalInput` with `baseWidgetType = "apitree"` takes the apitree props
`metadataTemplateKey`, `metadataTransformerTemplateKey`, `flatten`, `strict`,
and `multiSelect`, so the base `ui` keeps `metadataTemplateKey` and the
direct-mode tree picker loads. `metadataTemplateKey` is a routing key (e.g.
`"folders"`) that the app's metadata handler switches on, not a template body. Use it for an apitree that becomes a text input in agent
mode. See [`docs/reference.md`](docs/reference.md#example-apitree-with-agent-mode-fallback).

Any `UIElement` takes `conditions`, the same `Condition` list
`FieldSpec.conditions` (credential forms) and `ConditionalInput` use: the
property then renders as `"type": "conditional"` with its conditions, and the
widget keeps its base keys, `ui.flag`, manifest arg and `_input.py` type.
`hideWhen { new Condition { property = "x"; value = "y" } }` is the shorthand
for conditions that only hide the field. See
[Conditions on any widget](docs/reference.md#conditions-on-any-widget--conditions-and-hidewhen)
and the [`hide-when`](examples/hide-when/) example.

## Field Lifecycle — Deprecating and Sunsetting Fields

Every `UIElement` carries `lifecycle` and `lifecycleMessage` properties that
support backwards-compatible field retirement:

| Property | Type | Default | Description |
|---|---|---|---|
| `lifecycle` | `"active"\|"deprecated"\|"sunset"` | `"active"` | Lifecycle state of this field. |
| `lifecycleMessage` | `String?` | `null` | Optional human-readable note. Ignored when `lifecycle = "active"`. |

**Lifecycle states and their generated Python:**

| State | Python output | Meaning |
|---|---|---|
| `active` | `field: T = <default>` | In active use. |
| `deprecated` | `field: T = Field(default=..., deprecated=True)` | Accepted but consumers should migrate away. Pydantic v2 emits a `DeprecationWarning` when set. |
| `sunset` | `field: T = Field(default=..., deprecated=True, json_schema_extra={"x-lifecycle": "sunset"})` | Retained only for backwards-compatibility; no longer consumed by the app. |

**Backwards-compatibility rules (enforced by the `B005`/`B006` conformance gate):**

- A field's lifecycle may only _advance_ (`active → deprecated → sunset`).
- A field is **never removed** and its **type never changes** — these are breaking
  contract changes.
- To "rename" a field: deprecate/sunset the old field and add a new field with the
  new name and a default value.

```pkl
// Mark a field as deprecated — still accepted, consumers should migrate
["legacy_timeout"] = new NumericInput {
  title = "Legacy timeout"
  default = 60
  lifecycle = "deprecated"
  lifecycleMessage = "Use the standard pipeline timeout instead."
}

// Mark a field as sunset — retained for serialization compatibility only
["old_batch_mode"] = new BooleanInput {
  title = "Old batch mode"
  default = false
  lifecycle = "sunset"
}
```

After changing field lifecycle in `app.pkl`, run
`uvx atlan-application-sdk-conformance==<version> gen-contract-ledger` in the app
repo and commit the updated `contract_schema.lock.json` in the same PR. Use the
version-pinned `uvx` form, not a bare `uv run`: CI checks the ledger with an
unpinned `uvx` install (always the latest release) while `uv run` resolves the
app's *locked* conformance dev dependency, and the generator's output depends on
its own version — so regenerating with an older locked version can rewrite the
ledger byte-identically and leave a B006 finding standing with no diff to commit
(FND-607). Any B005/B006 finding names the exact command to run.

## App Repo Structure

```
your-app/
├── atlan.yaml                          # Generated — DO NOT EDIT MANUALLY
├── app.yaml                            # Generated — DO NOT EDIT MANUALLY
├── .gitignore                          # Must ignore app/generated/frontend/static
├── contract/
│   ├── app.pkl                          # Single source of truth
│   ├── PklProject                       # Package dependency declaration
│   └── PklProject.deps.json             # Resolved package lock
├── app/
│   ├── generated/                       # ATLAN_CONTRACT_GENERATED_DIR
│   │   ├── __init__.py
│   │   ├── _input.py
│   │   ├── {name}.json
│   │   ├── atlan-connectors-{name}.json
│   │   ├── manifest.json
│   │   └── frontend/static/             # App playground dist; ignored, not committed
│   └── ...
└── main.py
```

## SDK Integration

The SDK v3 handler serves files from `ATLAN_CONTRACT_GENERATED_DIR` (default: `app/generated`):

- `GET /workflows/v1/configmap/{id}` → reads `{id}.json`
- `GET /manifest` → reads `manifest.json`
- `GET /workflows/v1/configmaps` → lists available configmap IDs

### Recommended poe task

```toml
[project.optional-dependencies]
dev = [
    "poethepoet>=0.34.0",
]

[tool.poe.tasks]
generate.shell = "pkl project resolve contract && pkl eval --project-dir contract -m . contract/app.pkl"
generate-contract.ref = "generate"
```

The SDK certify gate runs `uv sync --all-extras --frozen`, then `uv run poe
generate`, then checks the regenerated output for drift. So:

- Name the task `generate`. Certify calls `poe generate`; `generate-contract` is
  an optional alias.
- Put `poethepoet` in an extra under `[project.optional-dependencies]`, not in a
  `[dependency-groups]` group. `uv sync --all-extras` always installs every
  extra. Of the dependency groups it installs only uv's default groups (just
  `dev`, unless `[tool.uv] default-groups` changes that), so poe in any other
  group is missing in CI and the drift check can't run. An extra doesn't depend
  on that setting. Run `uv lock`
  after adding it.
- Commit everything `poe generate` writes, and check `git status --short` is
  empty afterwards. The drift check may not cover every output (for example the
  root `atlan.yaml` and `app.yaml`), so a stale file it doesn't check can still
  ship.

Avoid the older per-app variant that evals into a subfolder and copies `*.json`
up: outputs it doesn't copy (`_input.py`, `atlan.yaml`, nested entrypoint dirs)
go stale without a diff.

**Generated Python is already ruff-clean.** Every `app/generated/*.py` file is
written the way `ruff check --fix` and `ruff format` leave it under ruff's
default settings (88 columns, default import sorting, `application_sdk` as a
third-party package). So an app's pre-commit ruff hooks change nothing in them,
and `poe generate` output matches what is committed. Don't add a formatting
step to `generate`, and don't exclude `app/generated/` from ruff. If ruff does
change a generated file, that is a toolkit bug: report it with the file and the
diff. One limit: an app whose ruff config differs from the defaults
(`line-length`, isort `known-first-party` / `known-third-party`, quote style)
can still see ruff rewrite these files.

### App playground

For local UI validation in consuming app repos:

```bash
git check-ignore app/generated/frontend/static
npx @atlanhq/app-playground@3.1.0 install-to app/generated/frontend/static
atlan app run -p .
```

`atlan app run -p .` serves the app and playground UI on port `8000`. Run after contract generation.

## PKL Reserved Keywords in Dynamic Objects

When using `Dynamic` objects (e.g., inside `AgentSelector.agentConfigEntries`), some JSON keys collide with PKL reserved keywords:

| Keyword | Workaround |
|---|---|
| `hidden` | Backtick escaping: `` `hidden` = true `` |
| `default` | Use `Mapping`: `["default"] = ""` — backtick escaping does **not** work for `default` in Dynamic |

## Testing Changes

After modifying any PKL module, regenerate all examples and verify no breakage:

```bash
./scripts/regenerate-all.sh            # regenerates every example under examples/
pkl test tests/*.pkl                   # Pkl behavior tests
python scripts/test-sdk-import.py      # imports every generated _input.py against SDK deps
uv run python scripts/check-ruff-stable.py  # ruff (default settings) changes no generated .py
```

`regenerate-all.sh` does not run ruff: the committed examples are exactly what
the toolkit writes. `src/PyFormat.pkl` lays the Python out; when
`check-ruff-stable.py` reports a diff, fix the renderer or `PyFormat.pkl`,
never the output.

Every PR that touches `src/` must pass generation for all examples.

## Documentation

Docs live in two places — both must be updated together when changing PKL modules:

| File | Content |
|---|---|
| `README.md` | Quick start, overview, widget summary tables |
| `docs/reference.md` | Detailed reference (classes, properties, examples) |

## Releasing

Releases are **automatic** — no manual trigger required.

1. Merge any PR that touches `contract-toolkit/` files. The Release Contract Toolkit workflow fires automatically, computes the next semver from unreleased conventional commits with `.github/scripts/release_train.py`, bumps `src/PklProject`, prepends `CHANGELOG.md`, and opens (or updates) a `bump-version-contract-toolkit` PR.
2. Review and merge the release PR.
3. The Publish Contract Toolkit workflow fires on merge: publishes the package and tags `contract-toolkit-v<version>`.

## Requirements

- [PKL](https://pkl-lang.org/) at the **pinned** version declared in
  `application_sdk/pkl_version.py` — a floor is not enough. pkl is a language, so a
  contract that renders under one release can be rejected outright by another
  (backslash line-continuations inside a multi-line string are valid from 0.28 on and
  an `Invalid character escape sequence` before it), which means a clean local render
  on some other version is not evidence CI will agree (FND-1864). Get the exact build
  the CI workflows use with `python -m application_sdk.dev.pkl path`, check the one on
  your `PATH` with `python -m application_sdk.dev.pkl check`, or `brew install pkl` for
  exploration only.
- Python 3 for SDK import validation
- `uv` (the SDK's locked ruff) for `scripts/check-ruff-stable.py`
- Application SDK import dependencies for `python scripts/test-sdk-import.py`
- Atlan CLI for consuming app workflows (`atlan app contract validate`, `atlan app contract generate`, `atlan app run -p .`)
- Node.js with `npm` / `npx` only when installing the app playground
