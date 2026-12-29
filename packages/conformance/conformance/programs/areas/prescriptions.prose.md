---
kind: responsibility
name: prescriptions-area
description: >
  Maintains the current P-series violation-set and drives SUGGEST-ONLY
  remediation: for each finding the model drafts a proposed fix, but the
  proposal is recorded for human review and never auto-applied — because
  P-series rules currently have no orthogonal gate that can validate a fix.
---

### Maintains

The current set of unsuppressed P-series (prescription) conformance findings
in the working tree, as reported by `suite.runner --series P`, each paired
with a model-drafted **proposed** fix for human review.

#### violations-prescriptions

The fingerprint-set of all unsuppressed FAILING P-series results.  Extends to
include WARNING results in strict mode.

Postcondition (suggest-only — the loop proposes but does not apply):

> Every P-series finding routes to the residue report with a drafted fix
> attached.  The working tree is left unchanged by this area; a human reviews
> each proposal and applies it (or rejects it) manually.  The deterministic
> `suite.runner --series P` exit code is therefore unchanged by this area —
> only humans clear P-series findings.

This suggest-only rule governs the `/remediate` loop in this file only.  The
agent-sdk migration lane is different: it follows **Contract fields (P001 +
P015)**, the P053 **For the migration lane** paragraph and the
`decided-defaults` blocks, and it applies its fixes to the working tree.  Its
pull request is the proposal a person reviews.

**Why suggest-only, not auto-applied (not an oversight):** P001 is a
migration. Removing an opt-out changes what a contract accepts on the wire, so
each site needs the app owner's decision on the payload shape. It has real
non-suppression fixes, in the order the P001 prescription below gives: remove
an opt-out that guards no unsafe field, drop an app override of an SDK base
field, use the SDK's own types in the same outer shape, bound safe collections,
move source-sized data by `FileReference`, retire dead fields, and fix
generated contracts at their source. Keep an opt-out with a justified inline
suppression only as the owner's last resort after those fail.

`MaxItems` is a **declarative marker — not runtime-enforced**. Adding it alone
neither makes `Any` acceptable nor clears an active opt-out finding. For a
payload-safe collection, (a) `recheck-narrowest` is satisfied by *any* bound,
including an absurd one, and (b) the orthogonal test gate is structurally blind
to whether the chosen bound is adequate: runtime behaviour does not change with
the bound, so no test can catch a hollow limit. Replacing a field's type also
changes the payload shapes the contract accepts, which must be reviewed against
actual producers and consumers as detailed below. Per design §6.1, a rule whose
gaming move no gate can catch must **not** be auto-applied — that would
normalise exactly the gaming the gate exists to prevent. The safe form is
**propose, don't apply**: the model drafts a concrete diff, a human is the gate.
When a gate that validates the bound exists (a runtime-enforced `MaxItems`, or
a payload-size behavioural check), this area can graduate to the full
`detect-fix-recheck` loop.

P002/P003 are BLOCK-tier and their fixes *are* validated by the orthogonal test
gate (`orthogonal_gate = "tests"`), unlike P001.  They are suggest-only here for
architectural consistency with the rest of this area, but they are strong
candidates to graduate to the `detect-fix-recheck` loop once the area
differentiates sub-groups by gate status.

The orchestration-seam rules (P004–P007, BLDX-1417) are also P-series and also
suggest-only here, for their own reasons: the app-side import rewrites (P004/P005)
land mostly under `tests/` (an integration harness) where `remediate-finding` may
not write, and they carry judgment (whether a public twin exists, and the
`Client`-annotation hole that depends on P007 being closed first); the SDK-side
rules (P006/P007) describe refactors (relocate Temporal behind the adapter; wrap a
raw type in an opaque SDK type) that no import edit can perform.  All four draft a
proposal for human review and never auto-apply.  (These rules are backed by a
separate, test-scanning `suite.checks.orchestration` check — see its module docs.)

The storage-seam rules (P008–P012, P044, P070) are also P-series and suggest-only: they
describe structural workflow refactors (data-flow topology, store-routing
contracts, durability-field ownership) that no local import rewrite can perform,
and the orthogonal gate is non-protective for structural regressions not yet
covered by tests.  All of them draft a proposal for human review.  (These rules are
backed by `suite.checks.prescriptions` alongside P001–P003.)

The client-seam rule (P019, BLDX-1430) is also P-series and suggest-only: the fix
replaces a hand-rolled raw-HTTP call to an Atlan service with the equivalent
`pyatlan` call, which is a semantic rewrite (the right pyatlan method depends on
the endpoint's meaning) that no mechanical import edit can perform, and the choice
of which pyatlan surface to use — or whether to suppress when no equivalent exists
— is the developer's call.  It drafts a proposal for human review and never
auto-applies.  (This rule is backed by a separate `suite.checks.client_seam` check
— see its module docs.)

The client-lifecycle rules (P056/P057, FND-3778) are also P-series and
suggest-only.  P057's fix is one line (add `await super().close()` to the
override), but P056's depends on where the client's use ends and whether the
function really owns it, which only the developer can confirm.  Both draft a
proposal for human review.  (These rules are backed by a separate
`suite.checks.client_lifecycle` check, which is silent unless the app's `uv.lock`
resolves `atlan-application-sdk` >= 3.46.0 — see its module docs.)

The offload-cancel rules (P064/P065, FND-4707) are also P-series.  P065's fix is
a one-line `for` → `async for` over a `get_batched_results` result, but it is
only correct for a sync-engine client, so it is drafted as a proposal after
checking which client produced the result.  P064 is not a mechanical rewrite: the driver
cancel to register differs per driver, and some drivers have none, so it is
routed to residue with a drafted proposal.  (These rules are backed by a
separate `suite.checks.offload_cancel` check, which is silent unless the app's
`uv.lock` resolves `atlan-application-sdk` at or above the floor in that
module — see its module docs.)

The httpx-proxy rule (P066) is also P-series and suggest-only.  The fix adds a
`proxy=` resolved from the environment to the transport, or drops the custom
transport, but which one is right depends on why the app built the transport
(TLS trust, pool limits, retries) and whether it ever reaches a non-local host,
so it drafts a proposal for human review.  (This rule is backed by a separate
`suite.checks.httpx_proxy` check — see its module docs.)

The run-scratch rule (P067) is also P-series and suggest-only.  The fix moves
a path from the system temp dir to `self.run_scratch_dir`, which changes where
the files land, and whether that is safe depends on what else reads the path,
so it drafts a proposal for human review.  (This rule is backed by a separate
`suite.checks.run_scratch` check, silent below the SDK release that ships
`App.run_scratch_dir` — see its module docs.)

The SqlApp run-override rule (P068, FND-4686) is also P-series and
suggest-only.  The fix adds a `finalize_extraction` call to a `run()` that
replaces `SqlApp.run()`, but which transform outputs it must be handed depends
on every entity the override drives, so it drafts a proposal for human review.
(This rule is backed by `suite.checks.prescriptions`, silent below the SDK
release that ships `finalize_extraction`.)

The catalog-seam rules (P071/P072/P073) are also P-series and suggest-only.  P071
moves an app's own asset lookup (a connection cache's `entities` table, the
publish cache, or `gold.assets` filtered by name) onto JoeStar, which changes
what the app resolves to wherever its rules differed; P072 replaces an import
of a JoeStar internal with the public surface, which may not exist yet; P073 flags any
reference to the connection cache's object-store location (`connection-cache/`,
`concache/`), even without a read, so the apps still naming it can be found and
moved off before it is retired.  All
draft a proposal for human review and never auto-apply.  (These rules are
backed by a separate `suite.checks.catalog_seam` check — see its module docs.)

The determinism / async-correctness rules (P020–P024) are also P-series
and suggest-only.  P020 (non-deterministic primitive in workflow context) has a
concrete mechanical proposal for time/uuid/sleep — swap to the SDK seam — but its
randomness case has no seam target, and P021 (workflow I/O) / P023 (blocking call
in an async def) describe structural moves into a `@task` that no local edit can
safely perform; P022 (un-awaited coroutine) proposes adding `await`, and P024
(sync pyatlan client) proposes the async client via the SDK seam — both
semantically load-bearing.  All five draft a proposal for human review and never
auto-apply.  (These rules are backed by a separate `suite.checks.determinism`
check — see its module docs.)

The persistence-seam rules (P048/P049, CONNECT-1275) are also P-series and
suggest-only: P048 describes a migration onto
`application_sdk.common.incremental.get_persistent_s3_prefix`, which relocates a
connection's state directory and so cannot be applied without knowing whether
existing markers must be read from the old location first; P049 asks the app to
give up a stricter contract than the SDK's, and whether that strictness was
deliberate is the developer's call.  Both draft a proposal for human review and
never auto-apply.  (These rules are backed by a separate
`suite.checks.persistence_seam` check — see its module docs.)

The credential-seam rule (P053, FND-2949) is also P-series and suggest-only:
the fix replaces an app's own credential router with
`application_sdk.credentials.route_credentials`, which can change which
credential a given input resolves to (the local copy may have skipped agent
routing, resolved leniently, or flattened inline pairs differently), so whether
the app's tests still describe the intended behaviour is the developer's call.
It drafts a proposal for human review and never auto-applies.  That is the
`/remediate` loop; the migration lane edits the code (see **For the migration
lane** under P053 below).  (This rule is
backed by a separate `suite.checks.credential_seam` check, which is silent
unless the app's `uv.lock` resolves `atlan-application-sdk` >= 3.40.0 — see its
module docs.)

The typed-boundary / state-seam / asset-modeling rules (P026–P028) are also
P-series and suggest-only.  P026 (getattr-with-default on a typed contract param)
is auto-fixable as `"judgment"`: it drafts attribute access `input.f` in place
of `getattr(input, "f", default)` only where the swap cannot raise, and routes
every other site to residue (see its entry below).  P027 (app_state read with no
populating writer) describes a structural fix — route the data through the typed
entrypoint/task contract — that no local edit can perform, and the writer may be
external to the scanned source.  P028 (hand-built qualifiedName f-string) proposes
constructing assets via the pyatlan `.creator()` factories, a semantic rewrite
performed by the `migrate-asset-modeling` skill (its `remediation_reference`);
the SDK has no qualifiedName seam, the creators own the grammar.  All three draft a proposal for
human review and never auto-apply.  (These rules are backed by
`suite.checks.prescriptions` alongside P001–P003.)

P052 (pyatlan asset serialized in app code — `to_nested_bytes()`,
`to_nested_dict()`, `pyatlan_v9` `to_atlas_format()` or the SDK's internal
`to_atlas_format_dict()`, called directly or through a saved local alias —
instead of through `entity_bytes`) is suggest-only too.  The proposal replaces
the call with `entity_bytes(asset, envelope=...)` from
`application_sdk.common.asset_serialization`, passing the app's declared
envelope and, unless the mapper already stamps them, `connection_name` and
`last_sync`.  The envelope must preserve the connector's released wire shape:
the call being replaced decides it.  `to_nested_bytes()` / `to_nested_dict()`
wrote relationship refs under `relationshipAttributes`, so that site pins
`EnvelopeShape.PYATLAN` (a deprecated one-cycle lever) rather than silently
flipping to the default `FLATTENED`; `to_atlas_format()` already wrote the
flattened shape, so `FLATTENED` preserves it.  Where the line needs a key the
model cannot hold, decode what `entity_bytes` produced and decorate that (the
`atlan-mysql-app` `map_table` shape).  The output still changes —
`connectionName` and the placeholder-guid strip now apply — so it is always
`"judgment"`.  A site whose
output is not an entity line at all (a `ConnectionRef` built from
`to_atlas_format`) gets an inline `# conformance: ignore[P052] <reason>`
instead.

P058 (an Atlas entity built as a raw `{"typeName": ..., "attributes": ...}`
dict and emitted — appended, extended, inserted, yielded, passed to
`entity_bytes` or returned from a `map_<entity>` mapper) is not auto-fixable.
The fix rebuilds the entity with the `pyatlan_v9.model.assets` creator for its
type and serializes it through `entity_bytes`, a semantic rewrite performed by
the `migrate-asset-modeling` skill (its `remediation_reference`).  It drafts a
proposal for human review and never auto-applies.  A type `pyatlan_v9` does not
model keeps its dict, which must carry top-level `"status": "ACTIVE"` on a
non-delete upsert, with an inline `# conformance: ignore[P058] <reason>` naming
the type.

### Requires

- `scope` — repository root path.
- `mode` — `"default"` or `"strict"`.
- `rule_ids` — optional list of exact rule IDs (propagated from the
  top-level entry). Forwarded verbatim into every runner invocation this
  area makes — the loop's detect calls and the suggest-only
  `detect-violations` calls alike — so a `--rule`-scoped run stays scoped
  here rather than silently widening to the whole series at this hop.
- `apply_unverifiable` — boolean, default `false`.  When `false`, behaviour is
  byte-identical to before this parameter existed: propose, never apply.  When
  `true`, the caller has accepted that **no gate can validate a P-series fix** and
  has taken responsibility for reviewing the result; see below for the two
  conditions that responsibility comes with.

### Continuity

Input-driven: re-render when any `*.py` file under `scope` changes.

### Execution

```prose
if apply_unverifiable:
  # Caller-accepted unverifiable mode.  The loop still runs both gates, but the
  # gates are BLIND here (see the note below), so passing them proves nothing.
  # Two conditions make this honest rather than a false green:
  #   1. every result is reported with classification = "unverifiable" (never
  #      "mechanical"), so no downstream consumer can mistake it for gate-verified;
  #   2. remediate-finding must populate `result.evidence` (see its Returns
  #      contract) with the source of the chosen value — a bound taken from
  #      the contract schema or a documented upstream limit, cited as a
  #      checkable path/identifier. An arbitrary bound is NOT a fix; return
  #      empty evidence and let the loop residue it un-applied.
  call detect-fix-recheck
    scope: scope
    series: "P"
    rule_ids: rule_ids
    mode: mode
    max_attempts: 5
    classification_override: "unverifiable"
    require_cited_evidence: true

else:
  # Suggest-only: detect, draft a fix per finding, route to residue WITHOUT
  # applying.  No gate can validate a P-series fix, so the human is the gate —
  # this area never mutates the working tree (contrast detect-fix-recheck, which
  # applies and keeps edits that pass their gates).
  let violations = call detect-violations
    scope: scope
    series: "P"
    rule_ids: rule_ids
    target: if mode == "strict" then "failing+warning" else "failing"

  for each finding in violations:
    let proposal = call remediate-finding
      finding: finding
      mode: mode

    # The proposal is recorded, never applied.  classification is always
    # "judgment" for P-series, so it lands in the human-review residue.
    add { finding, proposal } to residue with note "P-series suggest-only: proposed fix drafted for human review; NOT applied (no orthogonal gate validates a MaxItems bound or suppression)"
```

**The gates are blind here — this is why `apply_unverifiable` must be opt-in.**
P001's `orthogonal_gate` is `"tests"`, and `MaxItems` is a declarative marker that
is not runtime-enforced, so no behaviour changes with the bound: `recheck-narrowest`
is satisfied by *any* bound including an absurd one, and the test suite cannot
observe the difference.  A fix here therefore passes both gates whatever value it
picks.  Applying it is defensible only because the two conditions above replace the
gate with something a reviewer can actually check — a stated number and the source
it came from.  Never let a P-series result be reported as `"mechanical"`.

### Fix Prescription

_Read by `remediate-finding` when `finding.area == "prescriptions"`._

Drafts a **proposed** fix for human review.  This area is suggest-only: the
proposal is recorded in residue and **never applied** — see **Why suggest-only**
above.  `classification` is always `"judgment"` for all P-series rules.  This
applies to the `/remediate` loop only: the migration lane edits the working
tree, and its pull request is the proposal a person reviews.

