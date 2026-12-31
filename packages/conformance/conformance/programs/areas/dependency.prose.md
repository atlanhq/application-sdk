---
kind: responsibility
name: dependency-area
description: >
  Maintains the current D-series violation-set and drives remediation of
  pyproject.toml dependency-contract findings.  Mechanical fixes (add an SDK
  upper bound, delete a redeclared line, raise the requires-python floor) are
  applied automatically; the bare-SDK-pin case is proposed and routed to
  residue for human review.
---

### Maintains

The current set of unsuppressed D-series (dependency-contract) conformance
findings in the working tree, as reported by `suite.runner --series D`.

#### violations-dependency

The fingerprint-set of all unsuppressed FAILING D-series results.  Extends to
include WARNING results in strict mode —
D002/D003/D004/D006/D007/D008/D012/D013/D014/D015/D016/D017/D018 are WARN-tier, so they are
processed in strict mode; D001, D005, D009, D010, D011, D019 and D020 are BLOCK-tier and
processed in both modes.

This facet's fingerprint moves when any D-series finding is resolved (fixed or
suppressed with justification) or when new ones appear.  An unchanged
fingerprint-set across loop iterations is the oscillation signal.

Postcondition (deterministic validator — never render-attested):

> `atlan-application-sdk-conformance detect --repo . --series D` exits 0
> (zero unsuppressed FAILING results) after all remediable findings are
> processed.  In strict mode, additionally: the `atlan/summary.warning` count
> in the SARIF output is 0 (zero unsuppressed WARNING results).

### The re-detection gate is authoritative for this area

D-series edits change `pyproject.toml` text, **not** the installed
environment: the loop does not `uv sync` between the edit and the gates.  The
orthogonal gate (`uv run … pytest`) therefore runs against the *unchanged*
resolved env, so it can neither break (no wrongful revert) nor validate a
dependency edit — a green orthogonal result here is vacuous and must not be
read as confirming the fix.  The protective gate for D is
`recheck-narrowest`, which re-runs `suite.runner --series D` scoped to the
touched `pyproject.toml`; the detector reads the file directly, so the edit is
reflected and the finding's fingerprint genuinely disappears only when the
text is correct.  Treat D edits like suppression-only edits with respect to
trust in the test gate: rely on re-detection.

**No gate validates the D001 cap *value*, only its presence.** `D001`'s
detector (`_is_bounded_specifier`) tests only that an upper bound exists — a
wrong cap such as `<3.0.0` that *excludes* the installed major still clears the
finding and ships a broken pyproject.  The D001 prescription in this file's **Fix Prescription** section (cap at the
next major so the range includes the pinned version) is therefore the sole
safeguard for cap correctness; the remediator must follow it exactly, and the
human review of residue is the
backstop.

**`D011` validates the specifier's *shape*, not its *values*.**  The detector
rejects pins and uncapped ranges, so a bare name or `==0.13.0` cannot slip
through as `D001`'s wrong cap can.  What it does **not** check is whether the
cap is the right one: rewriting `>=0.17.0` to `<=0.1.0` clears the finding while
freezing the repo on an ancient release.  The prescription below (cap at
`1.0.0`; keep any existing floor, never lower one) is the only safeguard for
that, and human review of residue is the backstop.

The lock branch (branch 4) is also the one D-series finding whose fix is
**not** a `pyproject.toml` edit — it needs `uv lock`.  The re-detection gate
reads the lock for that branch, so an edit that does not run `uv lock` will not
clear it.

### Requires

- `scope` — repository root path.
- `mode` — `"default"` or `"strict"`.
- `rule_ids` — optional list of exact rule IDs (propagated from the
  top-level entry). Forwarded verbatim into every runner invocation this
  area makes — the loop's detect calls and the suggest-only
  `detect-violations` calls alike — so a `--rule`-scoped run stays scoped
  here rather than silently widening to the whole series at this hop.

### Continuity

Input-driven: re-render when `pyproject.toml` under `scope` changes.  In the
Claude Code skill path the skill caller drives re-invocation on demand rather
than watching the filesystem.

### Execution

