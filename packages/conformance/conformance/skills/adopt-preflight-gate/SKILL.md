---
name: adopt-preflight-gate
description: >
  Bump a v3 app to the latest application-sdk and adopt the SDK-native
  preflight gate safely. The gate runs the app's preflight_check handler as a
  mandatory activity at the start of every extraction workflow and always reports the
  verdict; by default it is soft (every outcome is reported but the run
  proceeds), and blocking real runs is a per-app opt-in (preflight_posture =
  Posture(gate_mode=PreflightGateMode.HARD)). Hard mode applies to everything the gate can attribute to the
  source — a NOT_READY verdict, anything the handler raises, a probe
  overrunning the enforced budget, a running attempt Temporal had to kill, a
  provably absent credential — but blocks only when the attributed failure's
  category is AUTH, PERMISSION, INVALID_INPUT, PRECONDITION or NOT_FOUND, or
  SOURCE_UNAVAILABLE or RATE_LIMITED still present on the gate's final attempt, and never on
  TIMEOUT; failures of the gate's own plumbing (its credential resolution, no
  worker) always fail open; an unreachable source is raised as a retryable
  SOURCE_UNAVAILABLE leaf (a 429 as RATE_LIMITED), which a hard gate retries and
  then blocks on; compute
  that is cold, warming or queued is reported from Handler.warmup, never raised;
  and the deprecated fail-open categories are never raised. Classifies the app's
  rollout bucket, sizes the check budget
  (Posture.gate_timeout_seconds, default 150s, ceiling 300s) and retry attempts
  (Posture.gate_max_attempts) against what the handler actually costs, sizing
  from SDK-measured gate_duration_ms rather than handler-authored check durations,
  fixes name collisions, audits the handler's status logic against the new
  semantics, runs an interactive check-design session with the developer
  (visualized as a decision tree: which checks block, which are advisory, what
  is missing), hunts for hidden preflight logic by behavior (not name) and
  consolidates it into the handler so both surfaces run one implementation,
  adopts typed check errors, and updates tests. Interactive: every
  blocking/advisory/consolidation decision belongs to the developer; the
  skill proposes, never imposes.
runs_before: [migrate-orchestration, migrate-deprecated-symbols]
mandatory_triggers:
  - "/adopt-preflight-gate"
  - "adopt the preflight gate"
  - "make this app preflight-safe"
  - "bump SDK preflight safe"
optional_triggers:
  - "update preflight checks for the gate"
  - "preflight gate migration"
  - "will this app break on SDK bump"
  - "size the preflight budget"
owner: connector-platform-team
inputs:
  - app_root: "auto-detected — the directory containing app/ and pyproject.toml"
outputs:
  - uv.lock + pyproject.toml (floor raised to >=3.24.1 — the gate plus the budget knobs — then pinned to the resolved latest outside the release cooldown, with the whole lock refreshed via `uv lock --upgrade`; the no-verdict/budget semantics need the first release after CNCT-99, so read the changelog rather than assuming the floor covers them)
  - app/handler.py (status logic per the agreed check tree; typed errors on failed checks)
  - app/failures.py (every app-specific typed class in one module — created or extended, shared with /typed-failures)
  - app/<app>.py (one `preflight_posture = Posture(...)`: gate_mode, plus gate_timeout_seconds / gate_max_attempts when the default budget does not fit; replaces any deprecated preflight_* ClassVars the app still sets)
  - deleted app-owned preflight @task + call sites (collision class, plus any duplicate readiness activities the developer agrees to consolidate — always with a coverage diff)
  - contract/app.pkl + regenerated app/generated/ (only if form-only metadata keys must move onto the input contract)
  - updated unit tests covering every verdict path
---

# Adopt the SDK-native preflight gate

## Conformance rules this skill clears

F001, F002, F003, F004, F005, F006, F007, F008, F009, F010, F011, F012, F014. These rules name this skill as their `remediation_reference`, and
`/remediate` hands their findings here. When the skill is done, run
`atlan-application-sdk-conformance detect --rule F001,F002,F003,F004,F005,F006,F007,F008,F009,F010,F011,F012,F014` and confirm none of
these rule ids is still reported.

## Scope boundary — check first

This skill is for **v3 apps only** (subclasses `App`, `@entrypoint` methods,
`Handler` in `app/handler.py`). If the app is v2 (Argo-era layout,
`application_sdk.workflows`/`handlers` imports), STOP: the app needs the v2 → v3
upgrade first ([`upgrade-v3`](https://github.com/atlanhq/application-sdk/blob/main/.claude/skills/upgrade-v3/SKILL.md),
in the `atlanhq/application-sdk` repo, not shipped with this package); this
skill picks up after.

Reference implementation for everything below: **atlan-mysql-app** (PR #340) —
short-circuiting auth check with typed error, advisory tables check that
fails without flipping a READY status. Read its `app/handler.py` before proposing changes.

## What changed (context you state to the developer up front)

- The SDK injects two activities at the start of every extraction workflow:
  `{app}:preflight_warmup`, one `Handler.warmup` probe (the default answers
  `READY` at once, so an app without a warmup notices nothing), then
  `{app}:preflight`, which calls the app's one `Handler.preflight_check`.
- `PreflightOutput.status` is the gate verdict: `NOT_READY` is reported
  (as `outcome="would_block"`), and **aborts the run** only when the app has
  opted into hard mode (`Posture(gate_mode=PreflightGateMode.HARD)`, typed `PreflightFailed`,
  red activity). A hard gate defers a `NOT_READY` whose primary failure is
  `SOURCE_UNAVAILABLE` or `RATE_LIMITED` to its next attempt with no row, and
  reports and blocks on it only at the final attempt; `READY` proceeds. "Advisory check failed, run anyway" is
  `READY` with the failed check kept as a typed row; there is no degraded
  status (`PARTIAL` is removed from the SDK).
- There is no per-check `blocking` flag. Importance is expressed by **control
  flow**: required checks short-circuit (return `NOT_READY` early), advisory
  checks run, record their failure as a row, and leave the status `READY`.
- **Return the verdict; don't raise it.** The returned status is what both
  surfaces render, so a block belongs there. But raising is *not* a no-op, and
  the gate classifies by **who raised**, never by the error's type: anything
  that escapes `preflight_check` is the handler's statement about the source if
  typed, or an app fault if untyped, and hard mode decides on the attempt it
  happens: it **blocks** when the category is `AUTH`, `PERMISSION`,
  `INVALID_INPUT`, `PRECONDITION` or `NOT_FOUND`, retries `SOURCE_UNAVAILABLE`
  and `RATE_LIMITED` and blocks on them at the final attempt, and reports
  `would_block` otherwise. Only the gate's own frames (credential resolution, the store
  probes) are plumbing that fails open. So an uncaught probe exception
  (`INTERNAL`) is a reported failure that loses every other check, never a
  block. A transient — a server restarting, a probe that did not answer, a
  429 — means the source could not be asked this time, and is the one thing to
  raise: a retryable leaf of `SourceUnavailableError` (`RateLimitedError` for a
  429, `AppTimeoutError` for an overrun). The gate's no-verdict path records the raise as an unverifiable
  source (`unverifiable_preflight_result`'s `NOT_READY` output, row classified
  `source_unverifiable`). `TIMEOUT` never blocks. `SOURCE_UNAVAILABLE` and
  `RATE_LIMITED` in hard mode are retried: a non-final attempt hands it to the next attempt
  (`preflight_gate_max_attempts`, default 2), and only the final attempt blocks,
  so a blip clears on the retry while a source that is really down stops the run
  before extraction fails on it. Soft mode reports `would_block` on the first
  attempt and proceeds. Every other source fault is a verdict on the attempt it
  happens. A source whose compute is cold, warming or queued is **not**
  unavailable: report that from `Handler.warmup` (`COLD` / `WARMING` /
  `QUEUED`) and mark the checks that need compute `WARMUP`; raising
  `SourceUnavailableError` for it blocks a hard-gated run.
  Classify it in one helper and re-raise only what it returns (atlan-mysql-app
  `app/failures.py` `transient_failure`, asserted by its `recoverable_transient`
  scenario). The raise loses that attempt's other check rows.
- A failed check should carry `error=<SDK leaf>(...).to_failure_details()` —
  category/code/audience/suggested_action flow to the Automation Engine and
  dashboards. Untyped failures fall back to the `PREFLIGHT_CHECK_FAILED`
  sentinel.
- Behavior to say plainly: by default the gate is **soft** — a handler that
  returns `NOT_READY` does **not** block the run; the verdict is always
  reported (as `outcome="would_block"`) but the run proceeds. Blocking real
  runs is a per-app opt-in (`Posture(gate_mode=PreflightGateMode.HARD)`, next section) taken
  once the app's checks are trusted.
- The two surfaces receive **credentials** differently — a nuance the "one
  implementation" principle hides. The UI's Test-Connection sends credentials
  inline in the request body; the gate has no body and **resolves** credentials
  from the extraction input's top-level triple (`credential_guid` /
  `credential_ref` / `agent_json`). It does not read
  `connection.attributes.defaultCredentialGuid`. So a green UI check is not
  proof the gate will resolve the same credential — if the guid only reaches the
  input via the connection, the gate sees none (phase-0 bucket 9).