- **P001 UnboundedContractFields** — two shapes, same rule.  Read the
  contract's fields around `finding.line` first, then decide.

  **Inspect for `Any` before touching the opt-out.**  Runtime
  `validate_payload_safety` refuses `Any` unconditionally — wrapping it in
  `MaxItems` does not make it acceptable.  Dropping `allow_unbounded_fields`
  while an `Any`-typed field remains raises `PayloadSafetyError` at
  class-definition time and the app will not import.  That is the edit that
  broke nine apps; do not draft it.

  **The opt-out does not govern unknown keys.**  `Input` drops keys the
  contract does not declare (logging which ones, once) whether or not
  `allow_unbounded_fields` is set — the flag only skips the payload-safety
  type check.  A contract that receives more args than it reads (an AE DAG
  node's `credential` / `credential_guid`) does **not** need the opt-out to
  tolerate them.  A justification that says it does is wrong; once every
  declared field is concretely typed, the opt-out comes off with nothing
  else changed.  Do not draft "keep the opt-out" for extra AE node args.

  **Narrowing a value type is a DATA change — diff the payloads, not just the
  types.**  `ledger-guard`, `validate_payload_safety` and an import check are
  all *structural*: they prove the retype is permitted, that the annotation is
  a legal payload type, and that the class defines.  **None of them proves
  that a payload the app receives today still validates.**  Replacing
  `dict[str, Any]` with `dict[str, str | int | bool | None]` silently rejects
  every inbound payload carrying a nested value, and that failure surfaces at
  submission or mid-run — never in a gate, and never in the re-detect.  A fix
  can clear the finding, keep the ledger byte-identical, import cleanly, pass
  the whole test suite, and still break every tenant whose stored credential
  has one nested key.

  So before drafting, enumerate the shapes the field actually carries, read
  out of the code rather than imagined:

  - **the field's parser / normalizer.**  The branches it takes
    (`isinstance(x, dict)`, `isinstance(x, str)`, a JSON-decode fallback) *are*
    the supported shapes, and its docstring usually lists them outright.
  - **its producers** — the generated `manifest.json` args, the handler, the
    integration and e2e fixtures, the local-dev payload.
  - **the sibling contracts on the same hop.**  If the `@task` contracts
    downstream already declare the narrow type, then a payload the entrypoint
    accepts is already dying one hop later, inside an activity, after the
    workflow has started.  The narrowing is then *aligning* the boundary, not
    restricting it — which is the strongest argument for the fix and is
    invisible unless you look for it.

  Then diff accept/reject across the change and put the result in the
  proposal, one row per shape.  A shape that goes from working to rejected is
  a **blocker** — widen the annotation until it passes, or the fix is wrong.
  A shape that moves from "fails mid-run" to "fails at submission" is an
  improvement, and saying so is what tells a reviewer the narrowing is safe.
  Writing "non-scalar values are now correctly rejected" without that table is
  an assumption wearing the costume of a verification.

  **Classify the class first.**  Generated (`app/generated/`) classes are
  fixed at their source; see step 7.  Entrypoint contracts (the `Input` and
  `Output` of an `@entrypoint` method, or of `async def run()` on a
  subclass of `App` or an SDK App class (for example `SqlApp`,
  `BaseMetadataExtractor`)) are recorded in the contract ledger, so a retype there
  is B005-guarded.  Task contracts are
  not in the ledger and can be narrowed freely.  The finding lists the fields
  this class declares that block removing the opt-out, those the check
  accepts that still bound nothing, and any whose type it cannot resolve;
  start from them.

  Then propose, in this order (cheapest wire-preserving fix first):

  1. **Nothing to fix: remove the opt-out.**  When the finding says every
     declared field is already payload-safe, deleting `allow_unbounded_fields`
     (or the `_allow_unbounded_fields` class attribute, here or on the mixin
     it comes from) is the whole fix.  This is the most common case, and suppressions often
     hide it behind a reason that is wrong ("the base's FilterMap is
     unbounded", "AE sends extra keys").  Import the module afterwards: a
     base or mixin outside this file may still carry an `Any`.

  2. **Drop an app-level override of an SDK base field.**  `connection`
     re-declared as `dict[str, Any]` over the base's `ConnectionRef`, or
     `include_filter` / `exclude_filter` as `dict[str, Any]` over
     `FilterMap | str`, is how most `Any` arrives.  Deleting the override
     inherits the safe type, keeps the wire shape, and is compatible under
     B005 by construction.  The SDK's `FilterMap` coercion accepts a list, a
     legacy string, and a one-level `APITree` tree.  It keeps two levels, so
     a tree the app reads deeper loses those levels: set
     `treeSelection = true` on the widget instead (step 3).

  3. **Use the SDK's own types, in the same outer shape.**
     | Field carries | Type it as |
     |---|---|
     | a connection | `ConnectionRef` (inherit it) |
     | credentials | `credential_guid` / `CredentialRef`: by reference, never inline across tasks |
     | `agent_json` | `AgentCredentialSpec` |
     | wizard metadata | a `BaseMetadataConfig` subclass, or a bounded `dict[str, str]` |
     | flat filters | `FilterMap` (`application_sdk.templates.contracts`) |
     | a tree-widget selection (`APITree` and similar) read below its second level | `TreeSelection` (`application_sdk.contracts.types`); generated contracts get it from `treeSelection = true` on the widget |
     | an extraction app's include/exclude filters as a tree | extend `TreeSelectionExtractionInput` (`application_sdk.templates.contracts`), whose filters are `TreeSelection \| str`; generated contracts get it from `treeSelection = true` on both filter widgets |
     | a dict with known keys | a small `BaseModel` with those fields |

     Absorb legacy wire shapes with a `@field_validator(..., mode="before")`
     normaliser rather than widening the annotation, and diff accept/reject
     (above) before proposing.

  4. **Bound a collection of safe values** with
     `Annotated[list[T], MaxItems(N)]` / `Annotated[dict[K, V], MaxItems(N)]`,
     only when `T` / `V` is already a legal payload type.  Every nested
     `dict` or `list` needs its own bound (a set or tuple of safe values
     passes the check as it is).  Choose `N` from the field's realistic
     cardinality and **state that assumption** in the proposal (for example,
     ~10000 entries ≈ ~1MB of JSON).  Add `from typing import Annotated` and
     `from application_sdk.contracts.types import MaxItems` if missing.

  5. **Move data that grows with the source system by reference.**  File
     lists, event batches and per-object results scale with the customer's
     data, so no `MaxItems` holds at 2MB for every tenant.  Write them to the
     object store and pass a `FileReference` (or a list of them, bounded), so
     only keys and counts cross the task boundary.

  6. **Retire a field nothing populates** — before concluding that an
     entrypoint-contract field is immovable, check whether it is *live*.  Grep the
     generated `manifest.json` `dag.<node>.inputs.args` for the field name and
     grep the repo for constructions of the contract.  A field absent from the
     manifest and constructed nowhere is dead weight (a defensive
     `getattr(input, "x", {})` at the read site is the usual tell).
     Retirement moves the ledger entry one status per merge, **in order**:
     mark it `Field(..., deprecated=True)` and regenerate the ledger
     (`active` → `deprecated`); in a later change mark it
     `Field(..., deprecated=True, json_schema_extra={"x-lifecycle": "sunset"})`
     and regenerate (`deprecated` → `sunset`); **then remove the field from
     source**.  An `active` field takes three merges; a field already
     `deprecated` takes the last two.  A skipped step fails: regeneration
     keeps an `active` entry `active` and B005 reports the skip, and
     `ledger-guard` refuses a hand-edited `active` → `sunset`.  B005 skips a
     sunset field only when it is *absent* from source, so marking it alone
     changes nothing, and an **unmarked** removal fires B005 at BLOCK tier.
     When several fields of one contract are being retired, move all of them
     through each step in the same change.  On a contract generated from
     `app.pkl`, the lifecycle is set in the Pkl source, and the
     contract-toolkit lifecycle docs govern removal; see them.  Never edit
     `app/generated/`.

  7. **Generated contract with `Any`: fix the source, never the file.**  The
     `contract/*.pkl` widget decides the shape, and the toolkit emits
     `dict[str, Any]` for widgets such as `APITree`.  For a tree widget, set
     `treeSelection = true`: the field generates as `TreeSelection`, and on an
     extraction app's `include-filter` / `exclude-filter` the class extends
     `TreeSelectionExtractionInput`.  Change the widget, or
     fix the toolkit's emission, and regenerate.  Do not hand-edit
     `app/generated/`, and do not keep a `post-generate` hook that re-inserts
     the opt-out.  When only the toolkit can fix it, say so in the proposal:
     the app cannot.

  **Not fixes, whatever the gate says.**  `object`, `JsonValue`, a bare
  `dict` / `list`, a recursive `TypeAliasType` with no bound
  (`TreeSelection` bounds every level), and a nested
  `BaseModel(extra="allow")` all pass `validate_payload_safety` while
  bounding nothing.  Propose one only as an owner's decision, named as such.
  A hand-rolled JSON union capped at a fixed nesting depth rejects any deeper
  live payload; prefer a JSON `str` the consumer parses when the shape is
  genuinely open.  Changing a `dict` the wire sends to a `str` (a
  `mode="before"` validator that JSON-encodes it) is not that case: it hides
  the shape from the check and bounds nothing.  A tree-widget selection has a
  known shape; type it `TreeSelection`.

  **Verify before proposing:** import the module; for an entrypoint-contract field
  run the `gen-contract-ledger` / `ledger-guard` commands shown under step 8;
  re-detect; and run
  `tools/migrate_v3/check_migration.py`, which fails on any remaining
  `allow_unbounded_fields=True`.  A proposal from steps 1–7 returns
  `outcome = "fix"`.

  8. **Keep the opt-out with a justified suppression** — the owner's call,
     reached only when 1–7 were tried and refused.

     **Do not assume a recorded field is frozen in source.**  `ledger-guard`
     refuses a change to a *recorded* `type`; `gen-contract-ledger` never
     deletes an entry and never rewrites a recorded type, so **narrowing the
     annotation in source leaves the ledger entry untouched and the guard
     passes**.  Verify, do not infer:

     ```bash
     uv run atlan-application-sdk-conformance gen-contract-ledger
     uv run atlan-application-sdk-conformance ledger-guard \
       --base-ref origin/main --ledger-path contract_schema.lock.json
     ```

     Only then propose `# conformance: ignore[P001] <reason>` on the
     declaration line, naming which steps were tried and what refused each.
     The directive keeps the gate green, but `check_migration` still fails on
     the opt-out, so the proposal must say it stays an open migration item for
     the owner.  Do **not** remove `allow_unbounded_fields`.  Return
     `outcome = "suppress"`.

  **Before returning `outcome = "fix"`: trace the field to its wire and to its
  consumers.**  A contract field is an interface with three sides, and the type
  is only one of them.  Narrowing it changes what the app *accepts* and what
  downstream code *receives*, neither of which the conformance gates observe —
  `recheck-narrowest` sees the finding clear and the test suite passes if
  nothing happens to cover the boundary.  Record each of these in `impact`:

  1. **What the wire sends.**  Find the field in the generated
     `manifest.json` (`dag.<node>.inputs.args`), then find the input that feeds
     it in `contract/app.pkl`.  The **widget class decides the shape** — e.g.
     `APITree` is declared `fixed type = "object"` in the contract toolkit, so
     it sends a nested JSON object, and a narrowed annotation that only accepts
     a flat mapping would reject a live payload.  The repo does not control this
     shape and cannot change it from the Python side.
  2. **What already normalises it.**  A `@field_validator(..., mode="before")`
     runs *before* validation, so it can absorb a shape difference the
     annotation would otherwise reject.  Widening that validator is usually how
     a field gets narrowed safely without touching the wire contract.  Say so
     in the proposal rather than leaving the reader to infer it.
  3. **Every consumer, and what it does with the value.**  Grep the field name
     across the repo.  Ask what each consumer *actually requires* — iteration
     and truth-testing (`if not x`, `for k in x`) behave identically for a dict
     and a list, whereas indexing or `.items()` does not.  A narrowing that
     preserves the operations the consumers perform is safe even when the
     concrete type changes.
  4. **Equivalence, demonstrated rather than argued.**  Run the pre-change and
     post-change paths over every shape the wire has carried — the widget's own
     output, a JSON string of it, an empty value, a malformed value, and any
     legacy shape the old validator explicitly handled — and compare the
     *consumer's* result, not the field's value.  Anything that decides scope
     (a filter deciding which assets a crawl covers) must produce an identical
     selection, because a silent change there widens or narrows a customer's
     crawl without failing anything.  Add those cases as tests in the same unit;
     the boundary was uncovered or the narrowing would not have been risky.

  Worth expecting: **the old path may be the broken one.**  In one run the
  pre-change validator turned a bare list into `{name: True}`, which the
  consumer then iterated — `TypeError: 'bool' object is not iterable`, raised in
  the task rather than as a validation error.  The narrowing fixed it as a side
  effect, and the old unit test had pinned the broken intermediate value without
  ever feeding it to the consumer.  If a shape crashes the legacy path, that is
  a finding to report in the proposal, not a mismatch to reconcile.

- **P002 CategoryFieldOverride** — a non-canonical subclass of `AppError` (or
  any of its categorical leaves) redeclares the `category` ClassVar in its
  own body.  Read the class definition around `finding.line`, then:

  1. Verify that the class inherits from a canonical leaf and that the parent's
     `category` value is semantically correct for this class's failure mode.
     (It almost always is — the redeclaration is typically a copy-paste artifact.)
  2. Delete the redeclaring `category` assignment from the class body.  The
     class will then inherit `category` from its canonical-leaf ancestor.

  If the redeclaring class appears to need a category that genuinely differs
  from its parent (i.e. it belongs under a different leaf), do **not** rename
  the field value — instead, note in residue that the class hierarchy may be
  wrong and name the leaf that better fits the semantic.

  The orthogonal test gate (`orthogonal_gate = "tests"`) validates the fix.

- **P003 ErrorCodePrefixMismatch** — a (transitive) subclass of an
  `application_sdk.errors` leaf either omits its own `code: ClassVar[str]`
  declaration or declares one that does not start with the leaf's category
  prefix.  The finding message names the leaf and the required prefix (e.g.
  `AuthError` → `AUTH_`).  Two cases:

  - **No `code` declaration** — add `code: ClassVar[str] = "<PREFIX>_<SUFFIX>"`
    to the class body (just below any docstring, or at the top of the body).
    Choose `<SUFFIX>` from the class name or its semantic intent: a class named
    `CredentialExpiredError` under `AuthError` becomes `AUTH_CREDENTIAL_EXPIRED`.
    Add `from typing import ClassVar` if not already imported.

  - **Code declared but wrong prefix** — if the value is otherwise sensible
    (e.g. `EXPIRED` instead of `AUTH_EXPIRED`), prepend the prefix.  If the
    value clashes with a different leaf's prefix (e.g. `INTERNAL_TIMEOUT` on an
    `AuthError` subclass), note in residue that the class may belong under the
    wrong leaf hierarchy.

  The orthogonal test gate (`orthogonal_gate = "tests"`) validates the fix.

**Orchestration-seam rules (P004–P007)** — also suggest-only; `classification`
is always `"judgment"`:

- **P004 DirectTemporalImport** (app) — the app imports `temporalio` directly.
  Draft a rewrite to the SDK seam by mapping the imported symbol:
  - workflow primitives `now`/`sleep`/`uuid4`/`wait_condition` and the
    interaction decorators `signal`/`query`/`update` (and `task` in place of
    `activity`) → `from application_sdk.app import …`;
  - `temporalio.client.Client` / `Client.connect(...)` and
    `temporalio.worker.Worker` → production boot through the SDK launcher
    (`application-sdk --mode worker|handler|combined`), local dev through
    `application_sdk.main.run_dev_combined`, and in tests the integration
    fixture kit (`application_sdk.testing.integration.fixtures`), which owns
    the client and the worker. A `create_temporal_client` / `create_worker`
    call fires P017 outside `tests/integration/`; see the
    `migrate-orchestration` skill;
  - a temporalio failure class → its `Temporal*` alias from
    `application_sdk.execution` (`TemporalApplicationError`,
    `TemporalTimeoutError`, `TemporalWorkflowFailureError`, …);
  - `temporalio.converter` data-converter use →
    `from application_sdk.execution import create_data_converter`.

  **Annotation:** if the only use of a `temporalio` symbol is to *annotate* a
  value the public seam returns (e.g. `Client` for the result of
  `create_temporal_client`), use `from application_sdk.execution import TemporalClient`
  (SDK 3.20.0). It is an alias of the temporalio type, not an opaque one, so
  the P007 leak stays open SDK-side; the app import is clean.

- **P005 PrivateOrchestrationInternalImport** (app) — the app reaches into an
  SDK-private module. Draft a rewrite to the public re-export when one exists:
  - `application_sdk.execution._temporal.worker.{create_worker,AppWorker}` →
    `application_sdk.execution.{create_worker,AppWorker}`;
  - `application_sdk.execution._temporal.backend.create_temporal_client` →
    `application_sdk.execution.create_temporal_client`;
  - `application_sdk.execution._temporal.converter.create_data_converter` →
    `application_sdk.execution.create_data_converter`.

  `create_data_converter_for_app` and `TemporalExecutorBackend` are public in
  `application_sdk.execution` since SDK 3.20.0.

  **No public twin — route to residue:** some internals have no public
  equivalent today (e.g. `PreflightGateInput`, `_resolve_gate_enforcement`).
  Do **not** invent a public import; note that the SDK must expose a public
  equivalent (or the app must drop the dependency).

- **P006 TemporalImportOutsideAdapter** (sdk) — `temporalio` is imported outside
  the `execution/_temporal/` adapter. The fix is a structural relocation of the
  Temporal usage behind the adapter, which no import rewrite can perform. Route
  to residue with a note that an SDK refactor is required. Do not attempt a
  mechanical edit.

- **P007 RawTemporalInPublicSurface** (sdk) — a public API re-exports or exposes
  a raw `temporalio` type. The fix is to wrap the value in an opaque SDK type (or
  stop re-exporting it) — a public-contract refactor. Route to residue with that
  guidance. Do not attempt a mechanical edit.

**Storage-seam rules (P008–P012, P044, P070)** — all suggest-only, scope=app,
WARN-tier;
`classification` is always `"judgment"`.  Read the full function/class context
around `finding.line` before drafting any proposal.

- **P008 FrameworkTransferInsideTask** — `self.upload(...)` or
  `self.download(...)` is called inside a `@task`-decorated method.
  `App.upload`/`download` are themselves framework tasks; nesting them violates
  Temporal's activity-within-activity constraint.  Draft a workflow restructure:
  - **Producing side**: remove the nested `self.upload()` call from the `@task`
    method; return the data (or a local file path) to the workflow layer instead.
    The workflow layer calls `App.upload()` as a separate task and passes the
    resulting `FileReference` onward.
  - **Consuming side**: accept a `FileReference` input field rather than calling
    `self.download()` inside the task body; the workflow layer calls
    `App.download()` before scheduling the task.
  Do not attempt a mechanical rewrite — the topology change requires
  understanding the full workflow.  Draft the refactored shape and route to
  residue.

- **P009 ManualObjectStoreConstruction** — app code constructs a cloud client or
  object store directly: `boto3.client(...)`, `S3Store(...)`, `GCSStore(...)`,
  `AzureStore(...)`, or any `create_store_from_binding*(...)` call.  The SDK
  provides a correctly routed store (including SDR mode) via
  `get_infrastructure().storage` (import from `application_sdk.infrastructure.context`).
  Draft a replacement that obtains the store through the SDK seam.  If the
  original construction passes configuration parameters (region, endpoint,
  credentials) that may not be available through the SDK, note those in residue
  as a follow-up for the SDK team — do not silently drop them.

- **P010 ManualFileReferenceConstruction** — a `FileReference(...)` constructor
  call sets SDK-owned durability fields: `storage_path`, `is_durable`, or
  `file_count`.  These are populated by the activity interceptor at persist time;
  setting them manually bypasses the persist/materialize contract.  Draft a fix
  that removes the SDK-managed fields from the constructor, leaving only
  caller-owned fields (e.g. `name`, `file_type`, metadata).  If the intent is to
  produce a pre-materialized `FileReference` from a known cloud URI, note in
  residue that the SDK may need a factory (`FileReference.from_uri(...)` or
  similar) — do not silently omit the URI.

- **P011 RawBytesInContract** — a `bytes`, `bytearray`, or `memoryview` field
  on an `Input`/`Output` contract embeds raw binary data across the Temporal
  payload boundary and risks hitting the 2 MB limit.  Draft a `FileReference`
  replacement:
  - **Producing side**: write the bytes to a local temp file, call `App.upload()`
    to transfer it, put the resulting `FileReference` in the contract field.
  - **Consuming side**: receive the `FileReference`, call `App.download()` to
    materialize the file, then read the local bytes.
  If the data is demonstrably ≤ 1 KB and truly inline (not file-like), propose
  a `str` field (base64-encoded bytes) with a `# conformance: ignore[P011]`
  suppression and state the size justification explicitly.

- **P012 FilePathStringInContract** — a `str` field whose name or docstring
  signals a filesystem path (`input_path`, `output_dir`, `file`, `directory`,
  etc.) carries a worker-local reference that is invalid on a different worker.
  Draft a `FileReference` replacement using the same producing/consuming pattern
  as P011.  If the path is always an object-store URI (not a worker-local path),
  propose renaming the field to clarify the semantics (e.g. `storage_uri`) and
  suppressing P012 with justification; state why the value is stable across
  workers.

- **P044 DirectStoragePrefixTransfer** — app code calls
  `storage.upload_prefix(...)` / `download_prefix(...)`, moving a whole prefix
  itself instead of declaring the data on the contract.  These are real SDK
  functions, so this is not P009's build-your-own-store shape; it is the
  sanctioned seam used one level below the storage contract.  Draft a proposal
  that names which of the two supported paths applies, because they are not
  interchangeable:
  - **task-to-task data** — replace with a `FileReference` field on the contract
    (same producing/consuming pattern as P011/P012).  The interceptor persists
    it after the producing task and materialises it before the consuming one,
    with a per-file SHA-256 sidecar; that is what makes a partial transfer
    detectable, which a directory-level non-emptiness check cannot do.
  - **phase or app hand-off** — replace with `App.upload()` / `App.download()`
    **hoisted to `run()` or the `@entrypoint`**, one call per phase.  State this
    explicitly in the proposal: leaving the call where the prefix call sat is a
    `@task` body, and `App.upload`/`download` are themselves framework tasks, so
    an in-place substitution trades a P044 finding for a P008 one.  Never
    propose that.
  If the transfer is a genuine bulk sync with no contract boundary to hang a
  reference on (a state directory synced wholesale, a one-off migration script),
  propose an inline `# conformance: ignore[P044] <reason>` instead and say why
  no contract boundary exists.  Do not propose a fix that merely moves the
  prefix call to a different module — the finding is about the level of the
  abstraction, not its location.

- **P070 SmallObjectReadWrittenToFile** — the result of `get_bytes` /
  `get_json` (or `CloudStore.get_bytes`) is written straight into a local
  file: a file download done through memory.  Those readers are for small
  objects; they hold the whole object in memory, outside the transfer budget,
  and skip the `.sha256` sidecar check.  Draft a replacement of the read and
  the write with one `await download_file(key, local_path=<the same path>)`
  (`download_file_chunked` for GB-class objects).  For a `CloudStore`, use
  `await store.download(key=..., output_dir=<its directory>)`: it returns a
  `list[Path]`, one entry for a single key, named after the key's last
  segment, so take `paths[0]` (and move it if the original wrote to a
  different file name) before using it as a path.  Keep the original's
  handling of a missing key.  The module-level `get_bytes` / `get_json`
  return `None` on a miss while `download_file` raises
  `StorageNotFoundError`, so a `None` check there becomes a typed `except`.
  `CloudStore.get_bytes` already raises `StorageNotFoundError` on a miss, so
  existing handling of that error around it carries over unchanged.  If the
  written file only feeds another task in the run, say it is a hand-off and
  propose a `FileReference` instead (same pattern as P011/P012).  Propose
  `# conformance: ignore[P070] <reason>` only for a small payload that must
  be materialised as-is, and state its size bound.

**Typed-boundary / contract-modeling rules (P013–P015, P059)** — migration rules
(`autofixable = false`), scope=app; `classification` is always `"judgment"`.
For P013, P014 and P059 the lane applies nothing: return
`not_remediable = true` with a `migration_brief`.  P015 is fixed in the same
edit as P001 on the same field: see **Contract fields (P001 + P015)** below.
Backed by `suite.checks.prescriptions`.

- **P013 UntypedEntrypointBoundary** (BLOCK) — an `@entrypoint` method, or an
  `async def run()` on an `App` subclass (the implicit entrypoint), has an
  input parameter or return annotation that is missing, a primitive/container
  (`dict`, `list`, `str`, `Any`, `dict[str, str]`, …), or an in-tree class that
  does not reach `Input` / `Output` (a plain `pydantic.BaseModel`, a
  dataclass).  A class the checker cannot find in the scanned tree is not
  flagged.  Target shape, from `atlan-metabase-app` `app/connector.py`:
  `async def extract_metadata(self, input: MetabaseInput) -> MetabaseOutput`,
  both sides SDK contract subclasses.  The brief names the new (or re-based)
  `Input` / `Output` classes and every caller that builds the old payload.  The
  runtime decorator already rejects these at import, so a shipped violation
  crash-loops the worker.  For the human reading the brief (in the `atlanhq/application-sdk` repo, not shipped with this package): `.claude/skills/upgrade-v3` Phase 2b;
  `docs/concepts/contracts.md` (Input and Output).

- **P014 UntypedTaskBoundary** (BLOCK) — the same check on a `@task` method's
  input parameter and return annotation.  Target shape, from
  `atlan-openapi-app` `app/connector.py`: each task has its own pair, e.g.
  `extract_spec(self, input: ExtractSpecInput) -> ExtractSpecOutput`.  The brief
  names the per-task `Input` / `Output` pair and the call sites in `run()` /
  the entrypoint that pass the old dict or string.  Same import-time rejection
  and pointers as P013.

- **P015 UnmodeledBoundedContractField** (WARN) — a field on an `Input` /
  `Output` contract is a dict of primitives or a container of `Any` (a bare
  `list` / `set` / `dict` counts as `Any`), bare or bounded
  (`Annotated[dict[str, str], MaxItems(N)]`).  For a container of payload-safe
  primitives, the bound satisfies payload safety without an opt-out, but the
  keys and values still have no schema.  A bound never makes `Any` safe:
  `Annotated[dict[str, Any], MaxItems(N)]` still raises `PayloadSafetyError`
  without the opt-out and is still a P001 finding — replace the `Any` first
  (see P001 above).  Containers of a typed class
  (`list[FooModel]`, `dict[str, FooModel]`) are exempt.  Lists and sets
  of a scalar primitive (`str`, `int`, `float`, `bool`, `bytes`) or a
  `Literal`, optional items included, such
  as `list[str]`, `Annotated[set[int], MaxItems(N)]` or `list[list[str]]`,
  are exempt too: they have no keys to model.  The target shape depends on
  the key set, read off the writers.  **Fixed keys** (the app writes a literal
  key set): one typed field per key on the contract itself.  Context passed
  to a task, from `atlan-metabase-app` `app/contracts.py`:
  `TransformTaskInput.connection_qualified_name: str = ""` and
  `connection_name: str = ""`; per-type counts on an `Output`, from
  `atlan-openapi-app` `app/contracts.py`:
  `OpenAPIConnectorOutput.api_spec_count: int = 0` and
  `api_path_count: int = 0` (the SDK `ExtractionOutput` does the same with
  `tables_extracted`, `columns_extracted`, …).  **Open keys with a structured
  value**: a bounded dict of a model with declared fields, from
  `atlan-metabase-app` `app/contracts.py`:
  `residual_files: Annotated[dict[str, FileReference], MaxItems(16)]`
  (a model with no fields and `extra="allow"` bounds nothing: see P001 "Not
  fixes"; a tree-widget selection is `TreeSelection`); keep the `MaxItems` bound:
  payload safety still requires it on the container.  The brief names the
  fields and lists every reader and writer of the old field.  On a ledgered
  contract (P001 above, "Classify the class first"), add the typed fields
  under new names with defaults, move every writer and reader onto them,
  then retire the old one through P001 step 6.  A contract used only by
  `@task` methods, and not inherited by a ledgered contract, changes in
  place.
  When the key set is genuinely open and the values are plain, propose
  `# conformance: ignore[P015] <reason>` instead.  For the human reading the brief (in the `atlanhq/application-sdk` repo, not shipped with this package):
  `docs/concepts/contracts.md` (Payload Safety, MaxItems).

- **P059 JsonEncodedContractField** (WARN) — a `str` or `list[str]` field on
  an `Input` / `Output` contract holds JSON text: app code writes it with
  `json.dumps` / `model_dump_json` or reads it back with `json.loads` /
  `model_validate_json`.  The finding names the first evidence site.  Payload
  safety and P015 grade only the declared `str`, so the shape and size of the
  value pass unchecked; packing a dict into a string is also how an app gets a
  `dict[str, Any]` past P001.  The brief reads the decoded shape off the
  encoder (the dict or model that goes into `json.dumps`) and every decoder,
  proposes a `BaseModel` for it (`list[Model]` for a list of records, bounded
  with `MaxItems`), and lists every writer and reader to rewrite.  A value that
  grows with the source goes in a `FileReference` instead.  On a field in the
  contract ledger, add the typed field under a new name and retire the old one.
  Propose `# conformance: ignore[P059] <reason>` only when a system outside the
  app needs the value as JSON text.

**Contract fields (P001 + P015)** — how the migration lane fixes both rules.
The lane edits the files: change the code, do not only describe a change.  The
suggest-only rule above is for the `/remediate` loop, not for the lane.
P015 on a field and P001 on its class are one edit: type each field the P001
finding lists, then remove the opt-out last, once the class's fields are all
payload-safe.  A P001 finding marked `atlan/safeSwap` with id
`remove-noop-optout` is that last step with nothing else to check: delete
`find` from the class line.

1. **Read each field's writers and readers first** (P001 "Narrowing a value
   type is a DATA change"): the producers, the generated `manifest.json` args,
   and every read.  Then pick the after-shape by what the field carries:

   | Field carries | After-shape |
   |---|---|
   | a re-declaration of an SDK base field (`connection`, `include_filter`, `exclude_filter`) | delete the override; the base type stays |
   | filters on a contract the app declares | `FilterMap \| str` when readers go two levels deep at most; `TreeSelection \| str` when they read deeper; an `ExtractionInput` subclass read deeper extends `TreeSelectionExtractionInput`; on a generated contract, `treeSelection = true` on both filter widgets |
   | a connection | `ConnectionRef` (from `atlan-metabase-app` `app/contracts.py`: `connection: ConnectionRef = Field(default_factory=ConnectionRef)`) |
   | credentials | `credential_guid` or `CredentialRef`, resolved inside the task; `agent_json` is `AgentCredentialSpec`.  The P053 fix on the same code moves with it |
   | wizard form state (`metadata`) | a `BaseMetadataConfig` subclass declaring the keys the app reads |
   | a whole-payload dict passed between tasks (workflow args, `config`, `extra`) | one typed field per key the task reads, with the current default; a key nothing reads is not carried |
   | a dict whose writers use a literal key set | one typed field per key (per-type counts: `<type>_extracted: int = 0`, like the SDK `ExtractionOutput`) |
   | a list of records | a `BaseModel` record with the keys the readers use, in `Annotated[list[Record], MaxItems(N)]` where `N` is the producer's own cap (a fetch limit or batch size constant in the app, cited by name); with no cap in the code, a `FileReference` (P001 step 5) |
   | a list of `FileReference` | `Annotated[list[FileReference], MaxItems(N)]` (from `atlan-openapi-app` `app/contracts.py`: `spec_files: Annotated[list[FileReference], MaxItems(1000)]`), or one `FileReference` to the directory that holds them |
   | open keys with plain values (keys come from the source system, not from the app) | keep the type; `# conformance: ignore[P015] open key set from the source system: <what the keys are>` |
   | nothing: no producer sends it and nothing constructs it | retire it (P001 step 6) |

2. **Where the class lives decides how it changes.**  A task contract changes
   in place.  A ledgered contract (P001 "Classify the class first") also
   changes in place when B005 accepts the retype: a widening, or `Any`
   replaced by a concrete type in the same outer shape
   (`dict[str, Any]` → `dict[str, str]`).  Any other retype on a ledgered
   contract (`dict` → a model, one dict → several fields) keeps the old field:
   add the typed fields under new names with defaults, move every writer and
   reader onto them, and mark the old field `deprecated=True` in the same
   change (retirement step 1).  A generated contract changes at its
   `contract/*.pkl` source only.
3. **Never drop a payload shape a producer sends today.**  When the diff of
   accept/reject (P001 "Narrowing a value type is a DATA change") shows one,
   widen the type (a union of bounded safe types) or add a
   `@field_validator(..., mode="before")` that maps the old shape onto the
   new type, until every live shape passes.
4. **Remove the opt-out last**, only when the class's own P001 finding would
   list no field, and import the module afterwards.  A class that inherits
   the opt-out (its P001 message says so) is fixed with the class that sets it.

Each default keeps what the app does today, or names the one change it makes
in `pr_note`.  A row with `block` is an owner decision: such a site waits for
the person the `brief` asks.

```decided-defaults
{"rule": "P001", "fix_shape": "remove-noop-optout", "decision": "Delete the allow_unbounded_fields=True keyword (or the _allow_unbounded_fields attribute) from a class whose P001 finding says every field it declares is already payload-safe; import the module afterwards. A base or mixin outside the file that still has an unsafe field is fixed first.", "why": "The opt-out is read only when the class is defined (validate_payload_safety); with every field safe the class is the same, and Input drops undeclared keys with or without it.", "interface": false}
{"rule": "P001", "fix_shape": "delete-dead-class", "decision": "Delete a contract class that nothing constructs, annotates or subclasses (tests included), with tests that only cover it.", "why": "Code no path runs changes no behaviour; keeping it keeps an opt-out nobody needs.", "interface": false}
{"rule": "P001", "fix_shape": "drop-sdk-override", "decision": "Delete the app's re-declaration of a field its SDK base already types (connection: ConnectionRef; include_filter / exclude_filter: FilterMap | str, or TreeSelection | str on a TreeSelectionExtractionInput). Readers keep working when they read at most the depth the base type keeps; otherwise use filter-tree-extraction-input.", "why": "The base type accepts the same wire payload the override did and is compatible with the contract ledger by construction."}
{"rule": "P015", "fix_shape": "drop-sdk-override", "decision": "Delete the app's re-declaration of a field its SDK base already types (connection: ConnectionRef; include_filter / exclude_filter: FilterMap | str, or TreeSelection | str on a TreeSelectionExtractionInput). Readers keep working when they read at most the depth the base type keeps; otherwise use filter-tree-extraction-input.", "why": "The base type accepts the same wire payload the override did and is compatible with the contract ledger by construction."}
{"rule": "P001", "fix_shape": "filter-tree-selection", "decision": "Filters on a contract the app declares that readers walk below the second level: type them TreeSelection | str. Filters read at most two levels deep take FilterMap | str.", "why": "TreeSelection keeps every level of the tree the widget sends and bounds each level; FilterMap keeps two levels."}
{"rule": "P001", "fix_shape": "filter-tree-extraction-input", "decision": "Filters of an extraction contract that readers walk below the second level: on a generated contract set treeSelection = true on both filter widgets in contract/app.pkl and regenerate (the class then extends TreeSelectionExtractionInput); on a hand-written ExtractionInput subclass, extend TreeSelectionExtractionInput instead. Delete the app's filter override either way.", "why": "TreeSelectionExtractionInput types include_filter / exclude_filter as TreeSelection | str, which keeps the whole tree the widget sends."}
{"rule": "P015", "fix_shape": "filter-tree-selection", "decision": "Filters on a contract the app declares that readers walk below the second level: type them TreeSelection | str. Filters read at most two levels deep take FilterMap | str.", "why": "TreeSelection keeps every level of the tree the widget sends and bounds each level; FilterMap keeps two levels."}
{"rule": "P015", "fix_shape": "filter-tree-extraction-input", "decision": "Filters of an extraction contract that readers walk below the second level: on a generated contract set treeSelection = true on both filter widgets in contract/app.pkl and regenerate (the class then extends TreeSelectionExtractionInput); on a hand-written ExtractionInput subclass, extend TreeSelectionExtractionInput instead. Delete the app's filter override either way.", "why": "TreeSelectionExtractionInput types include_filter / exclude_filter as TreeSelection | str, which keeps the whole tree the widget sends."}
{"rule": "P015", "fix_shape": "fixed-keys-to-fields", "decision": "A dict whose writers use a literal key set, on a task contract: one typed field per key with the value's current type and an empty default, set by every writer and read by every reader; delete the helper that built the dict. Keys nothing reads are not carried. On a ledgered contract, follow step 2 (in place only when B005 accepts the retype; otherwise a new field and retirement step 1 for the old one).", "why": "The same values cross the task boundary under declared names; no key the app reads is lost."}
{"rule": "P015", "fix_shape": "counts-to-fields", "decision": "Per-type counts with a fixed key set: one int field per key, default 0, named <type>_extracted or the name the readers already use. On a ledgered Output also keep the old dict, filled as today and marked deprecated=True (retirement step 1); on a task Output replace it.", "why": "Readers get the same numbers; the ledgered field retires one status per merge as B005 requires."}
{"rule": "P001", "fix_shape": "retire-dead-field", "decision": "A field no producer sends (absent from manifest.json args) and nothing constructs: on a task contract delete it; on a ledgered contract mark it Field(..., deprecated=True) and regenerate the ledger (retirement step 1), all such fields of the contract in the same change.", "why": "Nothing fills the field today, so retiring it changes no value any reader sees."}
{"rule": "P015", "fix_shape": "retire-dead-field", "decision": "A field no producer sends (absent from manifest.json args) and nothing constructs: on a task contract delete it; on a ledgered contract mark it Field(..., deprecated=True) and regenerate the ledger (retirement step 1), all such fields of the contract in the same change.", "why": "Nothing fills the field today, so retiring it changes no value any reader sees."}
{"rule": "P001", "fix_shape": "credentials-by-reference", "decision": "A task input that carries resolved credentials inline takes credential_guid or a CredentialRef instead, and the task resolves it itself (await self.context.resolve_credential_raw_or_inline or the app's existing resolver). The inline field is retired (retire-dead-field) once no caller sets it.", "why": "The task gets the same credential values; secrets stop crossing Temporal history."}
{"rule": "P015", "fix_shape": "credentials-by-reference", "decision": "A task input that carries resolved credentials inline takes credential_guid or a CredentialRef instead, and the task resolves it itself (await self.context.resolve_credential_raw_or_inline or the app's existing resolver). The inline field is retired (retire-dead-field) once no caller sets it.", "why": "The task gets the same credential values; secrets stop crossing Temporal history."}
{"rule": "P001", "fix_shape": "connection-ref", "decision": "A connection carried as a dict becomes connection: ConnectionRef = Field(default_factory=ConnectionRef) (inherit it when the SDK base declares it). Move every reader from dict access (connection[\"attributes\"][\"qualifiedName\"], .get(...)) to attributes (connection.attributes.qualified_name); where the dict is passed on, pass connection.model_dump(by_alias=True). If a producer can send qualifiedName as null, the site is narrow-drops-shape. On a ledgered contract, follow step 2 (in place only when B005 accepts the retype; otherwise a new field and retirement step 1 for the old one).", "why": "ConnectionRef mirrors the AE connection payload and keeps unknown fields (extra=\"allow\"), so every payload the app accepts today still validates and readers get the same values."}
{"rule": "P015", "fix_shape": "connection-ref", "decision": "A connection carried as a dict becomes connection: ConnectionRef = Field(default_factory=ConnectionRef) (inherit it when the SDK base declares it). Move every reader from dict access (connection[\"attributes\"][\"qualifiedName\"], .get(...)) to attributes (connection.attributes.qualified_name); where the dict is passed on, pass connection.model_dump(by_alias=True). If a producer can send qualifiedName as null, the site is narrow-drops-shape. On a ledgered contract, follow step 2 (in place only when B005 accepts the retype; otherwise a new field and retirement step 1 for the old one).", "why": "ConnectionRef mirrors the AE connection payload and keeps unknown fields (extra=\"allow\"), so every payload the app accepts today still validates and readers get the same values."}
{"rule": "P001", "fix_shape": "metadata-config", "decision": "Wizard form state carried as a dict becomes a BaseMetadataConfig subclass that declares, with the current types and empty defaults, every key the app reads; readers move from dict access to attributes. A metadata dict nothing reads is retire-dead-field. On a ledgered contract, follow step 2 (in place only when B005 accepts the retype; otherwise a new field and retirement step 1 for the old one).", "why": "BaseMetadataConfig keeps undeclared keys (dict-like base), so the payload the app accepts today still validates; the keys the app reads get a declared type."}
{"rule": "P015", "fix_shape": "metadata-config", "decision": "Wizard form state carried as a dict becomes a BaseMetadataConfig subclass that declares, with the current types and empty defaults, every key the app reads; readers move from dict access to attributes. A metadata dict nothing reads is retire-dead-field. On a ledgered contract, follow step 2 (in place only when B005 accepts the retype; otherwise a new field and retirement step 1 for the old one).", "why": "BaseMetadataConfig keeps undeclared keys (dict-like base), so the payload the app accepts today still validates; the keys the app reads get a declared type."}
{"rule": "P001", "fix_shape": "record-list", "decision": "A list of records passed between tasks becomes Annotated[list[Record], MaxItems(N)], where Record is a BaseModel with the keys the readers use (current types, defaults where a key can be missing) and N is the producer's own cap (a fetch limit or batch-size constant in the app, cited by name in the PR). With no cap in the code, write the records to the object store and pass a FileReference. On a ledgered contract, follow step 2 (in place only when B005 accepts the retype; otherwise a new field and retirement step 1 for the old one).", "why": "The same records cross the boundary, now with declared keys; the bound is a limit the producer already enforces, not a guess."}
{"rule": "P015", "fix_shape": "record-list", "decision": "A list of records passed between tasks becomes Annotated[list[Record], MaxItems(N)], where Record is a BaseModel with the keys the readers use (current types, defaults where a key can be missing) and N is the producer's own cap (a fetch limit or batch-size constant in the app, cited by name in the PR). With no cap in the code, write the records to the object store and pass a FileReference. On a ledgered contract, follow step 2 (in place only when B005 accepts the retype; otherwise a new field and retirement step 1 for the old one).", "why": "The same records cross the boundary, now with declared keys; the bound is a limit the producer already enforces, not a guess."}
{"rule": "P001", "fix_shape": "^filter-tree-selection$", "block": "TreeSelection needs atlan-application-sdk 3.44.0 or later, and the app locks an older one.", "brief": "Raise this app's atlan-application-sdk lock to 3.44.0 or later; the filter fix follows.", "requires": {"package": "atlan-application-sdk", "min": "3.44.0"}}
{"rule": "P001", "fix_shape": "^filter-tree-extraction-input$", "block": "TreeSelectionExtractionInput (and treeSelection = true on a generated extraction contract) needs atlan-application-sdk 3.48.0 or later, and the app locks an older one.", "brief": "Raise this app's atlan-application-sdk lock to 3.48.0 or later; the filter fix follows.", "requires": {"package": "atlan-application-sdk", "min": "3.48.0"}}
{"rule": "P015", "fix_shape": "^filter-tree-selection$", "block": "TreeSelection needs atlan-application-sdk 3.44.0 or later, and the app locks an older one.", "brief": "Raise this app's atlan-application-sdk lock to 3.44.0 or later; the filter fix follows.", "requires": {"package": "atlan-application-sdk", "min": "3.44.0"}}
{"rule": "P015", "fix_shape": "^filter-tree-extraction-input$", "block": "TreeSelectionExtractionInput (and treeSelection = true on a generated extraction contract) needs atlan-application-sdk 3.48.0 or later, and the app locks an older one.", "brief": "Raise this app's atlan-application-sdk lock to 3.48.0 or later; the filter fix follows.", "requires": {"package": "atlan-application-sdk", "min": "3.48.0"}}
{"rule": "P001", "fix_shape": "^keep-opt-out$", "block": "Every wire-preserving fix was tried and refused (P001 step 8); keeping the opt-out is the owner's last resort.", "brief": "Keep allow_unbounded_fields with '# conformance: ignore[P001] <reason>' naming what was tried, or accept the payload change?"}
{"rule": "P015", "fix_shape": "open-keys-ignore", "suppress": true, "reason": "open key set from the source system", "decision": "A dict whose keys come from the source system (per catalog, per partition, per entity name) and whose values are plain: keep the type and add '# conformance: ignore[P015] open key set from the source system: <what the keys are>' on the field line. Only when no writer uses a literal key set.", "why": "The guide's end state when the key set is genuinely open and the values are plain; a typed field per key cannot exist."}
{"rule": "P001", "fix_shape": "widen-to-live-shapes", "decision": "When the accept/reject diff shows a payload shape a producer sends today that the new type would reject, widen the type (a union of bounded safe types) or add a @field_validator(..., mode=\"before\") that maps the old shape onto the new type, until every live shape passes.", "why": "A shape that goes from working to rejected is a blocker in the guide; widening keeps every payload the app accepts today."}
{"rule": "P015", "fix_shape": "widen-to-live-shapes", "decision": "When the accept/reject diff shows a payload shape a producer sends today that the new type would reject, widen the type (a union of bounded safe types) or add a @field_validator(..., mode=\"before\") that maps the old shape onto the new type, until every live shape passes.", "why": "A shape that goes from working to rejected is a blocker in the guide; widening keeps every payload the app accepts today."}
```

**Typed-boundary read rule (P026)** — suggest-only, scope=app, WARN-tier;
`classification` is always `"judgment"`.  Backed by
`suite.checks.prescriptions`.

- **P026 GetattrOnTypedContractField** — inside an `@entrypoint` or `@task`
  method, `getattr(param, "field", default)` reads a field of a param whose
  annotation is not a primitive.  The detector unwraps `X | None` /
  `Optional[X]` on purpose and does not check that the class is a contract,
  that the field is declared, or that the param is unchanged, so check each
  condition yourself.  Draft `param.field` only when **all** of these hold:
  - the annotation resolves to a pydantic `Input` / `Output` contract;
  - `field` is declared on that class or inherited, including from the SDK
    base contracts, under that attribute name (a pydantic alias is not an
    attribute: `getattr(input, "specUrl", d)` on `spec_url = Field(alias="specUrl")`
    goes to residue);
  - the annotation is not Optional (`X | None` / `Optional[X]`);
  - the model is not `extra="allow"` with the read relying on an extra key;
  - the param is not rebound in the function, no `del param.field` (or
    `delattr`) removes `field` from the instance before this read, and no
    nested function shadows it.

  Then the read is identical, because pydantic fills every declared field and
  the default never fired.  Otherwise route to residue with the proposed
  shape.  For an undeclared `field` the note is: "the contract drift already
  happened: declare the field if a sender sends it (generated manifest args or
  a constructor in the repo), else replace the read with the default value".

  `param.field` is not `getattr` with the default removed.  It raises where
  `getattr` returned the default for: a `None` param; an undeclared field; an
  absent extra; a `TypedDict` annotation (a plain dict at runtime, so every
  attribute read fails); a property that raises `AttributeError`; an
  instance built with `model_construct()`, which skips validation and leaves a
  required field unset when it is not passed; and an instance whose field was
  removed with `del` (the models are mutable).  A site in any of these cases
  goes to residue.  Mirror
  `atlan-openapi-app` `app/connector.py` (`extract_spec` reads
  `input.spec_url`).  Cite as evidence the contract class and the line that
  declares `field`.

**Entrypoint-conformance rules (P017–P018)** — migration rules
(`autofixable = false`), scope=app, WARN-tier; `classification` is always
`"judgment"`.  The lane applies nothing: return `not_remediable = true` with a
`migration_brief`.  Backed by `suite.checks.entrypoint`, which scans test files
too.

- **P017 ManualWorkerBootstrap** (WARN) — the app calls `create_worker(...)`,
  `create_temporal_client(...)` or `AppWorker(...)` from
  `application_sdk.execution`; imports removed v2 boot surface
  (`application_sdk.worker`, `application_sdk.application`,
  `application_sdk.clients.temporal`); or calls `setup_workflow` /
  `start_workflow` / `start_worker` on `self`, `app` or an SDK-imported name.
  Target shape, from `atlan-mysql-app` `app/run_dev.py`: `main()` is one
  `await run_dev_combined(MySQLApp, ...)`, and nothing under `app/` builds a
  worker or client; production boots through the base-image CLI
  (`application-sdk --mode worker|combined --app module:ClassName`).  The brief
  names the boot file to delete or collapse onto `run_dev_combined` and the
  `ATLAN_APP_MODULE` / CLI wiring it needs.  Exemption: files under
  `tests/integration/` are exempt from the construction and lifecycle calls
  (the harness needs a worker handle), but not from the v2 imports.  For the human reading the brief (in the `atlanhq/application-sdk` repo, not shipped with this package):
  `.claude/skills/upgrade-v3` Phase 2b step 3; `docs/concepts/entry-points.md`
  (`run_dev_combined()`, Worker Auto-Discovery).

- **P018 ManualServerBootstrap** (WARN) — the app constructs `FastAPI(...)`,
  `uvicorn.Server(...)` / `uvicorn.Config(...)`, calls `uvicorn.run(...)`, or
  calls `setup_server` / `start_server` / `include_router` on `self`, `app` or
  an SDK-imported name.  Target shape, from `atlan-openapi-app`
  `app/run_dev.py`: the HTTP surface comes from the same
  `run_dev_combined(OpenAPIConnector, ...)` call as the worker; HTTP surface
  is `@entrypoint` methods triggered by
  `POST /workflows/v1/start?entrypoint=<name>`.  The brief lists each
  hand-rolled route and which `@entrypoint` or SDK handler endpoint replaces
  it.  No `tests/integration/` exemption for this rule.  For the human reading the brief (in the `atlanhq/application-sdk` repo, not shipped with this package):
  `docs/concepts/server.md`, `docs/concepts/entry-points.md` (HTTP dispatch).

**Client-seam rule (P019)** — suggest-only, scope=both, WARN-tier;
`classification` is always `"judgment"`.  Read the full function/class context
around `finding.line` before drafting any proposal — the proposal is a
**suggestion left to the developer's call**, never auto-applied.

- **P019 RawHttpToAtlan** — a raw HTTP call (`httpx`/`requests`/`aiohttp`/`urllib`)
  targets an Atlan service: its URL carries `/api/meta` (Atlas) or `/api/service`
  (Heracles).  `pyatlan` is the supported client and a core dependency; the SDK
  exposes it through `application_sdk.credentials`.  Draft a proposal in two parts:

  1. **Obtain the client through the SDK seam** (never hand-roll one):
     - inside an `App` subclass →
       `client = await self.get_or_create_async_atlan_client(credential)`
       (the `AtlanClientMixin`);
     - ad-hoc / outside an App →
       `client = create_async_atlan_client(cred)`
       (`from application_sdk.credentials import create_async_atlan_client`).

  2. **Replace the raw call with the matching pyatlan surface**, mapped by the
     endpoint marker in the flagged URL:
     - `…/api/meta/entity/…` (get an asset) →
       `await client.asset.get_by_guid(...)` / `get_by_qualified_name(...)`;
     - `…/api/meta/…` search / typedefs →
       `client.asset.search(FluentSearch…)`, `client.typedef.get(...)`;
     - `…/api/service/…` (workflows, packages, admin) →
       the matching pyatlan surface (`client.workflow…`, admin/token clients).
     If the offending call constructed a client object directly
     (`httpx.AsyncClient(base_url="…atlan…")`), the proposal is to delete it and
     obtain the pyatlan client from the seam in step 1.

  **No pyatlan equivalent — route to residue, do not fabricate a call:** if the
  endpoint has no pyatlan method (raise it with the SDK team), propose an inline
  `# conformance: ignore[P019] <reason>` instead, where the justification names
  the missing surface.  Either way the proposal is recorded for the developer to
  apply or reject; this area never mutates the working tree.

**Client-lifecycle rules (P056/P057)** — suggest-only, scope=app, WARN-tier;
`classification` is always `"judgment"`.  `BaseClient` keeps one shared
`httpx.AsyncClient` and its connection pool open until `close()`.  Read the
whole enclosing function (P056) or class (P057) before drafting.  For the human
reading the brief (in the `atlanhq/application-sdk` repo, not shipped with this
package): `docs/concepts/clients.md`.

- **P056 UnclosedBaseClient** — a function binds a `BaseClient` subclass to a
  local name and neither enters it with `async with` nor calls
  `await <name>.close()` in a `finally`, in a recognised shape: the
  `async with` or `try` is the next statement after the binding (only
  call-free assignments may sit between), or the `try` encloses the binding.
  The check matches shapes, not paths, so a call, `return` or branch between
  the binding and the cleanup fires, and so does cleanup nested under an
  `if`, a loop or an `except`, even when every path closes.  The message says
  which case fired: never closed, or closed in a shape that can be skipped.
  Draft, in order of preference:
  1. **`async with`** when the client's whole use fits in one block:
     `async with Client(...) as client:` and move the uses inside.
     `__aenter__` returns the client and does not call `load()`, so keep the
     `await client.load(...)` call inside the block.
  2. **`try` / `finally`** when the use spans code that cannot move into a
     block: start the `try` on the line after the binding, put
     `await client.close()` in the `finally`, and remove a happy-path
     `close()` it replaces.
  If the function hands the client to a longer-lived owner in a way the check
  could not see, do not move the close.  Propose an inline
  `# conformance: ignore[P056] <reason>` that names the owner that closes it.

- **P057 CloseOverrideSkipsSuper** — a `BaseClient` subclass overrides
  `close()` and does not await `super().close()` as a statement directly in
  its body or directly in the `finally` of a `try` in its body (a call under
  an `if` / loop / `except`, even in every arm, fires; so does one with a
  call or `await` before it in its block).  Draft: keep the subclass's own
  cleanup.  If that cleanup only assigns (`self.session_token = None`), add
  `await super().close()` as the last statement; if it calls or awaits
  anything, wrap it in `try` / `finally` with the super call in the
  `finally`.  There is no case
  where skipping the base close is correct, so do not propose a suppression.

**SqlApp run-override rule (P068)** — suggest-only, scope=app, WARN-tier;
`classification` is always `"judgment"`.  Read the whole `run()` and every
task it calls before drafting.  For the human reading the brief (in the
`atlanhq/application-sdk` repo, not shipped with this package): the `SqlApp`
class docstring in `application_sdk/templates/sql_app.py`.

- **P068 SqlAppRunOverrideUnverified** — a `run()` on an `SqlApp` subclass
  awaits neither `super().run()` (or `<Ancestor>.run(self, ...)`) nor
  `self.finalize_extraction` in its own body (an un-awaited call, or one in a
  nested function, does not count), so the `transformed_data_prefix` it returns is never
  checked against what the transforms declared.  Do not propose
  `super().run()`: replacing `run()` is a documented path.  Draft: collect
  every `TransformOutput` the override's `transform_*` calls return, build the
  `ExtractionOutput` as the override already does, and return
  `await self.finalize_extraction(base, transform_outputs)` in place of the
  bare return.  If the override also hands the tree to `App.upload_refs`,
  call `finalize_extraction` first and keep the hand-off after it.  Propose
  `# conformance: ignore[P068] <reason>` only when the override verifies its
  output another way, and name that way in the reason.

**Catalog-seam rules (P071/P072/P073)** — suggest-only, scope=app, BLOCK-tier
(only a new finding fails a PR); `classification` is always `"judgment"`.  Read the whole function around `finding.line`, and every caller that
consumes what it returns, before drafting.  For the human reading the brief:
`packages/joestar/README.md` in `atlanhq/atlan-query-intelligence-app`.

- **P071 CatalogStoreOutsideJoeStar** — a connector app (`atlan.yaml`
  `type: connector`) reads or writes the publish cache or `gold.assets` (any
  string naming either, the `("gold", "assets")` identifier, or `"gold"` /
  `"assets"` constants combined where used), or any app queries a connection
  cache's `entities` table (a cache column such as `qual_name` in the SQL, or
  a file naming the cache).  System and field apps may read the lakehouse.  Draft: if the app resolves assets,
  build the run's catalog once with `joestar.CatalogBuilder` (scoped to the
  connections the run needs) and replace the read with `Catalog.resolve` /
  `exact` / `suffix` / `find`; a miss that needs a placeholder takes
  `joestar.partials.create_partial`.  An app that only emits references
  (BIProcess inputs and outputs) needs no lookup at all — propose deleting the
  read and emitting the reference.  If the app reads the store for something
  JoeStar does not offer yet (a scan by GUID, a diff, an attribute export),
  name the JoeStar capability it needs in the brief rather than keeping the
  read.  State where the old lookup's rules (case folding, Table/View
  preference, connector aliases) differ from JoeStar's: those are the
  behaviour changes the developer must accept.  Propose
  `# conformance: ignore[P071] <reason>` only in the app that owns the store
  (publish, for the publish cache).
