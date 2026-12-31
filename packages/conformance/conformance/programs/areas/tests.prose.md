---
kind: responsibility
name: tests-area
description: >
  Maintains the current T-series violation-set and drives remediation of
  test-quality conformance findings: unmarked integration tests (T001), SDR
  test-coverage gaps (T002-T003), dev-entrypoint delegation (T004), assertion
  meaningfulness and silent non-execution (T005-T009), test-tier structure and
  placement (T010-T013), coverage-config integrity (T014-T015), e2e CI
  queue isolation (T016 worker-side overlay + T017 harness-side agent_spec),
  the directory-scoped integration tier being deselected by pyproject addopts
  (T018), a broadened pytest-asyncio fixture loop scope with no matching test
  loop scope (T019), full-DAG e2e CI wiring (T020 bespoke sdr-e2e workflow,
  T021 suites nothing runs, T022 missing two-store posture on an SDR app), and
  the e2e harness scaffold being hand-written rather than generated from
  contract/app.pkl (T023) or running without a declared RunMode (T024), plus
  e2e harness bases that disagree with the app's declared type (T026).
  Every rule in this series classifies as "judgment" — each fix requires reading
  the test's I/O intent, the app's manifest/contract, or the app's App subclass
  before a fix can be proposed with confidence.  T014/T015 are the most
  mechanical of the set (usually a one-line pyproject.toml edit) but still route
  to residue like the rest of the series — picking a real fail_under value or
  confirming an omit pattern is legitimate still requires judgment.  T016/T017
  are a matched pair (the worker queue and the harness queue must agree);
  T016 edits a file under `.github/` (outside write-scope) and T017 edits a file
  under `tests/` (also outside write-scope), so both route to residue.  T018 and
  T019 both edit `pyproject.toml` (within write-scope), but whether an
  integration-tier deselect is legitimate (T018), and which test-loop scope a
  suite should adopt (T019), are judgment calls, so both route to residue too.
  T020-T022 edit files under `.github/` and T023/T024 edit files under `tests/`
  — both outside write-scope — so the whole e2e-wiring block routes to residue.
---

### Maintains

The current set of unsuppressed T-series (test-quality) conformance findings
in the working tree, as reported by `suite.runner --series T`.

#### violations-tests

The fingerprint-set of all unsuppressed FAILING T-series results in the current
working tree, as reported by `suite.runner --series T`.

T-series rules are WARN-tier, so in **default** mode this facet is typically
empty (warnings do not fail the gate).  In **strict** mode the fingerprint-set
includes unsuppressed WARNING results, which is where T001 remediation runs.

This facet's fingerprint moves when any T-series finding is resolved (fixed or
suppressed with justification) or when new ones appear.  An unchanged
fingerprint-set across loop iterations is the oscillation signal.

Postcondition (deterministic validator — never render-attested):

**Default mode**: this facet is typically empty — all T-series rules are
WARN-tier and do not contribute to the FAILING count.  The gate exits 0
vacuously; no remediation runs.

**Strict mode**: `atlan-application-sdk-conformance detect --repo . --series T`
additionally reports `atlan/summary.warning` count 0 for T-series — every
T-series WARNING was cleared by a real fix or a justified suppression.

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

Input-driven: re-render this node when any `*.py` file under `tests/` within
`scope` changes.  In the Claude Code skill path the skill caller re-invokes on
demand.

### Execution

```prose
call detect-fix-recheck
  scope: scope
  series: "T"
  rule_ids: rule_ids
  mode: mode
  max_attempts: 5
```

### Fix Prescription

_Read by `remediate-finding` when `finding.area == "tests"`._

Consult the finding's `hint` and `message`, then look at the actual source
lines around `finding.line` in `finding.file` before proposing a fix.

**Judgment rules** (`classification = "judgment"`; route to residue).  Every
T-series rule is classified auto-fixable except T004, T008, T013, T014, T015,
T023, T025 and T026 (`autofixable = false`).  T004, T008, T013, T014, T015 and
T023 are suggest-only (migration): their fix needs a decision the lane cannot
verify, and each one's entry below says what a person checks before applying
it.  T025 and T026 are covered in their own entries below.  The write
scope still excludes `tests/` and `.github/`, so until the lane's write scope
is widened every T-series result is a **fully worked proposal** — the exact
decorator, marker, file move or config change, mirrored from the test layout
of the reference app named by `finding.canonical_reference` — routed to
residue for a human to apply, not an applied edit:

- **T001 UnmarkedIntegrationTest** — a test function or class under
  `tests/integration/` (or any path the runner identifies as an integration
  test location) carries none of the required pytest markers.  The required
  markers are listed in the finding message; typical values are `integration`,
  `s3_integration`, or other scope-specific markers defined in the project's
  `pyproject.toml` `[tool.pytest.ini_options] markers`.

  Fix: add the appropriate `@pytest.mark.<marker>` decorator to the test
  function or class.  Choose the marker by reading the test's body:
  - Tests that call external services, databases, or cloud APIs → `integration`
  - Tests that specifically exercise S3/object-store paths → `s3_integration`
  - When the test covers multiple integration scopes, apply all relevant markers.

  If the file is under `tests/integration/` but the test itself is a pure-unit
  test (no external I/O), propose moving it to `tests/unit/` rather than adding
  an integration marker — and note that in the edit description.

  If the correct marker for this test is genuinely ambiguous (e.g. a new
  integration type with no established marker), route to residue with a
  suggested marker name for the maintainer to enshrine in `pyproject.toml`.

  `classification` is always `"judgment"` — the specific marker choice requires
  reading the test's I/O intent.

