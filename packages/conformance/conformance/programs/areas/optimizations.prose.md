---
kind: responsibility
name: optimizations-area
description: >
  Maintains the current O-series violation-set and drives remediation of
  optimisation / recommendation findings.  Fully implemented: O-series fixes
  are judgment edits with a gate that bites (behavioural tests catch a
  bytes/str regression), so the bounded loop is safe to run here.
---

### Maintains

The current set of unsuppressed O-series (optimisation) conformance findings
in the working tree, classified by disposition (FAILING / WARNING) and
remediability.

#### violations-optimizations

The fingerprint-set of all unsuppressed FAILING O-series results in the
current working tree, as reported by `suite.runner --series O`.

Most O-series rules are WARN-tier; O007 and O008 are BLOCK-tier (FND-6481),
so in **default** mode this facet holds only their FAILING results (warnings do
not fail the gate).  In **strict** mode the fingerprint-set also includes
unsuppressed WARNING results, which is where O001 remediation actually runs.

This facet's fingerprint moves when any O-series finding is resolved (fixed or
suppressed with justification) or when new ones appear.  An unchanged
fingerprint-set across loop iterations is the oscillation signal.

Postcondition (deterministic validator — never render-attested):

> `atlan-application-sdk-conformance detect --repo . --series O` exits 0
> (zero unsuppressed FAILING results).  In strict mode, additionally: the
> `atlan/summary.warning` count for O-series in the SARIF output is 0 (every
> O-series WARNING was cleared by a real fix or a justified suppression).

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

Input-driven: re-render this node when any `*.py` file under `scope` changes.
This is the Reactor-ready wake source — in the Claude Code skill path, the
skill caller re-invokes on demand rather than watching the filesystem.

### Execution

```prose
call detect-fix-recheck
  scope: scope
  series: "O"
  rule_ids: rule_ids
  mode: mode
  max_attempts: 5
```

### Fix Prescription

_Read by `remediate-finding` when `finding.area == "optimizations"`._

Consult the finding's `hint` and `message`, then look at the actual source
lines around `finding.line` in `finding.file` before proposing a fix.

**Judgment rules** (`classification = "judgment"`; always route to residue).
Two classes of rule apply in this area: **O001, O005, O007 and O008 are `autofixable = true`** — the
lane applies the prescription below and residues the result for audit —
while **O002, O003, O004 and O006 are `autofixable = false`**, *migration*
rules: for those, apply nothing and return `not_remediable = true` with a
`migration_brief` built from the reference app named by
`finding.canonical_reference` (see `remediate-finding`'s *Reference apps,
impact analysis and verification*).  Produce a `"fix"` outcome only for the
four auto-fixable rules:

- **O001 MsgspecOverStdlibJson** — the site calls `json.dumps(...)` or
  `json.loads(...)` on the stdlib module.  `msgspec` is **not** a drop-in, so
  this is never mechanical:
  - Python contract build hooks under `contract/templates/`, and hooks directly
    in `contract/` (such as `merge_manifest.py`, run by `contract/post-generate.sh`),
    run with system Python outside the app's SDK environment. Leave their stdlib
    JSON calls unchanged and add no suppression; they cannot rely on the
    SDK-provided `msgspec`, and O001 does not flag them.
  - A compatibility fallback is already compliant: keep `json.dumps(obj)` when
    it is in an `except TypeError` handler for a `try` body that attempts
    `msgspec.json.encode(obj)` with the same argument expression. The normal path uses
    msgspec, while stdlib preserves a custom encoder fallback. Verify integers above 64 bits with downstream readers. This does not cover `json.loads`, a different
    argument, a handler without a matching msgspec attempt, or ordinary stdlib
    serialization.
  - `json.loads(s)` → `msgspec.json.decode(s)` is usually direct (msgspec accepts
    `str` or `bytes`).
  - `json.dumps(obj)` → `msgspec.json.encode(obj)` returns **`bytes`, not `str`**.
    Inspect the call site: if the result is written to a text sink, passed
    where a `str` is required, or concatenated with `str`, append `.decode()`.
    If it feeds a bytes sink (file opened `"wb"`, a socket, a hash), leave as
    bytes.
  - Use `order="sorted"` for key sorting, and `msgspec.json.format(encoded, indent=2)` for indentation. Check exact output and leave unsupported combinations for review.
  - **The output bytes change even with no kwargs to translate.** Two stdlib
    defaults have no msgspec equivalent: `json.dumps` separates with `", "` and
    `": "` while msgspec is always compact, and `ensure_ascii=True` escapes
    non-ASCII as `\uXXXX` while msgspec always writes UTF-8.  So only a call
    already passing `separators=(",", ":")` **and** `ensure_ascii=False`
    round-trips byte-identically.  For every other `dumps`, find what consumes
    the string.  If the string is stored as one attribute value and a consumer
    outside the app compares it as text, the next bullet applies instead: do
    not swap.  If a consumer
    inside the app hashes it, commits it, diffs it, signs it or compares it
    byte-for-byte, prove the change on real input (for a
    committed file, dump its current content both ways and compare) and say
    in residue what will change.  Do not rewrite a committed file to match;
    the edit touches the call site only.
  - **When the bytes leave the app, leave the site on stdlib `json`.**  No
    msgspec call reproduces stdlib's default output (no separators option, no
    `ensure_ascii` option). Rewriting msgspec's
    text corrupts values that contain `", "`.  So if the encoded string is
    stored as one attribute or field value and a consumer outside the app
    hashes or byte-compares that value as text, do not swap: any swap changes
    every stored value once on every tenant, and moves any length limit
    measured on the string.  This applies only where msgspec cannot reproduce
    the output: a call already passing `separators=(",", ":")` and
    `ensure_ascii=False` needs a golden test. If it passes the output is
    byte-identical to `msgspec.json.encode(...).decode()` and makes the swap.
    Prove the consumer before you stop: trace the string from the call to
    the attribute key or field it is stored in, then to the code outside the
    app that hashes or compares that value as text.  Then add
    `# conformance: ignore[O001] <reason>` where the reason names the
    attribute key or field and that location (repo and file:line), e.g.
    `ignore[O001] rawDataTypeDefinition, hashed as text at <repo>/<path>:<line>`.
    A reason that names neither, a consumer that only parses the JSON, or one
    inside the app, is not a reason: make the swap.  A `dumps` that
    serializes a whole entity or document never qualifies, even when that
    document is hashed later: it has no single attribute key to cite, and
    the publish app parses the whole document of an entity file before it
    diffs it.  So the dumps that writes the file makes the swap, while a JSON
    string stored as one attribute value inside that entity is hashed as text
    and stays.  O001 is WARN-tier, so only a strict-mode run hands the lane
    this finding: return `outcome = "suppress"` with
    `suppression_reason = "site-exception"` and residue it.  A directive
    already in place is the terminal state in any mode: do not strip it on a
    later run.
  - Translate `default=` to `enc_hook=` for unsupported types only. Normalize
    datetime, dataclasses, bytes and Decimal first if the consumer requires
    custom rendering. Convert NumPy arrays explicitly. Verify non-string keys,
    integers above 64 bits and NaN (encoded as null). Catch `msgspec.DecodeError`
    in place of parser-specific errors. Retain stdlib imports still in use.

- **O002 LegacyAssetSerialization** (asset-mapper, BLDX-1492) — an asset is
  serialized with the pydantic `.dict()` method in a module that imports pyatlan
  asset models.  The asset-mapper transform task writes assets through the SDK's
  serialization seam — `out_f.write(entity_bytes(asset, envelope=...) + b"\n")`
  (`from application_sdk.common.asset_serialization import entity_bytes`) — which
  emits the nested-entity wire shape the platform ingests; `.dict()` produces a
  flat dict that still needs hand-conversion.  For a `pyatlan_v9` asset, draft
  the switch to `entity_bytes(asset, ...)` (note it returns `bytes`, so the sink
  must be a bytes/JSONL writer).  Never draft `asset.to_nested_bytes()`: it
  bypasses the seam and trips P052.

  If the asset is a legacy `pyatlan.model.assets` model (O004 fires in the same
  file, and the O002 message says so), **do not** draft the `entity_bytes`
  switch on its own: a v1 model falls through to `model_dump()`, whose
  snake_case field names are not the Atlas wire shape, so the rewrite would
  emit malformed entities while looking finished.  The fix is the O004
  migration first — move the model to `pyatlan_v9.model.assets` and confirm
  every field the mapper sets exists on the v9 class — and only then the
  serialization switch.  Draft both together as one proposal, or route the
  site to residue if the model migration is not in reach.

  If the flagged `.dict()` is on a **non-asset** pydantic model, propose an
  inline `# conformance: ignore[O002] <reason>` instead.