- **P072 JoeStarInternalImport** — the app imports a JoeStar module other than
  `joestar` and `joestar.partials`.  Do not duplicate JoeStar's rules in the
  caller.  Prefer the existing public interface: the lookups an internal offers
  are public on `Catalog` (`exact`, `children`, `Hit.name`); the connections a
  catalog covers are the ones the app passed to `CatalogScope`; a column's
  order comes from the app's own source metadata, or its position in
  `Catalog.children` (declared order).  When the caller would otherwise copy
  JoeStar logic (e.g. the connector alias table), that logic belongs behind
  JoeStar's public interface as a proper argument:
  `joestar.partials.create_partial(..., connector="sybase")` stamps
  `connectorName` `sap-ase` itself, so the app no longer imports
  `joestar.profiles`.  Draft that change to JoeStar's interface, never a copy
  of the internal in the app.  If neither is possible, propose
  `# conformance: ignore[P072] <reason>` naming what the caller still needs.
- **P073 ConnectionCacheReference** — the app names the connection cache
  (any string containing `connection-cache` or `concache`, or an f-string
  interpolating a cache name), whether or not it reads the file.  The cache is being
  retired.  Draft: move connection identity (names, IDs) to the app's own
  configuration or workflow inputs, and asset resolution to JoeStar
  (`joestar.CatalogBuilder` / `Catalog`); delete the listing, key building or
  existence check.  State in the brief what the app used the keys for.  If it
  cannot move yet, propose `# conformance: ignore[P073] <reason>` naming why.

