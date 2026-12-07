---
kind: responsibility
name: security-area
description: >
  Maintains the current S-series (secret-hygiene) violation-set and drives
  SUGGEST-ONLY remediation: for each finding the model drafts a proposed fix,
  but the proposal is recorded for human review and never auto-applied —
  moving a secret to the store or onto the SDK resolution seam is a judgment
  call with no orthogonal gate that can validate it.
---

### Maintains

The current set of unsuppressed S-series (security / secret-hygiene) conformance
findings in the working tree, as reported by `suite.runner --series S`, each
paired with a model-drafted **proposed** fix for human review.

#### violations-security

The fingerprint-set of all unsuppressed FAILING S-series results.  Extends to
include WARNING results in strict mode (S001, S002 and S003 all ship at WARN).

Postcondition (suggest-only — the loop proposes but does not apply):

> Every S-series finding routes to the residue report with a drafted fix
> attached.  The working tree is left unchanged by this area; a human reviews
> each proposal and applies it (or rejects it) manually.  The deterministic
> `suite.runner --series S` exit code is therefore unchanged by this area —
> only humans clear S-series findings.

**Why suggest-only, not auto-applied (not an oversight):** no S-rule has an
`orthogonal_gate`.  Their real fixes are semantic relocations — moving a literal
into the secret store, or replacing a raw `os.getenv` with the SDK resolution
seam — that change where a credential comes from at runtime.  `recheck-narrowest`
can confirm the *literal / raw read* is gone, but no static gate can confirm the
replacement resolves the **same** secret correctly, and a wrong swap silently
breaks auth in production.  Per design §6.1, a fix no gate can validate must not
be auto-applied.  The safe form is **propose, don't apply**: the model drafts a
concrete diff, a human is the gate.  Some S002 findings are also legitimately
**not** code changes at all — e.g. platform self-auth (`ATLAN_*`) with no SDK
secret-store seam to migrate to — where a justified inline suppression is the
correct disposition, again a human call.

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
  `true`, the caller has accepted that no gate can prove the replacement resolves
  the same credential, and accepts the three conditions below.

### Continuity

Input-driven: re-render when any `*.py` file under `scope` changes.

### Execution

```prose
if apply_unverifiable:
  # Caller-accepted unverifiable mode.  S-series carries the highest cost of a
  # wrong fix in the whole suite: a credential that no longer resolves fails at
  # run time, in a tenant, with an auth error — not in any gate here.  Three
  # conditions, all mandatory:
  #   1. classification = "unverifiable" on every result — never "mechanical";
  #   2. the delivered change must be marked DRAFT with a named reviewer, so it
  #      cannot merge on a green check alone;
  #   3. the relocation target must be cited in `result.evidence` (see
  #      remediate-finding's Returns contract): the secret-store path or
  #      env-var NAME it now reads.  Never inline a value; never guess a key
  #      name — empty evidence means the loop rejects the fix un-applied.
  #      If the correct target cannot be established from the repo, abstain —
  #      residue is the right answer, a guessed key name is not.
  call detect-fix-recheck
    scope: scope
    series: "S"
    rule_ids: rule_ids
    mode: mode
    max_attempts: 5
    classification_override: "unverifiable"
    require_cited_evidence: true
    deliver_as_draft: true

else:
  # Suggest-only: detect, draft a fix per finding, route to residue WITHOUT
  # applying.  No orthogonal gate can validate an S-series fix, so the human is
  # the gate — this area never mutates the working tree.
  let violations = call detect-violations
    scope: scope
    series: "S"
    rule_ids: rule_ids
    target: if mode == "strict" then "failing+warning" else "failing"

  for each finding in violations:
    let proposal = call remediate-finding
      finding: finding
      mode: mode

    # The proposal is recorded, never applied.  classification is always
    # "judgment" for S-series, so it lands in the human-review residue.
    add { finding, proposal } to residue with note "S-series suggest-only: proposed fix drafted for human review; NOT applied (no orthogonal gate validates that the replacement resolves the same secret)"
```

**Never move a secret value.** Whichever mode is active, a fix may only change
*how* a credential is referenced — to an approved secret-store path or an
environment-variable **name**.  The value itself is never read into the edit, never
written to a comment, a test fixture, a commit message, or a PR body.  A finding
whose only clearing fix would require handling the value is `not_remediable`.

### Fix Prescription

_Read by `remediate-finding` when `finding.area == "security"`._

Drafts a **proposed** fix for human review.  This area is suggest-only: the
proposal is recorded in residue and **never applied** — see **Why suggest-only**
above.  `classification` is always `"judgment"` for every S-rule.  Read the full
function/class context around `finding.line` before drafting.