- **T002 MissingSdrTestClass** — the app declares `self_deployed_runtime: true`
  in `atlan.yaml` but no test drives the SDR (agent-mode) path.  Two harnesses
  satisfy the rule; prefer the first:

  **Preferred — agent-mode e2e test.**  A `BaseE2ETest` subclass (usually via the
  generated `*GeneratedE2EBase`) with a class-level `mode = RunMode.AGENT`:

  ```python
  @pytest.mark.e2e
  class TestMyAppE2E(MyAppGeneratedE2EBase):
      mode = RunMode.AGENT
  ```

  This is what the migrated fleet (openapi/mysql/metabase) uses — env-guarded
  (`ATLAN_BASE_URL`/`ATLAN_API_KEY`) and `e2e`-label-gated, so it validates the
  live SDR path rather than running on every PR.

  **Alternative — legacy SDR integration harness.**  A `BaseSDRIntegrationTest`
  subclass, using `manifest_path` (not `agent_spec_template`, see T003):

  ```python
  class TestMyAppSDR(BaseSDRIntegrationTest):
      manifest_path = "app/generated/manifest.json"
      workflow_type = "extraction"
  ```

  Route to residue — the correct harness, `manifest_path`/`workflow_type`, and
  mustache/agent-spec wiring require reading the app's contract, generated
  bases, and manifests.

  `classification` is always `"judgment"`.

- **T003 DeprecatedSdrHarness** — a class under `tests/` subclasses
  `BaseSDRIntegrationTest`, which is deprecated and will be removed in v4.0.
  **Do not invent an SDR replacement harness, and do not port the suite
  wholesale into an e2e test.** SDR is a deployment mode, not a test tier:
  `RunMode.AGENT` vs `RunMode.DIRECT` is only *where* the connector runs, so
  most of what an SDR suite asserts is not SDR-specific. Split the scenarios by
  concern:

  - `api="auth"` / `api="preflight"` scenarios → call the handler directly
    (`handler.test_auth(...)`, `handler.preflight_check(...)`) in the app's own
    unit or integration tests, negative cases included. Not an e2e.
  - credential resolution → already covered in application-sdk's
    `tests/unit/credentials`; per-app, test against fake secret stores rather
    than a live stack.
  - `api="workflow"` scenarios, and anything asserting a full DAG → `tests/e2e/`
    via the generated `*GeneratedE2EBase`, choosing the run mode with the `mode`
    ClassVar.

  **Ordering matters:** an agent-mode e2e (same shape as the T002 example above:
  `mode = RunMode.AGENT`, `@pytest.mark.e2e`, guarded import) is what satisfies
  T002, because agent-mode credential routing and upload behaviour are the parts
  that genuinely differ by mode. ADD that test first and confirm T002 is
  satisfied, THEN re-home the remaining scenarios per the list above and delete
  the `BaseSDRIntegrationTest` subclass (`test_sdr.py`) — an app that removes the
  SDR test before adding the agent-mode e2e would fail T002.

  **Also remove the orphaned old SDR CI** in the same change — deleting the
  legacy suite otherwise leaves a permanently failing check.  Fleet
  remediation found two shapes:

  1. an `sdr:` job inside `.github/workflows/tests.yaml` that runs the
     deleted suite (usually via the SDK composite action, pushing a PR-tagged
     image) — delete the job AND drop `sdr` from the `tests-passed` job's
     `needs:` list and its verify step;
  2. a standalone `sdr-integration*.yaml` workflow plus its
     `.github/sdr-e2e/` config directory — delete both.

  The agent-mode full-DAG e2e workflow replaces the old SDR CI.  Suppress with
  `# conformance: ignore[T003] <reason>` on the class definition line for a
  legitimate exception (e.g. a shim intentionally keeping the legacy harness
  during migration).

  `classification` is always `"judgment"`.

- **T004 DevEntrypointRequiresAppModule** — the repo-root `main.py` calls
  `application_sdk.main.main()` directly (via a bare name, an aliased module
  import, or a bare dotted chain).  `main()` always resolves its `App` class
  from `ATLAN_APP_MODULE`/`--app`, but `main.py` is also what CI's
  `connector-integration-tests` action runs directly (`python main.py`) for
  local/dev-mode testing, and the bootstrapped `tests-reusable.yaml` path has
  no input that lets a caller inject `ATLAN_APP_MODULE` into that job — so
  this fails every PR with `MissingAppModuleError`.  Fix: delegate to a local
  dev entrypoint — conventionally `app/run_dev.py` — that constructs the
  app's `App` subclass directly and calls `run_dev_combined(MyApp, ...)`:

  ```python
  # main.py
  import asyncio
  from app.run_dev import main

  if __name__ == "__main__":
      asyncio.run(main())
  ```

  If `app/run_dev.py` doesn't exist yet, draft one following the reference
  pattern in `atlan-metabase-app`, `atlan-openapi-app`, or `atlan-mysql-app`:
  import the app's own `App` subclass and call
  `await run_dev_combined(MyApp, example_input={...})` (add `credentials={...}`
  to provision a local credential; `credential_stores=` is deprecated and ignored).
  Route to residue — identifying the app's `App` subclass (module path and
  constructor requirements) and a representative `example_input` requires
  reading the app's own code, not just the finding.

  Suppress with `# conformance: ignore[T004] <reason>` on the call's line
  only when the app genuinely has no local dev-mode boot path and relies on
  `ATLAN_APP_MODULE` being set out-of-band even for CI (e.g. some
  utility/CSA apps) — state that reason explicitly.

  **Suggest-only (migration; `autofixable = false`).** A person applies this.
  `main.py` may still be launched as the production CLI — a workflow or stress
  test running `python main.py` against external Dapr + Temporal — and an
  explicit `os.environ.setdefault("ATLAN_APP_MODULE", ...)` before the call
  already prevents `MissingAppModuleError`.  Mirror `atlan-mysql-app`'s
  `main.py` → `app.run_dev` only after re-pointing every caller that relied on
  `main.py` being the production CLI (for example to
  `python -m application_sdk.main`); otherwise suppress with that reason.

  `classification` is always `"judgment"`.

