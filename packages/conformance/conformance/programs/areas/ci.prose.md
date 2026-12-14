---
kind: responsibility
name: ci-area
description: >
  Maintains the current C-series violation-set.  C002 (and C003's
  absent-`.gitignore` case) are mechanically remediated by invoking
  `atlan-application-sdk-conformance bootstrap` — a deterministic re-sync, not
  a model-authored edit.  C001 is mechanically pinned — the mutable ref is
  resolved to a commit SHA and the `uses:` line rewritten, a deterministic
  step — but always routed to residue for mandatory human sign-off afterward,
  since a live-resolved SHA cannot itself be judged trustworthy by any
  recheck; this is assisted, not autonomous, remediation.  C003's
  missing-entry case, C004, C005 and drifted `tests.yaml`/`renovate.json` route to
  residue for manual triage — the two drifted scaffolds with a concrete
  `--resync` remedy quoted for the human, the rest with no authored
  prescription at all.
---

### Maintains

The current set of unsuppressed C-series (CI / GitHub Actions) conformance
findings in the working tree, as reported by `suite.runner --series C`.

#### violations-ci

The fingerprint-set of all unsuppressed FAILING C-series results.  Extends to
include WARNING results in strict mode.

Postcondition:

> `atlan-application-sdk-conformance detect --repo . --series C` shows zero
> unsuppressed C002 findings (and zero C003 absent-`.gitignore` findings)
> after the `bootstrap` re-sync below, and zero unsuppressed C001 findings
> after every mutable ref is repinned to a resolved SHA — though on a passing
> recheck, every C001 fix is additionally escalated to residue for mandatory
> human sign-off (`external_influence`); a C001 fix whose recheck fails is
> reverted and residues via the ordinary "recheck failed" path instead, like
> any other rule.  Any C-series findings that remain
> (C003 missing-entry, C004, C005, drifted `tests.yaml`/`renovate.json`) are not yet
> remediable in this phase and are routed to residue for manual triage — see
> the Fix Prescription for exactly which findings that covers and why.

### Requires

- `scope` — repository root path.
- `mode` — `"default"` or `"strict"`.
- `rule_ids` — optional list of exact rule IDs (propagated from the
  top-level entry). Forwarded verbatim into every runner invocation this
  area makes — the loop's detect calls and the suggest-only
  `detect-violations` calls alike — so a `--rule`-scoped run stays scoped
  here rather than silently widening to the whole series at this hop.

### Continuity

Input-driven: re-render when any file under `.github/` changes.

### Execution

```prose
call detect-fix-recheck
  scope: scope
  series: "C"
  rule_ids: rule_ids
  mode: mode
  max_attempts: 5
```

`remediate-finding` dispatches C002 (and C003 absent-file findings) to the
mechanical `bootstrap` fix, and C001 to the SHA-resolution fix, both below.
Every other C-series finding returns `not_remediable = true` and is routed to
residue by the pattern itself. No special-casing is needed here beyond the
dispatch — `detect-fix-recheck`'s existing loop, recheck, and residue
machinery (including its `external_influence` → residue branch, which is
what routes every successful C001 fix to human review) apply unchanged.

### Fix Prescription

_Read by `remediate-finding` when `finding.area == "ci"`._

**C002 BootstrapWorkflowDrift** — a managed CI file (workflow shim, vendored
action file, or scaffold) is absent or has drifted from what
`atlan-application-sdk-conformance bootstrap` would write.
`classification = "mechanical"` — the fix is a deterministic re-sync, not a
model-authored edit: `bootstrap` overwrites managed files with the exact
canonical rendered template the C002 checker itself renders for comparison,
so there is nothing for the model to invent or judge.

*Procedure* — run once per remediation pass; one invocation re-syncs every
managed file, so it clears every other pending C002 (and C003 absent-file)
finding in the same pass. Also run this same procedure directly when handling
a standalone C003 absent-`.gitignore` finding — see that section below for why
it isn't safe to assume a C002 finding already triggered it:

1. Run, with no other flags, and capture stdout:
   ```
   atlan-application-sdk-conformance bootstrap --json
   ```
   `bootstrap` auto-detects every per-repo customization itself — `--app-name`
   from `atlan.yaml` (else the repo directory name),
   `--unit-tests-workflow` and `--use-ghcr-base` from an existing
   `build-and-publish.yaml` (else `"tests.yaml"` and the SDK default),
   `--services-script` from an existing
   `.github/test/setup-services.sh`, and `--enforce` from an existing
   `conformance.yaml`'s `exit-zero` mode (else hard-gate) — which the two
   granular 0-touch levers (`--conformance-blocking`, `--renovate-automerge`)
   then inherit, since neither was named on this invocation. No extraction step
   is needed here; re-running with no flags never resets a customized value
   to a default. `--json` doesn't change any of that — it only appends one
   trailing JSON line to stdout, after the normal human-readable output.