- **O003 UntypedAssetMapperReturn** (asset-mapper, BLDX-1492) — a function builds
  a pyatlan asset and returns it but declares no return annotation.  Draft the
  smallest mechanical fix: add `-> <Asset>` naming the asset class the function
  constructs (e.g. a function building and returning a `Table` becomes
  `def map_table(...) -> Table:`).  If the function legitimately returns a union
  or `Optional`, annotate accordingly.  Classification is `"judgment"` only
  because the author may intend a wider return type; the edit is otherwise
  mechanical.

- **O004 LegacyPyatlanAssetImport** (asset-mapper, BLDX-1492) — app code imports
  asset models from the legacy `pyatlan.model.assets` package instead of
  `pyatlan_v9.model.assets` (the optimized v9 surface the asset-mapper pattern is
  built on).  `pyatlan_v9` ships inside the existing `pyatlan>=9` dependency — no
  dependency change is needed.  Draft a proposal in two parts, and **never** a
  blind `pyatlan` → `pyatlan_v9` string swap:

  1. **Rewrite the import** — `from pyatlan.model.assets import Table, Column` →
     `from pyatlan_v9.model.assets import Table, Column`.

  2. **Adapt every construction site** — the v9 models are not a drop-in rename:
     attribute names and the serialization API differ.  In particular, switch
     asset serialization from the pydantic `asset.dict()` form to the SDK's
     `entity_bytes(asset, ...)` seam used by the transform task (this also clears
     any O002 finding without tripping P052).  Read each `Table(...)`/`Column(...)` call and confirm the
     kwargs exist on the v9 model; note any that don't in residue rather than
     dropping them.

  Shape the result after the reference asset-mapper apps (`atlan-openapi-app`,
  the migrated `atlan-metabase-app`); full guidance in `docs/upgrade-guide-v3.md`.
  **Intentional legacy pin:** if the connector is deliberately still on the
  built-in `AtlasTransformer` (which depends on `pyatlan`), propose an inline
  `# conformance: ignore[O004] <reason>` naming that constraint instead — the
  B001 deprecation nudge will steer the larger migration.  Classification is
  `"judgment"`.

- **O006 DirectRocksdictImport** (canonical-dependency) — app code imports the
  `rocksdict` package directly (`from rocksdict import Rdict`, `import
  rocksdict`, or an aliased/submodule form) and hand-rolls its own RocksDB
  wrapper.  The SDK already ships
  `application_sdk.common.spillable_dict.SpillableDict` — a
  `MutableMapping`-compatible dict built on the same `rocksdict.Rdict` — so the
  finding is a nudge to stop reinventing the wrapper.  `SpillableDict` is **not**
  a drop-in import swap, so this is never mechanical — judge the site first:

  - **Values** — `SpillableDict` pickles values on write and unpickles on read,
    so a hand-rolled JSON serialize/deserialize step (the shape that bit
    CNCT-80/CNCT-191: `put()` special-cases `str`, `get()` unconditionally runs
    `json.loads()`, and a stored string that is also valid bare JSON round-trips
    as `int`/`bool`/`None`) is simply deleted, not translated.  If the wrapper's
    only serialization is that hand-rolled JSON step, migrating to
    `SpillableDict` removes the bug class outright.
  - **Keys** — `SpillableDict` restricts keys to `str | int | float | bool |
    bytes` and raises `TypeError` on anything else.  If the flagged wrapper keys
    on a tuple, a `None`, or a custom object, a plain migration will not type —
    either reshape the key into a supported primitive, or suppress with
    `# conformance: ignore[O006] <reason naming the non-primitive key type>`
    (routed to residue).
  - **Options surface** — `SpillableDict` builds its own `rocksdict.Options`
    internally and exposes no tuning surface.  A wrapper that passes a custom
    `Options`/`BlockBasedOptions` (block cache, compaction style, prefix
    extractors) has no equivalent knob — that is a deliberate-`Options` case,
    so propose an inline `# conformance: ignore[O006] <reason>` naming the
    tuning it depends on rather than migrating.
  - **Association-list / merge semantics** — `SpillableDict.append_to_key` is a
    read-modify-write list append (unpickle the whole list, append, repickle),
    **not** RocksDB's atomic merge operator: it is not thread-safe and costs
    O(K²) for K repeated appends to one key.  If the flagged wrapper relies on
    a native `Rdict` merge/`append_to_key` for atomicity or for high-frequency
    append throughput, that is a justified suppression —
    `# conformance: ignore[O006] <reason>` naming the merge semantics
    `SpillableDict` does not provide.

  When none of those carve-outs applies (picklable values, keys already in
  `str | int | float | bool | bytes`, no custom `Options`), draft the migration:
  replace the `rocksdict` import and the hand-rolled wrapper class with
  `from application_sdk.common.spillable_dict import SpillableDict`, route the
  call sites through the `MutableMapping` API, and drop the now-dead
  serialize/deserialize helpers.  Classification is `"judgment"` (the
  key-type / `Options` / merge-semantics call requires reading the call site),
  so the edit is routed to residue for human confirmation.