**Offload-cancel rules (P064/P065)** — scope=app, WARN-tier.  A cancel stops
only the coroutine awaiting `run_in_thread`; the thread runs on.  Read the whole
enclosing function and the offloaded function before drafting.  For the human
reading the brief (in the `atlanhq/application-sdk` repo, not shipped with this
package): `docs/concepts/apps.md`, *Offloading Blocking Work*.

- **P064 UncancellableOffloadedCursorStatement** — `classification` is
  `"judgment"`.  A `run_in_thread` call offloads a DB-API cursor statement
  (`<cursor>.execute` / `executemany` on a cursor from `<conn>.cursor()`) and
  nothing in the offloaded function registers a driver cancel.  Draft, inside
  the offloaded function and right after the cursor is created:
  `handle = current_cancel_handle()` (from
  `application_sdk.execution.heartbeat`) and
  `if handle is not None: handle.set(<driver cancel>)`.  The driver cancel is
  driver-specific: `cursor.cancel` for pyodbc, `connection.cancel` for
  psycopg2, an abort keyed on the query id for Snowflake.  Identify the
  driver from the connection's construction before drafting, and say which
  you assumed.  When the driver has no thread-safe cancel, do not invent one:
  propose a server-side statement timeout and an inline
  `# conformance: ignore[P064] <reason>` on the `run_in_thread` line that
  names the driver and the timeout.  Cite as evidence
  `application_sdk/clients/sql.py` `BaseSQLClient.run_query`, which
  registers the cursor's cancel on a `CancelHandle` for every driver call.
  Route to residue with the proposal.