```prose
call detect-fix-recheck
  scope: scope
  series: "D"
  rule_ids: rule_ids
  mode: mode
  max_attempts: 5
```

### Fix Prescription

_Read by `remediate-finding` when `finding.area == "dependency"`._

Consult the finding's `hint` and `message`, then read the actual lines around
`finding.line` in `finding.file` (always `pyproject.toml`) before proposing a
fix.  The re-detection gate is authoritative for this area — see
**The re-detection gate is authoritative for this area** above.

**Mechanical rules** (`classification = "mechanical"`, `outcome = "fix"`):

- **D001 UnpinnedSdkDependency** (`classification = "mechanical"`) — the
  `atlan-application-sdk` entry in `[project.dependencies]` has a lower bound
  but no upper bound (e.g. `"atlan-application-sdk>=3.17"` or
  `"atlan-application-sdk[sql]>=2.3.1"`).  Add an upper bound at
  **(lower-bound major + 1).0.0** so the cap *includes* the pinned version and
  stops the next major: read the major from the existing lower bound
  (`>=3.x` → major 3 → `,<4.0.0`) and append it to the specifier, preserving
  any `[extras]`.
  `"atlan-application-sdk[sql]>=3.17"` → `"atlan-application-sdk[sql]>=3.17,<4.0.0"`.

  **Bare-pin exception** (`classification = "judgment"`): if the entry has no
  version at all (`"atlan-application-sdk"` or `"atlan-application-sdk[workflows]"`),
  there is no major to infer — the correct supported range is a human call.
  Route to residue with a proposed `">=<current>,<<next-major>.0.0"` for the
  maintainer to confirm.

- **D002 RedeclaredSdkManagedDependency** — the named package is already
  pinned by the SDK and redeclared in the app's `[project.dependencies]` or a
  `[project.optional-dependencies.*]` array.  Delete the entire redeclaring
  line (the SDK installs it transitively).  Remove only that one entry; leave
  the rest of the array intact.  If the deletion empties the array, leave the
  empty array rather than removing the table.

- **D004 RedeclaredSdkManagedDependencyInGroups** — same as D002 but the
  redeclaration is in a `[dependency-groups.*]` table. First check whether
  app-owned test source directly imports the package: if it does, keep the
  entry because it is a direct test dependency, not redundant SDK tooling. A
  production-only import does not qualify. For any other D004 finding, delete
  the entire redeclaring line; if the SDK-managed package is SDK test tooling
  the app genuinely needs, prefer pulling it in via
  `atlan-application-sdk[tests]` instead. Remove only that one entry.

- **D011 ConformanceDependencyContract** (`classification = "mechanical"` for
  branches 1, 2 and 3) — BLOCK-tier, no suppress path in default mode, same as
  D001.  One rule, four branches; read the message to tell them apart, because
  the fix differs.  The canonical target in
  all four cases is
  `"atlan-application-sdk-conformance<=1.0.0"` in
  `[dependency-groups].dev`.  A floor is accepted but not required, so a repo
  already carrying the earlier `">=0.17.0,<1.0.0"` (the form
  `atlan-app-template` ships) raises no finding and must not be rewritten.

  1. *"does not declare"* — the package appears in no dependency array, so
     `uv run atlan-application-sdk-conformance` (the form this loop and the
     bootstrapped `remediate` skill use) fails to spawn.  Add the canonical
     entry; create the `[dependency-groups]` table with a `dev` array if the
     file has none.  `finding.line` anchors at the `[dependency-groups]`
     header, or line 1 when there is no such table.  **Never** add it to
     `[project.dependencies]` — that ships a dev-only tool in the runtime
     image, and branch 2 below will then fire on your own edit.
  2. *"is declared in `[project.dependencies]`"* — a placement violation, not
     a spawn one: the script does run, so nothing else fires.  **Move** the
     entry — delete the `[project.dependencies]` line and add the canonical
     entry to `[dependency-groups].dev` (or to the dev group the repo already
     uses) — do not leave the runtime line in place beside a new dev-group
     entry, which is the failure mode this branch exists to catch.  If a
     correct dev-group entry already exists, deleting the runtime line is the
     whole fix.  `finding.line` anchors at the offending
     `[project.dependencies]` entry.
  3. *"cannot float"* — declared, but the specifier is a pin (`==0.13.0`,
     `===0.13.0`, `~=0.17.0`) or uncapped (`>=0.17.0` with no upper bound).
     Rewrite **that entry only** to the canonical capped form, preserving its
     position in the array.  Where the offending entry already carries a floor
     worth keeping, add the cap and leave the floor as it is
     (`>=0.19.0` → `>=0.19.0,<1.0.0`); never lower a floor, and never add one
     that was not there.  `finding.line` anchors at the declaring line.
  4. *"no entry in uv.lock"* — declared and floating, but unresolved in the
     lock.  This one is **not** a `pyproject.toml` edit: run `uv lock` and
     commit the result.  Classify it `judgment` and route to residue if the
     loop cannot run `uv lock` in its environment — a hand-edited `uv.lock` is
     never an acceptable fix.

  For branches 1, 2 and 3, note in the edit description that `uv lock` must be
  re-run so the change reaches the lockfile: the re-detection gate reads
  `pyproject.toml` for those branches and will pass without it, and branch 4
  then becomes the next finding.

