---
kind: responsibility
name: contract-toolkit-area
description: >
  Maintains the current K-series violation-set and drives remediation of
  contract-toolkit findings.  K001 (contract built on a legacy module --
  NativeApp, NativeAppBundle, Config, Credential or Renderers -- by amends,
  extends, or an imported module used as (X) { ... } / new X { ... }) and K002
  (an import of any of the five legacy modules) are guided migration fixes;
  toolkit 1.0.0 removed those modules, so on 1.0.0 or later each shape fails
  pkl eval with a cannot-find-module error.  K035 (the toolkit dependency
  resolves below the 1.0.0 floor) is a migration rule (autofixable = false):
  the bump needs the App.pkl move first, so the lane hands a brief to a human.
  K003 (stale Pkl lock), K004 (missing generated output), and K005 (stripped
  provenance banner) are generated-artifact freshness findings fixed by
  re-resolving / regenerating — all verified by the pkl-eval gate.  K006
  (a manifest.json JSONPath reference the Python Output contract does not
  declare) is fixed on the Python side — declare the field or mix in the SDK
  contract base that supplies it — and verified by the test-suite gate, not
  pkl-eval.  K007 (toolkit version below the latest published), K008 (toolkit
  sourced from a non-canonical base URI), K009 (unresolved scaffold placeholder
  in a generated artifact), and K010 (missing generated E2E scaffolding) are
  toolkit-hygiene findings fixed by re-pointing/bumping the PklProject dependency
  and regenerating — all verified by the pkl-eval gate.  K013 (a DAG node running a
  toolkit-owned workflow but still attributed to automation-engine) is fixed in
  contract/app.pkl -- by switching to the built-in node class or setting appName
  explicitly -- and verified by the pkl-eval gate.  K014 (atlan.yaml declares no
  release_model, so the app inherits the publish-on-merge default) is fixed either
  in the contract or in a hand-owned atlan.yaml, decided by whether the contract
  actually emits that file.  K015 (the manifest's legacy_workflow_types block and the
  SDK App's legacy_workflow_types declaration disagree) is fixed on whichever side is
  wrong -- in contract/app.pkl plus a regenerate, or in the App class attribute.
  K016 (a public hand-off with no artifact schema) and K017 (a declared artifact
  schema its own writer contradicts) are the artifact-schema pair: K016 is fixed by
  declaring the shape in contract/app.pkl and regenerating -- except on a field
  carrying the SDK's AssetArtifact marker, which is already declared by the Asset
  model and is a no-action case; K017 is fixed on
  whichever side is wrong -- the declaration or the writer.
  K018 (the extract node sends a flat arg the entrypoint's Input contract cannot
  receive), K019 (a uiConfig form key with no matching {{...}} placeholder),
  K020 (the extract node still nests args under a legacy metadata envelope) and
  K021 (an include_*/exclude_* field typed as a strict dict that rejects the AE's
  flat JSON string) are the inbound-config set, all remediable.  K018 is fixed on
  the Python side by declaring the field or mixing in ExtractionInput -- never by
  folding flat keys back into a metadata dict -- and verified by the test-suite
  gate.  K019 is fixed by wiring the form key into contract/app.pkl and
  regenerating.  K020 is fixed by removing a flatManifestArgs = false override, or
  simply regenerating a stale manifest; the edit is small but it flips the wire
  shape for live published workflows, so it always routes to residue as well.
  K021 is a Python edit -- union the field with str, mix in ExtractionInput
  without redeclaring a strict dict, or add a mode="before" validator -- verified
  by the test-suite gate.
  K027 (two entrypoints bind different Input/Output contract classes under one
  bare class name, so the contract ledger conflates them) is a mechanical Python
  rename -- regenerate with a toolkit that names bundle classes per entrypoint and
  import or subclass the unique name -- followed by a ledger regenerate, verified by
  the test-suite gate.
  K029 (deploy.dapr.objectstore is false, so the chart drops the object store the
  SDK requires) is fixed in contract/app.pkl by setting objectstore = true in the
  dapr block and regenerating, verified by the pkl-eval gate.
  K030 (deploy.dapr.secretstore is false on an app that resolves credentials, so
  every credential lookup fails) is fixed in contract/app.pkl by removing the
  explicit false or setting secretstore = true and regenerating, verified by the
  pkl-eval gate.
  K031 (ATLAN_TASK_QUEUE is pinned in the deploy env, so the on-demand worker polls
  the base queue and retries hang) is a migration rule (autofixable = false): the
  lane applies nothing and hands a brief to a human, who deletes the line from the
  contract (or from atlan.yaml when the app has no contract) and regenerates when
  the pin equals the derived queue, and migrates the queue first when it is a
  legacy name.
  K032 (an @task(pool=) names no dedicated worker pool, so its activities go to
  a queue nothing polls) and K033 (a dedicated pool no @task(pool=) routes to)
  are migration rules (autofixable = false): the right name, or whether the pool
  should exist, is the app owner's call, so the lane hands a brief to a human.
  K034 (the main worker overrides the platform's keda or vpa defaults) is a
  migration rule (autofixable = false): whether an override is deliberate is
  the app owner's call, so the lane hands a brief to a human.
  K036 (the generate poe task is not the standard one) is a pyproject.toml edit
  verified by the test-suite gate, like K012.  K037 (emitAtlanYaml, emitAppYaml
  or emitGeneratedArtifacts set to false, or check-freshness: false on the
  freshness workflow) is a migration rule (autofixable = false): what the
  hand-written file holds has to move into the contract first, so the lane hands
  a brief to a human.
  K001, K002, K003, K009, K011, K012, K015, K032, K035, K036 and K037 are
  BLOCK-tier (they fail the gate in default mode); the rest of the K-series is WARN.
---

### Maintains

The current set of unsuppressed K-series (contract-toolkit conformance)
findings in the working tree, classified by disposition and remediability.

#### violations-contract-toolkit

The fingerprint-set of all unsuppressed FAILING/WARNING K-series results in the
current working tree, as reported by `suite.runner --series K`.

All K-series rules are WARN-tier **except K001, K002, K003, K009, K011, K012, K015, K032, K035, K036, and K037 (BLOCK)**.
So in **default** mode this facet is empty *unless* a K001 (contract built on a
legacy module), K002 (legacy import), K003 (pin/lock drift),
K009 (unresolved scaffold placeholder), K011 (missing `app_id`), K012
(missing `generate` poe task), K015 (legacy-alias contract/code drift), or K032
(`@task(pool=)` naming an undeployed pool), K035 (toolkit below the 1.0.0
floor), K036 (non-standard `generate` task), or K037 (generation opt-out)
finding is present — those are FAILING results
that fail the gate and must be remediated in default mode.  In **strict** mode
the fingerprint-set also includes the unsuppressed WARNING results
(K004/K005/K007/K008/K010/K014/K016/K017/K018/K019/K020/K021/K029/K030/K031/K033/K034), which is where the rest
of K-series remediation runs.

The active scope decides which rules can appear: K001–K021, K027 and K029–K037 are all `scope=APP`,
so they surface only on consumer app repos.  The runner auto-detects scope, so
the SDK repo sees 0 findings.

This facet's fingerprint moves when any K-series finding is resolved (fixed or
suppressed with justification) or when new ones appear.  An unchanged
fingerprint-set across loop iterations is the oscillation signal.

Postcondition (deterministic validator — never render-attested):

> `atlan-application-sdk-conformance detect --repo . --series K` exits 0
> (zero unsuppressed FAILING results).  In strict mode, additionally: the
> `atlan/summary.warning` count for K-series in the SARIF output is 0 (every
> K-series WARNING was cleared by a real fix or a justified suppression).

### Requires

- `scope` — repository root path (provided by the top-level responsibility at
  expansion time).
- `mode` — `"default"` or `"strict"` (propagated from the top-level entry).
- `rule_ids` — optional list of exact rule IDs (propagated from the
  top-level entry). Forwarded verbatim into every runner invocation this
  area makes — the loop's detect calls and the suggest-only
  `detect-violations` calls alike — so a `--rule`-scoped run stays scoped
  here rather than silently widening to the whole series at this hop.

### Continuity

Input-driven: re-render this node when any `contract/**/*.pkl` file, the Pkl lock
(`contract/PklProject`, `contract/PklProject.deps.json`), or a generated artifact
(`atlan.yaml`, `app.yaml`, `app/generated/**`) under `scope` changes.  In the
Claude Code skill path the skill caller re-invokes on demand.

### Execution

```prose
call detect-fix-recheck
  scope: scope
  series: "K"
  rule_ids: rule_ids
  mode: mode
  max_attempts: 5
```

### Fix Prescription

_Read by `remediate-finding` when `finding.area == "contract-toolkit"`._

All K-series rules are **WARN-tier except K001, K002, K003, K009, K011, K012, K015, K032, K035, K036, and K037 (BLOCK)** —
the WARN rules surface only under `--strict` mode, while K001/K002 (legacy
contract module or import), K003 (pin/lock drift),
K009 (unresolved scaffold placeholder), K011 (missing `app_id`), K012
(missing `generate` poe task), K015 (legacy-alias contract/code drift), and K032
(`@task(pool=)` naming an undeployed pool), K035 (toolkit below the 1.0.0
floor), K036 (non-standard `generate` task), and K037 (generation opt-out) are FAILING results that must be remediated even
in default mode.
Before proposing any edit, read the actual lines around `finding.line` in
`finding.file`.  **Never hand-edit `atlan.yaml`, `app/generated/`, or any other
generated artifact directly** — those are outputs of `pkl eval`, and K004/K005
catch the staleness that hand-editing causes.  The *only* sanctioned way to
change a generated artifact is to regenerate it from the contract.  After every
edit to `contract/**/*.pkl`, `contract/PklProject`, or the Pkl lock (K001–K005,
K007–K011, K013, K016, K017, K029, K030, K035, K037), the `pkl-eval` gate runs `pkl eval` to verify the contract compiled
and regenerated cleanly.  **K006, K012 and K036 are the exceptions**: K006's fix is a
plain Python edit and K012's and K036's are `pyproject.toml` edits (all see below), none
involving `.pkl` or generated artifacts, so all are verified by the standard
test-suite gate instead of `pkl-eval`.  **K014 and K015 are either**, decided per
finding: K014's contract route regenerates and is verified by `pkl-eval`, while its
hand-owned-atlan.yaml route touches no `.pkl` and is verified by the test-suite gate.
K015 is the same shape — the contract-side fix edits `contract/**/*.pkl` and
regenerates (`pkl-eval`), the code-side fix edits the `App` class attribute only
(test-suite gate).  Its declared `orthogonal_gate` is `tests`, so use `pkl-eval`
additionally whenever the applied fix touched a `.pkl` or a generated artifact.
**K017 is either too**: its declared `orthogonal_gate` is `pkl-eval` because the
contract edit is the usual fix, but the writer-side fix is plain Python — use the
test-suite gate additionally whenever the applied fix touched only `.py`.
**K018, K021, and K027 are Python edits**, verified by the test-suite gate.

The freshness rules (K003/K004/K005) are remediated by running a pkl command
(`pkl project resolve` and/or `pkl eval -m . contract/app.pkl`), so they are
**remediable only when the `pkl` toolchain is available** in the environment.
When `pkl` is not installed, the fix cannot be applied or gate-verified — route
the finding to **residue** with a note to regenerate locally (or let the
self-hosted Renovate runner's `postUpgradeTasks` / CI freshness gate handle it),
rather than hand-editing the artifact.

---

**K001 ContractAmendsLegacyModule** — the contract file is built on a legacy
module (`NativeApp.pkl`, `NativeAppBundle.pkl`, `Config.pkl`, `Credential.pkl` or
`Renderers.pkl`) instead of `App.pkl`.  These modules no longer exist in toolkit
>=1.0.0: on 1.0.0 or later the contract fails `pkl eval` with a
cannot-find-module error, and a repo still on 0.x is below the K035 floor.  The
only fix is to move the contract to `App.pkl`; a suppression does not make a
1.0.0 contract evaluate.  The finding's message names the shape:

- `amends "…/<legacy>.pkl"` — any spelling, including the
  `package://…/app-contract-toolkit@<v>#/<legacy>.pkl` URI form;
- `extends "…/<legacy>.pkl"`;
- `(X) { … }` or `new X { … }` where `X` is bound by
  `import "…/NativeApp.pkl" as X` (or by a bare import, which binds the module
  name) — an entrypoint contract built inline on the legacy base.  Its import
  line is a separate K002 finding.

The finding may sit in any directory whose `PklProject` depends on the toolkit,
not only `contract/` (for example reference contracts under `docs/`).  Those
contracts are migrated the same way; evaluate them with their own `PklProject`.
`classification = "judgment"` (structural migration; no two contracts are
identical).  After applying the edit, the `pkl-eval` gate determines whether the
migration compiled.

*Procedure:*

1. **Change the amends line** to `amends "@app-contract-toolkit/App.pkl"` (for a
   package-dependency contract) or `amends "../../src/App.pkl"` (for the
   toolkit's own examples/tests).

2. **Fix the workflowType** — NativeApp.pkl used a `workflowType`
   (PascalCase) + optional `workflowTypeOverride` pair with automatic
   kebab-casing.  App.pkl accepts the verbatim string.  Take the string that the
   legacy contract would have emitted (apply PascalCase→kebab-case manually if
   needed), and set it as App.pkl's `workflowType`.  Omit `workflowType`
   entirely when it equals the `name` field (App.pkl defaults to kebab-casing
   `name`).  Drop `workflowTypeOverride` — it does not exist in App.pkl.

3. **Fix the connector field** — `NativeApp.pkl` required `connector` (it typed
   it as `Connectors.Type`).  `App.pkl` makes `connector` nullable; utility apps
   that have no connector type should set `connector = null` or omit the field.

4. **Remove NativeAppBundle wiring** (K001 on `NativeAppBundle.pkl`) — the
   bundle entrypoints should be collapsed into App.pkl's typed `entrypoints`
   block.  Each per-entrypoint contract file (`amends "@app-contract-toolkit/
   NativeApp.pkl"`) must also be migrated (K001 will fire for each file separately).
   An entrypoint built inline as `(NativeApp) { … }` / `new NativeApp { … }`
   becomes one entry in that `entrypoints` block; once none remain, remove the
   `import "…/NativeApp.pkl"` line (its K002 finding clears with it).

4a. **Credential base** (K001 on `Credential.pkl`) — a standalone credential
   contract has no App.pkl base of its own.  Fold it into the app's
   `contract/app.pkl` through `additionalCredentialConfigs`, then delete the
   standalone file.  `Config.pkl` / `Renderers.pkl` bases (`amends` or
   `extends`) migrate to `App.pkl`, with `Config.*` widgets replaced by the
   `Widgets.*` types App.pkl re-exports.

5. **Stage the `contract/*.pkl` edits** — do NOT run `pkl eval` manually; the
   `pkl-eval` gate does it and captures the result.

If `NativeAppBundle.pkl` is involved and the migration requires restructuring
multiple entrypoint files, `classification = "judgment"` and every migrated file
is individually residue-listed for human review.

---

**K002 LegacyContractApi** — the contract file imports a toolkit module that
no longer exists in toolkit >=1.0.0; on 1.0.0 or later the import fails
`pkl eval` with a cannot-find-module error.  `classification = "judgment"`
(each import requires understanding what the contract uses from it).

K002 no longer reports the NativeApp-only properties (`flatManifestArgs`,
`manifestMetadataArgs`, `workflowTypeOverride`): on `App.pkl` they fail
`pkl eval` on their own, and on a legacy base K001 fires.  When the `pkl-eval`
gate reports one, resolve it as K001 step 2 says (drop `flatManifestArgs` /
`manifestMetadataArgs`; fold `workflowTypeOverride` into `workflowType`).

Read the import named in the `finding.message` and apply:

- **`import "…Config.pkl"`** — remove the import.  Switch any `Config.*` widget
  references to the re-exported `Widgets.*` typealiases provided by `App.pkl`
  directly (e.g. `Config.UIConfig` → `UIConfig`, `Config.TextInput` →
  `TextInput`).

- **`import "…Credential.pkl"`** (Argo-era) and **`import "…Renderers.pkl"`**
  (Argo-era) — remove both; these modules are no longer used by App.pkl.

- **`import "…NativeApp.pkl"`** / **`import "…NativeAppBundle.pkl"`** (with or
  without `as X`) — the import exists to build contracts on the legacy base.
  Migrate every `(X) { … }` / `new X { … }` that uses it (each is a K001
  finding, see K001 step 4), then remove the import.

  (Note: `import "…Connectors.pkl"` is NOT a K002 finding — the Connectors
  registry is still imported explicitly by App.pkl consumers, so it is not
  flagged and needs no fix.)

If the contract file also has a K001 finding (amends a legacy module), address
K001 first — the import usually goes with the base.

---

**K003 ContractLockDrift** — `contract/PklProject` pins a dependency at a version
the resolved lock `contract/PklProject.deps.json` does not match (or the lock is
missing / lacks the dependency).  `classification = "mechanical"` (the fix is a
deterministic re-resolve), but it **requires `pkl`**.

*Procedure:*

1. Run `pkl project resolve` in the `contract/` directory to rewrite
   `PklProject.deps.json` so the lock matches the pin.
2. Run `pkl eval -m . contract/app.pkl` (or `uv run poe generate` where defined)
   so the regenerated artifacts reflect the newly-locked toolkit version.
3. Stage `contract/PklProject.deps.json` and every regenerated artifact.
4. Set `touched_files` to the union of every path reported changed by
   `git status --porcelain -- contract/ app/generated/ atlan.yaml app.yaml`,
   diffed before step 1 and after step 3 — see the write-scope note in
   `remediate-finding.prose.md` for why this determinism argument (read off
   a tool's own output, never model-judged) applies uniformly here and to
   `bootstrap`'s stdout-prefix extraction for C002. It is what lets
   `detect-fix-recheck` revert the lock plus every regenerated artifact, not
   just `finding.file`, if the `pkl-eval` gate rejects this fix.

If `pkl` is unavailable, do not hand-edit the lock JSON — route to residue with a
note to re-resolve locally (the self-hosted Renovate runner does this
automatically on renovate bumps, via `postUpgradeTasks`).

---

**K004 MissingGeneratedArtifact** — `contract/app.pkl` exists but an expected
output (`atlan.yaml`, `app/generated/manifest.json`, `app/generated/_input.py`)
is absent.  `classification = "mechanical"`; **requires `pkl`**.
A single-entrypoint system app (`type = "system"`) with no `uiConfig` is not
expected to carry `manifest.json` — the toolkit never emits one for it, so the
rule does not ask for it.  Never hand-write a `manifest.json` to clear K004.

*Procedure:*

1. Run `pkl eval -m . contract/app.pkl` (or `uv run poe generate`) to regenerate
   all outputs, then stage the newly-produced files.
2. Set `touched_files` the same deterministic way as K003 step 4 — the union
   of paths `git status --porcelain -- contract/ app/generated/ atlan.yaml
   app.yaml` reports changed, diffed before step 1 and after staging — so a
   `pkl-eval` gate rejection reverts every regenerated artifact this
   invocation produced, not just `finding.file`.
3. If an output is legitimately not produced for this app (e.g. a utility app
   that emits no manifest), the finding is `classification = "judgment"` —
   suppress with `// conformance: ignore[K004] <reason>` on the `amends` line of
   `contract/app.pkl` and route to residue.

If `pkl` is unavailable, route to residue with a regenerate-locally note.

---

**K005 GeneratedArtifactBannerStripped** — a generated text artifact
(`atlan.yaml` / `app.yaml` / an `app/generated/*.py` other than `__init__.py`) is
missing its `DO NOT EDIT` provenance banner, indicating a hand-edit.
`classification = "judgment"` — a stripped banner usually means deliberate
hand-authoring, which the static scanner cannot distinguish from an accidental
edit.

*Procedure:*

1. If the artifact should be generated, run `pkl eval -m . contract/app.pkl` to
   re-emit it with its banner, then stage the result.  **Do not** re-add the
   banner by hand to a file whose *content* was hand-edited — that hides real
   drift from the CI regenerate-and-diff freshness gate.
2. If the app deliberately hand-maintains this artifact, suppress with
   `# conformance: ignore[K005] <reason>` on the first line and route to residue.

K005 never graduates to BLOCK; a hand-maintaining app suppresses per file.

---

**K006 ManifestContractFieldMismatch** — a `$.extract.outputs.<field>` reference
in a committed `app/generated/**/manifest.json` DAG node names a field the
entrypoint's Python `Output` contract does not declare (directly, or via an
inherited base/mixin).  `classification = "mechanical"` when the fix is
"mix in the SDK contract base that already supplies this field" (see below);
`"judgment"` when it requires deciding what value the app itself should
compute and declaring a new field by hand.  **Does not require `pkl`** — this
is a pure Python edit, verified by the test-suite gate.

`finding.message` names the missing field(s), the manifest path, and the
Output contract class. Read the actual `Output` class at `finding.line` in
`finding.file` before proposing an edit.

*Procedure:*

1. **Check whether an SDK contract mixin already supplies the field(s)** named
   in the finding — most commonly `application_sdk.contracts.base.PublishInputMixin`
   for `connection_qualified_name`, `transformed_data_prefix`,
   `publish_state_prefix`, and `current_state_prefix` (the publish-pipeline
   fields; it also derives their values correctly from
   `connection_qualified_name`, so hand-declaring them independently is both
   unnecessary and a second place to drift). If so, add the mixin to the
   `Output` class's base classes — `classification = "mechanical"`.
2. **Otherwise, declare the missing field(s) directly** on the `Output` model
   with an appropriate type and a sensible default, and set its value wherever
   the class is constructed. `classification = "judgment"` — the fix requires
   understanding what the field should actually contain.
3. **Do not edit `app/generated/manifest.json`** to work around the finding —
   it is a `pkl eval` output, not the source of truth for what fields exist. If
   the referenced field is genuinely not needed (the pipeline step that
   consumes it should not be enabled for this app), the real fix is in
   `contract/app.pkl` (e.g. `pipeline.publish = null`) followed by
   `pkl eval -m . contract/app.pkl` — that is a **K001/K002-style contract
   change**, not a K006 fix; route it there instead if this is the actual
   intent.
4. **Verification is the standard test-suite gate**, not `pkl-eval` — a plain
   `uv run pytest` (or the app's configured test command) after staging the
   Python edit. Re-running `atlan-application-sdk-conformance detect --series K`
   also directly re-checks the fixed field is now visible (including through
   the mixin's inheritance chain).
5. If the mismatch is understood and deliberately deferred (e.g. the pipeline
   step is being removed in a separate, already-tracked change), suppress with
   `# conformance: ignore[K006] <reason>` on the `Output` class definition (or
   the comment-only line directly above it) and route to residue.

---

**K007 ToolkitVersionOutdated** — the `app-contract-toolkit` dependency in
`contract/PklProject` resolves (per the lock) to a version below the latest
published one.  `classification = "mechanical"`; **requires `pkl`**.

*Procedure:*

1. Bump the `@<version>` on the `app-contract-toolkit` `uri` line in
   `contract/PklProject` to the latest published version (the finding message
   names it).
2. Run `pkl project resolve` to refresh `contract/PklProject.deps.json`, then
   `pkl eval -m . contract/app.pkl` to regenerate the artifacts against the new
   toolkit.  Do NOT run `pkl eval` manually to fix `touched_files` — the
   `pkl-eval` gate does it; set `touched_files` the deterministic way described
   in K003 step 4 (the union of paths `git status --porcelain` reports changed).
3. If the lag is deliberate, suppress with `// conformance: ignore[K007]
   <reason>` on the `uri` line and route to residue.

If `pkl` is unavailable, route to residue with a bump-and-resolve-locally note
(the self-hosted Renovate runner does this automatically on renovate bumps, via
`postUpgradeTasks`).

---

**K035 ToolkitBelowFloor** — the `app-contract-toolkit` dependency in
`contract/PklProject` resolves (per the lock) to a version below 1.0.0, the
release that removed `NativeApp.pkl`, `NativeAppBundle.pkl`, `Config.pkl`,
`Credential.pkl`, `Renderers.pkl` and `emitEntrypoints`.  The floor is fixed;
it does not follow the latest release (that is K007, which is not reported
while K035 fires).  `classification = "judgment"`; **requires `pkl`**.
`autofixable = false`: the lane applies no edit and hands a brief to a human,
because the bump only evaluates once the contract is on `App.pkl`.

*Brief for the human:*

1. Clear every K001/K002 finding first: move the contract to
   `amends "@app-contract-toolkit/App.pkl"` (K001 procedure above) and drop the
   legacy imports.  On a 0.x toolkit the contract still evaluates, so this step
   can land on its own.
2. Bump the `@<version>` on the `app-contract-toolkit` `uri` line to 1.0.0 or
   later (the latest, so K007 stays quiet), run `pkl project resolve` to refresh
   `contract/PklProject.deps.json`, then regenerate with the repo's own generate
   task (`uv run poe generate`).  The Renovate toolkit-bump PR does this step;
   it cannot do step 1.
3. A suppression (`// conformance: ignore[K035] <reason>` on the `uri` line) is
   only for a tracked migration that keeps the app on 0.x for now; the reason
   names the tracking ticket.  Route to residue.

A pull-request or merge-queue run excuses a K035 finding the base branch
already carries, so an app on 0.x keeps green PRs until it migrates; a PR that
lowers the pin below 1.0.0 introduces the finding and fails.

---

**K008 ToolkitSourceNonCanonical** — the `app-contract-toolkit` dependency is
pointed at a base URI other than the canonical SDK-published package.
`classification = "mechanical"` when the fix is a straight re-point;
`"judgment"` when the fork is deliberate.  **requires `pkl`**.

*Procedure:*

1. Change the dependency `uri` in `contract/PklProject` to the canonical
   package base named in the finding message
   (`package://atlanhq.github.io/application-sdk/contracts/app-contract-toolkit@<latest>`).
2. Run `pkl project resolve`, then `pkl eval -m . contract/app.pkl`; set
   `touched_files` the K003-step-4 way.
3. If the app deliberately consumes a fork (rare — e.g. an in-flight toolkit
   change under review), `classification = "judgment"`: suppress with
   `// conformance: ignore[K008] <reason>` on the `uri` line and route to residue.

If `pkl` is unavailable, route to residue.

---

> **Superseded by P074 AppNameNotDerived (FND-6324).** These findings now
> arrive as P074 and are suppressed with `ignore[P074]`. The fix below is
> unchanged.

**K009 UnresolvedScaffoldPlaceholder** — a committed generated artifact
(`atlan.yaml`, `app.yaml`, or a file under `app/generated/`) still contains a
single-brace scaffold token (`{app_name}`, `{name}`, …).  **This is a BLOCK-tier
finding** — it fails the gate in default mode, because the current toolkit
renders these tokens to literals, so the artifact is wrong as shipped.
`classification = "judgment"` — the leftover is a symptom of a deeper cause
(outdated toolkit, never instantiated, or a legacy `NativeApp.pkl` base), so the
real fix is upstream, not a text substitution.  **requires `pkl`**.

*Procedure:*

1. **Upgrade the toolkit to the latest version first.** A leftover `{app_name}`
   almost always means the app is on an outdated `app-contract-toolkit` (a K007
   finding is usually present alongside): bump the `@<version>` in
   `contract/PklProject` to the latest and `pkl project resolve`. If the contract
   still amends `NativeApp.pkl` (K001), migrate to `App.pkl` first.
   **Never hand-edit the artifact** to delete or fill the placeholder — it is a
   `pkl eval` output; the token must disappear because the toolkit now renders it.
2. Regenerate with `pkl eval -m . contract/app.pkl` and stage the result; set
   `touched_files` the K003-step-4 way so a gate rejection reverts every
   regenerated artifact.  Confirm no `{...}` scaffold token remains.
3. `{{…}}` double-brace tokens are intentional E2E runtime substitutions and are
   never flagged — if one appears in a finding, that is a bug in the rule, not a
   fix target.
4. A placeholder in a `.json` output has no comment syntax to carry an inline
   suppression, so it cannot be suppressed in place — it must be regenerated (or
   the root-cause rule suppressed).  For a text artifact, suppress with
   `# conformance: ignore[P074] <reason>` on the placeholder line (P074 reports
   it now; `ignore[K009]` suppresses nothing) and route to
   residue.

If `pkl` is unavailable, route to residue with a regenerate-locally note.

---

**K010 E2EScaffoldingMissing** — a single-entrypoint `contract/app.pkl` exists
but the generated `app/generated/_e2e_base.py` the toolkit always emits for it is
absent.  `classification = "mechanical"`; **requires `pkl`**.

*Procedure:*

1. Run `pkl eval -m . contract/app.pkl` to regenerate all outputs (including
   `_e2e_base.py`), then stage them; set `touched_files` the K003-step-4 way.
2. If the app legitimately ships no E2E scaffolding, `classification =
   "judgment"`: suppress with `// conformance: ignore[K010] <reason>` on the
   `amends` line of `contract/app.pkl` and route to residue.

If `pkl` is unavailable, route to residue with a regenerate-locally note.

---

**K011 AppIdMissingFromContract** — the generated `atlan.yaml` has no top-level
`app_id`.  **This is a BLOCK-tier finding** — it fails the gate in default mode,
because without `app_id` the marketplace publish POSTs an empty identity and the
Global Marketplace returns 404, so the release is cut but never appears.
`classification = "judgment"` — the fix needs the app's correct GM UUID, which
is not derivable from the repo alone.  **requires `pkl`** (the value belongs in
the pkl source, and the artifact is regenerated, never hand-edited).

*Procedure:*

1. Recover the app's UUID.  It is stable per app: read it from the Global
   Marketplace admin UI (the app URL is `/admin/#/apps/<app_id>/versions`), from
   the `app_id` line of a prior successful publish log, or from git history of
   `atlan.yaml` before it was dropped (`git log -S 'app_id' -- atlan.yaml`).
2. Add it to the `metadata` block in `contract/app.pkl` — its entries are
   emitted as top-level `atlan.yaml` keys, exactly as `release_model` already is:

   ```
   metadata {
     ["release_model"] = "semver"
     ["app_id"] = "<your-app-uuid>"
   }
   ```
3. Regenerate with `pkl eval -m . contract/app.pkl` (or `uv run poe generate`)
   and stage the result; set `touched_files` the K003-step-4 way so a gate
   rejection reverts every regenerated artifact.  Confirm `atlan.yaml` now
   carries `app_id:`.  **Never hand-edit `atlan.yaml`** — it is a `pkl eval`
   output (K005 guards its provenance banner).
4. Suppression is almost never correct — a semver app with no `app_id` cannot
   publish.  Only for a non-published app that still ships an `atlan.yaml`:
   `# conformance: ignore[K011] <reason>` on the first line and route to residue.

If the UUID cannot be recovered or `pkl` is unavailable, route to residue with a
note naming what to look up.

---

**K012 GeneratePoeTaskMissing** — `pyproject.toml` defines no
`[tool.poe.tasks.generate]` task, so no local command writes the generated files
the way the SDK's checks regenerate them.  **This is a BLOCK-tier finding**.  `classification = "mechanical"`; **does not require `pkl`** (it is a
`pyproject.toml` edit).

*Procedure:*

1. Add the standard task.  Copy it from the SDK's `docs/guides/pkl-contracts.md`
   (Step 3), which carries the current ruff version; do not mirror the repo's
   `Makefile`:

   ```
   [tool.poe.tasks]
   generate.shell = """
     set -e
     PKL="$(python -m application_sdk.dev.pkl path)"
     "$PKL" eval --project-dir contract -m . contract/app.pkl
     uvx ruff==<version> check --fix --quiet --force-exclude app/generated
     uvx ruff==<version> format --force-exclude app/generated
   """
   ```

   Any other task is a K036 finding.  When the `Makefile` evaluates a second
   `.pkl` (e.g. a standalone credential contract), that contract belongs in
   `contract/app.pkl` as an `additionalCredentialConfigs` entry: set
   `classification = "judgment"` and route to residue.
2. Verify with `uv run poe generate`: it must succeed and leave the generated
   tree unchanged.  Stage `pyproject.toml` (and any regenerated artifacts).
3. Suppress only for an app never published through the marketplace pipeline:
   `# conformance: ignore[K012] <reason>` on the `[tool.poe.tasks]` header line
   and route to residue.

---

> **Superseded by P074 AppNameNotDerived (FND-6324).** These findings now
> arrive as P074, blocking, anchored on `contract/app.pkl`'s `name =` line. The
> fix below is unchanged.

**K013 ManifestNodeAppNameMisattributed** — a DAG node in a committed generated
`manifest.json` declares an `app_name` that disagrees with the app running it,
established by either its toolkit-owned `workflow_type` (paired with the raw
`DAGNode` default `automation-engine`) or a `task_queue` naming a known system
app.  The node's logs are written under one identity and read back under another,
so the step shows no logs in the Workflow Center (CNCT-24).
`classification = "judgment"` — choosing between the built-in node class and an
explicit `appName` depends on why the node was hand-written — and it **requires
`pkl`**, since the finding only clears once the contract is regenerated.

The finding is anchored on the generated `manifest.json`, but **the fix is never
in that file** — it is in `contract/app.pkl`.  There is no suppression path: JSON
carries no comment syntax, so a legitimate exception must be routed to residue.

*Procedure:*

1. Locate the offending node in `contract/app.pkl` — the `finding.message` names
   its DAG node id (e.g. `extraNodes["qi"]`) and its `workflow_type`.
2. **Prefer the built-in node class.**  Replace `new DAGNode { … }` with the
   matching class — `QueryIntelligenceNode`, `PublishNode`, `LineageNode`,
   `PopularityNode`, `NotificationNode` — which sets `appName` *and* the
   consistent `taskQueue` together, and carries the typed args for that workflow.
   This also removes the hand-written `workflowType` line.
3. **Only when the node must stay a raw `DAGNode`** — typically because it pins a
   task queue the built-in class would not emit — set `appName` explicitly to the
   app named in the `finding.message` (e.g. `appName = "query-intelligence"`).
   Leave the pinned `taskQueue` alone: the rule is about log identity, not
   routing, and silently re-deriving a live queue would move where the node runs.
4. Do NOT run `pkl eval` manually — stage the `contract/app.pkl` edit; the
   `pkl-eval` gate regenerates and captures the result.
5. Set `touched_files` to the union of every path reported changed by
   `git status --porcelain -- contract/ app/generated/`, diffed before step 2 and
   after step 4, so a rejected fix reverts the contract *and* every regenerated
   artifact (same determinism argument as K003 step 4).

There is no toolkit-side fix to fall back on: the toolkit renders what the
contract declares, deliberately — silently correcting an author-set `appName`
would make the contract text stop matching its generated output.  The contract is
the only place this is fixable.  If `pkl` is unavailable, route to residue with a
note to regenerate locally; never hand-edit `manifest.json`.

---

**K014 ReleaseModelUndeclared** — `atlan.yaml` declares no top-level
`release_model`, or declares an invalid/deprecated value.  A missing key is read
as `cd`, so the app auto-publishes to `channel='all'` on every merge without
anyone having chosen that.  **WARN-tier** (strict mode only).
`classification = "judgment"` — the *value* is a release-policy decision owned by
the app team, not derivable from the repo.

**The rule takes no side between `cd` and `semver`.**  Never silently pick
`semver` for an app that has not asked for it: switching an app to `semver` stops
merges publishing to tenants, so an app whose team is not yet cutting GitHub
Releases would silently lose its delivery path.  An invalid value is mechanical
(correct it to the intended model); a *missing* value needs the owner's intent, so
prefer residue with the question unless the intent is already recorded in the repo
(e.g. a release policy doc, or the contract already declaring it — see step 1).

*Procedure:*

1. **Check the contract first.**  If `contract/app.pkl` already declares
   `["release_model"]` and only the committed `atlan.yaml` lacks the rendered key,
   the intent is settled: regenerate (step 3) and stop.  This is a pure staleness
   fix with no policy decision.
2. **Determine where the key belongs — by observation, not inference.**  Run
   `pkl eval -m <tmpdir> contract/app.pkl` and check whether `atlan.yaml` appears
   in the output.

   **Do not** infer this from the presence of `contract/app.pkl`, nor from which
   template the contract `amends`.  Both are unreliable: most contracts do *not*
   emit `atlan.yaml`, and a `NativeApp.pkl` contract can still emit one through
   its own `additionalOutputFiles` block.  Getting this backwards is itself the
   bug — putting the key in a generated `atlan.yaml` means the next toolkit bump
   silently reverts it.

   - **The eval emits `atlan.yaml`** → the file is generated.  Declare the key in
     the pkl `metadata` mapping (the same untyped hatch K011 uses for `app_id`):

     ```
     metadata {
       ["release_model"] = "semver"
     }
     ```

     If the contract instead builds `atlan.yaml` itself via an inline
     `additionalOutputFiles["atlan.yaml"]` mapping, add the key inside *that*
     mapping — a top-level `metadata` block will not reach it.  **requires `pkl`.**
   - **The eval does not emit `atlan.yaml`** → the file is hand-owned.  Add
     `release_model:` to it directly, near `build_tag:`.  Does **not** require
     `pkl`, and no regeneration step applies.
3. If the contract route was taken, regenerate with `pkl eval -m . contract/app.pkl`
   (or `uv run poe generate`) and set `touched_files` the K003-step-4 way so a gate
   rejection reverts every regenerated artifact.  **Never hand-edit a generated
   `atlan.yaml`** — K005 guards its provenance banner.
4. **Abort to residue if the committed `atlan.yaml` is already drifted** from a
   fresh eval beyond the one key being added.  Regenerating a drifted file sweeps
   unrelated reversions into a fix labelled "declare release_model" — the same
   failure class K005 and the freshness rules exist to prevent.  Report the drift
   instead; it needs an owner decision per field.
5. Suppression (strict mode): `# conformance: ignore[K014] <reason>` on the first
   line of `atlan.yaml` or the line above the key.  Rarely right — declaring the
   value is one line.  Route to residue.

If `pkl` is unavailable, the emission test in step 2 cannot be run; route to
residue rather than guessing which file to edit.

---

**K015 LegacyWorkflowTypeContractDrift** — the generated
`app/generated/**/manifest.json` `legacy_workflow_types` block and the SDK `App`
subclass's `legacy_workflow_types` class attribute do not declare the same
`alias -> entry-point` pairs, or disagree on `removal_version`.  **BLOCK-tier**:
remediate in default mode.

An alias is inbound-only — the worker keeps answering a pre-migration Temporal
workflow type that unmigrated callers still dispatch, while every SDK-initiated
dispatch emits the canonical `{app}:{entry-point}` type.  Only the class attribute
registers the alias with the worker; only the manifest block is read by P016 when
it decides whether a bare DAG node routes an entry point.  **Which side is wrong
is a judgement call, and getting it backwards is harmful**, so classify before
editing:

1. Read the finding message.  It names the direction and the offending pairs.
2. **Manifest declares an alias the `App` does not** — the contract advertises a
   type the worker rejects, so every unmigrated caller fails at dispatch.  Decide
   with the owner whether the alias is still wanted:
   - still wanted → add it to `legacy_workflow_types` on the `App` subclass;
   - no longer wanted → remove it from `legacyWorkflowTypes` in the contract and
     regenerate.
   Do **not** default to deleting from the contract: the alias was added because
   real callers needed it, and dropping it is the outage the alias prevents.
   **Route to residue when the owner's intent is not evident from the diff or a
   linked ticket.**
3. **`App` declares an alias the manifest does not** — add it to
   `legacyWorkflowTypes` in `contract/**/*.pkl` and regenerate.  This direction is
   safe to apply: the class attribute is the site that already governs runtime, and
   the manifest is catching up.
4. **`removal_version` disagreement** — the expiry is app-level, not per-alias.
   Align the manifest's `legacyWorkflowTypesRemovalVersion` to the class attribute's
   `legacy_workflow_types_removal_version`, or the reverse if the owner is pushing
   the deadline out.  The value must be dotted-numeric or empty; the toolkit
   constrains it and the SDK parses it with `int()` per part.
5. **Per-entrypoint manifests disagree with each other** — the block is app-level,
   so a multi-entrypoint bundle declares the **same** block on every entry point's
   contract.  Add the missing copy and regenerate.  A bundle root cannot carry it:
   the toolkit refuses that at eval time.
6. **Non-literal declaration** (`legacy_workflow_types = SOME_NAME`) — the scan
   cannot read it, so neither agreement nor drift can be established.  Inline the
   dict literal.  If the indirection is deliberate, route to residue.
7. If a contract edit was made, regenerate with `pkl eval -m . contract/app.pkl`
   (or `uv run poe generate`) and set `touched_files` the K003-step-4 way so a gate
   rejection reverts every regenerated artifact.  **Never hand-edit the generated
   `manifest.json`** — K004/K005 catch that staleness.
8. Suppression: `# conformance: ignore[K015] <reason>` above the `App` subclass.
   Rarely right, and it does not stop P016 routing off the manifest block, so the
   two sites stay free to diverge.  Route to residue.

A contract edit is verified by `pkl-eval`; a class-attribute-only edit by the
test-suite gate.  An app with no `app/generated/` tree is out of scope — the class
attribute is then the only declaration site.

---

**K016 EntrypointArtifactSchemaMissing** — an entry point's `input`/`return`
contract declares a `FileReference` field that the entry point's committed
`artifact_schemas.json` does not describe.  **WARN-tier** (strict mode only).
`classification = "judgment"` — the *content* of a declaration (which fields, what
logical type, what is required) is domain knowledge about the artifact, not
derivable from the contract class.

**Never invent a field list.**  The whole point of the declaration is that it
states what the producer and the consumer agree the file contains; a guessed list
is a comment that documents a guess *as the spec*, which is precisely the failure
mode this rule exists to end.  Read what actually writes and reads the artifact —
the task that produces it, the downstream app or DAG node that consumes it — and
declare that.  When the artifact's real shape cannot be established from the repo,
route to residue with the question, rather than declaring a plausible-looking
schema.

*Procedure:*

0. **First, check whether the field is model-declared — and if it is, stop.**  A
   `FileReference` field carrying the SDK's `AssetArtifact` marker
   (`application_sdk.contracts.types`) is already declared, by the `pyatlan_v9`
   `Asset` model rather than by a field map, and the SDK's interceptor validates
   it against the whole of it.  There is nothing to author and nothing to
   suppress: this is a **no-action** case, not a fix and not a residue item.

   The rule already exempts these, so a finding on one means the exemption
   mis-fired — route to residue naming the field, rather than satisfying it with
   a declaration.  Two shapes to recognise:

   * the field's own annotation carries it —
     `Annotated[list[FileReference], AssetArtifact()]`;
   * the field is inherited from an SDK contract that carries it — most often
     `ExtractionOutput.transformed_files`, which the SDK declares, `SqlApp.run()`
     populates and `SqlApp.transform_entity` writes, so no connector authors any
     part of it.

   **A hand-written envelope for one of these fields is the defect, not the
   remedy.**  The asset hand-off is 500+ types and 4000+ properties, and the
   nested format omits every unset attribute, so anything authored for it is a
   partial restatement of `Asset` — and choosing `required` from what one
   connector happens to emit encodes a connector-local observation as a cross-app
   contract.  If the contract already declares such a field, **removing** that
   entry is the correct edit: the declaration is ignored at runtime (the model
   wins), so deleting it changes no behaviour.

1. **Find what writes the field.**  Follow the `FileReference` named in the
   finding to the code that populates it — the writer's columns (parquet) or
   record keys (NDJSON) are the declaration's field list.  If the artifact is an
   *input*, the declaration states what this app **requires** of what it reads;
   the consumer owns it, so read this app's own reader, not the producer's writer.
2. **Declare it in the pkl contract**, keyed by the contract field name — never by
   a storage path (a path-shaped key fails generation, by design):

   ```
   artifactSchemas {
     ["raw_queries"] = new ArtifactSchema {
       format = "parquet"   // or "ndjson" — the content format, not the suffix
       fields {
         new ArtifactField {
           name = "QUERY_ID"
           type = "string"
           description = "Warehouse-assigned query id; the parser's join key."
         }
       }
     }
   }
   ```

   `description` is required on every field and is never asserted at runtime —
   it is read by whoever is debugging the hand-off that just failed, so `name` +
   `type` alone do not satisfy it.  `artifactSchemas` is a **per-entry-point**
   property: a single-entry-point app declares it at the top level; a
   multi-entry-point bundle declares it on each entry point's `contract`.
   Declaring it on a **bundle root** is a generation error — the root has no
   contract model, so a key there could not name a real field.
3. **Regenerate** with `pkl eval -m . contract/app.pkl` (or `uv run poe generate`)
   and set `touched_files` the K003-step-4 way so a gate rejection reverts every
   regenerated artifact.  **Never hand-edit `artifact_schemas.json`.**
   **requires `pkl`.**  Verified by the `pkl-eval` gate.
4. **Suppression** (strict mode): `# conformance: ignore[K016] <reason>` on the
   field declaration, or on the contract class definition for a field inherited
   from a base.  Legitimate when the hand-off is deliberately unchecked — which is
   defensible for an artifact no other app reads, and the wrong call for one that
   crosses an app boundary.  Route every suppression to residue.

If `pkl` is unavailable the declaration cannot be regenerated or gate-verified;
route to residue with the proposed field list in the note rather than
hand-editing the generated file.

---

**K017 ArtifactSchemaWriterMismatch** — a declared artifact schema and the Python
that writes the artifact disagree: the writer's file extension cannot be the
declared `format`, or the record class it serialises carries a field the
declaration omits.  **WARN-tier** (strict mode only).
`classification = "judgment"` — the finding states *that* the two sides disagree;
which side is wrong is domain knowledge about the hand-off.

**Decide which side is wrong before editing either.**  The declaration is what a
consuming app reads, so "make the finding go away" has two opposite fixes and
picking the convenient one can silently redefine another app's input.  A format
mismatch usually means the writer changed and the declaration did not; a field the
writer emits and the declaration omits usually means the field is new and nobody
declared it.  Neither is a rule.

*Procedure:*

1. **Read both sides.**  The finding names the declaration file, the contract
   field, and either the extension the writer produces or the record class and
   field involved.  Follow the `FileReference` at `finding.line` to the writer,
   and read the declaration entry it is keyed under.
2. **If the declaration is right**, fix the writer — write the file under an
   extension the declared `format` can be (`.parquet`; or `.ndjson` / `.jsonl` /
   `.json`), or drop the undeclared field from the record class.  A plain Python
   edit, verified by the **test-suite** gate.
3. **If the writer is right**, correct the declaration in the pkl contract and
   regenerate with `pkl eval -m . contract/app.pkl` (or `uv run poe generate`),
   setting `touched_files` the K003-step-4 way so a gate rejection reverts every
   regenerated artifact.  **Never hand-edit `artifact_schemas.json`.**
   **requires `pkl`.**  Verified by the `pkl-eval` gate.  A newly declared field
   needs a real `description` — see the K016 procedure; never invent one to
   silence the finding.
4. **Suppression** (strict mode): `# conformance: ignore[K017] <reason>` on the
   `FileReference` construction the finding anchors on.  Legitimate only when the
   two sides are *knowingly* allowed to differ, which leaves the consuming side
   reading an assertion the producer does not honour.  Route every suppression to
   residue.

The rule is deliberately quiet on anything it cannot resolve — a path assembled
across functions, an ambiguous path variable, a record produced by a mapper, a
class that renames fields on the wire.  A finding here therefore means the two
sides were both read and they disagreed; it is not a heuristic to argue with.

If `pkl` is unavailable and the correct fix is the contract side, route to residue
with the proposed change in the note rather than hand-editing the generated file.

---

**K018 ManifestArgNotDeclaredOnInputContract** — the `extract` node sends a flat
arg the entrypoint's `Input` contract cannot receive, so Pydantic drops it and the
run falls back to the field's default. `classification = "mechanical"` when the
missing keys are all supplied by an SDK contract base the class can mix in;
`"judgment"` when a field has to be declared by hand and its type or default is
not obvious. **Does not require `pkl`** — a pure Python edit, verified by the
test-suite gate.

An arg wired to a non-value widget (the `Sage` / `SageV2` preflight runner —
`preflight_check = "{{preflight-check}}"` — or an `InfoBanner`) is **not** a K018
finding: the detector skips it, because nothing at runtime reads it. Never declare
a field, or retype the entrypoint's `Input` (for example to the generated
`AppInputContract`), just to receive such an arg. If a pinned older suite still
reports one, the fix is a conformance bump, not an app edit — route it to residue.

`finding.discriminator` is the arg key; `finding.message` names the manifest path,
the depth it was sent at, and the `Input` class. Read the actual class at
`finding.line` in `finding.file` before proposing an edit.

The `Input` class is the entrypoint's first parameter annotation: an `@entrypoint`
method, or an undecorated `async def run` on a class that subclasses, directly or
through in-repo bases in any file, `App` or an SDK App template (`SqlApp`,
`BaseMetadataExtractor`, ...) imported from `application_sdk`. An app that writes
no `run()` and inherits it unchanged from a template that defines one (`SqlApp`,
`SqlMetadataExtractor`, `IncrementalSqlMetadataExtractor`, `SqlQueryExtractor`)
is paired with that template's `run()` input, because the runtime validates
against exactly that model; the finding is then anchored on the app class, and
the message names any in-repo contract (typically a generated
`AppInputContract`) that declares the key but is bound to no entrypoint. The fix
there is to override `run()` with an `Input` that subclasses the template input
and declares the key — editing the unbound contract changes nothing at runtime.
Only an app with no visible entrypoint at all (`BaseMetadataExtractor` defines no
`run()`) falls back to its sole live `ExtractionInput` descendant. If `finding.file` is still a generated
`app/generated/_input.py` while the app overrides `run` with a hand-written
`Input` (for example through a base the scan cannot resolve), the pairing is wrong — route to residue instead of editing either
class.

*Procedure:*

1. **Check whether an SDK contract base already supplies the key(s).**
   `application_sdk.templates.contracts.sql_metadata.ExtractionInput` carries the
   standard config set — `include_filter`, `exclude_filter`, `temp_table_regex`,
   `extraction_method`, plus the connection/credential triple. If the class does
   not already derive from it and the missing keys are in that set, add it to the
   bases — `classification = "mechanical"`. Prefer this to hand-declaring: the
   base also carries the validators that normalise these values.
2. **Otherwise declare the missing field(s) directly** on the `Input` model.
   The Automation Engine substitutes `{{...}}` placeholders as strings, and the
   fleet convention for these config args is a plain `str` with an empty or
   documented default (`use_source_schema_filtering: str = "false"`). Match the
   surrounding fields' style. `classification = "judgment"` — confirm the type
   and default against how the app actually reads the value.
3. **Never propose a `@model_validator(mode="before")` that folds flat keys into
   a `metadata` dict.** The value becomes reachable, so it passes a naive read,
   but it rebuilds the nested envelope the platform moved away from: the app goes
   on reading `workflow_args["metadata"]["some-kebab-key"]` instead of a typed
   field, the contract still does not describe what it consumes, and the next key
   relocation breaks it identically. Flat args are the contract. If a fold already
   exists, removing it is part of the fix, not a separate change.
4. **`model_config = ConfigDict(extra="allow")` is a valid but narrow answer** —
   only for an app that deliberately reads arbitrary AE-supplied keys off
   `model_extra`. Do not reach for it to silence a finding; declaring the field is
   nearly always right. `classification = "judgment"`, and say why in the residue
   entry.
5. **Do not edit `app/generated/manifest.json`** to drop the arg — it is a
   `pkl eval` output. If the arg genuinely should not be sent, remove the widget
   from `contract/app.pkl` and regenerate; that is a K019-shaped change, route it
   there.
6. **Verification is the standard test-suite gate**, not `pkl-eval`. Re-running
   `atlan-application-sdk-conformance detect --series K` re-checks the key is now
   visible, including through an inherited base.
7. If the mismatch is understood and deliberately deferred, suppress with
   `# conformance: ignore[K018] <reason>` on the `Input` class definition and
   route to residue. There is **no per-key form** — the `:subject` grammar
   exists only for TOML-anchored rules (T025), so `ignore[K018:include_filter]`
   matches no rule and suppresses nothing while looking like it worked. One
   suppression covers every key on that class; if only some are deliberate, fix
   the rest rather than suppressing the lot.

---

**K019 FormKeyMissingFromManifestArgs** — a `uiConfig` widget in
`contract/app.pkl` has no matching `{{form-key}}` placeholder in any generated
manifest, so its value never reaches the run *and* is never persisted (the args
template doubles as the connection's `DefaultParameters` schema).
`classification = "mechanical"` for the wire-it-up fix; `"judgment"` when the
control looks genuinely unwanted. **Requires `pkl`** — verified by the
`pkl-eval` gate.

`finding.discriminator` is the form key; `finding.line` is the widget's
declaration in `contract/app.pkl`.

*Procedure:*

1. **Default to wiring the key up, not deleting the control.** A widget the
   product deliberately shows is the more likely intent, and a user setting a
   value that silently vanishes is the bug being reported. The toolkit emits an
   arg for a form field when its `includeInManifest` is set, so the fix is
   normally to set `includeInManifest = true` on that widget in
   `contract/app.pkl`, then regenerate with `pkl eval -m . contract/app.pkl`.
   Read the widget first — a field routed through `manifestTopLevelArgs` or
   `manifestMetadataArgs` is wired differently and needs the mapping entry
   instead. `classification = "mechanical"`.
2. **Deleting the widget is the other valid fix and is not the loop's call.**
   Removing a control changes what the product offers. If the field looks
   genuinely dead, propose nothing and route to residue with that reading stated
   — `classification = "judgment"`.
3. **Do not hand-edit `app/generated/**/manifest.json`** to add the placeholder.
   It is a `pkl eval` output; the next toolkit run reverts the edit and K004/K005
   catch the tampering.
4. **Verification is the `pkl-eval` gate** — the contract must compile and
   regenerate cleanly — plus re-detection, which confirms the placeholder now
   exists. Commit the regenerated artifacts with the contract change.
5. Non-value widgets are already excluded by the detector (`InfoBanner`,
   `Sage`/`SageV2`), so a finding here is a real config control. If one is
   nonetheless intentionally frontend-only, suppress with
   `// conformance: ignore[K019] <reason>` on the widget's line and route to
   residue.

---

**K020 ManifestArgsLegacyNestedEnvelope** — the `extract` node still emits the
legacy `args.metadata{}` envelope instead of flat top-level args.
`classification = "judgment"` in every case, despite the edit itself being
small. **Requires `pkl`** — verified by the `pkl-eval` gate.

**Read this before proposing anything: the fix is safe in the repo and risky in
production.** Published workflow versions carry the nested shape. The platform's
workflow re-render recovers config by matching template *paths*, so a key moving
from `args.metadata.x` to `args.x` resolves to nothing and is stripped from the
published DAG — fail-open, so an emptied include-filter means the next crawl
takes everything (CONNECT-1318 / APPPLAT-371). The migration is correct and
necessary; it must not happen as a side effect of an automated sweep.

*Procedure:*

1. **Determine which of the two causes applies** — `finding.message` says which.
   *Opt-out:* `contract/app.pkl` sets `flatManifestArgs = false`. *Stale
   artifact:* the flag is unset, so the contract would render flat today and the
   committed manifest simply predates the flattening.
2. **Stale artifact** — regenerate with `pkl eval -m . contract/app.pkl` and
   commit the result. No contract edit needed. This is the smallest change and
   still flips the wire shape, so step 5 applies in full.
3. **Opt-out** — *remove* the `flatManifestArgs = false` line rather than setting
   it `true`; the default is already `true`, and an explicit re-statement is one
   more thing to drift. If the contract also sets `manifestMetadataArgs`, unpick
   that in the same change: it pins specific keys into the envelope. Then move
   whatever the app reads out of `args.metadata` onto declared flat fields on its
   `Input` contract (a K018-shaped edit) so the app still receives them, and
   regenerate.
4. **Never hand-flatten `app/generated/manifest.json`** — `pkl eval` output.
5. **Always route to residue, even on a clean gate.** State in the residue entry
   that the app has live tenants whose published workflows carry the nested
   shape, that the first re-render after this lands is the moment config can be
   dropped, and that someone must verify published workflows still carry their
   filters afterwards. A green `pkl-eval` gate proves the contract compiles; it
   proves nothing about tenant state.
6. Suppress with `// conformance: ignore[K020] <reason>` in `contract/app.pkl`
   when the migration is scheduled rather than declined — a suppression here
   states that the work is tracked, not that the nested shape is fine.

---

**K021 FilterFieldRejectsAeString** — an `include_*` / `exclude_*` field on the
entrypoint's Python `Input` contract is typed as a (possibly `Annotated`) strict
`dict` with no `str` union and no `mode="before"` validator, so Pydantic rejects
the flat JSON string the Automation Engine sends (`'{}'`, `'{"^db$": ["^schema$"]}'`)
and the workflow crashes at validation (CONNECT-1333 / CONNECT-1389).
`classification = "mechanical"` when the fix is a `str` union or mixing in
`ExtractionInput` without redeclaring the field; `"judgment"` when an app-local
before-validator is the right shape. **Does not require `pkl`** — a pure Python
edit, verified by the test-suite gate.

`finding.discriminator` is the field name; `finding.message` names the Input
class. Read the actual class at `finding.line` in `finding.file` before proposing
an edit.

*Procedure:*

1. **Union the annotation with `str`** — `include_filter: FilterMap | str` (or
   `dict[str, list[str]] | str`). Pydantic then tries the `str` arm and the JSON
   string validates. `classification = "mechanical"`.
2. **Mix in `ExtractionInput` without redeclaring a strict dict.**
   `application_sdk.templates.contracts.sql_metadata.ExtractionInput` already
   types `include_filter` / `exclude_filter` as `FilterMap | str`. A *bare*
   subclass is silent. A type override (`include_filter: dict[str, Any]`) drops
   the SDK `json_schema_extra` the live `_coerce_filter` keys on, so the inherited
   validator returns the AE string unchanged and Pydantic rejects `'{}'` — that
   override is the CONNECT-1333 shape, not a fix. Prefer deleting the redeclared
   field (inherit the union) or adding `| str` to it.
3. **Otherwise add a `mode="before"` validator** —
   `@field_validator("<field>", mode="before")` (or a `mode="before"`
   `@model_validator`) that coerces the string yourself. An `after`-mode
   validator does **not** count: it runs after field validation, so the string is
   already rejected. `classification = "judgment"`.
4. **Do not edit `app/generated/manifest.json`.** The crash is on the Python
   contract, not the wire shape.
5. **Verification is the standard test-suite gate**, not `pkl-eval`. Re-running
   `atlan-application-sdk-conformance detect --series K` re-checks the field now
   unions with `str` or has a before-validator.
6. If the mismatch is understood and deliberately deferred, suppress with
   `# conformance: ignore[K021] <reason>` on the `Input` class definition and
   route to residue. There is **no per-field form** — one suppression covers
   every filter field on that class.

**K027 EntrypointContractClassNameCollision** — two or more entrypoints bind
Input or Output contract classes that are declared in different places but
reach the contract ledger under one bare class name (the import-de-aliased name
the annotation uses, or the declaring class's own name). The ledger and B005/B006
key contracts by that name, so the classes share one ledger identity (FND-3140).
`classification = "mechanical"`. **Does not require `pkl`** unless the chosen fix
is a regenerate.

The finding anchors on each colliding entrypoint method. `finding.discriminator`
is the colliding name; `finding.message` names the entrypoints, the declaring
modules, and the role (Input or Output).

*Procedure:*

1. **Generated bundle classes.** If the classes come from
   `app/generated/<entrypoint>/_input.py`, make sure the app's toolkit names them
   `<Entrypoint>AppInputContract` (bump it and regenerate with
   `pkl eval -m . contract/app.pkl`, then the `pkl-eval` gate, if it is older).
   Import that unique name, not the `AppInputContract` alias, wherever an
   entrypoint annotation or an app subclass uses it. A subclass of the alias
   (`from app.generated.miner._input import AppInputContract as _Gen` then
   `class MinerInputContract(_Gen)`) still resolves its base by the shared bare
   name, so its ledger entry can carry another entrypoint's fields.
2. **Hand-written classes.** Rename each class the app owns under a unique name and
   annotate the entrypoint with it. Never hand-edit `app/generated/`.
3. **Regenerate the contract ledger** (`gen-contract-ledger`) so its keys follow the
   new names, and commit it with the rename. A field the old shared name recorded
   but the contract never had now reports as B005: mark it `sunset` in the ledger.
4. **Verification is the standard test-suite gate.** Re-running
   `atlan-application-sdk-conformance detect --series K` confirms no name is
   reached from two declarations.
5. If the collision is understood and deliberately deferred, suppress with
   `# conformance: ignore[K027] <reason>` on each entrypoint method definition and
   route to residue.

**K029 DeploymentObjectStoreDisabled** — the app's contract sets
`objectstore = false` in its `deploy.dapr` block, or its generated `atlan.yaml`
carries `deploy.dapr.objectstore: false`. The atlan-app chart then omits the
object-store Dapr component, and the SDK, which requires it, fails worker and
handler startup with `DeploymentObjectStoreMissingError`.
`classification = "mechanical"`. **requires `pkl`** (the artifact is regenerated,
never hand-edited).

The finding anchors on the explicit assignment in `contract/**/*.pkl` when there
is one, and otherwise on the `objectstore:` line of `atlan.yaml` — an older
contract-toolkit defaulted `objectstore` to `false` and rendered it as soon as any
other Dapr component was enabled.

*Procedure:*

1. In `contract/app.pkl`, make the `dapr` block say `objectstore = true`:
   change an explicit `false`, or add the assignment beside the components the
   block already enables:

   ```
   deploy = new DeployConfig {
     dapr { objectstore = true; secretstore = true }
   }
   ```
2. Regenerate with the repo's generate task (`uv run poe generate`, or
   `pkl eval -m . contract/app.pkl`) and stage the result; set `touched_files` the
   K003-step-4 way. Confirm `atlan.yaml` now carries
   `deploy.dapr.objectstore: true`. **Never hand-edit `atlan.yaml`.**
3. Verification is the `pkl-eval` gate.
4. Suppression is almost never correct — no app built on the SDK starts without
   the store. If one is justified, `// conformance: ignore[K029] <reason>` on the
   contract line (or `# conformance: ignore[K029] <reason>` on the `atlan.yaml`
   line) and route to residue.

If `pkl` is unavailable, route to residue with a regenerate-locally note.

**K030 CredentialSecretStoreDisabled** — the app resolves credentials (a
contract amending `App.pkl` keeps `hasCredentialConfig` on, which is the default
unless `type = "system"`, or declares `additionalCredentialConfigs`), but its
contract sets `secretstore = false` in `deploy.dapr`, or its generated
`atlan.yaml` carries `deploy.dapr.secretstore: false`. The deployer then leaves
out the Dapr secret store, and every credential lookup fails with HTTP 500.
`classification = "mechanical"`. **requires `pkl`** (the artifact is regenerated,
never hand-edited).

The finding anchors on the explicit assignment in `contract/**/*.pkl` when there
is one, and otherwise on the `secretstore:` line of `atlan.yaml` — a
contract-toolkit release that defaulted `objectstore` to `true` but `secretstore`
to `false` rendered it for every contract with a `deploy` block.

*Procedure:*

1. In `contract/app.pkl`, make the `dapr` block say `secretstore = true`:
   change an explicit `false`, or add the assignment beside `objectstore`:

   ```
   deploy = new DeployConfig {
     dapr { objectstore = true; secretstore = true }
   }
   ```
   (On a contract-toolkit whose `secretstore` default follows the app's
   credentials, removing the explicit `false` is enough.)
2. Regenerate with the repo's generate task (`uv run poe generate`, or
   `pkl eval -m . contract/app.pkl`) and stage the result; set `touched_files` the
   K003-step-4 way. Confirm `atlan.yaml` now carries
   `deploy.dapr.secretstore: true`. **Never hand-edit `atlan.yaml`.**
3. Verification is the `pkl-eval` gate.
4. Suppression is almost never correct — an app with credentials cannot resolve
   them without the store. If one is justified,
   `// conformance: ignore[K030] <reason>` on the contract line (or
   `# conformance: ignore[K030] <reason>` on the `atlan.yaml` line) and route to
   residue.

If `pkl` is unavailable, route to residue with a regenerate-locally note.

**K031 PinnedWorkerTaskQueue** — the contract's deploy env sets
`["ATLAN_TASK_QUEUE"]`, or `atlan.yaml` carries `ATLAN_TASK_QUEUE` under
`deploy.env` or `pools.<name>.env`. That overrides the SDK's per-deployment queue
`atlan-{app}-{deployment}`, so the on-demand (`-od`) worker polls the base queue
and retries the activity rerouter moves to the `-od` queue are never picked up;
the run hangs until its timeout. `classification = "judgment"`.

K031 is a **migration** rule (`autofixable = false`): apply nothing, and return
the `migration_brief` that `remediate-finding` describes. The one known fleet
finding pins a legacy queue name, and its fix is a queue migration, not a
deletion. The procedure below is for the human who picks up the brief.

The finding anchors on the `["ATLAN_TASK_QUEUE"] =` line in `contract/**/*.pkl`
when there is one, and otherwise on the key in `atlan.yaml`. An app with only
`atlan.yaml` (no `contract/`) is still checked.

*Procedure:*

1. Delete the `["ATLAN_TASK_QUEUE"] = ...` line from the `env` block in
   `contract/app.pkl` **only when the pinned value equals
   `atlan-<contract name>-<deployment>`** (or its `{deployment_name}`-token
   form), i.e. the queue the SDK derives anyway. Otherwise it is a legacy queue
   name that the manifest (`taskQueuePrefix`, node `taskQueue`) and the KEDA
   trigger still use: do not delete it. First move the manifest's task queue
   and the scaling trigger to the derived name (a queue migration), or
   suppress with a reason.
2. Regenerate with the repo's generate task (`uv run poe generate`, or
   `pkl eval -m . contract/app.pkl`) and stage the result; confirm `atlan.yaml`
   no longer carries `ATLAN_TASK_QUEUE`. **Never hand-edit a generated
   `atlan.yaml`.** **requires `pkl`** for a contract app. An app with no
   `contract/` deletes the line from `atlan.yaml` directly.
3. Suppression is almost never correct — the pinned queue breaks on-demand
   retries. If one is justified, `// conformance: ignore[K031] <reason>` on the
   contract line (or `# conformance: ignore[K031] <reason>` on the `atlan.yaml`
   line).

**K032 TaskPoolNotDeployed** — a `@task(pool="x")` names a pool that is not a
dedicated worker pool: not a `deploy.pools` key after the first, not a
`deploy.workerPools[].name` in `atlan.yaml`, and with no non-empty
`ATLAN_POOL_<POOL>_QUEUE` in the main worker's env (the first pool's `env` in the
contract, or `deploy.env` in `atlan.yaml`; an override anywhere else never reaches
the workflow). The first `pools` key is the main worker, which polls
the base queue, so naming it is a finding too. The task's activities go to
`atlan-<app>-<deployment>-x`, which nothing polls, and hang until their timeout.
`classification = "judgment"`.

**K033 UnusedWorkerPool** — a `deploy.pools` key after the first that no
`@task(pool=)` names. `classification = "judgment"`.

Both are **migration** rules (`autofixable = false`): apply nothing, and return
the `migration_brief` that `remediate-finding` describes. A K032 finding
anchors on the `pool=` line of the Python source; a K033 finding on the pool's
key line in `contract/**/*.pkl`, or in `atlan.yaml` when the contract declares
no pools.

*Procedure (for the human who picks up the brief):*

1. When both fire with near-identical names (`haevy` / `heavy`), the `pool=` is
   misspelt: fix it in the Python. Nothing to regenerate.
2. When K032 names the first `pools` key, the task meant to run on the main
   worker: drop `pool=`. If it needs its own resources, declare a new pool after
   the first key instead.
3. When K032 names a pool that should exist, add it to `deploy.pools` after the
   first key in `contract/app.pkl` and regenerate with the repo's generate task
   (**requires `pkl`**). **Never hand-edit a generated `atlan.yaml`.**
4. When K033 flags a pool nothing should use, delete it from `deploy.pools` and
   regenerate.
5. Suppression is almost never correct for K032 (the task never runs). For
   K033 it is right for a pool the app routes to by other means:
   `// conformance: ignore[K033] <reason>` on the contract key line (or
   `# conformance: ignore[K033] <reason>` on the `atlan.yaml` key line).

**K034 WorkerScalingOverride** — the rendered `atlan.yaml` overrides the
platform's defaults for the main worker: `keda.enabled: false`, a
`keda.minReplicaCount` that keeps workers running while the queue is empty, any
`keda.cooldownPeriod`, or `vpa.enabled: false` / `vpa.updateMode: "Off"`. Each
is not recommended. The rule states no default values; those live in the
platform. `classification = "judgment"`.

A **migration** rule (`autofixable = false`): apply nothing, and return the
`migration_brief`. When the contract renders `atlan.yaml`, the finding anchors
on the line that sets the value: the first pool's `keda` / `vpa` block, or a
`["keda"]` / `["vpa"]` entry of `overrides` (`DeployConfig` itself has no
`keda` or `vpa`). Otherwise it anchors on `atlan.yaml`.

*Procedure (for the human who picks up the brief):*

1. Find why the setting exists (a comment, the commit that added it).
2. When there is no reason: set `enabled` to `true`, remove `minReplicaCount`
   and `cooldownPeriod`, and do not set `updateMode` to `"Off"`. Removing only
   an `enabled` key is not enough: while the `keda` or `vpa` block stays, the
   chart's own default (off) applies. A pool `vpa = new VpaConfig { … }` needs
   `enabled = true`, since `VpaConfig.enabled` defaults to `false`. Regenerate
   with the repo's generate task (**requires `pkl`**), or edit `atlan.yaml`
   when the app keeps it by hand. **Never hand-edit a generated `atlan.yaml`.**
3. A running activity keeps its worker, so no `cooldownPeriod` is needed to
   protect a long task.
4. When the setting is deliberate (an always-on host, a first-run memory spike
   VPA has no history for), keep it and move the reason into
   `// conformance: ignore[K034] <reason>` on the contract line, or
   `# conformance: ignore[K034:<setting>] <reason>` on the `atlan.yaml` line,
   where `<setting>` is `keda-disabled`, `min-replicas`, `cooldown` or
   `vpa-disabled`.

---

**K036 NonStandardGenerateTask** — the `generate` poe task in `pyproject.toml`
does not run the standard commands, so its output differs from what CI
regenerates.  The finding lists the missing and the extra commands.  **This is a
BLOCK-tier finding**.  `classification = "mechanical"` when every extra command
only prepares or repeats what the standard task does (see step 1), else
`"judgment"`.

*Procedure:*

1. Sort the commands the finding lists as extra.  These go away with no
   replacement:
   - `pkl project resolve` and a bare `pkl`: `application_sdk.dev.pkl` returns the
     pinned pkl, and the lock is refreshed only when the toolkit pin changes;
   - `--ca-certificates` and any code that builds a CA bundle: CI does not need it.
     A developer behind a TLS-inspecting proxy puts the certificate in pkl's own
     `cacerts` directory (see pkl's CLI documentation), once per machine.  Say so
     in the pull request;
   - `rm -rf app/generated`, `mkdir`, `echo`, and an eval into a scratch folder
     that is then copied back: the eval writes into place.  Deleting first also
     deletes the installed playground;
   - an unpinned `ruff`, `ruff` with `--select`, or `ruff` over a `*.py` pattern.

   A command that changes what the files contain does not: a copy into
   `app/generated/` from another folder, a patch script, `make`, a copy of
   `_input.py` into an app package.  Its effect has to come from
   `contract/app.pkl` first.  Set `classification = "judgment"`, say which command
   it is and what it changes, and route to residue.
2. Replace the whole task with the standard one (K012 step 1).  Keep an
   `npm exec --yes -- @atlanhq/app-playground@<version> install-to
   app/generated/frontend/static` line as the last command; drop nothing else
   silently.  Keep a `sh contract/post-generate.sh` line where it is, between the
   eval and ruff, while the hook exists.
3. Run `uv run poe generate`.  If a committed file changes, it was stale or
   hand-edited: read the difference.  A formatting change is expected.  A changed
   value is not: route it to residue with the difference.  Stage `pyproject.toml`
   and the regenerated files.
4. Suppress only while a tracked toolkit change is needed:
   `# conformance: ignore[K036] <reason>` on the line that defines the task or the
   line above, with the ticket in the reason, and route to residue.

---

**K037 GenerationOptOut** — a contract sets `emitAtlanYaml`, `emitAppYaml` or
`emitGeneratedArtifacts` to `false`, or the repo passes `check-freshness: false`
to the generated-freshness workflow.  **This is a BLOCK-tier finding**.
`classification = "judgment"`; **requires `pkl`**.  `autofixable = false`: the
lane applies no edit and hands a brief to a human.  Deleting the line alone makes
the next generate overwrite the hand-written file, and with it values that may
exist nowhere else.

*Brief for the human:*

1. For `emit… = false`, evaluate the contract into a scratch folder with the line
   removed and compare the result with the committed file, key by key.  Move every
   value that is meant into `contract/app.pkl`: the typed property when the toolkit
   has one (`deploy`, `pools`, `entrypoints`, `metadata`, `argoPackageNames`),
   `deploy.overrides` for a chart key it does not type.
2. Repeat until every remaining difference is a deliberate one, delete the line,
   run `uv run poe generate` and commit.  The hand-written comments go with the
   file; move the ones worth keeping into the contract.
3. For `check-freshness: false`, remove the input, run `uv run poe generate` and
   commit what changes.  A file that has to stay different is a contract gap:
   treat it as step 1.
4. A value the toolkit cannot express is a toolkit request.  Until it ships,
   suppress with the ticket in the reason: `// conformance: ignore[K037] <reason>`
   in the contract, `# conformance: ignore[K037] <reason>` in the workflow.

---

**Suppress outcome (strict mode only, WARNING-tier findings)**: the model may
propose an inline suppression comment — `// conformance: ignore[Kxxx]
<8–40 word justification>` for the `.pkl`-source / `PklProject`-anchored rules
(K001–K005, K007, K008, K010, K029, K030, K031, K033, K034 and K037 contract; `//` comments) or `# conformance: ignore[Kxxx]
<8–40 word justification>` for the artifact/Python-anchored rules (K006, K016 and
K017 Python, K018, K021, K027,
K009 text artifact, K014, K029, K030, K031, K033 and K034 `atlan.yaml`, K032 Python; `#` comments) — on the violating line or
the comment-only
line directly above it when a legitimate exception exists (e.g. a K004 finding on
an artifact the app deliberately hand-maintains).  Route every suppression to
residue for human audit.  Never propose a suppression as the fix for a K001 or
K002 finding: both are BLOCK-tier because toolkit 1.0.0 removes the legacy
modules, so the only fix is the App.pkl migration above.  A K001/K002
suppression that already exists is a human decision with a tracked migration
ticket; leave it in place and route the finding to residue.