- **P065 BatchedResultsIteratedOnLoop** — `classification` is `"judgment"`.
  Inside an `async def`, a sync `for` (or a sync comprehension) iterates the
  result of `await <client>.get_batched_results(...)`, directly or through a
  local name bound once from it.  First find the client's class.  If it is an
  `AsyncBaseSQLClient` (or anything built on an async SQLAlchemy engine), the
  result is a plain sync iterator and `async for` raises `TypeError`: do not
  rewrite; propose an inline `# conformance: ignore[P065] <reason>` naming the
  async-engine client and route to residue.  If the client cannot be
  identified, route to residue with the proposal and say so.  Otherwise
  draft: change that `for` to `async for` (a
  comprehension's `for` to `async for`).  Change nothing else: the loop body
  and the frames it receives are the same.  If the loop body calls blocking
  code that relied on running between synchronous fetches, leave it as is —
  this rule only moves the fetch off the loop.  Cite as evidence
  `application_sdk/storage/formats/__init__.py`
  `Writer._write_batched_dataframe`, which reads the same result with
  `async for`.

**httpx-proxy rule (P066)** — scope=app, WARN-tier.  httpx applies
`HTTPS_PROXY` / `NO_PROXY` only when the client builds its own transport, so a
hand-built transport opts the client out of the proxy.  Read the enclosing
function and find what the transport is for, and which URLs its client
requests, before drafting.

- **P066 HttpxTransportWithoutProxy** — `classification` is `"judgment"`.  An
  `httpx.AsyncHTTPTransport(...)` / `httpx.HTTPTransport(...)` is built with no
  `proxy=`.  If the client only ever reaches localhost (a sidecar, a local
  emulator), draft an explicit `proxy=None` on the call.  If the transport
  exists only to carry `verify=` / `limits=`, draft moving those onto
  `httpx.AsyncClient(...)` and dropping `transport=`, which lets httpx apply
  the proxy itself.  Otherwise draft a helper that resolves the proxy for the
  request URL with `urllib.request.getproxies_environment()` and
  `urllib.request.proxy_bypass_environment()` (so `NO_PROXY` is respected),
  and pass its result as `proxy=`; when one transport serves many hosts, the
  proxy has to be chosen per request.  Cite as evidence
  `application_sdk/clients/base.py` `_EnvProxyHTTPTransport`, the
  `BaseClient` default transport, which does the per-request choice.  Never
  propose a suppression for a transport that reaches a customer source.

**Run-scratch rule (P067)** — scope=app, WARN-tier.  `tempfile`'s system temp
dir is refused by the workflow sandbox, never removed by `cleanup_files`, and
outside the `./local/tmp/...` object-store mapping.  Read the enclosing
function and every reader of the path it builds before drafting.

- **P067 TempDirOutsideRunScratch** — `classification` is `"judgment"`.
  `tempfile.gettempdir()` (or `mkdtemp` / `mkstemp` with no `dir=`) in app
  code.  In an App method (`run()`, a `@task`, an interaction handler) draft
  `self.run_scratch_dir` in place of the system temp dir path, dropping any
  `<app-name>/<run_id>` suffix the app appended by hand: the property is
  already per-run.  For `mkdtemp` / `mkstemp` in a task, draft
  `dir=self.run_scratch_dir` after an `os.makedirs(self.run_scratch_dir,
  exist_ok=True)`, which keeps a fresh directory per attempt.  In a helper
  or client with no `self`, draft a `dir` / `scratch_dir` parameter its App
  caller fills from `self.run_scratch_dir`.  Never draft `os.makedirs` in
  `run()`: workflow code must not touch the filesystem.  The path moves from
  `/tmp/...` to `./local/tmp/...`, so check whether it is also handed to
  other code (an output prefix, a subprocess argument) and say so in the
  proposal.  Code that runs outside any workflow run (an HTTP handler, a
  CLI) has no run scratch directory; there, draft a justified
  `# conformance: ignore[P067]` and confirm the code removes what it makes.
  Cite as evidence `application_sdk/app/base.py` `App.run_scratch_dir`.

**Determinism / async-correctness rules (P020–P024, P069)** — all suggest-only,
scope=both, WARN-tier; `classification` is always `"judgment"`.  Read the enclosing
method around `finding.line` first, and confirm it is workflow context (`run` /
`@entrypoint` / `@signal` / `@query` / `@update`) versus a `@task` activity before
drafting.

- **P020 NonDeterministicPrimitiveInWorkflow** — a wall-clock/uuid/sleep/random
  call runs in a workflow-context method.  Draft, by category:
  - **time** (`datetime.now`/`utcnow`/`today`, `time.time`/`monotonic`/…) → replace
    with `self.now()` (or `from application_sdk.app import now`).
  - **uuid** (`uuid.uuid1`/`uuid.uuid4`) → replace with `self.uuid()` (or
    `from application_sdk.app import uuid4`).
  - **sleep** (`time.sleep`/`asyncio.sleep`) → replace with `await sleep(...)`
    from `application_sdk.app`.
  - **randomness** (`random.*`/`secrets.*`/`os.urandom`) → **route to residue, do
    not fabricate a swap**: the SDK exposes no deterministic-random seam.  Note
    that the randomness must move into a `@task`, or that the SDK should expose a
    deterministic-random primitive (raise a seam request).
  Verify the receiver before proposing — `self.now()` / `now()` are already the
  sanctioned forms and must never be rewritten.

- **P021 SideEffectIoInWorkflow** — file/network/env/process I/O runs in a
  workflow-context method.  The fix is structural: extract the I/O into a `@task`
  activity and have the workflow `await` it.  No local edit can perform this
  safely (it changes the workflow/activity topology) — draft the refactored shape
  (which call becomes a task, what the task returns) and route to residue.

- **P069 ImportInWorkflow** — an `import` statement runs inside a
  workflow-context method, on the workflow thread under Temporal's 2s deadlock
  timer.  Draft the import moved to module level.  Before proposing, check why it
  was local: if hoisting creates an import cycle, draft the cycle break instead
  (`if TYPE_CHECKING:` for annotation-only names, or move the shared name to a
  module both sides import) and say which you chose.  A local import under
  `if TYPE_CHECKING:` is never flagged and must not be moved.  When the finding
  is on a call ("Call to a() -> b() reaches an import of …"), the import lives
  in the helper at the `path:line` the message names, not on `finding.line`:
  open that file and draft the hoist there.  One hoist clears the finding for
  every workflow that reaches the helper.

- **P022 UnawaitedCoroutine** — a bare `self.<async-method>(...)` statement drops a
  coroutine.  Propose adding `await` (or wrapping in `asyncio.create_task`/`gather`
  if concurrency is intended).  State which intent you assumed: a missing `await`
  is the common case, but if the surrounding code suggests fire-and-forget, say so
  and propose `create_task` instead.  The change is load-bearing, so route to
  residue for human confirmation.

- **P023 BlockingCallInAsyncDef** — an event-loop re-entry bridge (`asyncio.run`/
  `run_until_complete`), a blocking sync call (`requests.get`/`post`/…,
  `urllib.request.urlopen`, `time.sleep`),
  tree-scale filesystem work (`shutil.rmtree`/`copytree`/`move`, incl. the
  `SafeFileOps.rmtree`/`SafeFileOps.move` wrappers), tree traversal (`os.walk`/
  `glob.glob`/`Path.glob`/`Path.rglob`), data-scale I/O (pandas and pyarrow
  readers and writers, whole-file `Path.read_text`/`write_bytes`/…, file-handle
  `json.load`/`json.dump`/`pickle`/`tomllib`), a `subprocess.*` call, work on
  a tracked client or handle (sync `httpx.Client`, a `boto3` client, an
  `open()` / `gzip.open()` handle, a `zipfile`/`tarfile` archive, an
  `Event.wait` / `Thread.join` / `Future.result`, a sqlalchemy or DuckDB
  `execute`), a whole-file copy/compress (`shutil.copyfile`, `gzip.compress`),
  `os.fsync`, or a call to a repo-defined sync helper whose body does any of
  these runs inside an `async def`.  Draft per category:

  - *bridge* — `await` the coroutine directly instead of re-entering a loop.
  - *blocking network / sleep* — `await` an async equivalent, or offload via
    `App.run_in_thread()` inside a `@task`.  Only the send is a finding
    (`requests.get`, `s.get`/`s.send` on a `requests.Session()`, or `o.open`
    on a urllib `build_opener()`, whether the client is built inline, in the
    same or an enclosing function, or on a `self.<attr>` in the class):
    building a `requests.Session()`, `HTTPAdapter()` or `build_opener()` does
    no I/O and is not flagged, so never move a constructor behind a sync
    helper to clear P023.
  - *tree op, data-scale I/O, whole-file, serialization* — offload with the
    callable *passed*, not called: `await run_in_thread(shutil.rmtree, path)`,
    `await run_in_thread(pd.read_parquet, path)`,
    `await run_in_thread(json.load, handle)`.  The offloaded form is silent
    because the check only matches a call.
  - *traversal* — same hop, but **materialise inside the thread**:
    `await run_in_thread(lambda: list(root.rglob("*")))`.  Offloading the bare
    `root.rglob("*")` returns a lazy generator and moves every syscall straight
    back onto the loop, so the finding disappears while the defect does not.
    Never propose the bare form.  The detector treats a `lambda` body as a sync
    scope (as it does a nested `def`), so this proposal verifies clean — check
    that before proposing any *other* shape, since a fix the rule re-flags is
    worse than none.
  - *subprocess* — prefer `asyncio.create_subprocess_exec` and `await` it;
    offload only when the sync API is unavoidable.
  - *client / handle work, query, fsync* — for wholly synchronous operations,
    offload the whole block that owns the client in one hop:
    `await run_in_thread(_read_rows, path)` around the `with open(...)` /
    `with engine.connect()` / `s3.get_object(...)` it contains.  Offloading the
    send alone while the connect or open stays on the loop moves half the cost.
    An `fsync` goes with the write it makes durable.  When a synchronous sink
    consumes an async producer (for example, `async for chunk in
    response.aiter_bytes()`), preserve streaming by keeping the producer awaited
    and offloading each sink call sequentially at the boundary:
    `await run_in_thread(handle.write, chunk)`.  The one-hop rule above still
    holds for the sink's own lifecycle: offload its open and close too
    (`fh = await run_in_thread(open, path, "wb")`, then
    `await run_in_thread(fh.close)` in a `finally`, with any `fsync` before it)
    rather than leaving a `with open(...)` on the loop around the chunk loop.
    Do not move the async producer into a sync worker or buffer the full
    response.  File `open` / `write` / `close` take no timeout, so the offload
    alone cannot bound a sink that stalls (a hung network mount): the worker
    thread cannot be reclaimed, and `run_in_thread`'s own hold is unbounded.
    Bound the task instead — wrap the open-through-close span in
    `async with self.task_context.holding_progress("<call site>", timeout=...)`,
    sized to the longest you would let the transfer run — so a wedged sink
    fails the task at that bound rather than at the duration backstop.  Say in
    the draft that the stuck thread itself is not recovered.
  - *wait* — `threading.Event` → `asyncio.Event`; a `Future` from
    `executor.submit` → `await asyncio.wrap_future(future)`; otherwise offload
    the wait.
  - *sync helper* — the finding names the call the helper reaches.  Offload
    the helper call (`await run_in_thread(helper, *args)`), or make the
    helper async if everything it does has an async equivalent.  Never push
    the blocking call one helper deeper: the rule follows exactly one hop, so
    that clears the finding without moving any work off the loop — a fix
    that games the detector.

  Two conditions make the offload proposal wrong, and both must be checked
  before drafting one: the call is already inside a sync `def` that is itself
  handed to an offloader (it is the fix, not the defect — such a call is not
  flagged, so a finding here means the closure is invoked directly), and the
  enclosing function is a workflow method (P021's territory; P023 does not fire
  there).  All of these are restructures — route to residue with the proposed
  shape, and name the import the patch needs
  (`from application_sdk.execution.heartbeat import run_in_thread`).

- **P024 SyncAtlanClientInApp** — app code constructs pyatlan's sync `AtlanClient`
  (or a factory like `AtlanClient.from_token(...)`).  Draft a swap to the async
  client through the SDK seam: inside an `App` that mixes in `AtlanClientMixin`,
  `client = await self.get_or_create_async_atlan_client(credential)`; ad-hoc /
  outside an App, `client = create_async_atlan_client(cred)`
  (`from application_sdk.credentials import create_async_atlan_client`).  The
  downstream calls on the client then become `await`-ed, so this is a restructure
  — route to residue with the proposed shape; do not mechanically rename the
  class.  Leave `AsyncAtlanClient` usage untouched.

**Execution-seam rules (P031, P036, P054)** — suggest-only, WARN-tier;
`classification` is always `"judgment"`.  Each replaces a hand-rolled
concurrency primitive with a shape whose lifecycle is safe on the event loop,
and each needs `result.evidence` citing that shape's own path plus the
reference call site —
the blind gate cannot tell a correct hop from a plausible one.

- **P031 SharedDefaultExecutorOffload** — blocking work is offloaded onto
  asyncio's **shared default** executor: `asyncio.to_thread(fn, ...)`, or
  `loop.run_in_executor(None, fn, ...)` (the `None` is what makes it shared).
  Temporal's Python SDK uses that same executor internally, so long blocking
  calls there can exhaust it and deadlock the worker.  Draft a swap to the
  SDK's dedicated sdk-blocking pool —
  `await self.run_in_thread(fn, arg)` inside an `App`, otherwise
  `from application_sdk.execution.heartbeat import run_in_thread`.  Keep the
  callable **passed, not called** (`run_in_thread(fn, arg)`, never
  `run_in_thread(fn(arg))`), and materialise any lazy iterator inside the
  thread, exactly as P023 prescribes.  A `run_in_executor` whose first
  argument is an executor other than `None` is not this rule; a `with`-scoped
  executor is P054, and any other executor the app owns is a deliberate choice —
  say so and route to residue rather than rewriting it.  On a
  preflight path, F011 sees the swapped call too: use the module-level
  `application_sdk.execution.heartbeat.run_in_thread` there (preflight runs on
  `Handler`, and `App.run_in_thread` raises outside a `@task`); it carries no
  deadline, so the draft must keep or add an enclosing
  `asyncio.wait_for(..., timeout=...)` or `async with asyncio.timeout(...)`
  sized from the remaining preflight budget; a swap without one moves F011 to
  the new line rather than clearing it.  Mirror
  `atlan-openapi-app app/connector.py`.  Cite as evidence
  `application_sdk/execution/heartbeat.py` (`run_in_thread`) and that call
  site.

- **P036 HandRolledProcessIsolation** — the code builds a process-based
  primitive directly: `ProcessPoolExecutor(...)`, `multiprocessing.Process(...)`
  or `multiprocessing.Pool(...)`.  The SDK seam owns the pool lifecycle, the
  timeout, and what a crashed child means for the activity — three things a
  hand-rolled pool gets wrong silently.  Draft a swap to
  `run_fault_isolated(...)` when a crash must fail the activity, or
  `run_best_effort(...)` when it must not, both from
  `application_sdk/execution/heartbeat.py`; state which semantic you assumed
  and why, because that is the whole decision.  No reference app builds one,
  so there is no call site to copy — cite the seam module and the two
  functions' own contracts as evidence.  This is a restructure (the child's
  entry function and its arguments must be picklable): route to residue with
  the proposed shape, never a mechanical constructor swap.