- **D006 IncompatibleRequiresPython** — the app's `[project].requires-python`
  lower bound is below the SDK's floor.  Replace only the lower-bound clause
  with the SDK floor named in the finding message (`>=3.11`), preserving any
  upper bound: `requires-python = ">=3.10,<4.0"` → `">=3.11,<4.0"`;
  `requires-python = ">=3.10"` → `">=3.11"`.

- **D016 RequiresPythonExcludesRuntimePython** — the app's
  `[project].requires-python` shuts out Python 3.13, the version
  `app-runtime-base:3` ships.  Replace only the upper-bound clause so the
  runtime version named in the finding message is admitted, preserving the
  lower bound: `">=3.11,<3.13"` → `">=3.11,<3.14"`; `">=3.11,<=3.12"` →
  `">=3.11,<3.14"`.  Never lower the floor and never pin `==3.13.*`.  For an
  exact-pin spelling (`==3.12.*`, `~=3.12.0`) the intent is not mechanical:
  propose `">=3.11,<3.14"` and route to residue for human confirmation.  The
  runtime's patch floats with the image, so the range must admit every 3.13.x:
  for an explicit exclusion that shuts out any of 3.13 (`!=3.13.*`,
  `!=3.13.4`) or a micro-version pin or bound (`==3.13.0`, `<3.13.5`,
  `>=3.13.2`), do not raise an unrelated upper bound — route to residue for
  human confirmation, proposing removal of that clause.
  State in the edit description that `uv lock` must be re-run (the lock's
  `requires-python` and cp313 wheels must follow) and that the app's tests
  should be run on Python 3.13; a dependency that has no 3.13 build surfaces
  only there, and is the one legitimate reason to suppress instead.

- **D017 DeprecatedSdkExtra** (`classification = "mechanical"`, except the
  `[sql]`-widening case below) —
  `finding.line` points at an `atlan-application-sdk[...]` reference whose
  extras list names a deprecated shim; the finding message names the extra
  and its fix.  Edit **that extras list only**, keeping the version
  specifier, marker and every other extra as they are:
  `workflows`, `storage`, `iam_auth`/`iam-auth` and `azure` are removed
  outright; `daft`, `sqlalchemy` and `pandas` become `sql`, listed once
  however many of them were present.  Remove the brackets when the list ends
  up empty:
  `"atlan-application-sdk[iam-auth,pandas,sql,workflows]>=3.33,<4"` →
  `"atlan-application-sdk[sql]>=3.33,<4"`;
  `"atlan-application-sdk[iam-auth,workflows]>=3.33,<4"` →
  `"atlan-application-sdk>=3.33,<4"`.  Never touch `[incremental]` or any
  other extra.  State in the edit description that `uv lock` must be re-run
  and its diff reviewed.  Dropping a core shim changes only the lock's
  metadata.  Replacing `pandas` or `sqlalchemy` with `sql` keeps every package
  the shim installed but can add others (`[pandas]` alone gains `sqlalchemy`
  and `duckdb`), so classify that edit `judgment` and route it to residue
  when the SDK's other extras did not already include `sql`.