2. This single command resolves, in one pass: every absent/drifted managed
   workflow shim, every *retired* shim still on disk (deleted, and reported
   in `touched` like any other write), every absent/drifted vendored action
   file, an absent `.gitignore` (C003's absent-file case — see below), an
   absent `renovate.json`, and an absent `tests.yaml`.
3. `outcome = "fix"`. Parse the invocation's last stdout line as JSON
   (`json.loads(stdout.strip().splitlines()[-1])`) and set `touched_files` to
   its `touched` array — see the write-scope note in
   `remediate-finding.prose.md` for why this is genuinely deterministic (the
   CLI's own code decides each entry, not the model reading prefixed prose
   lines) and how it drives `detect-fix-recheck`'s revert scope if this fix
   is later rejected by a gate. This no-flags procedure never produces a
   `renovate.json.bak` entry itself (that only happens when `--enforce` or
   `--renovate-automerge` is passed explicitly), but capture it if present in `touched` rather than
   assuming a fixed set of paths is exhaustive here too. `orthogonal_gate =
   "skip"` on both C002 and C003 (set on the rule definitions) — the Python
   test suite is skipped entirely, not just for this fix: a
   `.github/`/scaffold-only change cannot affect Python behaviour.
   `recheck-narrowest` (re-running `suite.runner --series C`) and the
   parseability check `orthogonal-gate.prose.md`'s `"skip"` branch runs over
   every touched YAML/JSON file are the only verification that applies —
   C002/C003 fixes are not unconditionally escalated to residue the way
   C001's are, so that parseability check is what catches a syntax-breaking
   rewrite before it auto-accepts.
4. Any C002 finding still present after this pass is genuinely not
   bootstrap-fixable and falls into the residue cases below.
5. `bootstrap`'s write footprint is wider than `.github/`/`.gitignore` —
   see the write-scope note in `remediate-finding.prose.md` for the full
   accounting, all captured by the same `touched` array from step 3:
   `.claude/skills/remediate/SKILL.md` (and the SDK-repo exception to
   overwriting it, enforced in `conformance/bootstrap/command.py` and
   reported as `"skipped": true` in the JSON line), and
   `contract_schema.lock.json`'s
   new-baseline residue note when it is created rather than already present.

*Not resolved by this procedure — route to residue:*

- **`tests.yaml` / `renovate.json` drift** (file exists but content diverged
  from canonical) — `bootstrap` never overwrites either on a bare re-run
  (write-if-absent scaffolds). `classification = "judgment"` for both, but
  quote the concrete remedy in the residue entry rather than leaving the human
  to derive it:

  ```
  atlan-application-sdk-conformance bootstrap --resync
  ```

  That re-renders both files from their canonicals while reusing the values
  read back off each existing file — `tests.yaml`'s recognized param set
  (app-name, app-image-name, enable-e2e, services-script, a
  unit-coverage-fail-under at or above the SDK's own floor,
  force-external-runtime, and any explicit `secrets:` mapping) and
  `renovate.json`'s declared auto-merge mode — so the structural catch-up lands
  without resetting any of them. One exception is worth quoting in the residue
  entry when it applies, because `--resync` resolves it by *deleting* the app's
  line: a `unit-coverage-fail-under` BELOW the SDK floor is not preserved (an
  app may raise its coverage bar, not duck under it), and the C002 message says
  so and names the value whenever that is the case. Strictly less destructive than the delete-and-regenerate this
  used to advise for `tests.yaml`, and it does NOT require choosing an
  enforcement mode for `renovate.json` the way `--enforce` /
  `--renovate-automerge` do: those two CHANGE the mode (a repo-policy decision
  the model must not make unilaterally), `--resync` preserves whatever the file
  already declares.

  Both stay out of the mechanical pass anyway, and the reason is specific: a
  customization *outside* the recognized values (an extra job, a changed
  trigger, a repo-local packageRule) is replaced by the re-render, and while
  the previous content is kept as `<name>.bak`, `*.bak` is in the
  bootstrap-managed `.gitignore` — so an autonomous fix would drop that
  customization with no trace in the resulting diff for a reviewer to catch. A
  human must confirm the drift is stale structure and not something the app
  meant to keep.

  Since FND-604 `--resync` will not drop a *declaration* it cannot carry
  forward: on a `tests.yaml` that declares something the canonical has no place
  for, it leaves the file untouched and prints what it would have lost. Read
  that output — a `skipped:` line means the structural catch-up did NOT land and
  the residue entry needs the reason quoted, not the command repeated. What it
  still replaces is everything that is not a declaration: hand comments, and a
  canonical key whose value the app changed. That residue is why the
  classification stays `judgment`.

---

**C003 GitignoreMissingEntry** — two distinct cases with different
remediability:

- **`.gitignore` is absent** — `classification = "mechanical"`. Run the C002
  `bootstrap` procedure above directly for this finding too: it scaffolds a
  standard `.gitignore` whenever none exists. Do **not** assume a C002
  finding already triggered this in the same pass — `detect-fix-recheck`
  batches findings per file, so a repo with a missing `.gitignore` but no
  other managed-file drift (zero C002 findings that round) would otherwise
  have nothing invoke `bootstrap`, and `recheck-narrowest` would then find
  `.gitignore` still absent and misroute this to residue as "recheck
  failed" even though it's fully mechanical. `bootstrap` is idempotent, so
  invoking it again when a C002 pass already ran earlier in the same round
  is harmless.
- **`.gitignore` exists but is missing a standard entry** — **not** resolved
  by `bootstrap` (it only ever writes `.gitignore` when the file is
  entirely absent; it never edits an existing one).
  `classification = "judgment"` — route to residue. A human should confirm
  the missing entry is actually wanted before it's appended (e.g. a repo
  that deliberately tracks `.env` for a documented reason).