- **P054 ScopedExecutorJoinedOnCancel** — inside an `async def`, a `with`
  statement builds a `ThreadPoolExecutor` and the body offloads to it with
  `.run_in_executor(<that name>, ...)`.  Exiting the `with` calls
  `pool.shutdown(wait=True)` on the event loop thread, so a cancel during a
  blocking driver call freezes the whole worker, not just the cancelled task
  (FND-2873).  Draft by default a dedicated executor created **without**
  `with` — the same `ThreadPoolExecutor(...)` constructor arguments, including
  `max_workers` — with `executor.shutdown(wait=False)` in `finally`.  That shape
  removes the join on cancel and keeps today's thread behaviour: the calls stay
  on one thread only when `max_workers=1` (some DB-API cursors break when
  `execute` and `fetchmany` run on different threads), so never change
  `max_workers`.  The `shutdown(wait=False)` goes last, in a `finally` that
  wraps every use of the pool, after any cleanup that still offloads to it
  (for example an inner `finally` that closes the cursor through the pool, as
  an async generator that yields batches does).  Draft
  `await run_in_thread(fn, arg)` instead (the SDK seam, and it does not join on
  cancel) only when the block makes a single offload call with no thread
  affinity; pick `self.run_in_thread` or the module-level
  `application_sdk.execution.heartbeat.run_in_thread` exactly as P031 does
  (module-level on a preflight path), and keep the callable **passed, not
  called**.  Route to
  residue, with the proposed shape, when the `with` block also calls
  `pool.submit(...)` or `pool.map(...)` whose result it does not await (the
  `with` exit waits for that work today), when the pool object is used, stored
  or passed outside the block, or when the executor is not a
  `ThreadPoolExecutor` built in that `with`.  Cite as evidence
  `application_sdk/clients/sql.py` `BaseSQLClient.run_query` — every driver call
  goes through `run_in_thread` — and the offending call site.

**SDR-readiness rules (P029/P030, P037/P038/P039, P042, P051, P075)** — all suggest-only,
scope=app; `classification` is always `"judgment"`.  All gate on
`self_deployed_runtime: true` in `atlan.yaml`.  Suggest-only is about *how the
loop treats them* — never auto-edit an SDR finding, always draft and route to
residue — and is independent of tier: P029, P030, P038 and P039 are BLOCK, so
their residue entries are release-blocking for the app and should be written to
say so.

