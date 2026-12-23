# Investigating preflight conformance findings

This guide is the investigation contract for agents and reviewers. Start at the reported rule, inspect the exact source revision and SDK version, and trace the handler selected by the affected entrypoint. Use synthetic inputs, errors, identifiers and credentials in reproduction artifacts. Connector names describe implementation patterns; they do not establish that every revision of that connector is defective.

## Evidence and scope

A static finding identifies a supported source pattern. Confirm its reachability and final effect before changing behavior. Absence of findings does not prove conformance: imports, dynamic dispatch, factories and complex control flow can exceed analysis coverage. F019 identifies some unresolved paths, not every possible blind spot.

Separate **violation found** from **not evaluated/unresolved** in reports. Conformance never executes tests: F016 checks that the required scenarios are *defined* (registered, collectable, not skipped, asserting the contract), and whether they *pass* is the test gate's measure. The two are reported by different gates and are not combined. Record the command, revision, SDK version, scenario, expected outcome and observed evidence. See [scenario registration](preflight-testing.md).

F001, F003, F006 and F007 block (SARIF `error`); the other preflight rules warn. F016 warns while the fleet registers its scenarios and is promoted to block once it has. F017 and F018 were retired in 0.39.0 and deleted in 0.40.0. The generated [catalog page](rules/preflight.md) is the source of truth for tiers. Under `--exit-zero` an exit code of zero can still include violations and undefined scenarios. A guide is not permission to change gate policy or suppress an unresolved result.

## Shared preflight contract

Use SDK `PreflightInput`, `PreflightOutput`, `PreflightCheck` and typed failure details. Failed checks need stable codes, meaningful messages and audience-appropriate suggested actions. Resolve requirements per entrypoint: a failed mandatory check blocks; a supported advisory failure may retain a typed failed row while returning `READY`. `PARTIAL` is deprecated. Declare which probes are mandatory in behavioral scenarios rather than guessing from names or exception classes.

Retryability alone does not justify returning `READY` after a failed probe. Demonstrate that extraction tolerates or recovers from the condition. Test recovery separately from persistent exhaustion. A Monte Carlo connection failure after retries, for example, needs different evidence from a transient that extraction successfully recovers from. Preserve external cancellation and distinguish failure to start a gate from failure after it starts.

## F001

**Contract:** the SDK owns the reserved `preflight` activity name. A collision can prevent worker startup.

**Investigate:** resolve the task decorator and effective registered name, including wrappers. A similarly named ordinary helper is not a collision. **Fix:** rename the app task or move its applicable probes into the SDK handler after checking callers. **Verify:** construct worker activity registrations and assert unique names. Dynamic registration needs execution evidence.

## F002

**Contract:** avoid competing app-owned and SDK-owned preflight paths; their checks and verdicts can diverge.

**Investigate:** trace callers and compare responsibilities. A task whose name mentions preflight might perform separate work; naming alone does not prove redundancy. **Fix:** consolidate genuine duplicates into the handler, preserving every required probe and workflow behavior. **Verify:** exercise each entrypoint and confirm each required probe runs once. Do not delete a task solely from its name.

## F003

**Contract:** every check that can fail must return typed error details. A free-text message loses actionable failure metadata.

**Investigate:** follow variable verdicts, keyword dictionaries, public SDK re-exports and wrapper factories to the returned failed check. S3 public imports and BigQuery/Fivetran conditional verdicts illustrate why literal-only matching is insufficient. **Fix:** attach the appropriate typed error on failure, preserving successful branches. **Verify:** force each failure branch and assert its code, category, audience, message and action. Static uncertainty requires a scenario, not an assumption that the check always passes.

## F004

**Contract:** metadata consumed by the gate must survive serialization of the selected extraction input.

**Investigate:** identify the entrypoint contract, inherited fields, dump behavior and any supported extras. A field on a different entrypoint is insufficient proof. **Fix:** declare the intended field on the correct contract or remove an obsolete read. **Verify:** compare handler inputs from HTTP and reconstructed workflow inputs using synthetic values. Dynamic keys and unresolved contracts limit static proof.

## F005

**Contract:** returned typed results must carry the failure; a warning log cannot substitute for gate evidence. The SDK emits one outcome row per run and levels it from the verdict, so a handler WARNING about the same failure duplicates the row.