---

**C004 UnretriedToolDownload** — a CI step downloads a tool over the network
with no retry. `classification = "judgment"` — route to residue.

Not mechanical, because the three available remediations differ in value and
only a human can pick:

- wrap the command in `.github/scripts/with-retry.sh`;
- add `--retry 5 --retry-delay 5 --retry-all-errors` (curl) or
  `--tries=5 --waitretry=10 --retry-on-http-error=429,500,502,503,504` (wget);
- **stop downloading** — take the tool from the runner tool cache, or from
  `atlanhq/application-sdk/.github/actions/setup-deps@main`, so the happy path
  makes no network request at all.

The third is usually best and is never derivable from the finding alone: it
depends on whether the tool is already present on the runner image and whether
the repo consumes the shared CI path. Auto-applying a retry would also
entrench a download that should have been deleted, which is why this rule is
`autofixable = true` but `classification = "judgment"`: propose the option
that matches how `atlan-openapi-app`'s workflows obtain the same tool (the
reference named by `finding.canonical_reference`), never the cheapest one,
and route every result to residue.

Note this rule may not touch `.github/` mechanically in any case — see the
Write-scope constraint in `remediate-finding.prose.md`; C001 is the sole
exception there.

---

**C001 UnpinnedActionReference** — a `uses:` reference is pinned to a mutable
tag or branch instead of a full 40-hex commit SHA.
`classification = "mechanical"` (resolving a ref to its current commit is
deterministic, not an interpretive call) but `external_influence = true`
(the SHA comes from a live GitHub lookup, not the source file itself) — see
the Write-scope constraint
in `remediate-finding.prose.md` for why this is the one narrow exception to
the "no other rule may touch `.github/`" rule, and why it is nonetheless
always escalated to residue.

*Procedure*, per finding:

1. Read `finding.message` (or the actual line at `finding.file`:`finding.line`)
   to get the exact `owner/repo[/path]@<ref>` string. Do not use the message's
   paraphrase for the replacement — re-derive `owner/repo` and `ref` from the
   literal `uses:` line so whitespace/quoting is preserved exactly.
2. **Validate before running anything.** `owner`, `repo`, and `ref` come from
   a file under `.github/`, which is exactly the content a finding's source
   branch may not be trustworthy about (e.g. remediation running against an
   unreviewed branch) — never interpolate them into a shell command without
   validating first. Reject the finding (`not_remediable = true`; do not
   proceed to step 3) unless `owner` and every `repo`/path segment match
   `^[A-Za-z0-9._-]+$` and `ref` matches `^[A-Za-z0-9._/-]+$`. When invoking
   `gh api` / `git ls-remote` below, pass `owner`, `repo`, and `ref` as
   separate literal command arguments — never string-concatenate them into a
   shell line that could re-interpret metacharacters.