## Hard mode — the gate-level opt-in (CNCT-81)

Enforcement is a **gate** property, not a handler property. The handler always
returns the honest verdict; the gate decides what to do with `NOT_READY`:

- **soft** (default): never raise — the run proceeds and the dodged block is
  emitted as `outcome="would_block"` (with `gate_mode="soft"` and the per-check
  `check_matrix`) on the gate outcome event. The verdict is always reported, so
  connector-pulse can rank apps by how often they *would* have blocked real
  runs; that list is the "your checks are ready to enforce" queue.
- **hard**: raise `PreflightFailed`, run aborts on `NOT_READY` when the
  primary failure is customer-actionable (`AUTH`, `PERMISSION`,
  `INVALID_INPUT`, `PRECONDITION`, `NOT_FOUND`; an untyped verdict counts as
  `PRECONDITION`), or is `SOURCE_UNAVAILABLE` / `RATE_LIMITED` still failing
  at the final attempt (earlier attempts retry). The opt-in for every app whose checks are trusted to gate
  real runs.

Opting in is deliberately explicit and deliberately small:

```python
from application_sdk.handler.contracts import PreflightGateMode
from application_sdk.preflight.policy import Posture


class MyApp(App):
    # git-blamed: checks are trusted to block runs
    preflight_posture = Posture(gate_mode=PreflightGateMode.HARD)
```

`preflight_posture` is the only source of the posture, and it holds every
per-app preflight setting (see "Declaring the posture" in
`docs/concepts/apps.md`); there is no deploy-time env override (the former
`ATLAN_PREFLIGHT_GATE_MODE` is in the removed-env-var registry and warns at boot
if still set). The worker and the workflow both read the app class, so the two
frames cannot disagree.

**An app on the seven deprecated ClassVars** (`preflight_gate_mode`,
`preflight_gate_timeout_seconds`, `preflight_gate_max_attempts`,
`preflight_warmup_ceiling_seconds`, `preflight_warmup_probe_timeout_seconds`,
`preflight_warmup_mode`, `preflight_verify_storage`) still works until v4.0.0,
with a `DeprecationWarning` at class definition. Move them into one `Posture`
during adoption: `preflight_gate_mode = "hard"` becomes
`gate_mode=PreflightGateMode.HARD`, and each other name drops its
`preflight_` prefix (`preflight_verify_storage` becomes `verify_storage`).
Drop the `Literal` / `ClassVar` imports the old lines needed. Keep app tests
that assert `MyApp.preflight_gate_mode == "hard"`: a declared posture sets that
name. Rewrite a test that asserts `"preflight_gate_timeout_seconds" not in
vars(MyApp)` to read `MyApp.preflight_posture` instead, because a declared
posture writes all seven names onto the class. Not before the SDK release that
ships `Posture`'s settings; on an older SDK keep the ClassVars. The worker logs an INFO line per hard app at boot, and emits a
queryable `Preflight gate posture` event per app carrying the resolved mode and
budget.

Hard mode covers every outcome the gate attributes to the **source** — a
`NOT_READY` verdict, anything the handler raises (typed or not), a probe
overrunning the budget, a running attempt Temporal had to kill, a provably
absent credential (the secret store answers not-found, or the object store
still has no credential config after its re-read ladder). Failures of the gate's own **plumbing** (the gate's
credential resolution failing, a collapsed not-found wrapping a transport error,
no worker ever running the attempt) always fail open, in both postures. When
Temporal kills a running attempt the workflow applies the mode from the failure
chain — the previous attempt's typed evidence (`source_unverifiable`), else a
`TIMEOUT` attributed to the app owner under its own `frame_lost` classification,
because the chain cannot separate a stalled probe from a lost worker — so a dead
frame is never a silent proceed. The outcome event carries `gate_classification`
(`verdict` / `source_unverifiable` / `frame_lost` / `gate_broken` /
`deprecated_fail_open` / `not_run`) so the cases are separable in pulse.

## The check budget — size it before flipping to hard

`Handler.preflight_check` gets `Posture.gate_timeout_seconds` (default 150,
clamped 5-300) and the SDK **enforces** it: the gate cancels the handler when it
elapses. An overrun is a `TIMEOUT`, which hard mode reports and does not block,
so a budget below the handler's real cost quietly turns a hard gate into a
report. This is not a formality.

It bounds the **whole handler call**, not each check — one slow probe can consume
the budget and leave the rest unrun. And it is a **deadline, not a reservation**: a
handler returning in 3s holds its worker slot for 3s regardless of the budget. So
a generous budget costs nothing on a healthy run; it only changes the run that
would otherwise have been cut short.

`Posture.gate_max_attempts` (default 2, clamped 1-3) sets the retries. A
retry exists for the gate's own plumbing — a secret-store blip, a worker that died
mid-attempt — not for the source: a handler fault is a verdict on the attempt it
happens, so a second attempt never rescues a slow probe or a transient. Both
timeouts derive from these two numbers, so an app declaring a large budget usually
wants `1`: at the 300s ceiling, two attempts reserve a ~10 minute
`schedule_to_close` for a retry that can only help if the gate itself broke.

```python
class MyApp(App):
    preflight_posture = Posture(
        gate_mode=PreflightGateMode.HARD,
        gate_timeout_seconds=250,  # this source's probe is genuinely slow
        gate_max_attempts=1,  # a retry won't rescue a slow check
    )
```

What the skill checks during adoption:

- **Size from the p99 of *successful* runs, not the max.** Sizing to the worst
  observed run makes the timeout decorative — nothing ever overruns, so hard mode
  is back to enforcing only `NOT_READY` verdicts. Sizing to p95 blocks 5% of runs.
- **Read `gate_duration_ms`, never `check_matrix` durations.** Per-check
  `duration_ms` is written by the app, and rows predating SDK 3.25 carry durations
  from *abandoned* attempts (see the orphaned-attempt note below), so they read far
  above any budget that was ever in force. `gate_duration_ms` is measured by the
  SDK. Headroom is `gate_duration_ms / (gate_timeout_seconds * 1000)`.
- **Measure the handler's real cost before flipping to hard.** If the app runs a
  comparable probe as a `@task` elsewhere, its `timeout_seconds` is the honest
  estimate — a check that mirrors a 600s task will not fit in the default.