- **T005 AssertionFreeTest** — a collected test's body is non-empty but
  contains no recognised assertion. Read the test body and the function it
  calls to identify the intended outcome, then assert on a concrete outcome —
  e.g. a return value, a record count, a side effect on disk, or a raised
  exception. If successful completion without an exception is itself the
  substantive outcome and the call has no meaningful return value or separate
  observable state to assert (e.g. a TLS handshake), mark the call with
  `# should not raise` / `# must not raise`; T005 recognizes this as the
  assertion. Do not add `assert True` or any other constant-true placeholder to
  make the finding go away — that converts a T005 into a T007
  (`VacuousAssertion`), which is not a fix.

  A test that hands its outcome to a shared helper already asserts when the
  helper is a plain module-level function whose own body holds a real `assert`,
  defined in the same file or imported straight from the repo's `tests/` tree.
  Leave such a test alone.  An async helper has to be awaited: a bare call never
  runs its body, so add the `await`.  A helper with no `assert`, a fixture, a method, or a
  helper re-exported through another module is not followed: name it
  `assert_*`, or assert in the test.

  A direct same-name override of the SDK's `BaseE2ETest.test_full_dag_runs_end_to_end`
  is already assertion-bearing: the inherited full-DAG scenario grades the run's
  outcome. Keep that delegation rather than deleting it or adding a redundant
  assertion. This exception is deliberately limited to that SDK scenario, reached
  through a base imported from `application_sdk.testing.e2e` or the generated
  `app/generated/_e2e_base.py`; an app-local intermediate base, or an arbitrary
  call to a superclass test/helper, still needs an outcome assertion.

  When a meaningful return value or observable state change is available,
  assert on that outcome instead (and keep a no-raise marker only if successful
  completion is also part of the contract). Route to residue only when the
  intended outcome remains unclear after inspecting the test and callee, or
  requires an app-specific decision; explain that uncertainty.

  `classification` is always `"judgment"` — knowing what outcome a test
  *should* verify requires reading the code under test, not just the finding.

- **T006 EmptyTestBody** — a collected test's body is only a stub
  (`pass`/`...`/a docstring). Either implement the test by reading what it is
  named to cover and what the surrounding test class/module already
  exercises, or propose deleting it if it duplicates coverage elsewhere.
  Never fill a stub with a vacuous assertion just to satisfy the checker.

  `classification` is always `"judgment"`.

- **T007 VacuousAssertion** — every assertion in a collected test is a
  constant-true expression (`assert True`, `assert 1`) that can never fail.
  Read what the test body actually exercises (the setup code above the
  vacuous assert almost always reveals the intended check — e.g. a comment
  like "verify cleanup was performed" right above `assert True` is a strong
  signal of what to assert instead) and replace the constant with a real
  assertion on that outcome.

  `classification` is always `"judgment"`.

- **T008 UncollectableTestFile** — a file under `tests/` defines
  `test*`/`Test*` collectables but its filename doesn't match pytest's
  default collection glob (`test_*.py`/`*_test.py`), so it is silently never
  collected. Fix: rename the file to match the convention (e.g.
  `tests/unit/connector_tests.py` → `tests/unit/test_connector.py`). Check
  for import references to the old filename (rare, since test modules are
  not usually imported by name) before renaming.

  **Suggest-only (migration; `autofixable = false`).** A person applies this.
  Rename only real test modules.  A helper or mixin module whose `Test*`
  classes carry no `test_` methods is not a collectable: renaming it to
  `test_*.py` makes pytest import it twice and can stop the whole tier from
  collecting.  Keep the filename and, if needed, rename only the class.

  `classification` is always `"judgment"` — even when the new name is
  unambiguous, the fix renames a file under `tests/`, which is outside the
  remediator's write-scope (see `remediate-finding.prose.md`); route to
  residue with the suggested rename for a human to apply.

- **T009 UnconditionalModuleSkip** — a module-level
  `pytest.skip(..., allow_module_level=True)` is not guarded by an `if`/`try`,
  unconditionally disabling every test in the file. Read why the skip was
  added (check git history / a nearby comment) to decide the fix:
  - If the file should run again, remove the skip and re-verify the tests
    still pass — or, if they don't yet, route to residue with what's broken.
  - If the file needs a real precondition guard (the legitimate e2e
    pattern), wrap it: `if not os.environ.get('<VAR>'): pytest.skip(..., allow_module_level=True)`.
  - If the file is intentionally, permanently disabled pending removal,
    suppress with `# conformance: ignore[T009] <reason>` naming the tracked
    removal issue, rather than leaving an unexplained unconditional skip.

  `classification` is always `"judgment"` — the correct outcome depends on
  why the skip exists, which the finding alone doesn't say.

- **T010 MissingUnitTestSuite** — no collectable tests under `tests/unit/`.
  Draft an initial unit suite covering the app's helper functions and
  `@task`-decorated activities directly (call them as coroutines — the
  decorator only attaches metadata outside the workflow runtime), following
  the shape in the three reference apps' `tests/unit/` (`atlan-openapi-app`,
  `atlan-mysql-app`, `atlan-metabase-app`): typed `Input`/`Output` contracts,
  a `pytest.fixture` for the app instance, and real outcome assertions. This is not exemptable — do not propose a
  suppression or an `exempt_test_tiers` entry for T010.

  `classification` is always `"judgment"` — route to residue; a from-scratch
  unit suite requires reading the app's actual handler/mapper/client code,
  not just the finding.