- **O005 UnresolvedAppNamePlaceholder** (superseded by P074 AppNameNotDerived,
  FND-6324: findings now arrive as P074, blocking and not auto-fixed; the fix
  below is unchanged) (dag-write-path, CONNECT-183) — a plain
  string literal (or an escaped-brace f-string, `f"atlan-{{app_name}}-prod"`,
  whose braces are *not* interpolated) still carries an unsubstituted
  `{app_name}` token, so the literal token freezes into whatever it is assigned
  to instead of the real app name.  This is never a mechanical fix — the right
  resolution depends on where `app_name` is actually available, so
  classification is always `"judgment"`:
  - If the app name is already in scope at the literal's site (a variable, a
    parameter, a manifest field), draft the smallest resolution: an f-string
    (`f"atlan-{app_name}-prod"`) or `"atlan-{app_name}-prod".format(app_name=...)`.
    Keep every other placeholder in the template untouched — a second
    unresolved token (e.g. `{dep}`) is out of O005's scope and must not be
    "fixed" by binding it to something wrong.
  - If the name is *not* in scope, the value must be threaded in from the
    caller that has it — draft that threading, or note in residue that the
    call graph needs a human (the rule is WARN-tier precisely because this
    judgment cannot be automated).
  - **Shared helper (FND-195):** `application_sdk.common.task_queue`
    (`derive_task_queue` / `resolve_manifest_tokens`) is the canonical
    remediation target, but it ships only with the SDK release that carries
    FND-195 — do **not** draft an import of it into a repo pinned to an
    earlier SDK (the import would not exist).  Prefer the in-scope f-string /
    `.format(app_name=...)` fix there, and note the helper as the follow-up
    once the SDK is bumped.
  - **Legitimate cross-file resolution:** if the template is deliberately
    resolved by a caller in a *different* file than the one scanned (the
    rule's known blind spot), propose an inline
    `# conformance: ignore[P074] <reason naming the resolving caller>` (P074
    reports it now; `ignore[O005]` suppresses nothing) instead
    of an edit, and route it to residue for human audit — an escaped-brace
    f-string (`f"{{app_name}}"`) is almost never legitimate, since nothing
    downstream can interpolate it either.
  - Never "resolve" the token by hardcoding a concrete app name: that hides
    the finding while freezing the wrong value into every other tenant.

**Suppress outcome (strict mode only, WARNING-tier findings)**:

When `mode == "strict"` and the site legitimately needs stdlib `json` (e.g.
interop with a library that requires a `str` and the bytes-decode round-trip
is wasteful, or a `json.JSONEncoder` subclass), the model may propose an
inline `# conformance: ignore[O001] <justification>` instead of a fix.  Route
every suppression to residue for human audit.  The byte-changing-defaults
carve-out above is one such `site-exception`: like every O001 suppression the
lane writes it only in strict mode, and once it is in place no mode strips
it.

- **O007 ReplaceOrjson** (FND-6481) — migrate bound references, including aliases.
  Add `import msgspec`. Only automate plain `orjson.loads(x)` to
  `msgspec.json.decode(x)` and `orjson.dumps(x)` to `msgspec.json.encode(x)`
  when the shape and error contract are verified. Review `default=` as
  `enc_hook=` because native bytes, datetime and Decimal bypass hooks.
  For manual review use `msgspec.Raw` only for validated fragments, `order="sorted"`
  for sorting, `msgspec.json.format` for indentation and append a newline for NDJSON.
  Replace JSONDecodeError with msgspec.DecodeError. For byte input also handle UnicodeDecodeError. Review OPT_NON_STR_KEYS
  and all other flags individually. Leave ambiguous edits in residue.
  Rerun detection and the app tests, including representative byte comparisons.

- **O008 OrjsonImport** (FND-6481) — resolve O007 first. Remove only the stale
  import bindings. Preserve unrelated imports and check the application starts.
  Leave dynamic access or unresolved aliases for review.