3. Resolve `ref` to its full 40-hex commit SHA:
   - Preferred (handles tags, branches, and short SHAs uniformly):
     `gh api repos/<owner>/<repo>/commits/<ref> --jq .sha`.
   - Fallback when `gh` is unavailable/unauthenticated (tags and branches
     only — cannot expand an already-short SHA):
     `git ls-remote https://github.com/<owner>/<repo> -- <ref>`. The `--`
     separator is required, not optional — `ref`'s validated charset in
     step 2 still permits a leading `-` (e.g. `--tags`), which without `--`
     `git` would parse as an option rather than a ref pattern instead of
     failing closed. If the ref is an annotated tag, `git ls-remote --tags`
     returns both
     `refs/tags/<ref>` and the peeled `refs/tags/<ref>^{}` — always prefer
     the peeled (`^{}`) SHA, which is the commit the tag points to, not the
     tag object itself.
   - If neither resolves (no network egress, ref not found, ambiguous match),
     `not_remediable = true` for this finding — do not guess a SHA.
4. Rewrite the `uses:` line's ref suffix only, from
   `uses: <owner>/<repo>[/path]@<ref>` to
   `uses: <owner>/<repo>[/path]@<full-sha> # <original-ref>`.
   The trailing `# <original-ref>` comment is required, not cosmetic — it's
   what keeps the pin human-auditable and matches the exact comment
   convention C002's own drift check already tolerates (`_ACTION_PIN_RE` in
   `bootstrap_drift.py` strips `@<sha> # ...` before comparing, so this
   never causes new C002 drift). Change nothing else on the line or in the
   file.
5. `outcome = "fix"`. `orthogonal_gate = "skip"` (set on the C001 rule
   definition) — a `.github/` ref-pin change cannot affect Python behaviour,
   so the test suite is skipped; `recheck-narrowest` plus the `"skip"`
   branch's YAML parseability check (see `orthogonal-gate.prose.md`) are the
   only gates. Belt-and-suspenders here since step 6 always routes this
   finding to residue for human sign-off regardless of gate outcome, but the
   parseability check still means a syntax-breaking rewrite is caught and
   reverted automatically rather than reaching residue at all.
6. On a passing recheck, regardless of `classification` (`"mechanical"`),
   `external_influence = true` sends this finding down
   `detect-fix-recheck`'s existing residue branch. This is intentional, not a
   fallback: the resolved SHA reflects whatever the tag/branch currently
   points to, and nothing about a successful re-check can validate whether
   that commit is trustworthy — a human must eyeball the diff (owner/repo,
   resolved SHA, and the preserved ref comment) before it merges. A recheck
   that fails takes the ordinary `detect-fix-recheck` path instead — reverted
   and residued as "recheck failed" — and never reaches this branch.

---

**C005 IsortAlongsideRuff** — the repo still configures isort next to ruff.
`classification = "judgment"` — apply the edit below, then route to residue
for review.

Ruff is the only sorter in the reference apps (`atlan-openapi-app`,
`atlan-mysql-app`) and in the SDK (FND-4247). The edit is small, but it is not
purely mechanical: the ruff bump it usually comes with reformats code, and a
repo may call isort from a script this rule cannot see.

*Procedure*, per repo (the three finding shapes are one edit):

1. In `.pre-commit-config.yaml`, delete the whole isort hook (the `repo:` item
   that carries it, or the one `- id: isort` entry for a `repo: local` hook).
   Leave every other hook alone.
2. In `pyproject.toml`, delete the `[tool.isort]` table and the `isort`
   requirement from every list that names it (`dependencies`, an
   optional-dependencies list, a dependency group). A `[tool.ruff.lint.isort]`
   table is ruff's own and stays.
3. In `uv.lock`, delete the `[[package]] name = "isort"` block and the two
   `isort` lines under the root package (its `dependencies` entry and its
   `requires-dist` entry), then run `uv lock --check`. If `isort` is also
   required by another locked package, leave the block and say so in the
   residue note.
4. If the `ruff-pre-commit` rev is older than the one in
   `atlan-openapi-app`, move it up, run `pre-commit run ruff --all-files` and then
   `pre-commit run ruff-format --all-files` (one hook id per command), twice
   over, and commit what it rewrites separately from the isort
   removal. Never move the rev down.
5. Search the repo for isort run by hand (`git grep -n -w isort`): a poe task, a
   workflow step, a hook script, a test that reads the pre-commit file. Move
   each to `ruff check --select I --fix` or delete it, and list them in the
   residue note.

Residue: always, with the commands run and any `isort` reference left behind.