**Investigate:** determine whether the warning describes failure, progress or recovery, and whether the SDK emits the final outcome. **Fix:** return typed failure evidence and remove redundant failure logging; preserve useful progress at the appropriate level. A best-effort cleanup helper called from `preflight_check` (close a client, release a session) has no `PreflightCheck` to return: WARNING is forbidden, DEBUG/INFO do not clear E004 even through a redaction helper, and the jointly valid log is sanitized `logger.error` or `logger.critical`; typed failure remains preferred when the caller can carry it. **Verify:** capture blocked and advisory outcomes and inspect their severity and fields. A warning call by itself does not prove the workflow lost its failure.

## F006

**Contract:** supported handlers declare SDK input/output types and return valid SDK output instances.

**Investigate:** resolve aliases, inherited methods and per-entrypoint callbacks. Identically named local classes are not SDK contracts. **Fix:** replace legacy dictionaries or booleans with typed outputs while preserving caller expectations. **Verify:** call the real handler for success and failure, validate serialization and the declared return type. Annotations alone do not validate runtime values.

## F007

**Contract:** errors reaching failed checks carry nonblank messages and useful suggested actions.

**Investigate:** trace the final error through subclass defaults, factories, replacement and conversion. Athena reconstructs some intermediate classifier errors with guidance; Cognos raised-only errors are distinct from returned failed-check errors. Do not count either intermediate shape as proof of missing final guidance. **Fix:** add guidance at the final shared error definition or construction that owns the action. Write it for the error's `audience` (ADR 0013), which the finding message names: customer-facing text the customer can act on for `USER` (mysql's "Grant SELECT on the databases you want to crawl to the connection's MySQL user, then run the workflow again."); an engineer-facing remediation for the connector owners for `APP_OWNER`; an operator hint for platform on-call for `PLATFORM` (openapi's `TenantObjectStoreUnavailableError`: "Configure the Dapr objectstore binding on this deployment, or supply an external object-store credential."). Heracles and Automation Engine notifications forward the action without filtering by audience, so keep internal file paths and exception text out of it. Check every place the error is raised — a shared classifier often also serves extraction and test-auth, not only the gate. **Verify:** execute all consumers of a shared factory and inspect returned details. Nonblank text is mechanically testable; usefulness requires review against the actual failure and audience.

## F008

**Contract:** expected source failures should produce intentional typed verdicts rather than accidentally escape the handler.

**Investigate:** trace matching exception handlers and distinguish expected failures, programming defects and external cancellation. Check the installed SDK's mode semantics: PR3685 describes the target origin-based behavior, not a release floor. **Fix:** convert expected failures to checks with the correct mandatory/advisory classification. Replace deprecated `PARTIAL` with an explicit readiness decision. **Verify:** test recoverable and persistent failures in supported modes and confirm subsequent extraction behavior.

## F009

**Contract:** aggregation respects mandatory/advisory checks, short-circuit dependencies and typed aggregate failure evidence.

**Investigate:** compare every branch against declared requirements. Mode-style `all(c.passed)` aggregation can incorrectly block advisory failures; Hive-style asymmetric branches need semantic tests. **Fix:** aggregate against explicit requirements and retain the decisive failure. **Verify:** healthy, mandatory, advisory, mixed-resource and short-circuit scenarios. Computed status expressions and source policy may exceed static analysis.

## F010

**Contract:** gate execution receives the intended entrypoint and routable credential/input shape before workflow-body normalization.

**Investigate:** trace construction, snapshot reconstruction, credential resolution and routing. **Fix:** normalize at the supported boundary shared by gate and extraction. **Verify:** exercise crawler/miner or other applicable entrypoints with their distinct synthetic credential shapes. Static presence of a field does not prove credentials resolve successfully.

## F011

**Contract:** probes remain awaitable and bounded across connection, authentication, query and fetch phases.

**Investigate:** inspect the underlying driver, not just an async wrapper. Confirm whether a flagged call actually blocks. Every thread offload is an executor wait here: `asyncio.to_thread`, `run_in_executor`, and the SDK's `run_in_thread` without a `offload_timeout`, which moves the work to the SDK pool but waits as long as the call runs. On a preflight path use the module-level `application_sdk.execution.heartbeat.run_in_thread`: preflight runs on `Handler`, which has no `run_in_thread`, and `App.run_in_thread` / `task_context.run_in_thread` raise `AppContextError` outside a `@task`. **Fix:** use supported async operations, or offload with two bounds. First, give the call a driver-level connect, socket or statement timeout: only that returns the thread. Second, give the caller a deadline sized from the remaining preflight budget: `await run_in_thread(fn, arg, offload_timeout=remaining)`. On expiry it fires the call's cancel handle (so a driver cancel registered on `current_cancel_handle()` runs), counts the call stranded on `offload.stranded_threads`, and raises `TimeoutError`; a driver's own `timeout=` keyword still reaches `fn`. Only the module-level function takes `offload_timeout`: the `App` and task-context wrappers pass every keyword to `fn`. On an SDK without `offload_timeout`, keep or add the enclosing `asyncio.wait_for(..., timeout=...)` or `async with asyncio.timeout(...)` instead; F011 accepts both forms. **Verify:** hang each phase, confirm event-loop progress and bounded completion. A deadline frees the caller, not the thread: neither `offload_timeout` nor cancelling a thread await establishes termination of the thread, so confirm the driver timeout returns it.

## F012

**Contract:** attempts, retries and cleanup fit inside the remaining gate budget.

**Investigate:** trace elapsed time, timeout units, floors, added margins and nested deadlines. Equal outer/inner boundaries can race. **Fix:** allocate smaller inner deadlines and leave cleanup time; stop retrying when no useful budget remains. **Verify:** short budgets, retry exhaustion and boundary timing with a controlled clock where possible. A syntactically suspicious timeout needs unit and driver-semantics confirmation.

## F013

**Contract:** owned connections, tasks and threads are released on success, failure and cancellation without blocking the event loop.

**Investigate:** establish resource ownership and whether close methods are synchronous, asynchronous or already offloaded. **Fix:** use supported cleanup with bounded lifetime; preserve cancellation propagation. **Verify:** cancel during each acquisition/use phase and observe no surviving owned work or resources. A returned coroutine or elapsed-time assertion alone cannot prove cleanup.

## F014

**Contract:** output fields and logs exclude raw secrets and unsafe exception representations. On the gate, the SDK's preflight runner redacts and caps the free text on the handler's rows and their typed errors, and masks the value of every secret-named credential it resolved: one of four characters or more wherever it appears, a shorter one only where it stands as a token of its own. `/check` and SDR test-connection do not run through the runner yet, so keep raw exception text off the row there. The handler's own logs are always the handler's to keep clean.

**Investigate:** follow values to serialized checks, aggregate errors and traceback locals without exposing real credentials. **Fix:** use safe messages and SDK sanitization at the relevant boundary; retain stable diagnostic codes. **Verify:** inject unique synthetic secrets into exceptions and inspect every output and log sink. Static matching cannot certify arbitrary sanitizers or every external logging sink. Traceback warnings consider credential reads in the associated try operations or log expression, excluding unrelated locals and nested definitions. They indicate potential exposure when diagnostic rendering is enabled, not proof that a configured sink emits secrets.

## F015

**Contract:** apps must migrate off the gate helpers SDK PR #3685 renamed before those aliases are removed. Their notices name v3.40.0, which has already shipped; removal is deferred until the apps still on them migrate, and no release is scheduled for it.

The five renamed symbols the SDK still serves (`resolve_gate_budget_seconds`, `resolve_gate_attempts`, `_is_gate_broken`, `_GATE_BROKEN_CATEGORIES`, `CLASSIFICATION_VERDICT`) still **work**, as deprecated aliases that emit a `DeprecationWarning` naming their replacement, until the deferred removal lands. Four more (`CLASSIFICATION_GATE_BROKEN`, `CLASSIFICATION_SOURCE_UNVERIFIABLE`, `GATE_RETRY`, and the `preflight_gate` alias of `UNVERIFIABLE_CHECK_NAME`) are already gone: an import of one fails with `ImportError`, so follow the same replacements below. The `ATLAN_PREFLIGHT_GATE_MODE` override is not checked here; it is inert, and a worker that still sees it warns at startup.

**Investigate:** a symbol import is working code that breaks when the deferred removal lands. **Fix:** follow the replacement named in its own deprecation notice (`gate_budget_seconds` / `gate_attempts` return `(value, complaint)`; `classify_gate_failure` replaces the private predicate; `PreflightClassification` members replace the `CLASSIFICATION_*` strings; `gate_retry_policy(GATE_ATTEMPTS_DEFAULT)` replaces `GATE_RETRY`; `application_sdk.handler.contracts.UNVERIFIABLE_CHECK_NAME` is the constant's home). **Verify:** the migrated code passes with `-W error::DeprecationWarning`. This is a WARN advisory, not proof of current incompatibility: until the removal lands, the remaining aliases resolve and the code runs.

## F016

**Contract:** an app that defines its own `preflight_check` defines every scenario in the required matrix, once for each distinct input contract its `@entrypoint` methods take, as a pytest-collected test under `tests/unit/` — the tier the test gate's unit job always runs — that drives the real handler.

**Who owns which scenario:**

| Owner | Scenarios | Proved by |
| --- | --- | --- |
| App | healthy, mandatory_failure, advisory_failure, recoverable_transient, persistent_failure, mixed_resources, extraction_fallback, credential_entrypoint_shapes, no_probe, typed_safe_output | the app's own F016 tests, driving its real handler |
| SDK | hung_probe, cancellation_cleanup, budget_retry | the SDK's own suite, once, through `run_preflight_scenarios` (faults `hung_probe`, `cancellation`, `budget_overrun`) |

The SDK-owned scenarios inject a probe in place of the app's handler, so what they prove is the runner's behaviour, the same for every app. F016 stops asking for them when the app's `uv.lock` resolves atlan-application-sdk 3.65.0 or later, the first release whose own tests prove them. Below that release, or with no `uv.lock` F016 can read, they stay required, so a conformance release never drops a scenario the app's SDK does not yet cover. A registration an app keeps for one is left ungraded: it neither counts nor raises a finding, and an existing suppression on it stays harmless. The source of truth is `conformance.preflight_scenarios.SDK_OWNED_SCENARIOS`.

**How many times a scenario is owed:** a scenario drives the handler with one input contract, so it proves the same thing for every entrypoint that takes that contract. F016 resolves each entrypoint's first parameter to the class that declares it — through imports, module-level rebindings, string annotations and `Optional`/`Annotated`, as the contract ledger reads it — and groups the entrypoints that share one. A registration for any entrypoint in a group covers the whole group; a missing scenario is reported once, under the group's first entrypoint by name, with the contract and the other entrypoints listed. An entrypoint whose contract does not resolve (no annotation, a name F016 cannot follow) owes the full matrix on its own, so an unread contract never lowers what an app owes. Two classes that share a bare name in different modules are two contracts.

**Investigate:** read the finding: it names the scenario and the entrypoint, or the input contract and its entrypoints, that is missing, or the test whose registration does not count and why — it does not run (skip, a true `skipif`/`xfail` condition, no runnable parametrized case), its run state cannot be read (a non-literal condition or `pytestmark` element), it is declared unsupported, its case runs a different entrypoint than its marker claims, it does not call `assert_preflight_result` from `conformance.preflight_testing` (or `assert_probe_lifetime` for hung_probe, cancellation_cleanup and budget_retry) as a statement of the test body or of a top-level loop over a non-empty literal, it names a scenario or entrypoint outside the matrix, or its marker or a decorator is outside the shapes F016 reads (see [Defining a scenario](preflight-testing.md#defining-a-scenario)). Verify fixtures invoke production handlers, replace source I/O only at controlled boundaries and declare mandatory probes. **Fix:** for entrypoints that share an input contract, register each scenario once, for any one of them — the `entrypoint_matrix` per-entrypoint shape still counts, it is just more than F016 asks; for entrypoints that differ, add each one's matrix. Add meaningful scenarios for healthy, mandatory/advisory failure, recovery/exhaustion, mixed resources, input shapes, no probes and safe typed output; for a missing hung_probe, cancellation_cleanup or budget_retry, upgrading the SDK to 3.65.0 or later is the fix, or add the scenario if the app must stay on an older SDK. Spell the marker's `rule`, `scenario` and `entrypoint` as literals, directly or through a module-level helper whose body is a single `return` (the `entrypoint_matrix` shape in atlan-metabase-app). **Verify:** `detect --series F` reports no F016, and the test job runs the scenarios; introduce a representative defect and show the scenario fails in the test job. A marker or hand-built expected output is not proof of handler behavior — defining the scenario is conformance, and the test gate is what proves it passes.

## F019

**Contract:** unresolved dispatch, imports or contracts remain visible as analysis gaps.

**Investigate:** locate the actual handler and follow registries, dynamic imports or factories. Snowflake-style dispatch requires checking every registered probe. **Fix:** use a supported resolvable pattern where appropriate, or — for a value-level gap, see below — define the F016 scenarios its message names. **Verify:** demonstrate that a known defect on that path is detected. Do not relabel unresolved as compliant or change runtime semantics merely to satisfy static discovery.

### Which F019 findings scenarios clear, and which they do not

F019 covers two different gaps, and only one of them is cleared by defining the scenarios. Read the message: it says which one you have.

A **value-level** gap means the handler was found and analysed, but one expression's value could not be resolved — a computed aggregation passed to `checks=` or a row inside one the analysis cannot read, an expanded `**kwargs` failure constructor, a computed `suggested_action`, an unresolved error expression on a failed or passed row, an untyped `except` clause, a dynamic `passed`. Each of those names one property that `assert_preflight_result` asserts, and only the scenarios whose result has the rows that property is about exercise it. So each gap clears on its own: `detect --series F` drops it once those scenarios are defined for every input contract — registered, unskipped, and calling that assertion — whatever else the matrix still lacks. The message names them, and the SARIF result lists them in `atlan/clearedByScenarios`. A gap that still stands ends its message with `Still undefined: …`, naming only the ones the app has yet to define for every input contract, also listed in `atlan/undefinedScenarios`, so there is no need to cross-check the F016 findings:

| Gap | Property | Scenarios that clear it |
|---|---|---|
| expanded failure constructor, computed `suggested_action`, unresolved or untyped error on a failed row | failed checks carry a typed `FailureDetails` with a nonblank message and suggested action | mandatory_failure, advisory_failure, persistent_failure |
| unresolved error on a passed row | passed checks carry no failure evidence | healthy |
| dynamic `passed` without a typed error | both of the above, since the value decides which applies | healthy, mandatory_failure, advisory_failure, persistent_failure |
| computed aggregation, unreadable row in `checks=` | the verdict agrees with the mandatory/advisory roles, the short-circuit order and the retry/fallback semantics | healthy, mandatory_failure, advisory_failure, mixed_resources, recoverable_transient, persistent_failure, extraction_fallback |

None of them needs an SDK-owned scenario (hung_probe, cancellation_cleanup, budget_retry), so a value-level gap clears the same way whatever SDK the app locks. A scenario defined for one input contract but not another is still undefined, and a suppressed F016 finding does not define its scenario. Conformance does not run those tests; the test gate does, and it is the test gate that proves the assertions hold.

A **structural** gap means the analysis never got to the code: a file that would not parse, a `preflight_check` that does not resolve to a supported async SDK handler, a callback bound dynamically, an input contract class that is not in the registry (so metadata parity was never evaluated). No number of defined scenarios closes these, because a test does not tell the analysis what it failed to read. Their messages do not ask for scenarios; they ask for a statically resolvable shape. Fix the shape.

Zero F019 warnings is reachable for a handler whose only gaps are value-level, but *not* for one whose dispatch or contracts the analysis cannot resolve at all — that is a permanent marker until the shape changes.

Both halves of the `checks=` gate are about resolvability, not syntax. A bare
variable — `PreflightOutput(status=NOT_READY, checks=checks)`, the shape the
short-circuit pattern produces — is reported because the analysis cannot read
the roles, the order or the verdicts out of it. Rewrapping it in a list display,
`checks=[*checks]`, is a semantically identical copy and reports the same thing:
the unpacked element is named on the finding. Building each row inline, or in a
helper whose returns resolve, is what makes the list readable; defining the
F016 matrix is what clears it when the rows genuinely cannot be fixed literals.

Re-typing a caught SDK error onto a failed row — `except AppError as exc: ... error=exc.to_failure_details()` — resolves rather than reporting: the clause proves the value is an `AppError`, so the details are typed. Their message and suggested action belong to whichever raise site built the error, and F007 grades them there, not on the row. A clause naming no typed error — `except Exception`, a bare `except:`, a driver class — stays unresolved and says so; narrow it to the `AppError` subclasses the probe raises, or construct a typed error on that path.


## PARTIAL verdicts — reported by B001, not by an F rule

`PreflightStatus.PARTIAL` is deprecated in the SDK, removed in the first minor release after the reference apps stop returning it, anchored at v3.40.0. The gate treats it exactly like READY, so a PARTIAL verdict can conceal a blocking source failure behind a degraded label, and the gate emits a `DeprecationWarning` when a handler returns it.

There is no preflight rule for it. Reading a deprecated SDK enum member is what **B001** `DeprecatedSdkSymbolUsage` reports, fleet-wide, from the deprecated-symbol manifest — carrying the SDK's own migration guidance on the finding. An F-series rule would put a second WARN on the same line, so the preflight series deliberately has none.

**Investigate:** determine whether each failed probe prevents extraction or whether extraction supports proceeding. Inspect the same source operation and recovery path used by extraction.

**Fix:** return NOT_READY for blocking failures and READY when extraction can proceed. Keep failed check evidence typed and actionable; never relabel a failed probe as passed to satisfy the rule.

**Verify:** exercise both outcomes with real-handler scenarios. F016 accepts a PARTIAL result only when every failed check is advisory and the scenario expects PARTIAL; a failed mandatory probe must give NOT_READY.

Known gap: B001 matches the enum member (`PreflightStatus.PARTIAL`), so a raw-string spelling — `PreflightOutput(status="partial")` — is not reported. `status` is typed `PreflightStatus`, so that spelling is already off-contract; it is an accepted gap rather than a rule of its own.

## F020

**Contract:** a `# conformance: ignore[...]` directive that cites P032, P033, P034, P035, P047, F017 or F018 suppresses nothing. The P-ids moved to F001 to F005 when the preflight rules got their own series; F017 and F018 were retired with no replacement. The parser matches ids as plain strings.

**Investigate:** for a moved id, find the finding the directive was written for and confirm it still fires under the new id on the same line. A directive whose finding is gone is dead weight, not a carve-out. **Fix:** replace a moved id with the one named in the message and keep the justification; delete the directive if the finding no longer fires or its rule was retired. **Verify:** rerun `--series F`. F020 disappears, and the renamed rule is suppressed with its justification counted in `atlan/summary.suppressing`.

## F021

**Contract:** in an app that declares `preflight_gate_mode = "hard"`, every failed check, and every aggregate `error=` on a verdict that is not READY, is typed in a category the hard gate can block on. A hard gate blocks only on the SDK's blocking policy (`application_sdk.preflight.policy.BLOCKING`: AUTH, PERMISSION, INVALID_INPUT, PRECONDITION, NOT_FOUND, plus SOURCE_UNAVAILABLE and RATE_LIMITED on its final attempt). A failure typed in any other category (TIMEOUT is the usual one) lets the run proceed with a `would_block` row, so the hard posture never blocks on that check. INTERNAL is exempt: the classify-else-`InternalError` fallback proceeds by design, because an unclassified failure is the app's bug, not the customer's.

**Investigate:** ask whether the failure is deterministic and something the customer can act on. A probe that times out against a source that answers slowly is not. A probe that times out because the host is firewalled usually is, and it belongs in SOURCE_UNAVAILABLE. Also check whether the same verdict always carries a blocking failure beside this one. Attribution ranks deterministic blocking failures first, so the run then blocks anyway. **Fix:** type the check with a blocking leaf (`AuthError`, `AppPermissionDeniedError`, `InvalidInputError`, `PreconditionError`, `NotFoundError`; `SourceUnavailableError` or `RateLimitedError` for a fault the retry may clear). If proceeding is intended, suppress the line with a justification saying the gate warns and proceeds. At runtime the gate also logs a warning once per app and entrypoint when a hard gate proceeds on a NOT_READY verdict because of its category. **Verify:** run an F016 scenario for the failure on a hard gate and confirm it blocks, or confirm the suppression's justification names the intended proceed. Rerun `--series F` and F021 disappears.