- **Size probes to `PreflightInput.timeout_seconds`, don't defeat it.** That field
  carries what remains *after* credential resolution. `max(input.timeout_seconds,
  <bigger constant>)` discards it; a `deadline` whose per-probe floor never forces
  an early return makes it decorative. Both read as "budget honoured" in review
  and are not.
- **Bound the whole handler, not just the probes.** Client build, connect, and
  auth are network I/O and count against the budget.
- **Keep probes awaitable.** Cancellation lands at an `await`, so blocking
  synchronous I/O on the event loop escapes the budget entirely *and* stalls the
  worker's other activities. Run blocking drivers in a thread.
- **Fan-out is where budgets die.** A per-catalog/per-schema loop scales with the
  source, not with the code. Prefer a bounded scope, concurrency, or an early exit
  once the check is satisfied.

Rules the skill enforces during adoption:

- Never soften the handler to dodge the gate. Returning `READY` for a
  failure that should block hides the truth from every surface; posture
  belongs on the App class, verdicts belong in the handler.
- **Never return `NOT_READY` for a transient.** A 429 or a dependency outage is
  "ask me later", not "the source is not ready". An untyped `NOT_READY` is
  attributed to `PRECONDITION`, so hard mode fails *closed* on a blip with no
  retry; a typed `SOURCE_UNAVAILABLE` / `RATE_LIMITED` one is retried like a
  raise but is recorded as the source's verdict when the source said nothing,
  and F008 flags it when the transient is the verdict's only evidence. Never
  return it as a failed *mandatory* row on `READY` either:
  a failed mandatory row on `READY` is a green light nothing verified, and
  `assert_preflight_result` rejects it. Raise a retryable `SourceUnavailableError`
  leaf when the source did not answer, a `RateLimitedError` when it answered 429,
  and an `AppTimeoutError` for an overrun: the gate reports an unverifiable
  source; a hard gate retries the first two and blocks if they persist to the
  final attempt, each under its own reason (an outage sends the customer to the
  source's operator, an exhausted limit to whoever is spending it), and the
  overrun proceeds. Never raise a `DependencyUnavailableError`,
  `ResourceExhaustedError` or `CancelledError` leaf for this: that is the
  deprecated fail-open idiom — it logs a `DeprecationWarning` and a
  `deprecated_fail_open` row, and F008 flags it. Wait for a `Retry-After` only when it
  fits inside `input.timeout_seconds` with margin.
- Soft is the default landing state with two exit conditions, both required
  before declaring `Posture(gate_mode=PreflightGateMode.HARD)`:
  1. the app's `would_block` rows track real workflow failures (the checks are
     right, not just loud), and
  2. the app's p99 `gate_duration_ms` sits comfortably inside its declared
     budget (the checks fit, so an overrun is signal rather than routine).
  Flipping on (1) alone converts a fail-open into a block on every slow run.
- An app with no `preflight_check` handler needs no posture: the DefaultHandler
  never returns `NOT_READY`, so the gate never has anything to enforce.

## What the gate emits, and which numbers to trust

Every outcome writes one `Preflight gate outcome` row. v3 apps log to
`otel_logs.service_logs` (not `combined_workflow_logs`, which is the Argo path),
and `LogAttributes` is a `Map`, so `LogAttributes['outcome']` works directly while
`check_matrix` needs `JSONExtractArrayRaw` on the string value.

| attribute | meaning |
| --- | --- |
| `outcome` | `proceeded` / `would_block` / `blocked` / `no_verdict` / `skipped`, and `warmup_exhausted` when the source was still warming at the app's warmup ceiling |
| `reason` | the verdict status on a clean proceed; the first failed check's error code on a proceed past a failed check (a `READY` past a 429 reads `RATE_LIMITED_API`, not `ready`); the primary code on a block; the underlying fault on a `no_verdict` |
| `gate_mode` | resolved posture, on every row including the workflow-emitted ones |
| `gate_classification` | `verdict` / `source_unverifiable` / `frame_lost` / `gate_broken` / `deprecated_fail_open` (a raised transient in the pre-3.35 fail-open set, proceeds until 3.40.0) / `not_run` (skipped) |
| `gate_attempt` | the attempt that ran, on every row; `0` only when none did (skipped, or no worker ever started it) |
| `gate_duration_ms` | **SDK-measured** elapsed; the only number that can size a budget |
| `gate_timeout_seconds` | the budget in force, so headroom needs no join |
| `check_matrix` | per-check name/passed/error_code/duration_ms, plus `tier` on a `warmup` check (a `preflight` check, the default, has none); `[]` where no check ran |
| `gate_tier` | runs that waited on a warmup only: `preflight` / `warmup`, which dispatch wrote the row |
| `warmup_outcome` | runs that waited on a warmup only: `warming` on the `preflight` row (`unavailable` when the first probe said so); on the `warmup` row `ready` / `unavailable` / `failed` / `exhausted` / `broken`; also `broken`, with no `gate_tier`, on the single row of a run whose first probe activity failed |
| `warmup_duration_ms` / `warmup_transitions` | runs that waited on a warmup, once the wait ended: workflow-clock wait, and the JSON list of observed states with offsets (`{"state", "at_ms"}`) |

**Splitting `warming` out of `no_verdict`.** A run whose newest row is the
`preflight` one (`warmup_outcome = 'warming'`) ended while the source was still
getting ready — cancelled, or its worker lost mid-wait. Count it, and every
`warmup_exhausted` row, in their own `warming` bucket, not in `no_verdict`; a
`no_verdict` row with `warmup_outcome = 'broken'` is the gate's own warmup
plumbing and stays there. A `broken` row with no `gate_tier` is a run whose
first probe activity failed; the gate ran every tier in one dispatch, so that
row carries a real verdict and counts like any other. A `warmup_exhausted` or warmup `unavailable` row
stamps `gate_mode` with the posture's `warmup_mode`, the setting that
decided it, not with its `gate_mode`.

Every key above the `gate_tier` row is present on **every** outcome, the workflow-emitted rows included, so
parse unconditionally rather than branching on field presence — a branch
mishandled in the dropping direction is how a gate that never reached a verdict
vanishes from the numerator.

**The orphaned-attempt caveat, for anything sized on historical data.** Before SDK
3.25 the gate had no timeout of its own. Temporal's `start_to_close` is enforced
server-side, and a non-heartbeating activity's coroutine is *not* stopped by it — so
the workflow gave up at 25s and failed open while the abandoned handler kept
running, finished minutes later, and emitted its own outcome row. Consequences when
reading old data:

- a `blocked` row does **not** prove the run was blocked; the workflow may have
  moved on long before it was written
- the same `workflow_run_id` can carry both `blocked` and `no_verdict`, both at
  attempt 1 — that pair is the signature
- `check_matrix` durations far above any budget come from those orphans, not from
  probes that were permitted to run that long

The SDK-side cancel fixes this: the gate's own timer fires before Temporal's, so the
work actually stops and the row means what it says. Size budgets from
`gate_duration_ms` going forward, or from `temporal.activity.duration_ms` on the
`activity.ended` event, which the log interceptor has always measured honestly.

## The design principle every decision flows from

**One implementation, two surfaces.** `Handler.preflight_check` is the single
authority on "is this source ready" — the UI's Test-Connection button and the
gate at the head of every run both execute the same function. Two copies of
readiness logic (a handler AND an activity, or checks buried in extraction
code) inevitably drift: the UI says ready while the run fails, or worse the
inverse. Drift is the anti-pattern this whole feature exists to kill.

Corollaries the skill acts on:

1. **Consolidation always flows activity → handler**, never the other way.
   The handler is reachable by both surfaces; an activity is reachable by one.