- **T011 MissingIntegrationTestSuite** / **T012 MissingE2ETestSuite** — no
  collectable tests under `tests/integration/` or `tests/e2e/`. Two possible
  fixes, and the finding alone can't tell you which applies:
  1. The app genuinely needs this tier — draft a suite following the
     reference shape in `atlan-mysql-app`/`atlan-metabase-app`/
     `atlan-openapi-app` (integration: embedded Temporal + testcontainers or
     mocked infra; e2e: a thin class inheriting the SDK-generated
     `*GeneratedE2EBase`, env-guarded, `@pytest.mark.e2e`).
  2. The app is a genuine scaffold/minimal app with nothing to exercise at
     this tier yet — propose adding to `pyproject.toml`:

     ```toml
     [tool.conformance]
     exempt_test_tiers = ["integration"]  # or ["e2e"], or both
     ```

     State the reason in a comment above the table (e.g. "no external source
     configured yet — tracked in <ticket>").

  Route to residue either way — deciding between "draft the suite" and
  "exempt the tier" requires knowing whether the app has a real source/
  system-app integration to test, which only reading the app's code
  (handlers, clients, `atlan.yaml` entrypoints) can answer.

  `classification` is always `"judgment"`.

- **T013 TestFileOutsideTierDir** — a collectable test file lives under
  `tests/` but outside the four canonical tier directories. Read what the
  test actually exercises (external I/O → `tests/integration/`; no I/O →
  `tests/unit/`) and move it into the matching tier directory. If the file
  is genuinely non-tier test infrastructure that happens to match the
  collection glob (rare), suppress with
  `# conformance: ignore[T013] <reason>` instead of moving it.

  **Suggest-only (migration; `autofixable = false`).** A person applies this.
  A repo-declared tier such as `tests/parity` (contract / performance parity
  against a legacy host) needs a decision rather than a move.  When files do
  move, move their `conftest.py`, fixtures and options with them — never
  delete a `conftest.py` or a session fixture the moved tests need.

  `classification` is always `"judgment"` — even when the correct tier is
  unambiguous from the test's imports/fixtures (e.g. it uses a
  `testcontainers` fixture → integration), the fix moves a file under
  `tests/`, which is outside the remediator's write-scope (see
  `remediate-finding.prose.md`); route to residue with the suggested
  destination for a human to apply.

- **T014 CoverageGateDisabled** — `[tool.coverage]` is configured, but the
  *effective* coverage floor is absent or `0`. First read the current *unit*
  coverage (the unit job's `coverage.json` artifact, or `coverage report` after
  `pytest tests/unit`) and take the whole number `<N>` at or below it — never
  above, or the fix itself fails the gate it sets. Then set `<N>` on the input
  that gates the unit tier:

  - **`tests-reusable.yaml` caller** — set `unit-coverage-fail-under: "<N>"`
    in the `with:` block (the mysql reference uses `"90"`). This input is the unit tier's only gate: the unit
    job runs `coverage report --fail-under=<input>` (default `0`), so
    `[tool.coverage.report].fail_under` never applies there. Write a quoted
    whole number — `bootstrap --resync` reads it back and keeps it; a decimal
    is not read back and makes `--resync` refuse the file.
  - **Leave `--cov-fail-under=0` in `pytest-args` alone.** `pytest-args` only
    reaches the integration tier. Removing the flag applies the TOML
    `fail_under` to integration coverage — a different measurement that can
    fail integration runs — and still leaves the unit gate at `0`.
  - **Direct `connector-unit-tests` user** — set its `fail-under:` input to
    `<N>`.
  - **No CI coverage gate** — set `[tool.coverage.report].fail_under = <N>`.

  Keep a positive `fail_under` in `pyproject.toml` as the local-run fallback
  (mysql keeps `84`), and ratchet the floor up in follow-up PRs; do not jump
  straight to the 90-100% target.

  `classification` is `"judgment"` — selecting a safe floor requires the
  repo's actual current unit coverage, which isn't in the finding.
  **Suggest-only (migration; `autofixable = false`).** A person applies this.
  The unit coverage floor that gates CI lives under `.github/`, which a person
  sets: for a `tests-reusable.yaml` caller it is the
  `unit-coverage-fail-under` input; for a direct `connector-unit-tests` caller
  it is that job's `fail-under:` input (both described above).  `fail_under`
  in `pyproject.toml` alone does not gate the unit tier.


- **T015 CoverageOmitsProductCode** — `[tool.coverage.run].omit` excludes
  real product code under `app/`, or `source` is configured but excludes the
  `app/` tree entirely. Read each offending `omit` entry named in the
  finding's message: if it targets a real handler/client/mapper module,
  remove it from `omit` (or narrow `source` to include `app/`) so that
  module contributes to (and is held to) the coverage floor. Only keep an
  `app/`-rooted omission if it targets generated contract artifacts
  (`app/generated/**`) or test infra — anything else should come out.

  `classification` is `"judgment"` — confirming a given module is safe to
  keep omitted (vs. real product code that should count) requires reading
  what the module does, not just its path.
  **Suggest-only (migration; `autofixable = false`).** A person applies this.
  Remove an omit only after tests bring coverage at or above the floor — an
  omit removed without tests fails the unit tier.  Vendored third-party code
  (for example a `_vendored_*` module) may stay omitted, suppressed with a
  reason naming it.