- **P029 SdrManifestMissingAgentJson** (BLOCK) — a `manifest.json` under
  `app/generated/` is missing the `agent_json` key in `dag.extract.inputs.args`.
  Without this slot the SDR platform cannot inject credentials at dispatch time;
  the workflow runs to "success" but the extraction agent receives no credentials
  and writes zero assets (the MSSQL regression pattern, atlan-mssql-app#177).
  The finding is anchored at line 1 of the manifest file — JSON has no comment
  syntax and inline suppression is not available.  The only remedy is a Pkl-layer
  change: add `agent_json` to the extract inputs in `contract/app.pkl` and
  re-run `pkl eval` to regenerate the manifest.  Do not hand-edit the generated
  JSON.  Fleet-remediation notes: a manifest generated by an **older
  contract-toolkit** may lack the `{{agent-json}}` slot entirely — regenerate
  with the current toolkit; `flatManifestArgs: true` is required so
  `agent_json`/`extraction_method` land at the extract-args TOP LEVEL
  (with `false` they are buried under `args.metadata` and agent-queue routing
  breaks); and AE fetches the manifest from the **deployed app service**, so
  the fix only takes effect once the deployed image ships the regenerated
  manifest.  Draft the required `app.pkl` addition and route to residue for the
  developer to apply.

- **P030 SdrUploadNotCalled** (BLOCK) — no real `self.upload(...)` or
  `self.upload_refs(...)` **call**
  exists in any app source file outside `tests/` (matched on the AST, so a
  comment or docstring merely *mentioning* it does not clear the finding),
  making the `ENABLE_ATLAN_UPLOAD` gate structurally unreachable — OR a custom
  `upload_to_atlan` bridge is defined whose body performs no storage-transfer
  call (a **no-op stub**, anchored at the definition).  A bridge that delegates
  to a same-class helper is graded on what the helper does, and an abstract
  declaration (`raise NotImplementedError` / `pass` / `...`) is not a stub —
  a subclass may implement the real transfer.  The absence finding is anchored at line 1 of `atlan.yaml` — the
  check builds its `Finding` directly and does not call `_parse_directives`, so
  inline YAML suppression is not honoured.  Fleet remediation found this
  finding REAL far more often than assumed (4 of 15 swept connectors had a
  genuine silent-zero-asset publish); the traps:

  - delegating to SDK `SqlApp.run()` does NOT satisfy P030 — `run()` persists
    to the *deployment* store only; publish reads the *tenant bucket*;
  - a no-op `upload_to_atlan` stub (comment claiming another stage owns the
    transfer) satisfies a code-review glance but moves no bytes;
  - a deprecated SDK upload shim can re-root artifacts under the code-derived
    app name and drop `transformed/` — transfer runs, publish finds nothing;
  - inline writers that target the deployment store only.

  **Never mark a P030 finding a false positive without a green full-DAG e2e
  (extract → publish) proving assets land in Atlas** — workflow status is not
  evidence (every trap above reports "success").  A *working* key-preserving
  `upload_to_atlan` bridge is **not** a P030 finding at all: bytes move, so it
  is reported under **P042** instead, with its own (lower-urgency) framing.  Do
  not propose a P030 remedy for it.  Draft a proposal that adds
  `await self.upload(output_key)` in the appropriate `@entrypoint`-decorated
  method or `run()` method, after extraction completes.  Route to residue for
  human confirmation.

  **Which call to draft.**  `App.upload_refs(...)` (SDK 3.33.2) satisfies this
  rule too, and is the one to propose whenever the hand-off is a *declaration*
  — a `FileReference` list a fanned-out step produced — rather than one
  directory this pod wrote.  It is a peer framework task over the same
  `_upload_impl` body (same `ENABLE_ATLAN_UPLOAD` gate, same ADR-0014
  dual-write routing) that lands every declared ref under one destination
  prefix by reference and verifies the delivered tree against the declaration.
  A `self.upload(local_path)` drafted where the transforms fanned out uploads
  only the subset of files this pod happened to hold — green in a
  single-container e2e, zero-to-partial in distributed production.  If the app
  already calls `upload_refs`, there is no P030 finding to remedy: do not
  propose a second upload.

  **Working transfers that still fire P030.**  Before drafting, check whether
  bytes already move through a path this check does not recognise: an app
  task that calls `storage.transfer.upload` (against
  `create_store_from_binding` or `upstream_storage`), or a call to the
  inherited `BaseMetadataExtractor.upload_to_atlan` shim.  The shim forwards to
  `self.upload(local_path=output_path, tier=RETAINED)`, which writes under
  `App.upload`'s own run prefix: it delivers only when the app hands that same
  prefix downstream, and is the re-rooting trap above when it does not —
  compare the two before calling it working.  Neither shape is the named
  bridge P042 reports, so both land here.  The proposal is the conversion,
  framed as a refactor that must not move a key:

  - `App.upload` / `upload_refs` are tasks: call them from the entrypoint,
    never inside another task;
  - either keep the activity and have it stage a local tree mirroring the key
    layout, returned as a directory `FileReference`, then upload it once with
    `storage_path` pinned to the prefix the app returns (replay-safe only for
    runs pinned to this build; an unversioned or `AUTO_UPGRADE` worker
    replays in-flight runs against the new entrypoint, so guard the new
    `App.upload` call with `workflow.patched(...)`); or declare the task
    outputs to `upload_refs` with a
    `DeclaredFile.label` per key;
  - skip empty entities (`upload_refs` raises on an empty declared file);
  - keep side outputs in a delivery (`resolvable/` for ARS, miner Process
    files) — a second private write left behind is the same bridge again;
  - upload the whole tree when downstream nodes read more than `transformed/`
    (for example `parsed/`); for the shim, swap in its own body and pin
    `storage_path` if the published prefix differs from the run prefix.

  Evidence: run the full-DAG e2e on main first as a baseline, then on the
  change, and compare the Atlas inventory per type; a type the inventory does
  not list in either run is not proven by it.  Cite both runs in
  `result.evidence`.

- **P042 SdrHandRolledUploadBridge** (WARN) — a custom `upload_to_atlan` that
  **does** perform a real storage transfer, with neither `self.upload(` nor
  `self.upload_refs(` anywhere in
  the app.  Anchored at the bridge definition.  Distinguish it from P030
  carefully: nothing is silently dropped here, so P030's silent-zero-asset
  language is wrong and the urgency is lower — the app works today.  What is
  wrong is that an SDK-owned contract has been reimplemented on a symbol the
  SDK marks `@deprecated` with `removal_version: 4.0.0`, so B001 already flags
  the call sites and the deadline is the v4.0 removal.

  `App.upload()` additionally carries ADR-0014 dual-write routing,
  transformed-asset validation in a child process, the canonical
  `artifacts/apps/{app}/workflows/{workflow_id}/{run_id}` prefix, `@task`
  retry/replay, and beneath it the cross-pod deployment-store fallback (a
  KEDA-scaled SDR worker where `local_path` does not exist on this pod),
  partial-local reconcile, and SHA-256 sidecar dedup.  A green full-DAG e2e
  shows the bridge worked on that run; it does not show it tracks the contract.

  Do **not** force a rewrite in the remediation loop: on v3 connectors whose
  transform outputs live in the deployment store at handoff, a naive swap to
  `self.upload(local_path)` passes single-container e2e and regresses
  distributed production.  `await self.upload_refs(...)` over the transforms'
  declaration is the swap that does not — it streams from the deployment store
  for the files this pod never held — so draft that where the app has a
  declaration to hand it, and `await self.upload(...)` otherwise.  Either way
  route to residue for a human to sequence against a distributed e2e.  If the
  bridge exists because `App.upload()` cannot express something the app needs,
  record that in the residue as an SDK gap rather than a suppression.

  Detection is name-based: only an app method named `upload_to_atlan` is
  graded here.  The same working shape under another name, and calls to the
  inherited SDK shim, are reported as P030 — use the P030 conversion recipe
  for them.

- **P051 SdrPreflightUnavailable** (WARN) — an SDR app (`self_deployed_runtime:
  true` in `atlan.yaml`) locks `atlan-application-sdk` below `3.30.0` in
  `uv.lock`.  The interactive-setup surfaces (test authentication, preflight
  checks, metadata browsing) first ship at that floor; heracles rejects
  interactive dispatch below it (`BelowFloorError`) and the frontend hides the
  widgets.  The detector reads the *locked* version (what the worker ships),
  not the pyproject specifier.  Suggest-only, `classification` is always
  `"judgment"`, never auto-edit.

  Draft a residue that raises `atlan-application-sdk` to `>= 3.30.0` in
  `pyproject.toml`, then `uv lock --upgrade-package atlan-application-sdk`,
  rebuild and redeploy the worker.  The floor is necessary but not sufficient:
  contract widgets still have to be declared for the interactive UX to appear.
  Do not bump this to BLOCK — the app still extracts and publishes; it only
  lacks the onboarding UX.

- **P075 SdrInteractiveSetupWidgetsHidden** (WARN; to be promoted to BLOCK) — a generated setup form
  under `app/generated/` with an `extraction-method: "agent"` branch does not
  render, in agent mode, one of: Test Authentication on the agent credential
  widget (`ui.showTestAuthentication: true`), a preflight widget
  (`sageV2`/`sage`), or a metadata filter tree (`sqltree`/`apitree`/...) that a
  non-agent mode renders.  One finding per form per missing widget, anchored at
  the property it names; the message carries the exact contract edit.  Miner
  forms are exempt from the preflight part.  Suggest-only, `classification` is
  always `"judgment"`, never auto-edit — and never hand-edit the generated JSON.

  Draft a residue with the contract edit for each finding, in the entrypoint's
  `contract/*.pkl`:
  - Test Authentication: `allowTestAuthentication = true` on the
    `AgentSelector` (a toolkit that defaults it on fixes this with a bump and
    regenerate).
  - Preflight: add the `SageV2` input's name to the `required` list of the
    `UIRule` whose `whenInputs` is `{ ["extraction-method"] = "agent" }`
    (declare a `SageV2` first if there is none, or delete an
    `extraction-method = "agent"` `Condition` that swaps its widget).
  - Metadata filter: delete the `Condition { property = "extraction-method";
    value = "agent" ... }` that overrides the filter's tree widget with a text
    input, and list the filter in the agent `UIRule.required` if it is gated.
  Then the repo's generate task, commit `app/generated/`, republish.  The
  worker must also clear P051's SDK floor or the frontend still hides the
  widgets.

- **P037 SdrAgentJsonNotConsumed** (WARN) — the app performs custom credential
  resolution (a bare `CredentialRef(credential_guid=...)` construction or a
  `resolve_credential_raw(...)` call) but never routes through an agent-aware
  resolver entry point (`CredentialRef.resolve(input)` /
  `CredentialRef.from_workflow_args(workflow_args)`, or a `CredentialRef` built
  with an `agent_spec`/`agent_json` kwarg).  Resolving strictly by
  `credential_guid` ignores the forwarded `agent_json`, so in agent (SDR) mode
  the credential never resolves and the workflow writes zero assets while
  reporting "success".  The finding is app-level, anchored at
  the first custom-resolution call site.  Apps that lean on the SDK's transparent
  resolution (no `CredentialRef` / `resolve_credential_raw`) are not gated in.
  Draft a proposal that
  routes resolution through `CredentialRef.resolve(input)` /
  `CredentialRef.from_workflow_args(workflow_args)`, keeping the direct
  `credential_guid` path only as a fallback; route to residue for confirmation.

- **P038 SdrArtifactMisrooted** (BLOCK) — the object-store output path/prefix
  (`artifacts/apps/<identity>/...`) is rooted from the *workflow-input*
  `application_name` field (read as `input_data.get("application_name", ...)`,
  `input_data["application_name"]`, or `input.application_name`) instead of the
  SDK app identity (`APPLICATION_NAME` / `self._app_name`).  That field's contract
  default is `""` and AE forwards only manifest-declared args, so it stays empty
  and artifacts land under `artifacts/apps//workflows/...` (empty app segment);
  `self.upload()` succeeds but the publish app finds 0 assets (complementary to
  P030 — the upload IS called, but mis-rooted).  The
  finding is anchored at the offending f-string.  The heuristic is deliberately
  narrow (it keys on the `application_name` input field feeding an
  `artifacts/apps` literal); it does not catch every mis-rooting — an app that
  forwards an empty `output_prefix` input field without an `artifacts/apps`
  literal is statically indistinguishable from a correct app and is left to
  runtime/e2e detection.  Draft a proposal that roots the prefix from
  `APPLICATION_NAME` / `self._app_name` (or `WORKFLOW_OUTPUT_PATH_TEMPLATE`);
  route to residue for confirmation.

- **P039 SdrAgentJsonDroppedByInputContract** (BLOCK) — the generated manifest
  declares `{{agent-json}}` at the extract-args top level (P029 passes), but the
  generated extract-input contract model (`AppInputContract` in a generated
  `_input.py`) subclasses the bare `Input` base, declares no `agent_json` field,
  and rejects extra fields — so Pydantic silently drops the forwarded
  `agent_json` at model construction.  The extract input's `credential_ref` is
  then `None` and extraction fails with `PipelineContractError` / 0 assets even
  though the manifest and connector code look correct.  This is
  orthogonal to P029 (manifest side) and P037 (code resolves by guid only) — all
  three must be clean.  The finding is anchored at the `AppInputContract` class.
  Contracts that subclass the SDK `*ExtractionInput` family (which declares
  `agent_json`) or set `allow_unbounded_fields=True` / `extra="allow"` are exempt.
  The remedy is a
  Pkl-layer change: declare `agent_json` on the extract-input contract in
  `contract/app.pkl` (or set `allow_unbounded_fields=True`) and regenerate; do
  not hand-edit the generated `_input.py`.  Route to residue for confirmation.

**Transform-template rule (P040)** — suggest-only, scope=app,
`classification = "judgment"`; backed by `suite.checks.transform_templates`,
which scans template YAML, not Python.

- **P040 TransformTemplateReservedKeyword** (WARN) — a transform SQL template
  (consumed by `application_sdk.transformers.query`) uses a bare DuckDB
  reserved keyword (`column`, `order`, `group`, `qualify`, ...) as a
  `source_query:` value.  The transformer renders `{source_query} AS {name}`,
  so the keyword lands in the *expression* slot as a column reference and
  reaches DuckDB unquoted → `ParserException` at runtime for every transform of
  that entity type on the daft-less SDK >= 3.22 runtime — latent until the
  first real pipeline run.

  **The fix is the SDK bump, not the template.**  From SDK 3.28.0 the
  transformer quotes a `source_query` that resolved as a plain column
  reference, so the keyword renders as valid SQL with no template change; the
  rule carries `superseded_by: sdk>=3.28.0` and describes only apps pinned
  below it.  Propose raising the `atlan-application-sdk` floor to `>=3.28.0`
  and relocking.

  Only when the app genuinely cannot move off an older SDK, fall back to
  embedding SQL quotes in the value (`source_query: '"order"'`; YAML-level
  quotes do not survive parsing).  Say so explicitly in the residue — that
  edit is worse than it looks below 3.28.0, where the transformer matches the
  quoted text as raw text, resolves nothing, and drops the attribute from
  published output instead of raising.  Either way, verify locally with a
  template harness (synthetic raw parquet through the real
  `DuckDBConnectionManager`) rather than one CI cycle at a time.

  **Scope note — the alias position is deliberately not graded.**  The column
  identifier reaches only the `AS` alias slot, which DuckDB does not restrict
  (`SELECT 1 AS column` and `AS qualify` both parse on the pinned 1.5.5).  So
  do **not** "fix" a reserved-word attribute name: there is no runtime failure
  there, and renaming it changes the emitted Atlan attribute.

  Note this does *not* rest on the identifier being dot-quoted:
  `flatten_yaml_columns` dots a key only when it is nested under a non-leaf
  parent, and every shipped template carries `typeName:` and `status:` as
  top-level leaf keys under `columns:`, emitted bare.  The alias-slot argument
  is the whole reason, and it stands on its own.

**Error-seam rules (P043, P045)** — migration rules (`autofixable = false`),
scope=app, WARN-tier; `classification` is always `"judgment"`.  The lane
applies nothing: return `not_remediable = true` with a `migration_brief`.
Backed by `suite.checks.error_seam`, which scans test files too.  Both cover
only `Error`-suffixed classes under `application_sdk.storage.formats` today,
bound with the `from X import Y` form.

- **P043 NonPublicErrorControlFlow** (WARN) — `except X`, `except (X, Y)`,
  `isinstance(e, X)`, `issubclass(t, X)` or `class Y(X)` depends on such a
  class that `application_sdk.errors` does not export.  A class the public
  surface does export is left to P045.  Target shape, from `atlan-mysql-app`
  `app/handler.py` (`if isinstance(e, AppError): raise`) and
  `app/failures.py` (subclasses of `AuthError`), both imported from
  `application_sdk.errors`.  The brief replaces the branch with
  `except AppError` plus a decision on `.code`, and names the codes the old
  handler meant to match.  Read them off the SDK source, not the class name:
  the old and new classes are usually siblings, so the brief must also say
  which exception the boundary raises today.  Update test fixtures that
  freeze the old class in the same brief.

- **P045 PrivateErrorClassImport** (WARN) — the app imports an `Error`-suffixed
  class from `application_sdk.storage.formats.*` (most often `format_errors`).
  Target shape, from `atlan-metabase-app` `app/errors.py`: every SDK error class
  comes from `from application_sdk.errors import (...)`.  When the class is
  exported there (the finding message says "Import it from
  'application_sdk.errors' instead"), the brief is the import-path change.
  When it is not, the brief is the P043 shape — catch `AppError`, branch on
  `.code` — and, if the app needs the typed class, a request to the SDK team
  to promote it.  Helper functions in the same modules are not flagged.

**Portability rule (P046)** — suggest-only, scope=sdk,
`classification = "judgment"`; backed by `suite.checks.text_io_encoding`, which
also walks `packages/**` (the shared discovery walk drops any `conformance`
path component, and this rule governs that package's sources too).

- **P046 LocaleDependentTextIO** (WARN) — `Path.read_text()`,
  `Path.write_text()` or a **text-mode `open()`** with no `encoding=` use
  `locale.getpreferredencoding()`: UTF-8 on the Linux containers we ship on and
  on macOS, **cp1252 on Windows**, which the SDK's unit matrix runs
  (`windows-latest`, 3.11 → 3.14).  The trigger is narrower than "non-ASCII" —
  cp1252 maps `é` and `—` fine and has no mapping for `→` or `✓` — so the
  failure is a `UnicodeDecodeError` on the Windows legs alone while every other
  leg stays green.

  **Check the mode before proposing anything.**  Only text mode decodes.  The
  builtin `open` / `io.open` / `aiofiles.open` and `<path>.open(...)` are text
  unless the mode says `b`; `gzip`/`bz2`/`lzma` and the `tempfile` factories are
  binary by default, and they disagree on explicit modes (`gzip.open(p, "w")` is
  binary, `NamedTemporaryFile(mode="w")` is text).  If the payload is genuinely
  bytes, the fix is to open in **binary** mode, not to bolt an encoding onto a
  text handle.

  **Two remedies, and picking the wrong one is the common mistake.**  When the
  read feeds `msgspec.json.decode` / `json.loads` — the message says so, naming the
  parser — the fix is `path.read_bytes()`: both parsers accept bytes natively,
  so the decode is a wasted round trip *and* is the entire source of the locale
  dependency.  Adding `encoding="utf-8"` there papers over a conversion that
  should not be happening.  Everywhere else, `encoding="utf-8"` (or the suite's
  own `safe_read_text`, which defaults to it and returns `None` rather than
  raising on undecodable bytes) is the fix.

  **A shared wrapper is fixed at the wrapper.**  `SafeFileOps.open`
  (`application_sdk.common.file_ops`) resolves UTF-8 for text-mode callers, so
  its call sites are correct with no `encoding=` and the rule skips them.  When
  a fix would otherwise mean adding the same kwarg at every call site of one
  helper, change the helper's default instead and say so in the residue.

  **Never propose a round-trip test as the pin.**  A fixture that writes and
  reads back its own sample passes against this bug on every UTF-8 platform,
  i.e. on every leg that stays green when Windows goes red.  A regression pin
  must assert on the `encoding=` argument.

  `tests/**` is deliberately out of scope: nearly every match there is a test
  writing its own ASCII fixture and reading it back, where the locale cannot
  bite.  The one dangerous test-side shape — a test reading *repo sources* — is
  a much smaller population and is not graded by this rule.

**Retry-ladder rule (P060)** — suggest-only, scope=sdk,
`classification = "judgment"`; backed by `suite.checks.retry_ladder`.

- **P060 HandRolledRetryLadder** (WARN) — a `sleep` call (`asyncio.sleep`,
  `time.sleep`, `anyio.sleep`, or a bare `sleep` imported from one of them) in
  a `for` / `while` / `async for` loop whose body also holds a `try` with an
  `except` handler.  The finding sits on the sleep's line.  `sleep(0)`,
  `workflow.sleep`, loops with no `try`/`except`, code inside a nested `def`,
  and `application_sdk/common/backoff.py` itself are not flagged.

  **Read the loop before drafting.**  A genuine retry ladder — attempt, catch,
  wait, attempt again — migrates onto
  `application_sdk.common.backoff.retry_async(call, backoff=Backoff(...),
  retry_if=..., on_retry=..., on_giveup=...)`: state the ladder's shape as a
  `Backoff` (geometric `base`/`factor`/`cap`, or explicit `steps`) and let the
  helper own the loop.  Preserve the old ladder's attempt count and budget, and
  choose jitter deliberately: `Jitter.FULL` (the default), `Jitter.SPREAD` where
  the floor matters, `Jitter.NONE` only on the workflow path.  A loop with its
  own control flow — a supervisor that resets its streak, a loop racing a
  shutdown event — keeps its loop and takes the number from
  `Backoff.delay(retry)`.

  **Not every match is a ladder.**  A poller whose `try` only guards a log call
  or a best-effort side task, with the sleep as its fixed cadence, is not a
  retry.  Propose `# conformance: ignore[P060] <reason>` naming the cadence,
  not a migration.

**Fetch-failure wiring rule (P076)** — suggest-only, scope=app,
`classification = "judgment"`; backed by `suite.checks.fetch_failure_wiring`.

- **P076 FetchFailuresNotWired** (WARN) — the app calls `record_fetch_failure`
  with a `scope`, but no publish node in the generated manifests passes both
  `fetch_failures_path` and `fetch_failure_count`, so Publish still deletes the
  assets under the scope.  Draft the contract edit: on the publish node that
  publishes those assets, map both args to the extract node's outputs
  (`$.extract.outputs.fetch_failures_path`,
  `$.extract.outputs.fetch_failure_count`; use the real node id), check that the
  extract output class inherits `PublishInputMixin`, and regenerate.  Never edit
  the generated `manifest.json`, and never delete the `record_fetch_failure` call
  to clear the finding.

- **P048 AppDerivedPersistentArtifactPrefix** (WARN) — app code assembles the
  connection-scoped layout `persistent-artifacts/apps/<app>/connection/…`
  itself instead of asking the SDK where a connection's persistent state lives.
  The finding is anchored at the expression that builds the path (a literal, an
  f-string, a `+` chain or a `"/".join([...])` — the path is matched across the
  whole expression, because the CONNECT-1136 defect carried the layout in no
  single literal).

  **Establish which of the two shapes this is before drafting anything.**  Read
  the enclosing function, not just `finding.line`:

  1. **The path is the SDK's connection directory** — the app is rebuilding
     `persistent-artifacts/apps/{app}/connection/{connection_id}`.  Draft the
     migration onto the seam::

         from application_sdk.common.incremental import get_persistent_s3_prefix

         prefix = get_persistent_s3_prefix(connection_qualified_name, app_name)

     Import from the **package**, not from `.helpers` / `.marker`: the package
     is the published surface (its `__all__`), the submodules are an
     implementation detail that may move.  Where the app then reads or writes
     the incremental marker beneath that prefix, propose
     `fetch_marker_from_storage` / `persist_marker_to_storage` in the same
     breath rather than leaving a hand-rolled marker key on top of an
     SDK-derived prefix.  Return `outcome = "fix"`.

  2. **The path only resembles the layout** — it is a *different* directory the
     helper cannot produce and does not own.  The check matches the exact
     four-segment sequence, so the shapes an earlier root-segment match caught
     (`apps/<app>/state/…`, `apps/<app>/workflows/<id>/config.json`, the
     Argo-compatibility `{cqn}/parquet/markers/<phase>`) no longer fire — but a
     new one can.  Propose an inline
     `# conformance: ignore[P048] <reason>` naming what the path *is*, and say
     in the residue that the seam does not own it.  Return
     `outcome = "suppress"`.

  **Say the migration cost out loud.**  Moving off a hand-built prefix moves the
  directory the app's cross-run state lives in, so the first run after the fix
  reads no marker and behaves like a full crawl unless the old key is read as a
  fallback (or the state is copied across).  A proposal that does not mention
  this is not reviewable — a silent full re-crawl on a large connection is a
  worse outcome than the drift the rule is reporting.  Never claim the edit is
  mechanical.

  **Do not propose "suppress" merely because the site is in another repo.**  The
  tier is already WARN for exactly that reason: these are existing sites awaiting
  a migration, not a merge block.

- **P049 StrictConnectionQualifiedNameParse** (BLOCK) — a function takes a
  `connection_qualified_name`, splits it apart itself, and can `raise` out of
  its own body, without deriving the value through `get_persistent_s3_prefix`
  or `extract_epoch_id_from_qualified_name`.  The SDK **warns and proceeds**
  when the last segment is not an epoch; an app that raises on the same input
  fails only for connections named rather than epoch-stamped, which is a
  property of how a tenant provisions connections and of nothing under test.
  The finding is anchored at the earliest `raise` in the function.

  Draft, in order of preference:

  1. **Delegate the parse (preferred)** — replace the local split with the seam
     and let the SDK decide what is fatal::

         from application_sdk.common.incremental import (
             extract_epoch_id_from_qualified_name,
             get_persistent_s3_prefix,
         )

     Use `get_persistent_s3_prefix` when the function wants the state
     *location*, and `extract_epoch_id_from_qualified_name` when it wants the
     connection id alone.  A typed app error raised *around* the SDK call —
     catching the SDK's own error and re-raising the app's — is the correct
     post-fix shape and clears the rule.  Return `outcome = "fix"`.

  2. **Keep the parse, drop the strictness** — where the function genuinely
     cannot call the seam (an import cycle, or the value is not a connection
     qualified name after all), propose demoting the `raise` to the SDK's own
     contract: `logger.warning(...)` with a `%`-style message and proceed with
     the segment.  Matching the SDK's degradation is the point of the rule; the
     local parse is not.  Return `outcome = "fix"`.

  3. **Fallback** — only when the stricter contract is *deliberate* and the
     app's own reason is stronger than the SDK's, draft an inline
     `# conformance: ignore[P049] <reason>` on the `raise` line.  The
     justification must say what breaks if the name-based qualified name is
     accepted, not merely that the app prefers to raise.  Return
     `outcome = "suppress"`.

  **The layouts the helper does not own are not a P049 escape.**  The rule does
  not care what path the function builds — only that it re-decides which
  segment is the connection id and hard-fails.  A function whose parse feeds an
  unrelated directory still diverges on exactly the input CONNECT-1136 broke on.

  **This one is BLOCK, and finds zero violations across every connector app
  today.**  So a P049 finding is new code, not inherited drift: treat a
  suppression proposal as the exception it is, and never propose one without
  reading the enclosing function.

- **P053 LocalCredentialRouting** (WARN) — app code turns a workflow input's
  credential channels (a pre-built `CredentialRef` field, `credential_guid`,
  `agent_json`, inline `credentials`) into a credential itself, or declares its
  own copy of the credential types.  The finding names which shape fired:
  `CredentialRef.resolve(...)` / `CredentialRef.resolve_or_none(...)`,
  `CredentialRef(credential_guid=...)`, `inline [{key, value}] flattening`
  (grouped per function, anchored at the first site), or a module-level
  `CredentialValue` / `CredentialMap` / `InlineCredentials` / `Bounded*Credential*`
  alias.  It only fires when the app's `uv.lock` resolves
  `atlan-application-sdk` >= 3.40.0, so the seam is importable.

  Draft, by shape:

  1. **A local router** (`build_credential_ref(input)` and relatives) —
     replace the body with the seam and delete the local copy::

         from application_sdk.credentials import route_credentials

         ref, inline = route_credentials(input)

     Declare `run_credential_field: ClassVar[str] = "<app>_credential"` on the
     input class only when it carries more than one `CredentialRef` field;
     `route_credentials` otherwise finds the toolkit-generated one itself.  It is
     a class declaration, not a call argument, so the preflight gate makes the
     same choice.  On the task side, replace the
     `resolve_credential_raw(ref)`-or-inline branch with
     `self.context.resolve_credential_raw_or_inline(ref, inline)`.  A `SqlApp`
     subclass that only needs the ref already has
     `self.resolve_credential_ref(input)`.  Return `outcome = "fix"`.

  2. **Inline flattening over a dict payload** (`workflow_args.get("credentials",
     [])` iterated into a dict) — `route_credentials` reads attributes, not
     dict keys, so propose `normalize_inline_credentials(raw)` from
     `application_sdk.credentials` for that half, and say in the residue that
     the dict-shaped router should move onto the typed input so the whole
     function can become `route_credentials(input)`.  Return
     `outcome = "fix"`.

  3. **A local type alias** — replace the alias with an import of
     `CredentialValue` / `CredentialMap` / `InlineCredentials` from
     `application_sdk.credentials`.  The SDK's `CredentialValue` also admits
     `float`, so a field retyped onto it accepts slightly more than a local
     `str | int | bool | None` did; name that in the proposal.  Return
     `outcome = "fix"`.

  **Say what the migration changes.**  The local copies disagreed on
  behaviour, not just shape: one that built `CredentialRef(credential_guid=...)`
  directly never routed `agent_json`, so after the fix an agent-mode run
  resolves through the agent for the first time; one that used
  `resolve_or_none` swallowed a misrouted input that `route_credentials` now
  raises on (`CredentialRoutingError`, naming the cause).  A proposal that does
  not name which of these applies is not reviewable.  Never claim the edit is
  mechanical.

  **Fallback** — a second, per-source credential GUID carried in some other
  field (`CredentialRef(credential_guid=input.cloud_source)`) never fires: the
  rule only matches the input's own `credential_guid` channel.  What can still
  fire outside the seam's model is `CredentialRef.resolve` over an object that
  is not the entry-point input; for that, propose an inline
  `# conformance: ignore[P053] <reason>` naming what is resolved, and return
  `outcome = "suppress"`.  Being in another repo is not a reason to suppress;
  the tier is already WARN for that.

  **For the migration lane.**  The lane edits the files: change the code, do
  not only describe a change.  An app override of `resolve_credential_ref`
  (or the deprecated `_resolve_credential_ref`) is a local router like any
  other: `SqlApp`'s own method is `CredentialRef.resolve_or_none(input)`, so on
  a `SqlApp` subclass an override whose body is only that call is deleted, and
  any other override returns `route_credentials(input)[0]`.  `normalize_inline_credentials` differs from
  most local flatteners: it raises `CredentialParseError` on a repeated key or
  a non-scalar value, gives `""` for a missing `value`, and keeps `extra.*`
  keys flat and dotted; move every reader of a nested `extra` dict onto the
  dotted keys in the same edit.  A fix never logs, prints or copies a
  credential value.

```decided-defaults
{"rule": "P053", "fix_shape": "route-credentials", "decision": "Replace CredentialRef.resolve(input) or CredentialRef.resolve_or_none(input) on the entry-point input, and any try/except CredentialRoutingError that falls back to inline credentials around it, with ref, inline = route_credentials(input) from application_sdk.credentials; pass inline on where the code used the inline credentials, and delete the local router. Where the old code raised when no credential was given, keep that: raise CredentialRoutingError() when ref is None and inline is empty. A misrouted input (agent mode with an empty spec) now raises CredentialRoutingError instead of falling back to a GUID or to inline credentials; the PR names that change. Inside the app's own resolve_credential_ref / _resolve_credential_ref override: when the class extends SqlApp (whose method is only CredentialRef.resolve_or_none(input)) and the override's body is only that call, delete the override; otherwise the override returns route_credentials(input)[0].", "why": "route_credentials is the routing the preflight gate uses, so the gate and the tasks resolve the same credential; every input that routes today resolves to the same ref.", "pr_note": "A misrouted credential input now fails at routing with CredentialRoutingError instead of falling back to a GUID or inline credentials."}
{"rule": "P053", "fix_shape": "guid-ref-route", "decision": "CredentialRef(credential_guid=input.credential_guid) built from the entry-point input becomes ref, inline = route_credentials(input), with the same raise kept where the old code raised on no credential. Only the input's own credential_guid channel: a second, per-source GUID field is not changed.", "why": "The guide's after-shape: route_credentials is the routing the preflight gate uses; a GUID input resolves to the same credential as before.", "pr_note": "Agent-mode inputs (extraction_method=agent with agent_json) now resolve through the agent instead of the GUID; a misrouted input fails at routing with CredentialRoutingError."}
{"rule": "P053", "fix_shape": "inline-normalize", "decision": "An inline [{key, value}] flattening becomes normalize_inline_credentials(raw) from application_sdk.credentials (on a typed input, the inline half of route_credentials). Move every reader of a nested extra dict onto the dotted extra.* keys in the same edit; keep whatever the old code did when there were no credentials.", "why": "The guide's after-shape: one normaliser, so the same pairs give the same keys in every app.", "pr_note": "Malformed inline credentials now fail with CredentialParseError instead of being kept or overwritten: a repeated key, a non-scalar value, an extra given as a string that is not a JSON object, or a key that is the dotted parent of another key. A pair with no value gives \"\"."}
{"rule": "P053", "fix_shape": "not-entry-input-ignore", "suppress": true, "reason": "resolves a credential that is not the entry-point input", "decision": "CredentialRef.resolve over an object that is not the entry-point input (a per-source or per-connection object): keep the call and add '# conformance: ignore[P053] resolves a credential that is not the entry-point input: <what it resolves>' on the call line.", "why": "The guide's end state for this shape: the seam routes only the entry-point input's own channels."}
```