2. **Anything that behaves like preflight IS preflight.** If code verifies
   source readiness before extraction — regardless of what it is named or
   where it lives — its natural home is the handler, where the UI benefits
   from it too. Phase 0 hunts for these by behavior, not by name.
3. **Deletion requires a coverage diff.** Consolidating or deleting duplicate
   readiness logic must never lose a check: enumerate what the old code
   verified, prove each item exists in the handler, fold gaps in first.

Frame it to the developer as what they gain: write a check once, and the
Test-Connection button, every scheduled run, the Temporal failure pane, and
the failure dashboards all get it — with a typed, actionable error — for free.

## Phase 0 — Classify the app

Run these detections and report the bucket(s) before changing anything:

1. **Collision class** — a `@task` whose activity name resolves to
   `{app_name}:preflight` (a task method literally named `preflight`, or
   explicit `name="preflight"`). The worker will REFUSE TO BOOT on the bumped
   SDK (`WorkerActivityNameCollisionError`). Known fleet members: atlan-presto-app,
   clickhouse, power-bi-app, qlik-sense-cloud-app, redshift-app, teradata-app,
   trino.
2. **Coexistence class (named)** — other `*preflight*`-named `@task`s (e.g.
   `miner_preflight_check`). Non-breaking: they keep running alongside the
   gate. Each is a consolidation candidate for phase 2.
3. **Hidden preflight (semantic hunt)** — readiness logic that is preflight in
   behavior but not in name. Scan `@task` bodies and entrypoint code that runs
   BEFORE the extraction fan-out for:
   - connect-and-probe patterns (`SELECT 1`, ping, token validation, list-one
     API call) whose result only gates whether to continue;
   - tasks named `test_*`, `validate_*`, `check_*`, `verify_*`, `*_probe`;
   - early-exit guards in `run()` that abort before any data is extracted.
   Classify each hit with the developer in mind:
   - **True preflight** — read-only source-readiness verification, no
     side effects the extraction depends on → consolidation candidate:
     it belongs in the handler so the UI check runs it too.
   - **Execution guard owned by the SDK** (e.g. the sql template's
     `prime_sql_auth` warm-up) → leave alone; it is infrastructure, not app
     preflight, and the SDK maintains it.
   - **Business logic wearing a check's clothes** (produces state extraction
     consumes, seeds caches the run needs) → leave in the workflow; moving it
     to the handler would make the UI path perform work.
   When unsure which of the three, ask the developer — that is a phase-2
   question, not a guess.
4. **Gate eligibility** — the entrypoint input contract must carry the
   credential-routing triple (`extraction_method`, `credential_guid`,
   `agent_json`), normally by extending the toolkit `ExtractionInput`
   (check `app/generated/*_input.py` or `contract/`). Missing triple on a
   source-ful app = the gate silently skips; fix the contract.
5. **Handler presence** — no `Handler.preflight_check` at all → the gate runs
   the SDK DefaultHandler no-op (never blocks). Valid state; offer to write a
   handler in phase 2 but do not require it.
6. **Silent-drift audit** — list every `input.metadata` / `input.connection_config`
   key read inside `preflight_check`, and cross-check each against the input
   contract's fields. On the gate path, metadata is rebuilt from the extraction
   input's `model_dump`; a UI-form-only key is **absent** — a hard `[...]` read
   crashes, which is a handler crash (`INTERNAL`) and therefore a
   `would_block` row on every run in either mode, with every other check lost;
   a defensive `.get(..., default)` silently runs the check with wrong
   config. Every unmatched key needs a decision in phase 2.
7. **Multi-credential class** — an app that needs more than one credential to
   verify a source (e.g. an API token AND an object-store credential), whose
   per-auth-type guids live in separate input fields, not on the single
   top-level `credential_guid` triple. The gate resolves only that one triple,
   so the symptom on the gate path is the handler receiving `credentials=[]`,
   defaulting to one auth type, and raising missing-credential on every gated
   run — reported on every run in soft mode, and **aborting every run in hard
   mode** when the raise is typed `NOT_FOUND` or `AUTH`. Detect by: multiple `*_credential_guid` fields on the
   input contract, or a handler that resolves guids itself (`CredentialResolver`
   / `get_credentials` called inside `preflight_check`). If found, the app
   adopts the SDK `preflight_credential_refs` primitive in phase 2 (see 2g) — it
   must NOT hand-roll credential resolution or the fail-open taxonomy.
8. **Multi-entrypoint class (crawler + miner, etc.)** — more than one
   `@entrypoint` method on the App class (grep `@entrypoint`). The gate is
   injected per workflow type and `PreflightInput.entrypoint` is baked from the
   entry-point's registered name — so a miner run reliably arrives with
   `entrypoint="miner"`, a crawler run with `entrypoint="crawler"`. The single
   `preflight_check` must branch on `input.entrypoint` and run only that
   entrypoint's checks; each entrypoint gets its own tree in phase 2 (see 2h).
   Two traps: (a) a `getattr(input, "entrypoint", "crawler")`-style default is
   dead code — the field always exists, defaulting to `""`, which is falsy
   against `== "miner"`, so a mis-set default silently routes miner runs down
   the crawler branch; (b) entrypoints usually differ in how credentials arrive
   (next bucket).
9. **Late-credential-derivation class** — the input carries the credential
   triple, but `credential_guid` / `credential_ref` is populated *inside the
   entrypoint body* rather than at input construction. Classic case: a miner
   that reuses the crawler's connection, so the guid arrives only on
   `connection.attributes.defaultCredentialGuid` and the body derives it
   (`input.model_copy(update={"credential_guid": ...})`). The gate runs before
   any body code, so it resolves an **empty triple** → `credentials=[]` → the
   handler's connect step fails → soft `would_block`, while extraction (which
   derives the guid late) still succeeds. Tell-tale triad: UI Test-Connection
   green, miner gate soft-fails, extraction runs anyway. Detect by grepping
   entrypoint bodies for credential assignment or `defaultCredentialGuid` reads
   before the first extraction activity. Fix in phase 2 by lifting the
   derivation to input construction (see 2h). SDK-side fix tracked in CNCT-92.
10. **Non-routable `extraction_method` class** — the credential router
    (`CredentialRef.resolve`) reads `extraction_method` as the routing
    *selector*. It accepts `agent` (+ populated `agent_json`) or a value in
    `GUID_ROUTED_EXTRACTION_METHODS` (`direct`, plus the miner kinds
    `query_history` and `s3`) with a `credential_guid`; anything else raises
    `CredentialRoutingError`. Query-extraction / miner-family manifests
    sometimes set `extraction-method` to some other extraction *kind*, which
    names what is extracted, not how creds are routed. Left as-is, the gate's
    `resolve()` raises on every run. The gate resolves credentials through
    `CredentialRef.resolve_or_none` in **both** soft and hard mode, and that
    catches the error, logs a WARNING with the stacktrace, and falls back to a
    GUID ref when a `credential_guid` is present. So with a guid the gate still
    gets its credentials in either mode — the cost is a misleading stacktrace
    on every run. Without a guid it resolves `credentials=[]`, and the gate
    mode then decides the verdict (soft-skip or hard-abort). Detect by
    grepping the manifest (`app/generated/**/*.json`) and the input model for
    `extraction-method` / `extraction_method` values outside `agent` and
    `GUID_ROUTED_EXTRACTION_METHODS`. Fix in phase 2 by normalizing it at input
    construction (see 2h). Same SDK ticket: CNCT-92.

## Phase 1 — Bump and boot