- **D018 SdkTestExtraInRuntimeDependencies** (`classification = "mechanical"`,
  except the runtime-import case below) — `finding.line` points at the
  `atlan-application-sdk[...]` entry in `[project.dependencies]`; the finding's
  discriminator names the test-only extra (`tests` or `harness`).  Remove that
  extra from the runtime entry, keeping the version specifier, marker and every
  other extra; remove the brackets when the list ends up empty.  If no
  `[dependency-groups]` entry already requests the extra (the message says
  which), add `"atlan-application-sdk[<extra>]<same specifier>"` to
  `[dependency-groups].dev`, creating the table if needed:
  `"atlan-application-sdk[sql,tests]>=3.33,<4"` in `[project.dependencies]` →
  `"atlan-application-sdk[sql]>=3.33,<4"` there plus
  `"atlan-application-sdk[tests]>=3.33,<4"` in `[dependency-groups].dev`.
  State in the edit description that `uv lock` must be re-run and its diff
  reviewed.  If app source outside the test tree imports a package the extra
  provides (`pandera`, `pytest`, `kubernetes`), classify the edit `judgment`
  and route it to residue: that package has to be declared directly in
  `[project.dependencies]` first.

- **D007 NonStandardBuildBackend** — set `build-backend` to `"hatchling.build"`
  in `[build-system]` and ensure `requires = ["hatchling"]`.  Build-affecting:
  state in the edit description that the app must `uv lock` / rebuild and that a
  human should confirm no backend-specific config (e.g. setuptools
  `[tool.setuptools]` tables) is left orphaned.

- **D008 WeakenedTypeChecking** — raise `[tool.pyright].typeCheckingMode` to
  `"standard"` (leave `"strict"` untouched; only `"off"`/`"basic"` are flagged).
  Replace only the mode value.

- **D015 PyrightExcludeClobbersDefaults** (`classification = "mechanical"`) —
  `finding.line` points at the `[tool.pyright].exclude` key.  **Append** the
  three built-in defaults pyright stopped applying the moment the key was
  declared — `"**/.*"`, `"**/node_modules"`, `"**/__pycache__"` — to the
  existing array, keeping every entry the repo already wrote and matching the
  array's current formatting (one entry per line if it is multi-line, inline if
  it is not).  `exclude = []` takes the same treatment: the empty list is a
  clobber, not a no-op, so it is filled rather than deleted.

  **Never delete the `exclude` key** to "restore the defaults".  The repo's own
  entries are there for a reason — `.github/**`, `app/generated/**`, scale
  fixtures — and dropping them trades a slow run for a noisy one.

  **Never introduce an `include` key.**  Scoping `include` to the source roots
  also clears this rule and is a perfectly good fix, but it changes *what gets
  type-checked* rather than what gets skipped, so it is a judgment call an app
  owner makes and not one the loop may make for them.  If a finding's repo
  already has `include`, the detector will not have raised it at all.

  Only `**/.*` is graded, so a repo that already excludes `.venv` by name is
  never a finding here — do not "normalise" such a file.

- **D009 RemoteDaprComponentFetch** — `finding.line` points at the offending
  URL; find the enclosing `[tool.poe.tasks.*]` entry (whichever form it's
  written in — `task.shell = "..."` shorthand or a full
  `[tool.poe.tasks.task]` table) — it fetches Dapr component YAMLs from
  `raw.githubusercontent.com` or the GitHub contents API for
  `atlanhq/application-sdk`. Replace that task's body with a local copy from
  the installed wheel, preserving the task's name:

  ```toml
  [tool.poe.tasks]
  download-components.shell = """
  python -c "
  import application_sdk, pathlib, shutil
  src = pathlib.Path(application_sdk.__file__).parent / 'components'
  shutil.copytree(src, 'components', dirs_exist_ok=True)
  "
  """
  ```

  Preserve the task's existing name; only its body changes. This is BLOCK-tier
  and has no suppress path in default mode, same as D001.

  Verify the new body by running it directly — `uv run --frozen python -c`
  with the same three lines — not through `uv run poe download-components`:
  poe re-launches the task through its own `uv run` without `--frozen`, and
  on a laptop with a machine-wide default index that re-resolves `uv.lock`
  onto the package firewall (D013) in a repo D012 has not fixed yet.