- **T016 E2EDeploymentNameNotInherited** — an e2e CI docker-compose overlay
  under `.github/` (a YAML file with a top-level `services:` key that mentions
  `ATLAN_DEPLOYMENT_NAME`) assigns `ATLAN_DEPLOYMENT_NAME` in a service's
  `environment` to a literal that does not reference the inherited
  `${ATLAN_DEPLOYMENT_NAME...}` env var.  The SDK's `sdr-e2e` composite action
  derives a per-leg `ATLAN_DEPLOYMENT_NAME` (`e2e-full-ci-<run_id>[-<leg>]`) and
  exports it to `$GITHUB_ENV`; a hard-coded overlay value overrides that
  inherited env, so the worker container polls a different Temporal queue than
  the harness dispatches to — the extract activity stalls with "No Workers
  Running" until the run times out (observed on atlan-mysql-app; atlan-metabase-app
  had the same bug in map form).

  The fix is deterministic: wrap the existing hard-coded value as the fallback
  default so the value is inherited when set and preserved for local
  `docker compose` runs when not.  For the list form
  `- ATLAN_DEPLOYMENT_NAME=<value>`:

  ```yaml
  - ATLAN_DEPLOYMENT_NAME=${ATLAN_DEPLOYMENT_NAME:-<value>}
  ```

  For the mapping form `ATLAN_DEPLOYMENT_NAME: "<value>"`:

  ```yaml
  ATLAN_DEPLOYMENT_NAME: "${ATLAN_DEPLOYMENT_NAME:-<value>}"
  ```

  (A bare pass-through list entry `- ATLAN_DEPLOYMENT_NAME`, with no `=`, is
  also acceptable — it inherits the runner env directly.)

  **Route to residue** with the suggested edit — this function may not write
  under `.github/` (see the write-scope constraint in
  `remediate-finding.prose.md`; the remediator must never touch the CI gate it
  is judged against), so T016 is not auto-applied even though the transform is
  mechanical.

  **Pair with T017.** T016 fixes the *worker* queue; the *harness* must land on
  the same queue via its `agent_spec` (T017). If the connector's e2e test
  hard-codes `agent_spec` (see T017), applying this overlay fix *alone* makes
  the worker inherit the leg suffix while the harness stays pinned to the
  un-suffixed queue — breaking a previously-passing e2e (the atlan-metabase-app
  regression). When routing a T016 finding to residue, check for a T017 finding
  in the same repo and note that both must be applied together, never one alone.

  Suppress with `# conformance: ignore[T016] <reason>` on the assignment line
  only when the overlay is intentionally single-queue (never fans out across
  matrix legs) and the hard-coded name is deliberate — state that reason
  explicitly.

  `classification` is always `"judgment"` (edits a file outside write-scope;
  routed to residue for a human to apply).

- **T017 E2EAgentSpecPinsQueue** — an `agent_spec` override under `tests/`
  returns a hard-coded `AgentSpec(agent_name=...)` (a plain string or an
  f-string like `f"myconn-e2e-full-ci-{self.run_id}"`) that neither reads
  `ATLAN_DEPLOYMENT_NAME` nor calls `super().agent_spec()`. The harness builds
  its extract-node queue as `atlan-{agent_name}`; a hard-coded name pins it to
  `atlan-<app>-e2e-full-ci-<run_id>` (no matrix-leg suffix), so once the worker
  inherits the sdr-e2e per-leg `ATLAN_DEPLOYMENT_NAME` (T016) the two diverge
  and the run hangs with "No Workers Running".

  Fix (preferred): **delete the override.** `BaseE2ETest.agent_spec` derives
  `atlan-{app}-{deployment}` from the worker's env in CI and falls back to
  `{connector_short_name}-{connection_name_prefix}-{run_id}` locally, so no
  override is needed on either path — the harness picks up the per-leg suffix
  automatically and always matches the worker queue. Also drop the now-unused
  `AgentSpec` import if nothing else in the file uses it.

  If the override must stay (pinning a genuinely different agent identity), make
  it read the deployment env — defer to `super().agent_spec()` when
  `ATLAN_APPLICATION_NAME` + `ATLAN_DEPLOYMENT_NAME` are set, keeping the run-id
  name only as a local fallback (mirrors `SQLAppE2ETest.agent_spec`):

  ```python
  def agent_spec(self) -> AgentSpec:
      if os.environ.get("ATLAN_APPLICATION_NAME") and os.environ.get(
          "ATLAN_DEPLOYMENT_NAME"
      ):
          return super().agent_spec()
      return AgentSpec(agent_name=f"myconn-e2e-full-ci-{self.run_id}")
  ```

  **Route to residue** with the suggested edit — this edits a file under
  `tests/`, outside the remediator's write-scope (see
  `remediate-finding.prose.md`).

  **Pair with T016** (see above): the worker overlay and the harness agent_spec
  must be fixed together. A repo showing only a T017 finding (overlay already
  inherits, agent_spec still hard-coded) is actively broken and needs this fix;
  a repo showing both must have both applied in the same change.

  Suppress with `# conformance: ignore[T017] <reason>` on the `def agent_spec`
  line only when the hard-coded queue is deliberate (a single-leg suite that
  never fans out, whose overlay also hard-codes the same un-suffixed value) —
  state that reason explicitly.

  `classification` is always `"judgment"` (edits a file outside write-scope;
  routed to residue for a human to apply).