0. **Daft-cliff pre-check (mandatory when the lock resolves SDK <3.20.0).**
   SDK v3.20.0 removed daft and moved the transformation layer to
   DuckDB/pyarrow — the bump below drags the app across that cliff. Check
   `uv.lock`'s resolved `atlan-application-sdk` version; if it is below
   3.20.0, or `grep -rn "import daft" app/` hits, **invoke
   `/migrate-off-daft` now** and complete it before proceeding — it owns the
   breakage taxonomy (empty `[daft]` extra, changed transformer contracts,
   missing `duckdb`, the silent literal-vs-column precedence flip) and its
   done-bar is output parity: transformed output structurally identical, no
   attribute lost. Only when its step-4 evidence is green does phase 1
   continue; the daft migration and the gate adoption land as separable
   changes, in that order.

   Applies to apps *already* past the cliff too: on every SDK release
   3.20.0-3.25.0 the DuckDB transform raises `AttributeError:
   DuckDBPyConnection ... has no attribute 'to_arrow_table'` when the lock
   resolves `duckdb<1.5.0` (application-sdk#2940). The bump below cannot
   escape it — the target version is inside that range. Pin
   `duckdb>=1.5.0,<1.6.0` as a direct dependency, or wait for the release
   carrying #2940; see `/migrate-off-daft` class 3b.
1. **Always resolve the current latest SDK first.** `.info.version` alone
   may still be inside the release cooldown, so list versions with upload
   dates and pick the newest one older than 7 days:
   `curl -s https://pypi.org/pypi/atlan-application-sdk/json | jq -r
   '.releases | to_entries[] | [.key, .value[0].upload_time] | @tsv'`.
   Pin that version — it must also satisfy the gate floor,
   **`>=3.24.1`** — in `pyproject.toml`. (Pinning an in-cooldown version and
   then locking with the `--exclude-newer` bound below is unsatisfiable and
   fails with an unhelpful resolution error.)
   **Tiebreak when the floor itself is still inside the cooldown** (no
   version satisfies both): the floor wins. Adopt the in-cooldown version,
   drop the `--exclude-newer` bound for the SDK only (keep it for everything
   else via `uv lock --upgrade-package atlan-application-sdk` after the
   bounded full refresh), and flag the fresh pick for human review in the PR
   — per the org's fresh-dependency rule — noting the date the cooldown
   clears. Then refresh the whole lock, not
   just the SDK:
   `uv lock --upgrade --exclude-newer "$(date -u -v-7d +%Y-%m-%dT%H:%M:%SZ)"`
   (GNU date: `date -u -d '7 days ago' ...`) followed by
   `uv sync --all-extras --all-groups` — the `--exclude-newer` bound keeps
   every transitive pick inside the org's release-age cooldown, and the full
   refresh means stale transitive pins don't surface as unrelated breakage
   mid-adoption. (If the full upgrade drags in
   an unrelated failure, bisect by falling back to
   `uv lock --upgrade-package atlan-application-sdk` and report the
   offending dep — but the full refresh is the default.)
   3.24.0 carries the gate, the multi-credential primitive
   (`preflight_credential_refs` / `credentials_by_name`), and the
   per-entrypoint credential handling this skill relies on; **3.24.1 adds the
   budget knobs** (`preflight_gate_timeout_seconds` /
   `preflight_gate_max_attempts`), which the sizing steps below need — hence
   the floor. Raise the declared floor if it sits below `>=3.24.1`. (Earlier
   revisions of this skill said "don't raise the floor", then pinned
   `>=3.24.0` — both retired.) After the bump, confirm the surfaces landed:
   `PreflightInput.credentials_by_name` / `preflight_credential_refs` must be
   importable, or the upgrade didn't take.
2. **Boot the worker.** Boot is the collision detector.
3. Collision fix (if bucket 1): delete the app's `@task preflight`, its call
   site in the workflow, and any now-orphaned private preflight input/output
   contracts. THEN — mandatory — **diff the deleted activity's checks against
   `Handler.preflight_check`**: every check the activity performed must exist
   in the handler (the gate runs the handler, so coverage moves — it must not
   vanish). Fold gaps into the handler before proceeding.
4. Run the app's existing test suite; fix fallout from the bump before
   touching preflight logic, so phase-2 diffs stay clean.

## Phase 2 — Interactive check-design session

This is the heart of the skill. Do not silently rewrite the handler — the
blocking/advisory structure is the developer's judgment; you propose and they
decide.

### 2a. Render the current state as a tree

Parse the existing `preflight_check` and draw what it does today, in
execution order, as a decision tree the developer can react to:

```
current structure (as-implemented):

[auth probe] ──fail──> return NOT_READY            (blocks: yes)
     │ pass
     ▼
[tables check] ──fail──> status = NOT_READY (!)    (blocks: yes — is this intended?)
     │ pass
     ▼
all pass ──> READY
```

Annotate every place where the *implemented* behavior may not match intent —
the classic bug is `status = READY if all(c.passed) else NOT_READY`, which
promotes every advisory check to run-blocking.

Include the phase-0 consolidation candidates in the same picture, marked as
living outside the handler, so the developer sees the whole readiness surface
at once:

```
outside the handler today (phase-0 findings):

[crawler_preflight @task]     duplicates auth+tables    → consolidate?
[validate_filters (in run())] read-only filter probe    → consolidate?
[warm_cache @task]            seeds extraction state    → stays (business logic)
```

### 2a-bis. The consolidation question, per candidate

For every named-coexistence activity and every "true preflight" semantic hit,
ask: *"This verifies <X> before extraction, but only runs in the workflow —
the UI Test-Connection never sees it. Move it into `preflight_check` so both
surfaces run it, and delete the activity?"* On yes: fold the logic into the
handler as a check in the tree below, then delete the activity **with the
coverage diff** (north-star corollary 3). On no: record why in the phase
report — it stays as accepted, documented duplication (phase-4 cleanup list).

### 2b. Ask the classification questions, per check

For each check, ask (AskUserQuestion where available, plain questions
otherwise), using these litmus tests:

- **"If this check fails, can extraction produce anything useful?"**
  No → required (short-circuit `NOT_READY`). Yes → advisory (failed row on `READY`).
- **"Does every later check depend on this one?"** Yes → it must run first and
  short-circuit (no point checking permissions when auth failed).
- **"Who fixes a failure of this check?"** Customer (credentials, network,
  grants) → the error's default USER audience is right. The app team or Atlan
  (internal state, unexpected config) → the error must use an APP_OWNER /
  PLATFORM-audience leaf, otherwise the blocked run is attributed to the
  customer's configuration in the SLA split.

### 2c. Propose the target tree and the canonical ordering

Present the proposed structure the same visual way, and let the developer
edit it before you write code. Canonical ordering (from the design review):
**reachability → authentication → authorization → advisory probes** — each
tier short-circuits the tiers after it.

```
proposed:

[connectivity]  ──fail──> NOT_READY  (error=SourceUnavailableError, stop)
     │ pass
[auth]          ──fail──> NOT_READY  (error=AuthError, stop)
     │ pass
[read access]   ──fail──> NOT_READY  (error=AppPermissionDeniedError, stop)
     │ pass
     ├─[server version]   ──fail──> mark failed, continue   (advisory)
     └─[optional feature] ──fail──> mark failed, continue   (advisory)

status: NOT_READY only via a short-circuit above;
        READY otherwise, with any failed advisory check kept as a row.
```

### 2d. Suggest missing checks

Compare against the family baseline and propose (never force) additions:

- **SQL sources**: reachability/DNS of the host; authentication (connect +
  trivial query); read authorization (information_schema / catalog probe
  scoped by the configured filters); server version (advisory); optional
  extensions the miner needs (advisory — e.g. pg_stat_statements).
- **API/BI sources**: token validity; required scopes/permissions; access to
  the configured workspace/project/site; API version or tenant feature flags
  (advisory).
- **Any source**: if the check uses filter/config metadata, it must come from
  contract fields (phase-0 silent-drift audit) — suggest adding missing fields to
  `contract/app.pkl` and regenerating, rather than reading form-only keys.

### 2e. Implement

Write the handler to the agreed tree. Requirements:

- Checks append to a list as they run; short-circuits return the list built so
  far (`PreflightOutput(status=NOT_READY, checks=checks)`).
- Status logic is explicit — never `all(c.passed)` when any check is advisory.
- Time each check and set `duration_ms`; the UI shows it.
- `error=` only on failed checks, statically-clean form:
  `error=AuthError(message="...", suggested_action="...", cause=exc).to_failure_details()`
- `message` = one clean sentence, no hosts/credentials/stack traces (the
  `cause=` chain carries a redacted, capped repr for diagnostics).
- `suggested_action` on every failed check — F007 blocks without it. Write it
  for the leaf's audience (ADR 0013): a step the customer can take for USER, an
  engineer-facing remediation for APP_OWNER, an operator hint for PLATFORM. No
  internal file paths or exception text: some surfaces forward it unfiltered.

Leaf selection quick table (`application_sdk.errors`):

| Failure | Leaf | Audience default |
|---|---|---|
| bad credentials / login rejected | `AuthError` | USER |
| host unreachable / refused / DNS | `SourceUnavailableError` | USER |
| source throttled the probe (429) | `RateLimitedError` | USER |
| missing grants / scopes | `AppPermissionDeniedError` | USER |
| required state/extension/version absent | `PreconditionError` | USER |
| Atlan-side dependency down (object store, sidecar) | `DependencyUnavailableError` | PLATFORM |
| app-internal inconsistency | `InternalError` (or subclass) | APP_OWNER |

### 2f. App-specific error classes (when the leaves aren't enough)

Three tiers, lightest first — pick the lightest that fits:

1. **Bare leaf** — `AuthError(message="...", suggested_action="...")`.
   Semantics (category/code/audience/retryable) come from the leaf. Fine for
   standard failures; the generic leaves ship no default action, so pass one.
2. **Per-instance overrides** — `AuthError(message="...", suggested_action="...",
   retryable=True, cause=exc)`. `message`, `suggested_action`, `retryable`,
   `cause` are instance fields on every leaf. Right for one-off checks; no
   class needed.
3. **App subclass** — when the same message/action is reused across checks,
   when the app wants its own `code` for aggregation (dashboards and the
   Automation Engine group by code), or when the failure carries app-specific
   evidence. What you CANNOT override per-instance: `category`, `code`,
   `audience` — those are ClassVars (fixed aggregation keys), and changing
   them is exactly what a subclass is for.

Subclasses live in **`app/failures.py`** (same home the [`typed-failures`](https://github.com/atlanhq/application-sdk/blob/main/.claude/skills/typed-failures/SKILL.md)
skill establishes — reuse the file if it exists). Pattern:

```python
from dataclasses import dataclass
from typing import ClassVar
from application_sdk.errors import AuthError


@dataclass(kw_only=True)
class MySQLAccountLockedError(AuthError):
    """MySQL rejected login due to FAILED_LOGIN_ATTEMPTS lockout."""

    # reusable defaults — override AppError's instance fields
    message: str = "MySQL account is locked out after repeated failed logins."
    suggested_action: str | None = (
        "Wait for auto-unlock or have a DBA run ALTER USER ... ACCOUNT UNLOCK, "
        "then re-run preflight."
    )
    # distinct code for aggregation; category/audience inherit from AuthError
    code: ClassVar[str] = "MYSQL_ACCOUNT_LOCKED"

    # any extra dataclass field lands in FailureDetails.evidence automatically
    lockout_seconds_remaining: int | None = None
```

Usage in a check is identical to a leaf:

```python
error=MySQLAccountLockedError(cause=exc, lockout_seconds_remaining=300).to_failure_details()
```

What the owner gets for free: category `AUTH` and audience `USER` inherited
(no re-declaring), the distinct code shows up in the gate outcome event's
`reason` and in AE/top-error-code dashboards, `lockout_seconds_remaining`
rides in `evidence`, and the `cause` chain is redacted and capped by the SDK.
Two guardrails: evidence field names must not look secret-bearing
(`*_secret` / `*_password` / `*_token` are rejected at the wire boundary), and
if the failure is app-internal rather than customer-fixable, base the subclass
on an APP_OWNER-audience leaf (`InternalError`) — not on `AuthError` — or the
SLA split misattributes it (see the audience litmus question in 2b).

During the interactive session: when the developer picks the same leaf with
the same custom message/action for two or more checks, proactively offer to
extract a subclass into `app/failures.py`.

**One module, no exceptions.** Every typed class the app raises — from preflight
checks *and* from extraction tasks — lives in `app/failures.py` (or whatever
single module the app already uses; match it, don't add a second). Scattered
definitions are how the same root cause ends up with two different codes
depending on which surface hit it, which silently splits its aggregation in AE
and the dashboards. If the app has untyped raise sites left over, run the
[`typed-failures`](https://github.com/atlanhq/application-sdk/blob/main/.claude/skills/typed-failures/SKILL.md) skill first (in the `atlanhq/application-sdk` repo, not
shipped with this package) — it owns the sweep and this skill assumes its output.

**Pick the leaf by who must act, because that is what the SLA split reads.**
`audience` is a ClassVar, so the leaf choice *is* the routing decision:

| Audience | Leaves | Means |
| -- | -- | -- |
| `USER` | `AuthError`, `AppPermissionDeniedError`, `NotFoundError`, `PreconditionError`, `InvalidInputError`, `AlreadyExistsError`, `SourceUnavailableError`, `RateLimitedError` | the connector owner must fix credentials, permissions, or source config |
| `PLATFORM` | `DependencyUnavailableError`, `ColdStartRaceError`, `ResourceExhaustedError` | infra ops must act |
| `APP_OWNER` | `InternalError`, `DataIntegrityError`, `UnimplementedError`, `AppTimeoutError`, bare `AppError` | **the app team owns it** — a connector or SDK bug |

Two traps that land a source problem on the app's ledger:

- **Untyped is not neutral.** A bare `Exception`, a bare `AppError`, or
  `InternalError` resolves to `APP_OWNER`. Leaving a source failure untyped does
  not defer the decision — it silently files the bug against the app.
- **A slow source is not `AppTimeoutError`.** That leaf is `APP_OWNER` (and
  retryable). A source that will not answer belongs in `SourceUnavailableError`
  (`USER`). Reach for `AppTimeoutError` only when *our own* deadline is the fact
  being reported.

### 2f-bis. Soft mode and the failure-rate SLA (do this before flipping to hard)

Soft mode deliberately lets a run proceed after the gate has already said the
source is not ready or could not be verified. That run will often fail later, in
extraction, on **the same root cause the gate just reported** — and if those
downstream raise sites are untyped, each of those failures is filed against the
app (`APP_OWNER`, per the table above) even though the gate's own row already
attributed it correctly. The app's failure rate absorbs a source problem it
diagnosed but was told not to block on.

So while the app is still soft, walk the failure paths for each check the gate
can report and confirm the extraction-side failure for that same cause carries
the same leaf the check does:

1. **Take each blocking check** and ask: if the gate reports this and the run
   proceeds anyway, where does extraction die? Name the raise site.
2. **Make it the same leaf.** If the check reports `AuthError`, the extraction
   failure for bad credentials must also be `AuthError` — not `InternalError`,
   not untyped. One root cause, one code, one audience, on both surfaces.
3. **Do not swallow it into a retry loop** that eventually raises something
   generic. The last error standing is the one the Automation Engine attributes,
   so a typed cause wrapped in an untyped retry-exhausted error routes to
   `APP_OWNER`.
4. **Do not pre-empt the gate.** Deleting a check because "extraction will fail
   anyway" loses the early, cheap, correctly-attributed signal and keeps only
   the late, expensive one.

Why this matters beyond tidiness: the gate's outcome row and the workflow's
failure share `workflow_run_id`, so a run that failed downstream of a
`would_block` is identifiable — the pair is the evidence that the failure was an
accepted-risk proceed, not a regression. That evidence is only usable if the
downstream failure is typed; otherwise the two rows disagree about whose fault
it was and the app's is the one that counts.

Logging on those paths, per [`docs/standards/logging.md`](https://github.com/atlanhq/application-sdk/blob/main/docs/standards/logging.md): log the typed error
(pass the exception, not `str(exc)` interpolated into a message), keep the level
at `error` only for genuine failures, and never log credential values or a
driver message that embeds a connection string — the SDK redacts
`FailureDetails.cause_repr`, but a hand-built log line is yours to keep clean.

### 2g. Multi-credential apps — declare named refs, don't hand-roll

Only if phase 0 flagged the multi-credential class. The gate resolves exactly
one credential off the top-level triple, so an app with per-auth-type guids
must tell the gate which guids to resolve — **declaratively**. Do not
re-implement resolution or the outage-vs-not-found taxonomy in the handler:
that boilerplate is dangerous (a store outage misread as a bad credential
blocks healthy runs), and the SDK now owns the one correct implementation.

Declare a `ClassVar` map of ref-name → the input field holding that guid, on
the extraction input:

```python
class MyAppExtractionInput(ExtractionInput):
    preflight_credential_refs: ClassVar[dict[str, str]] = {
        "api": "api_credential_guid",
        "object_store": "object_store_credential_guid",
    }
```

The gate resolves each guid inside the activity under one fail-open taxonomy
(confirmed outage → the workflow fails open, never blocks; genuine not-found →
an empty group so the handler decides `NOT_READY`) and hands the handler the
results grouped by name:

```python
async def preflight_check(self, input: PreflightInput) -> PreflightOutput:
    api = input.credentials_by_name["api"]
    obj = input.credentials_by_name.get("object_store", [])
    ...
```

Guardrails:

- It MUST be a `ClassVar`, not a pydantic field. Declared as a field, the gate
  reads `{}` and silently falls back to the single-triple path (the SDK logs a
  warning if you get this wrong, but it fires per gated run while building the
  gate input — not once at boot — so declare it correctly up front rather than
  relying on spotting the warning).
- The named guids must be top-level fields on the input contract (the gate reads
  them from the extraction-input snapshot). If they arrive nested under AE
  `metadata`, lift them onto the contract — the same fix as the phase-0
  silent-drift audit.
- Delete the app's hand-rolled credential resolution + taxonomy once the
  primitive is in; that consolidation is the point (one correct implementation
  in the SDK). Coverage diff still applies (north-star corollary 3).
- Single-credential apps declare nothing and keep the top-level triple path —
  zero change.

This primitive ships in the SDK release the phase-1 lock upgrade pulls; if
`PreflightInput.credentials_by_name` / `preflight_credential_refs` aren't present
on the installed SDK, the upgrade didn't land — re-run phase 1 before adopting.

### 2h. Multi-entrypoint apps — one handler, per-entrypoint trees + per-entrypoint creds

Only if phase 0 flagged the multi-entrypoint class (bucket 8). One
`preflight_check`, branching on `input.entrypoint`; design each entrypoint's
tree separately in 2c (a crawler validates schemas/tables; a miner validates
its query-history prerequisites, e.g. `pg_stat_statements`). Keep the branches
disjoint — never run the crawler's tables probe on a miner run, or vice versa.

The load-bearing gate-path issue is **credential sourcing per entrypoint**
(bucket 9). If an entrypoint's guid arrives only on the reused connection, lift
it onto the top-level `credential_guid` at **input construction** so the gate —
which runs before the body — resolves it:

```python
class MyMinerInput(QueryExtractionInput):
    @model_validator(mode="after")
    def _lift_credential_guid_from_connection(self):
        # gate reads the top-level triple before any body code runs, so the
        # connection's guid must be lifted here, not in run()
        if not self.credential_guid and self.connection is not None:
            derived = (
                getattr(self.connection.attributes, "default_credential_guid", "")
                or getattr(self.connection.attributes, "defaultCredentialGuid", "")
            )
            if derived:
                self.credential_guid = derived
        return self
```

Precedence — get this exactly, especially for SDR apps:

1. an explicit top-level `credential_guid` / `credential_ref` always wins —
   never overwrite it;
2. `agent_json` (SDR) wins over any guid sitting on the connection;
3. fall back to `connection.attributes.defaultCredentialGuid` only when the
   whole triple is empty.

Then delete the old body-side derivation (coverage diff, corollary 3) so there
is one source of truth. Temporal deserializes the workflow input through
pydantic before dispatching the gate, so a `mode="after"` validator has already
run — verify it (don't assume) by feeding a connection-only input through
`PreflightGateInput.from_extraction_input(input, "<entrypoint>")` and asserting
`.credential_guid` is populated.

This is an app-side stopgap. The connection-carries-its-default-guid pattern is
platform-wide, so the durable fix is the gate resolving it directly (CNCT-92);
when that lands, delete the validator.

**Also normalize `extraction_method` if it isn't router-routable** (phase-0
bucket 10). Lifting the guid is not enough if the router can't route it: the
gate calls `CredentialRef.resolve`, which only accepts `agent` or a value in
`GUID_ROUTED_EXTRACTION_METHODS`. A manifest that sets `extraction-method` to
any other extraction *kind* makes `resolve()` raise, and it limps along only
on `resolve_or_none`'s GUID-ref fallback. Map it to the routing selector at
construction, mirroring `resolve()`'s own precedence (agent creds win over a
guid):

```python
@model_validator(mode="after")
def _route_extraction_method_for_gate(self):
    if self.extraction_method not in ("direct", "agent"):
        agent = self.agent_json
        if agent is not None and agent.is_populated():
            self.extraction_method = "agent"
        elif self.credential_guid:
            self.extraction_method = "direct"
    return self
```

Leave it untouched when there's nothing to route (no guid, no agent) — let the
gate decide on an empty credential rather than inventing a route. When it bites
if skipped: works via the caught fallback while a `credential_guid` is present,
in soft and hard mode alike, at the cost of a stacktrace on every run; a run
without a guid resolves no credentials and the gate mode decides the verdict. Nothing reads the extraction
*kind* value for behaviour, so remapping is safe — verify with a grep. Same
durable SDK fix: `resolve()` should route "non-agent + guid → GUID" itself
(CNCT-92), after which this validator is deleted too.

## Phase 3 — Tests (mandatory, thorough)

Update or write unit tests so every verdict path is pinned. Minimum matrix:

1. All checks pass → `READY`, full check list, durations set.
2. Each required check failing → `NOT_READY`, short-circuit proven (later
   checks absent from the list), `error` present with the agreed
   category/audience and `suggested_action`.
3. Advisory-only failure → `READY`, run-proceeding semantics documented in
   the test name, failed advisory check present with `passed=False`.
4. No `blocking=`/`category=`/`suggested_action=` kwargs anywhere (grep-clean
   — those fields no longer exist on `PreflightCheck`).
5. Gate-path input shape: `preflight_check` called with a `PreflightInput`
   built only from contract fields + credentials (no form-only keys) behaves
   correctly — this is the regression test for the phase-0 silent-drift audit.

Then the full app suite green, pre-commit clean, and one final worker boot.
Do not claim done with anything less.

For a multi-entrypoint or late-credential-derivation app, add a gate-path check
the unit suite can't give you: start the real workflow (`uv run main.py`,
provision a guid via `/dev/local-vault`, then `/start?entrypoint=<ep>` with the
guid **only** on `connection.attributes.defaultCredentialGuid`) and read the
gate verdict from the "Preflight gate outcome" event. The console drops the
event's structured extras, so read the local observability logs
(`local/dapr/objectstore/artifacts/apps/observability/non-sdr/logs/**.json.gz`,
gzipped JSONL) and confirm `outcome="proceeded"` with the entrypoint's checks in
`check_matrix`. Read `gate_classification` to tell the two non-verdicts apart:
`gate_broken` on a `no_verdict` row is the gate's own plumbing (e.g. flaky
embedded Dapr locally) — not a real verdict, re-run. `source_unverifiable` on a
`would_block`/`blocked` row means the handler crashed or overran its budget, which
*is* about your checks and will abort the run once the app is on hard mode. An
`outcome="skipped"` row means the gate never ran at all — check the `reason`
(`input_not_credential_resolvable` is a contract problem, see step 4).

## Pitfalls (each observed live during the rollout — check all of them)

- `all(c.passed)` status logic → advisory checks silently promoted to
  run-blocking.
- Raise-to-block → the verdict belongs in the returned status; anything the
  handler raises is decided by its category (`AUTH`, `PERMISSION`,
  `INVALID_INPUT`, `PRECONDITION`, `NOT_FOUND` block a hard gate on any
  attempt, `SOURCE_UNAVAILABLE` and `RATE_LIMITED` on the final one; an
  untyped raise is `INTERNAL` and does not block), and the checks already
  recorded are replaced by one synthetic row.
- Returning a transient (429, no answer, overrun) on a check the run needs →
  as an untyped `NOT_READY` it is attributed to `PRECONDITION`, so a hard
  gate fails *closed* on a blip; as a failed row on `READY` it
  starts the run against a source nobody verified. Raise a retryable
  SOURCE_UNAVAILABLE, RATE_LIMITED or TIMEOUT leaf (`SourceUnavailableError` /
  `RateLimitedError` / `AppTimeoutError`) instead. Only an *advisory* check keeps a transient as a failed row on
  `READY`.
- Keeping the old `_FAIL_OPEN_ERRORS: raise` idiom from pre-3.33 exemplar apps
  → raises `DependencyUnavailableError` / `ResourceExhaustedError` /
  `CancelledError` leaves, which never block, so a source that is down does
  not stop the run. Re-type each *source* transient onto the retryable
  `SourceUnavailableError` / `RateLimitedError` / `AppTimeoutError` leaf and
  keep raising it; keep the tuple as the list of transients. A fault in an
  Atlan platform service (Dapr, the secret store, the object store) stays
  `DEPENDENCY_UNAVAILABLE` (E021).
- Sizing checks to a budget the handler can't meet, or reading
  `input.timeout_seconds` and then overriding it (`max(input.timeout_seconds,
  <bigger constant>)`, or a deadline whose per-probe floor never forces an early
  return) → the overrun blocks every run in hard mode.
- `error` on a passed check → ignored by the gate; remove it.
- Form-only metadata keys → silently absent on the gate path; defensive
  `.get` hides it (checks pass with wrong config), hard access crashes — which
  blocks every run in hard mode. Fix the contract, not the symptom.
- Deleting a colliding activity without the coverage diff → checks vanish.
- Wrong audience on an internal failure → customer's SLA split absorbs an app
  bug.
- Untyped extraction failure for a cause the gate already reports → in soft mode
  the run proceeds, dies later on that same cause, and defaults to `APP_OWNER`;
  the app's failure rate absorbs a source problem it correctly diagnosed (2f-bis).
- Typed cause swallowed by a retry loop that finally raises something generic →
  the last error standing is what AE attributes, so the typing is wasted.
- Typed classes spread across modules → one root cause aggregates under two
  codes depending on which surface raised it. One `app/failures.py`.
- Skipping the boot check before pushing a bump → collision discovered as a
  prod crash-loop instead of locally.
- Multi-credential app hand-rolling credential resolution + fail-open taxonomy
  in the handler → dangerous duplication (a store outage misread as a bad
  credential blocks healthy runs). Use `preflight_credential_refs` +
  `credentials_by_name` (2g); declare it as a `ClassVar` — a pydantic field
  silently no-ops back to the single-triple path.
- Credential derived from the connection in the entrypoint body → the gate sees
  an empty triple and soft-fails `would_block` while extraction succeeds. Lift
  the guid at input construction, not in `run()` (phase-0 bucket 9, 2h).
- Trusting a green UI Test-Connection as gate readiness → the UI gets creds
  inline; the gate resolves them from the triple, so they can disagree. Read the
  "Preflight gate outcome" event (`outcome`/`reason`/`check_matrix`), not the
  UI, to know what the gate actually did.
- Sizing a budget from `check_matrix` `duration_ms` → those are handler-authored,
  and on pre-3.25 rows they come from *abandoned* attempts that kept running after
  the workflow gave up, so they read far above any budget that was in force. Use
  `gate_duration_ms`.
- Sizing a budget from the worst observed run → the timeout becomes decorative
  (nothing ever overruns, so hard mode is back to enforcing only `NOT_READY`).
  Size from the p99 of *successful* runs; p95 blocks 5% of them.
- Reading a `blocked` row on pre-3.25 data as proof the run was blocked → an
  orphaned attempt writes that row minutes after the workflow already failed open.
  The signature is `blocked` and `no_verdict` on the same `workflow_run_id`, both
  at attempt 1.
- Raising `gate_timeout_seconds` toward the ceiling while leaving
  `gate_max_attempts` at 2 → at 300s that reserves a ~10 minute
  `schedule_to_close`, and a retry cannot rescue a systematically slow check
  anyway. Pair a large budget with `1`.
- Mis-set `entrypoint` default in `preflight_check` → multi-entrypoint runs
  routed down the wrong branch (a miner silently running the crawler's checks).
- `extraction_method` names an extraction *kind* outside `agent` and
  `GUID_ROUTED_EXTRACTION_METHODS`, not a routing selector →
  `CredentialRef.resolve` raises and the gate survives only on
  `resolve_or_none`'s GUID-ref fallback, in either gate mode. Without a
  `credential_guid` it resolves no credentials and the mode decides the verdict.
  Reads green because the error is caught — a false all-clear. Normalize to `direct`/`agent` at input construction (phase-0
  bucket 10, 2h).

## Agent protocol — stop points and what to report at each

The skill is a conversation with checkpoints, not a batch job. Three hard
stops:

1. **After phase 0** — report the bucket(s), the consolidation candidates
   (with your three-way classification and reasoning), the eligibility
   verdict, and the silent-drift key list. No edits yet. The developer may
   already know some candidates are intentional; let them say so here.
2. **After 2c/2a-bis** — the agreed target tree and consolidation decisions,
   restated as the plan of record ("these checks, this order, these block,
   these are advisory, these activities fold in, these stay"). Get an explicit
   yes before writing code. This restatement goes verbatim into the PR
   description later.
3. **After phase 3** — the full verify evidence: test matrix results, suite +
   pre-commit output, worker boot confirmation. Then hand off for PR review.

Between stops, work autonomously. If anything contradicts these instructions
(an SDK surface that moved, a pattern that doesn't fit the buckets), STOP and
report rather than improvising — the buckets came from a fleet audit, but the
fleet has ~80 apps and this skill has met seven of them.

## Done means

Bucket reported → bumped and booting → check tree agreed with the developer
and implemented → typed errors on failed checks, all defined in one module
(`app/failures.py`) → each blocking check's extraction-side counterpart raises
the same leaf, so a soft-mode proceed cannot file a source failure against the
app → budget sized to what the handler actually costs → test matrix green →
suite + pre-commit green. Summarize the final tree in the PR description so
reviewers see the blocking structure at a glance.