- **S001 HardcodedCredential** — a string literal is stored as a credential-named
  variable, keyword argument, or dict value.  Trace every reader of the value and
  identify what the literal means before choosing a fix:

  1. **Not a credential** — an absence sentinel (for example, `"None"`) or a
     mode/scheme marker that tells other code which auth path is active (for
     example, a fixed label returned in place of a bearer token when another
     header carries the auth).  The finding is a false positive: draft an inline
     `# conformance: ignore[S001] <reason>` naming what the literal is and which
     code reads it.  **Do not change the value** — replacing it with `None` or `""`
     changes what every reader sees (truthiness checks, header building, equality
     against the marker), in auth code no gate here exercises.  Return
     `outcome = "suppress"`.

  2. **Actual credential** — remove the literal and resolve the secret at runtime
     through the SDK seam:
     - inside an `App` subclass with a credential context →
       `cred = await self.context.resolve_credential(ref)` where `ref` is a
       `CredentialRef` (`from application_sdk.credentials import CredentialRef`
       and the `basic_ref`/`api_key_ref` factories);
     - lower-level / ad-hoc →
       `value = await secret_store.get("<name>")` via the `SecretStore` protocol
       (`from application_sdk.infrastructure.secrets import SecretStore`).
     Name the secret key you assumed in the proposal.  Return `outcome = "fix"`.

  3. **Fallback** — a genuinely non-secret sample confined to a local-only path the
     discover walk did not exclude (rare) is handled as route 1: an inline
     `# conformance: ignore[S001] <reason>` explaining *why* the value is not a real
     credential.  Return `outcome = "suppress"`.

- **S002 RawEnvCredentialAccess** — a credential-named environment variable is read
  directly via `os.getenv` / `os.environ`.  Draft, in order of preference:

  1. **The real fix (preferred)** — replace the raw read with SDK resolution,
     using the same seams as S001 (`context.resolve_credential(ref)` inside an
     `App`, or `secret_store.get("<name>")` otherwise).  Map the env-var name to
     the credential key and state that mapping in the proposal.  Return
     `outcome = "fix"`.

  2. **Fallback (common for platform self-auth)** — if the value is platform /
     transport auth that the SDK exposes **no** secret-store seam for (e.g. an
     `ATLAN_*` token the app uses to call Atlan itself at process startup), draft
     an inline `# conformance: ignore[S002] <reason>` naming the missing seam.
     Do **not** fabricate a resolution call against a store that cannot supply the
     value.  Return `outcome = "suppress"`.

     "Platform self-auth" on its own is not a sufficient reason.  Name the
     **specific value** and the **specific SDK function or seam** that cannot
     supply it — "no `SecretStore` seam supplies `ATLAN_OAUTH2_CLIENT_SECRET`,
     injected into the pod by `envFrom` before any credential context exists" —
     not "no seam exists" in the abstract.  A suppression that names the missing
     seam can be retired the day that seam ships; one that gestures at a general
     gap never is, and it outlives the problem (BLDX-1419).

     Check first that the read really has no seam.  The fallback is for values
     the app needs *before* it can resolve anything — process-startup auth
     against Atlan itself — and for **deployment secrets the platform injects
     into the pod environment** (an `atlan.yaml` secret mapping, a chart-mounted
     secret such as an object-store HMAC pair) that no `SecretStore` the app uses
     is populated with.  Rewiring those reads to `context.get_secret(...)` /
     `secret_store.get(...)` resolves a name the store does not hold, so the value
     comes back empty in every tenant.  Name the injected value and where the
     platform injects it in the suppression reason.  A source credential the
     workflow already receives as a `CredentialRef` has a seam whatever its
     env-var name looks like, so it takes route 1.

  Never migrate a dev harness onto the seam: `run_dev*.py`, `scripts/` and
  standalone utility scripts (a repo-root module other than `main.py` with its own
  `__main__` block) are excluded from S002 by design, so a finding there should
  not occur — if one does, treat it as a detector-scope bug, not a remediation
  target.

- **S003 CredentialInTaskPayload** — a resolved credential crosses a `@task`
  boundary, so Temporal stores it in workflow history.  The finding names the
  shape: a credential-named **field** on an `Input` / `Output` contract, or a
  task that **returns** what a credential-resolution call gave it.  Find every
  task that reads the field (or the returned value) before drafting:

  1. **The real fix (preferred)** — carry the reference, resolve in the task.
     Replace the field with `credential_ref: CredentialRef | None = None` (or keep
     the `credential_guid` the input already has) on each task input that needs
     the secret, and in each of those tasks read it with
     `await self.context.resolve_credential_raw(input.credential_ref)` — or
     `resolve_credential_raw_or_inline(ref, inline)` when the task already takes
     the local-dev inline channel, so local runs keep working.  Drop the
     field from the task output that used to hand it on, and stop returning the
     resolved object.  For a token the app uses to call Atlan itself, use
     `AtlanClientMixin.get_or_create_async_atlan_client(input.credential_ref)`
     (`application_sdk.credentials.atlan_client`).  A field already recorded in
     the contract ledger is retired through the ledger's deprecate-then-sunset
     route, not deleted in one step (B005).  List every task the proposal touches.
     Return `outcome = "fix"`.

  2. **Not a credential** — the name matches but the value is not a secret: a
     paging cursor the detector's list does not know, an opaque public
     identifier, a share link id.  Draft an inline
     `# conformance: ignore[S003] <reason>` naming what the value is and which
     source API issues it.  Return `outcome = "suppress"`.

  Never clear the finding by renaming the field or by copying the value into
  another local before returning it.  The secret still lands in workflow
  history; only the detector stops seeing it.  After the fix ships, the
  credential that was passed must be rotated, because the old value stays in
  history until retention expires — say so in the proposal.