- **D012 UnpinnedPackageIndex** (`classification = "mechanical"`) — the root
  `pyproject.toml` does not pin PyPI as uv's default index, so the repo
  inherits whatever default index the machine supplies.  Two branches; read the
  message to tell them apart.

  1. **No default index** — append the stanza.  It is a fixed block, identical
     in every repo:

     ```toml
     [[tool.uv.index]]
     name = "pypi"
     url = "https://pypi.org/simple"
     default = true
     ```

  2. **Default index is not PyPI** — `finding.line` points at the offending
     `url =` line inside the `[[tool.uv.index]]` table that carries
     `default = true`.  Replace **only that value** with
     `"https://pypi.org/simple"`.  Leave the entry's `name` and every other
     index table alone: a non-default (`explicit = true`) internal index is
     legitimate and must survive the edit.

  Two constraints on the edit, both of which have already caused an incident
  elsewhere:

  - **Write it into `pyproject.toml`, never into a project-level `uv.toml`.**
    A `uv.toml` does override the user-level config, but it also suppresses
    `[tool.uv]` in `pyproject.toml` entirely — silently dropping every setting
    declared there (`sources`, `constraint-dependencies`, …).  uv warns about this,
    but names only `constraint-dependencies`, so the rest goes unremarked.
  - **Do not regenerate `uv.lock` as part of this fix.**  Adding the index does
    not change resolution — same versions, same hashes — so the lock must come
    out of the edit byte-identical.  If the working tree's lock is *already*
    rewritten, that is D013's finding, not this one; fix D012 first so the
    repair does not immediately undo itself.

  **Before editing, check whether D013 also fired on this repo.**  It matters
  for the gates, not just for the ordering advice above: the orthogonal gate
  runs `uv run poe test`, which is itself a `uv` invocation, so in a repo whose
  lock is poisoned the gate can rewrite `uv.lock` while validating the edit —
  the loop's own verification step becomes the thing that changes a file it
  never touched.  With the pin now in place that rewrite moves the URLs back
  *toward* PyPI, which is the desired end state, but it is still an unexpected
  diff.  Record it in the edit description so the reviewer sees the lock change
  came from the gate rather than from the prescription.

  If the repo is genuinely mandated onto an internal mirror, do not edit: propose
  `# conformance: ignore[D012] <reason>` on the finding's line and name the
  mandate in the justification.

**Advisory rules** (`autofixable = true` — the lane applies the prescription;
`classification = "judgment"` — WARN-tier, every result is routed to residue
for human confirmation):