- **T018 IntegrationTierDeselectedByAddopts** — `[tool.pytest.ini_options].addopts`
  in `pyproject.toml` carries a `-m 'not <marker>'` selection expression, and one
  or more collectable tests under `tests/integration/` carry that deselected
  marker. The reusable Tests workflow (application-sdk#2852) runs the integration
  tier **by directory** (`pytest tests/integration/`, no `-m` re-selection), but
  `addopts` applies to every pytest run, so the deselect is still applied to the
  integration job and removes those tests from the only job meant to run them.
  When it deselects every collectable test the job collects nothing and pytest
  exits 5 (a hard CI failure); when it deselects only some, those run in no tier
  at all (the unit job never collects `tests/integration/`; the integration job
  deselects them), so they silently stop contributing signal. This is the inverse
  of T001: keep the `integration` marker present (T001), but do **not**
  `addopts`-deselect it — the directory is the tier boundary.

  The fix is to remove the `-m 'not …'` deselection from `addopts` and rely on
  the directory boundary plus the standard `integration` marker (T001), exactly
  as `atlan-mysql-app` / `atlan-metabase-app` do. Before:

  ```toml
  [tool.pytest.ini_options]
  markers = ["s3_integration: ...", "azure_integration: ..."]
  addopts = "-m 'not s3_integration and not azure_integration'"
  ```

  After:

  ```toml
  [tool.pytest.ini_options]
  markers = ["integration: requires external services; deselect locally with -m 'not integration'"]
  # no addopts -m deselection
  ```

  For tests that need an external service (an emulator, a live source), self-skip
  at runtime when it is unavailable — a module-scoped autouse fixture that probes
  the endpoint and calls `pytest.skip(...)` — so a bare local
  `pytest tests/integration/` stays green without the service while CI (which
  provisions it) runs the tests. Do not fall back to an `addopts` deselect for
  this: it hides the tests from the CI tier too.

  **Route to residue** with the suggested edit. Unlike T016/T017 the target file
  (`pyproject.toml`) is within write-scope, but deciding whether a given deselect
  is legitimate — versus one that silently drops a real integration tier — is a
  judgment call series-typical for the T-series, so T018 is not auto-applied.

  Suppress with `# conformance: ignore[T018] <reason>` on the `addopts` line only
  when the deselection is deliberate and the deselected tests are run by some
  other explicitly-configured CI job (rare — prefer the directory + runtime-skip
  pattern above); state that reason explicitly.

  `classification` is always `"judgment"` (whether an integration-tier deselect
  is legitimate requires reading the app's CI jobs and test intent; routed to
  residue for a human to confirm).

- **T019 AsyncioTestLoopScopeUnset** — `[tool.pytest.ini_options]` in
  `pyproject.toml` sets `asyncio_default_fixture_loop_scope` to a broadened scope
  (`session` / `package` / `module` / `class`) but does not set
  `asyncio_default_test_loop_scope`, which defaults to `function` — **and** a
  collectable test's body awaits `execute_app` / `execute_workflow` /
  `start_workflow` (the finding message names the offending tests). Async
  fixtures then share one long-lived event loop while each test runs on its own
  function-scoped loop. The named test drives a fixture-owned Temporal
  worker/client (bound to the fixture loop) from its own body: it awaits work the
  fixture's loop must service, but that loop is idle while the test's loop runs,
  so the await never completes and the test hangs until the suite timeout fires.
  The trap is silent — tests that only read a value a fixture already computed
  pass. Like T018, the rule is correlated, not config-only: a suite with the
  mismatched config but all execution inside fixtures is not flagged.

  The durable fix is a one-line config edit: set `asyncio_default_test_loop_scope`
  explicitly, usually to the same scope as the fixtures, so tests and fixtures
  share a loop. Before:

  ```toml
  [tool.pytest.ini_options]
  asyncio_mode = "auto"
  asyncio_default_fixture_loop_scope = "session"
  # asyncio_default_test_loop_scope unset -> defaults to 'function'
  ```

  After:

  ```toml
  [tool.pytest.ini_options]
  asyncio_mode = "auto"
  asyncio_default_fixture_loop_scope = "session"
  asyncio_default_test_loop_scope = "session"
  ```

  Restructuring the offending test so its async work runs inside a same-scope
  fixture (the test body only asserts on the result) also removes the hang and
  matches how most suites already drive workflow execution — but it leaves the
  config trap for the next author, so prefer the explicit test-scope setting.

  **Route to residue** with the suggested edit. The target file
  (`pyproject.toml`) is within write-scope, but choosing the right test-loop
  scope — and confirming the broadened fixture scope is itself intended — is a
  judgment call series-typical for the T-series, so T019 is not auto-applied.

  Suppress with `# conformance: ignore[T019] <reason>` on the
  `asyncio_default_fixture_loop_scope` line only when the mismatch is deliberate
  (e.g. every async fixture is loop-agnostic and no test drives fixture-owned
  work in-body); state that reason explicitly.

  `classification` is always `"judgment"` (the correct test-loop scope depends on
  how the suite's async fixtures and tests interact, which the finding alone
  doesn't say; routed to residue for a human to confirm).

- **T020 BespokeFullDagE2EWorkflow** — a workflow calls
  `atlanhq/application-sdk/.github/actions/sdr-e2e` directly instead of
  delegating to `tests-reusable.yaml`.

  The reusable owns everything the hand-rolled copy re-implements: the `e2e`
  label gate, the `discover-e2e-suites` matrix (one leg per
  `tests/e2e/test_*.py`), the per-leg `ATLAN_DEPLOYMENT_NAME` derivation that
  keeps worker and harness on one Temporal queue (T016/T017), the GHCR image
  build, the full-DAG `config-dir` / `secrets-script` / `components-dir` /
  `compose-overlay` set, the two-store posture, and the `Tests Gate` aggregator.
  A copy pins one hard-coded `test-path` (a second suite is silently never run),
  ships no matrix and therefore no queue isolation, skips the required gate, and
  misses every input the reusable later gains.

  Fix — the whole workflow collapses to:

  ```yaml
  jobs:
    tests:
      uses: atlanhq/application-sdk/.github/workflows/tests-reusable.yaml@main
      with:
        app-name: "<connector>"
        app-image-name: "atlan-<connector>-app"
        two-store: true
      secrets: inherit
  ```

  Two shapes, two different edits — read `finding.file` before proposing one:
  a standalone `sdr-full-dag.yaml` / `sdr-integration*.yaml` is **deleted**; an
  `sdr:` job that grew inside `tests.yaml` is **replaced in place** by the caller
  (do not delete `tests.yaml`). Keep the repo's real e2e assets either way — the
  `tests/e2e/` suites and the `.github/e2e/` config dir (`app.yaml`,
  `make-secrets-e2e-full.py`, `e2e-full-components/`,
  `e2e-full-docker-compose.yaml`) — the reusable points the action at exactly
  those paths. The trigger changes from a bespoke `sdr-full-dag` label to a
  `/e2e` PR comment (bootstrap's `test-commands.yaml`). `atlan-mysql-app/.github/workflows/tests.yaml` is the
  reference; `atlan-application-sdk-conformance bootstrap` regenerates it.

  **Route to residue** — the target is under `.github/` (outside write-scope),
  and converting a bespoke workflow means reconciling its inputs (native build
  steps, extra secrets, disk-reclaim steps) against what the reusable already
  does.

  Suppress with `# conformance: ignore[T020] <reason>` on the `uses:` line when
  the connector needs OS-level native build deps before `uv sync` (ODBC, SAP
  JCo, Kerberos headers) — the reusable's own header documents that exemption.
  Name the dependency in the justification.

  `classification` is always `"judgment"`.

- **T021 E2ESuiteUnreachableInCI** — the repo ships collectable `tests/e2e/`
  suites and nothing under `.github/workflows/` runs them. The finding message
  names which of the three shapes applies: no runner at all, a caller with
  `enable-e2e: false`, or a caller with an empty `app-image-name` (which disables
  the connector image build the e2e worker container starts from).

  Fix: add or repair the caller (see T020's snippet). `enable-e2e` defaults to
  true and should be left alone; `app-image-name` must be the repo's GHCR package
  name. Wiring it costs nothing per-commit — the e2e job still only runs on a
  `/e2e` PR comment or a `workflow_dispatch` with `run_e2e: true`.

  This most often appears *after* a T020 remediation: the bespoke workflow was
  deleted and the caller never wired, turning "wrong runner" into "no runner".
  When both fire on the same repo, fix them as one edit.

  **Route to residue** (target under `.github/`).

  Suppress with `# conformance: ignore[T021] <reason>` when the suites are
  deliberately local-only (e.g. a manual scale harness that must never run in
  CI); say so explicitly.

  `classification` is always `"judgment"`.

- **T022 E2ETwoStorePostureDisabled** — `atlan.yaml` declares
  `self_deployed_runtime: true`, the repo ships e2e suites, and the caller does
  not pass `two-store: true`.

  Under the default single-store posture the e2e worker's `objectstore` and
  `atlan-objectstore` bindings resolve to the same bucket, so a connector that
  writes transformed artifacts to the deployment store and never bridges them
  upstream still publishes assets. On a real tenant the two stores differ,
  publish reads an empty prefix, and the run reports success with zero
  created/updated/deleted assets — the P030 silent-zero class, masked by the very
  e2e meant to catch it.

  Fix: add `two-store: true` to the caller's `with:` block. It forwards to the
  sdr-e2e action's `enable-two-store`, forcing `objectstore` to the CI-local
  binding and setting `ENABLE_ATLAN_UPLOAD=true` on the worker. See ADR-0014
  (`docs/adr/0014-two-store-storage-architecture.md`) and `atlan-mysql-app#381`.

  Expect the first run under the new posture to fail if the bridge is missing —
  that failure is the point. Check for a P030 finding on the same repo and treat
  them together: P030 names the missing `App.upload()` bridge statically, T022
  is what makes the e2e able to prove it.

  **Route to residue** (target under `.github/`).

  Suppress with `# conformance: ignore[T022] <reason>` only for an app whose
  extract genuinely produces no artifacts to bridge.

  `classification` is always `"judgment"`.

- **T023 E2EHarnessScaffoldHandWritten** — a module under `tests/` declares
  scaffold the contract toolkit generates from `contract/app.pkl`. The finding
  message names which of the three shapes applies:

  1. identity attrs (`connector_short_name`, `argo_package_name`,
     `argo_template_name`, `app_service_url`, `connection_type`,
     `connection_category`) on an e2e harness subclass — generated into
     `app/generated/_e2e_base.py` as `<Name>GeneratedE2EBase`;
  2. a `CredentialBody` subclass — generated into `_e2e_credential.py` as
     `<Name>CredentialBody` / `<Name>AgentCredentialBody`;
  3. a `MustacheSubstitutions` / `SQLMustacheSubstitutions` subclass — generated
     into `_e2e_substitutions.py` as `<Name>MustacheSubstitutions`.

  The hand-written copy is owned by no generator. It is *not* reverted by the
  next `poe generate` — it simply stops agreeing with the contract the moment the
  contract moves, and the drift surfaces as a tenant-side AE failure inside a
  120-minute e2e run rather than as a diff.

  Fix: import the generated modules and keep only what the contract cannot know —
  the source under test, the asset floors, and the run mode.
  `atlan-mysql-app/tests/e2e/test_mysql_e2e.py` is the reference:

  ```python
  from application_sdk.testing.e2e import RunMode
  from app.generated._e2e_base import MysqlGeneratedE2EBase
  from app.generated._e2e_credential import MysqlAgentCredentialBody

  class TestMySQLE2E(MysqlGeneratedE2EBase):
      mode = RunMode.AGENT
      include_filter = r"^def\.e2e_main$"
      expected_min_asset_counts = {"Database": 1, "Table": 2}

      def database_spec(self) -> DatabaseSpec: ...
      def _credential_body(self) -> MysqlAgentCredentialBody: ...
  ```

  If the generated modules are absent, the repo will also be showing **K010**
  (missing `_e2e_base.py`) and possibly **K007** (toolkit version floor):
  regenerate with `pkl eval -m . contract/app.pkl` (or `uv run poe generate`) and
  commit the output first, then re-parent the test. Never hand-edit generated
  files — when the contract cannot express something the test needs, fix it at
  the pkl source and regenerate.

  **Route to residue** — the target is under `tests/` (outside write-scope), and
  re-parenting a test class requires confirming the generated base's values match
  what the test was asserting.

  Suppress with `# conformance: ignore[T023] <reason>` when a genuinely test-only
  model is meant (e.g. a negative-path credential body that must be malformed).

  **Suggest-only (migration; `autofixable = false`).** A person applies this.
  Re-parent onto the generated e2e classes only when the generated model
  carries every `{{...}}` token the manifest uses (for example
  `{{agent-json}}`, `{{extraction-method}}`) with the same defaults the
  hand-written model had (for example `preflight-check`).  Add a missing token
  in a small test-side subclass of the generated model rather than editing
  generated files.  Never change `contract/app.pkl`, `app/generated/**` or
  `atlan.yaml` published values (source category, UI inputs) to clear a test
  rule, and never import a generated module the app does not emit (a skipped
  e2e module is a silent loss).  Run one e2e leg before merging.

  `classification` is always `"judgment"`.

- **T024 E2ERunModeUnset** — a collectable e2e test class (`Test*`) transitively
  subclasses the SDK e2e harness and neither it nor any repo-visible ancestor
  sets a class-level `mode`, so it inherits `BaseE2ETest`'s `RunMode.DIRECT`.

  The reusable e2e job always starts a CI-side worker container on a per-leg
  Temporal queue and expects the AE extract activity to be routed to it — routing
  that only happens under `RunMode.AGENT`, where the harness rewrites the extract
  node's `task_queue` to `atlan-{agent_name}`. Left at the default, the harness
  dispatches extraction to the tenant's own production queue: the container under
  test never runs, and the run either hangs on a queue no CI worker polls or
  greens against code the PR never exercised.

  Fix: declare it explicitly on the test class.

  ```python
  from application_sdk.testing.e2e import RunMode

  class TestMyConnectorFullDAG(MyconnGeneratedE2EBase):
      mode = RunMode.AGENT
  ```

  `RunMode.AGENT` is the right answer for the normal CI-worker run and is also
  what T002 accepts as an SDR app's coverage. An explicit `mode = RunMode.DIRECT`
  is never flagged — a deliberate tier-5 run against a deployed tenant pod is
  legitimate; the rule asks only that the choice be written down. A shared in-repo
  base that sets `mode` for its subclasses satisfies the rule.

  **Route to residue** (target under `tests/`), and check for a T022 finding on
  the same repo: the SDK warns at runtime when `TWO_STORE` is on and the suite
  runs DIRECT, so the two interact.

  Suppress with `# conformance: ignore[T024] <reason>` on the `class` line when
  the mode is set dynamically (e.g. parametrised from an env var) rather than as
  a class attribute.

  `classification` is always `"judgment"`.

- **T025 EntrypointWithoutE2ECoverage** — the app is in **bundle mode**
  (`app/generated/` holds one `<name>/manifest.json` subdirectory per
  entrypoint) and at least one of those entrypoints is exercised by no
  collectable e2e test class.  The finding names the uncovered entrypoint;
  the others already have suites, so the shape to copy is in this repo.

  Fix: add one suite per uncovered entrypoint under `tests/e2e/`, subclassing
  that entrypoint's **generated** base — `app/generated/<name>/_e2e_base.py`
  exposes `<Name>GeneratedE2EBase`, which is why K010 insists the scaffolding
  exists.  No reference app is in bundle mode, so there is no cross-repo suite
  to mirror: copy the shape from this repo's already-covered entrypoints (or,
  if none is covered yet, the `<Ep>GeneratedE2EBase` subclass shown in the
  rule's full description).  The
  new class counts as covering its entrypoint by the same resolution the SDK
  harness uses — the generated base, a class-level `entrypoint`, or a
  `manifest_path` under `/generated/<ep>/` (`BaseE2ETest.entrypoint` /
  `manifest_path` and `_derive_entrypoint` in
  `application_sdk/testing/e2e/base.py`).  Set `mode` explicitly on the new
  class (T024) — `RunMode.AGENT` for the normal CI-worker run.

  Two things to establish before drafting, because both change the answer:
  whether the generated base for that entrypoint actually exists (if it does
  not, this is a **K010** finding first — say so and let the contract
  regenerate before writing a test against a base that is absent), and
  whether the entrypoint is genuinely meant to run end to end (a maintenance
  or teardown entrypoint may legitimately have no full-DAG suite, which is a
  suppression with that reason, not a fabricated test).

  **Route to residue.** The write scope excludes `tests/`, so the deliverable
  is a fully worked proposal — the file path, the base class to subclass, the
  `mode`, and the entrypoint it covers — never an applied edit.  Never draft a
  suite with no assertions or a stubbed body: that trades T025 for T005/T006
  and leaves the entrypoint just as unproven.

  `classification` is always `"judgment"`.

- **T026 E2EHarnessTenantPoolMismatch** — `atlan.yaml`'s top-level `type`
  (compared case-insensitively) disagrees with the base of a collectable e2e
  test class under `tests/e2e/`: a `system` app whose suite does not reach
  `SystemAppE2ETest`, or a `connector` whose suite does.  `utility` is never
  flagged; any other type, or no `atlan.yaml`, is not graded.

  Fix (`system`): make `SystemAppE2ETest` (from `application_sdk.testing.e2e`)
  the first base.  When the suite subclasses the generated
  `<Name>GeneratedE2EBase`, the base itself is stale — the toolkit emits a
  `SystemAppE2ETest` parent for a `type = "system"` contract — so the fix is
  regeneration (`pkl eval -m . contract/app.pkl`), never a hand edit of
  `app/generated/`.  Then the repo must be added to the selected repositories
  of the `E2E_SYSTEM_TENANT_MATRIX_JSON` secret; until it is, CI cannot place
  the suite on the system-app pool and the harness refuses to run it.  That
  step is a human onboarding decision, so say so in the residue.

  Fix (`connector`): base the suite on the generated `<Name>GeneratedE2EBase`
  (or `BaseE2ETest` / `SQLAppE2ETest`).  If the app genuinely is a system app,
  the declared `type` in `contract/app.pkl` is what is wrong — propose that
  change instead, and never suppress to keep a connector on the system pool.

  **Route to residue.** The write scope excludes `tests/`, and the `system`
  fix needs secret onboarding no edit can do.

  `classification` is always `"judgment"`.

**Suppress outcome (strict mode only, WARNING-tier findings)**:

When `mode == "strict"` and `finding.disposition == "warning"`, the model may
propose a suppression instead of a fix if the location is a false positive
(e.g. a conftest helper that looks like a test but is not one; or, for
T011/T012, an app with a deliberate `exempt_test_tiers` entry not yet added):

```
# conformance: ignore[TNNN] <concise justification, 8–40 words>
```

using the specific rule id from `finding.rule_id` (e.g. `T001`, `T009`,
`T014`).

The justification must describe *why* the marker is inappropriate here, not
merely that the rule is being suppressed.  Route every suppression to residue
for human audit regardless.