- **D003 UnusedDependency** — a package declared in `[project.dependencies]`
  (or a `[project.optional-dependencies.*]` / `[dependency-groups.*]` array) is
  not imported anywhere in the scanned Python source.  The finding message names
  the package.  This is intentionally advisory: a dependency can be loaded
  dynamically, via an entry-point/plugin, or invoked as a server binary (e.g.
  `uvicorn`) without an explicit import.  Two such loads are recognised and not
  reported: `tzdata` when the source imports `zoneinfo`, and `pandas` when it
  imports `duckdb` and calls `fetchdf()`, `fetch_df()` or `fetch_df_chunk()`.
  Draft one of:

  1. **Remove the entry** (preferred if the package is genuinely unused): delete
     the line.  State in the edit description that you verified no dynamic load
     or entry-point registration references the package.
  2. **Move to the correct group**: if the package is test/dev tooling that
     belongs in `[dependency-groups.dev]` or `[dependency-groups.test]`, propose
     moving it there rather than removing it.
  3. **Suppress**: if the package is intentionally runtime-loaded (plugin,
     optional backend, server process), propose a `# conformance: ignore[D003]
     <reason>` comment on the entry line and explain the load mechanism.

  4. **Retain a documented app-specific minimum**: if a core dependency
     intentionally enforces a documented app-specific minimum version for an
     SDK-managed transitive package, compare it with the SDK's declared range.
     If the SDK's declared range does not guarantee the required minimum, retain
     the app-local requirement with a reasoned D003 exception.  Name the exact
     app requirement and the SDK range gap in the reason.  This exception also
     applies to a `[tool.uv] constraint-dependencies` entry.  Do not use it for
     a generic transitive floor.  A currently resolved lockfile version alone
     is not a future guarantee; remove the app-local requirement and exception
     only after the SDK range guarantees the floor.

  **A `[tool.uv] constraint-dependencies` entry in an app is also D003.**
  Every entry is surfaced for review.  Generic transitive floors belong in
  `atlan-application-sdk`'s dependency ranges, not in an app's direct
  dependencies or constraints; remove a generic app-local floor and move any
  generally required floor upstream.  Do not move a floor from
  `[project.dependencies]` into `constraint-dependencies` merely to clear
  D003, since that only relocates it.  Keep only the narrow, documented
  app-specific exception in item 4 when the SDK's declared range does not
  guarantee that minimum.  The SDK's own pyproject is exempt.

  Never auto-delete without reading the codebase context — dynamic imports,
  `__import__`, `importlib.import_module`, entry-point declarations in
  `[project.entry-points.*]`, and `console_scripts` are all legitimate uses.

- **D013 NonPyPILockfileIndex** (`classification = "judgment"`,
  `not_remediable = true`) — **always route to residue; never edit a file for
  this finding.**  The lock records a non-PyPI host, or embeds an index
  credential.

  This is deliberate, not a gap.  The repair is not a text edit: rewriting hosts
  inside `uv.lock` by hand would produce a lock whose URLs no longer match the
  resolution that generated it, which is a worse failure than the one being
  fixed, and the loop's write scope cannot run `uv` to regenerate it properly.

  Emit a residue entry carrying the recovery recipe, and lead with which branch
  fired:

  - **Credential branch** (message says *rotate the credential*) — this outranks
    everything else in the area: an index credential is in version control.
    The residue entry must say so plainly, and must say to rotate the credential
    **before** the lock is regenerated.  Do not reproduce the offending values in
    the residue entry — the finding deliberately does not quote them, and residue
    is written to a file that gets read and shared.
  - **Host branch** — restore the committed lock from version control (the diff
    is the giveaway: N insertions, N deletions, no version and no hash changed).
    If a dependency genuinely did change, re-lock with
    `uv lock --default-index https://pypi.org/simple`.

  In both cases, check whether D012 also fired.  If it did, the pin is missing
  and the rewrite will recur on the contributor's next `uv` command — say so in
  the residue entry, because fixing only the lock is a repair with a known
  expiry date.

- **D014 AbsoluteResolverFence** (`classification = "judgment"`,
  `not_remediable = true`) — **always route to residue; never delete the key.**
  A `[tool.uv] exclude-newer` (or an `exclude-newer-package` entry) is pinned to
  a fixed date, which freezes every resolve in the repo rather than applying the
  rolling cooldown its comment usually claims.

  The edit is one line, which is exactly why it must not be automatic.  Deleting
  the key does not merely clear the finding: the next `uv lock` jumps the repo
  across every release the fence was holding back — on the repos measured for
  FND-1985 that was up to 33 days, 12 conformance minors and 4 SDK minors at
  once.  Nothing in the D-series loop resolves or tests that jump (the loop does
  not `uv sync` between edit and gates), so the fix would land unvalidated and
  its blast radius would first be felt in the app's next image build.

  And the finding cannot tell drift from a deliberate hold.  At least one
  instance is an owner-gated fence with a tracking issue
  (`atlan-mongodbatlas-app`, FND-1125) whose carve-outs exist so a specific
  migration can proceed; deleting it would silently undo someone's decision.
  That distinction lives in a ticket, not in the file, so a human makes it.

  Emit a residue entry that:

  - names the fenced date and which form fired — repo-wide `exclude-newer`, or
    `exclude-newer-package.<name>` (the finding's discriminator carries the
    package, so per-package fences are addressable individually);
  - says the remedy is to delete the key and re-lock, and that the central
    rolling cooldown in `renovate-config/default.json` already covers the repo,
    so nothing is lost by removing it;
  - flags the catch-up jump as the thing to review, not the deletion;
  - if a tracking issue is referenced in a comment near the key, names it and
    says the hold may be deliberate.

  If the hold is genuinely intended, the proposal is a suppression rather than a
  deletion: `# conformance: ignore[D014] <reason and owner>` for the whole
  fence, or `# conformance: ignore[D014:exclude-newer-package.<name>] <reason>`
  to keep one carve-out while the repo-wide fence is still reported.  A
  suppression here must name an owner — an unattributed hold is how these rot.

- **D020 OrjsonInLockfile** (`classification = "judgment"`,
  `not_remediable = true`, FND-6481) — **always route to residue; never edit
  `uv.lock`.**  The lock resolves orjson.  Every remedy ends in `uv lock`, which
  the loop's write scope cannot run, and one of them needs an SDK release that
  may not be published yet, so a text edit cannot clear the finding.

  The message names every package with an edge to orjson and one remedy per kind
  of parent.  Emit a residue entry that lists the parents and, for each kind
  named in the message:

  - **SDK below 3.68.0** (`atlan-application-sdk` / `atlan-application-sdk-api`)
    — raise the `atlan-application-sdk` floor in `[project.dependencies]` to
    `>=3.68.0` (keep the existing `<4` cap) and run `uv lock`.  If 3.68.0 is not
    on PyPI yet, say the finding waits for the release; do not pin a pre-release.
  - **Another library** (named in the message) — first check whether that
    library imports orjson unconditionally: read its import site in the
    installed package.  If it falls back to stdlib `json`, propose
    `[tool.uv] override-dependencies = ["orjson; python_version < '0'"]` in
    `pyproject.toml`, `uv lock`, and the app's tests.  If it does not, the
    override breaks it at import time: propose moving off the library, or a
    suppression with an owner, and say which.
  - **The app's own package** — orjson is declared in `pyproject.toml`; that is
    D019's finding, and fixing D019 (after O007/O008) clears this branch.

  Several kinds can apply to one lock; a bump alone does not clear a lock that
  another library also pulls orjson into, so the residue entry must list every
  branch the message names.  After the fix, re-run
  `atlan-application-sdk-conformance detect --repo . --rule D020`: the
  re-detection gate reads the lock, so only a regenerated lock clears it.

  D020 is BLOCK-tier, so the lane never proposes a suppression for it.  A
  deliberate exception is a human decision, written as
  `# conformance: ignore[D020] <reason and owner>` on the finding's line in
  `pyproject.toml` (uv's configuration — the first `[[tool.uv.index]]` header,
  else `[tool.uv]`, else line 1), never in `uv.lock`, which uv rewrites
  wholesale.

- **D010 QueryTransformerWithoutDuckdb** — the app imports the SDK query
  transformer (`application_sdk.transformers.query`; the finding message names
  the import site) but `duckdb` does not resolve: it is missing from `uv.lock`
  (or, with no lock, no `atlan-application-sdk[sql]`/`[incremental]` extra or
  direct `duckdb` dependency is declared).  Every `transform_metadata` call
  then fails at runtime with `ImportError: duckdb is required for
  DuckDBConnectionManager` — latent breakage that imports and mocked tests
  never exercise (fleet SDR sweep).  The finding is anchored at the SDK
  dependency line in `pyproject.toml`.

  **First check that the import site is live.**  The check matches the
  import anywhere in the source and does not test reachability.  Search for
  importers of the module the finding message names, outside that module;
  read its docstring and the repo's `CLAUDE.md`/`AGENTS.md`, which often mark
  superseded code as unused.  If nothing imports it, it is dead code: the
  `migration_brief` is to delete that module (and the templates only it
  reads), with no dependency change — adding `[sql]` would ship an unused
  `duckdb` to production.  If the repo keeps that code on purpose (frozen
  reference code for an in-progress port), the brief is a trailing
  `# conformance: ignore[D010] <reason>` on the finding's anchor line in
  `pyproject.toml` (the SDK dependency line in `[project] dependencies`, or
  line 1 when no SDK dependency is declared there), naming the dead import
  path and the owner — even on a `[daft]` pin, where the SDK bump below
  would ship an unused `duckdb`.  Only that file's suppressions are read, so
  a directive on the Python import line has no effect.  Only for a live
  import, continue below.

  **Check the extra on that line before proposing anything.**  If the app pins
  `atlan-application-sdk[daft]`, the defect is the SDK's, not the app's: that
  extra resolved to nothing over SDK 3.22–3.27 and aliases `[sql]` again from
  3.28.0.  Propose raising the SDK floor to `>=3.28.0` and leave the extra
  alone — the bump is the whole fix, and rewriting the app's extras instead
  pays per repo for a defect fixed once upstream.  (D017 separately asks for
  `[daft]` to become `[sql]` before v4.0.0; that is its own WARN finding, not
  part of the D010 fix.)

  Otherwise (a plain SDK pin with no extra — the shape the rule now describes),
  draft the edit that changes the SDK reference to `atlan-application-sdk[sql]`
  (or `[incremental]` for the incremental analytics stack).  Do **not** propose
  declaring `duckdb` directly as an equivalent option: it clears the finding
  but duplicates a pin the SDK's extras manage, leaving the app to track the
  SDK's range by hand.  Either way note that `uv lock` must be re-run; the
  relock touches the resolved environment, so route to residue rather than
  auto-applying (the D-series loop does not `uv sync` between edit and gates).
  D010 is `autofixable = false` — a **migration** rule: return
  `not_remediable = true` with a `migration_brief` naming the extra to adopt
  and the relock step, and apply nothing (see `remediate-finding`'s
  *Reference apps, impact analysis and verification*).

**Judgment rules** (`autofixable = true` — the lane applies the prescription;
`classification = "judgment"` — every result is routed to residue for human
confirmation):

- **D005 UnknownSdkExtra** — the `atlan-application-sdk[<extra>]` reference
  names an extra the SDK does not publish.  Propose the closest published extra
  if the name is an obvious typo or a renamed/removed extra (read the SDK's
  `Provides-Extra` set from the finding context); otherwise propose removing the
  bogus extra.  Mapping a dropped extra to its replacement requires judgement,
  so always route to residue for human confirmation.

**Suppress outcome (strict mode only, WARNING-tier findings)**:

When `mode == "strict"` and `finding.disposition == "warning"`, the model may
propose an inline suppression instead of a fix if the deviation is a deliberate,
justified exception for this app.  Applicable rules and notes:

- **D002 / D004 / D005 / D006 / D007 / D008 / D010 / D016 / D017 / D018** — standard inline
  suppression.
  TOML uses `#` for comments, so the directive trails the entry or sits on the
  line above it:

  ```
  "pyyaml>=6.0,<7",  # conformance: ignore[D002] <concise justification, 8–40 words>
  ```

- **D003** — the suppress path is **option 3 in the D003 advisory section
  above** (an inline `# conformance: ignore[D003] <reason>` on the entry line
  explaining the dynamic-load mechanism).  Use that path rather than the
  generic suppress outcome; it produces the same directive with the required
  load-mechanism justification.

The justification must describe *why* the deviation is acceptable here, not
merely that the rule is being suppressed.  Route every suppression to residue
for human audit.  D001, D009, D011, D019 and D020 are BLOCK-tier and have no
suppress path in default mode: a deliberate D019 or D020 exception is a human
decision.

- **D019 OrjsonDependency** (FND-6481) — resolve O007 and O008 first, then remove
  orjson from project requirements, extras and dependency groups. Use the SDK
  version that provides msgspec. Run `uv lock`, check for remaining transitive
  parents (D020 names them), rerun detection and run the app tests. Report remaining parents.
