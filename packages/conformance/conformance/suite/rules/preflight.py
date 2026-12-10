"""Preflight-gate rule definitions (F-series, BLDX-1545 and CONNECT-812).

The SDK injects a mandatory ``{app_name}:preflight`` activity as the first step
of every extraction workflow; it runs the app's ``Handler.preflight_check`` and
blocks the run on a ``NOT_READY`` verdict (application-sdk PRs #2361, #2626).
These rules make the gate pattern statically enforceable across the fleet:
they surface a boot-time collision at review time (F001), the app-owned duplicate
that drifts from the gate (F002), untyped failure results that lose their wire
metadata (F003), the silent metadata/contract drift that no runtime signal
can catch (F004), and preflight failures logged below the customer's default
ERROR filter (F005, FND-901).

F006-F020 add the CONNECT-812 contract, lifetime and behavioral rules.

There is deliberately no preflight rule for a ``PARTIAL`` verdict: it is a
read of the deprecated ``PreflightStatus.PARTIAL`` member, which B001 already
reports fleet-wide from the deprecated-symbol manifest, so a preflight-specific
rule would put a second WARN on the same line.

The detector lives in ``suite.checks.preflight`` and runs on the F leg of the
fleet CI matrix. F001-F005 were published as P032-P035 and P047 and moved here
in PR #3710 before any fleet suppression referenced them; the vacated P-ids are
retired and never reused. From here on the rule-id stability policy in
``prescriptions.py`` applies to F-ids unchanged.
"""

from __future__ import annotations

from conformance.suite.schema.catalog import (
    RemediationKind,
    RemediationReference,
    RuleDefinition,
)
from conformance.suite.schema.disposition import (
    EnforcementTier,
    RuleScope,
)

_EXISTING_RULES: tuple[RuleDefinition, ...] = (
    RuleDefinition(
        id="F001",
        canonical_reference=(
            "atlan-mysql-app app/handler.py — the preflight logic is the Handler's own "
            "`preflight_check` method. No @task in the three reference apps registers the "
            "activity name 'preflight'; that name belongs to the SDK gate, and registering it "
            "shadows the gate itself."
        ),
        scope=RuleScope.APP,
        name="ReservedPreflightActivityName",
        tier=EnforcementTier.BLOCK,
        category="preflight-gate",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.15.0",
        rationale=(
            "The SDK injects a mandatory pre-extraction gate as the activity "
            "'{app_name}:preflight'. An app @task that also registers the 'preflight' "
            "activity name collides with it: the worker raises "
            "WorkerActivityNameCollisionError at boot and never starts. Catching the "
            "collision statically surfaces it in the PR instead of on the first deploy. "
            "Customer impact: the worker never comes up, so every workflow the customer "
            "runs on that app is down from the moment the release deploys into their "
            "tenant — a full-app outage caused by a name collision no test exercises "
            "and no build gate sees."
        ),
        short_description=(
            "An app @task registers the 'preflight' activity name reserved by the SDK gate"
        ),
        full_description=(
            "The SDK reserves the activity name ``{app_name}:preflight`` for the "
            "injected preflight gate and registers it unconditionally on the worker. "
            "An app ``@task`` whose effective activity name is ``preflight`` (an explicit "
            '``@task(name="preflight")`` or a bare ``@task`` on a method named '
            "``preflight``) collides with the reserved name; worker boot fails with "
            "``WorkerActivityNameCollisionError``.\n"
            "\n"
            "Remediation: rename the task, or fold its logic into the app's "
            "``Handler.preflight_check`` (which the gate already calls). A non-literal "
            "``@task(name=<expr>)`` is not statically resolvable and is not flagged."
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.SKILL,
            target="adopt-preflight-gate",
        ),
    ),
    RuleDefinition(
        id="F002",
        canonical_reference=(
            "atlan-metabase-app app/handler.py — `preflight_check` is the single "
            "implementation and app/connector.py declares no preflight-named @task beside it. "
            "Two implementations drift, and only one of them is the one the gate actually "
            "runs."
        ),
        scope=RuleScope.APP,
        name="DuplicateInWorkflowPreflight",
        tier=EnforcementTier.WARN,
        category="preflight-gate",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.15.0",
        rationale=(
            "An app that defines Handler.preflight_check AND its own preflight-named "
            "@task has two preflight implementations that inevitably drift. The gate "
            "runs preflight_check, so the app-owned activity is redundant — the exact "
            "anti-pattern the SDK-native gate eliminates."
        ),
        short_description=(
            "App defines Handler.preflight_check and a separate preflight-named @task that will drift"
        ),
        full_description=(
            "When an app declares a ``Handler.preflight_check`` and also registers its "
            "own preflight-named ``@task`` (any ``@task`` whose effective name contains "
            "``preflight`` as a token but is not the reserved gate name — that exact "
            "case is F001), the two preflight paths diverge over time. The SDK gate "
            "invokes ``Handler.preflight_check``; the app-owned activity is dead weight "
            "that silently rots.\n"
            "\n"
            "Remediation: delete the app-owned preflight activity and keep the single "
            "``Handler.preflight_check`` implementation the gate calls."
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.SKILL,
            target="adopt-preflight-gate",
        ),
    ),
    RuleDefinition(
        id="F003",
        canonical_reference=(
            "atlan-mysql-app app/handler.py — the failed auth probe in "
            '`_run_preflight_probes` is `PreflightCheck(name="auth", passed=False, '
            "error=PreflightAuthError(cause=e).to_failure_details())`, where "
            "PreflightAuthError (app/failures.py) is an AuthError subclass that declares "
            "message and suggested_action as class defaults. A `passed=False` with no typed "
            "error gives the customer a red row and no reason for it."
        ),
        scope=RuleScope.APP,
        name="UntypedPreflightCheckFailure",
        tier=EnforcementTier.BLOCK,
        category="preflight-gate",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.15.0",
        rationale=(
            "A failed PreflightCheck constructed without a typed error= falls back to "
            "the generic PREFLIGHT_CHECK_FAILED code, so the Automation Engine and the "
            "UI lose the category/code/audience/suggested_action the typed form carries "
            "on the wire. Customer impact: failed workflows lose actionable typed failure details."
        ),
        short_description=(
            "PreflightCheck(passed=False) constructed without a typed error= — untyped failure"
        ),
        full_description=(
            "A ``PreflightCheck`` with proven or default ``passed=False`` and no typed "
            "``error=`` (absent, or the literal ``None``) is an untyped failure: the "
            "gate falls back to the generic ``PREFLIGHT_CHECK_FAILED`` code and only the "
            "deprecated free-text ``message`` reaches the caller. The typed form "
            "``error=AuthError(message=..., suggested_action=..., cause=exc)"
            ".to_failure_details()`` carries category / code / audience / retryable / "
            "suggested_action to the Automation Engine and the UI.\n"
            "\n"
            "Supported SDK public imports, literal values, local boolean bindings, "
            "and the default false value are recognized. An unresolved dynamic "
            "``passed`` without an error produces F019 instead of a proven violation. "
            "A locally-defined non-SDK class named ``PreflightCheck`` is not flagged."
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.SKILL,
            target="adopt-preflight-gate",
        ),
    ),
    RuleDefinition(
        id="F004",
        canonical_reference=(
            "atlan-openapi-app app/handler.py — `preflight_check` reads no `input.metadata` "
            "key at all: its configuration comes from `input.connection_config` "
            '(`cfg.get("import_type")`, `cfg.get("spec_url")`), so there is no metadata '
            "read for the gate path to drop. A metadata key the entrypoint's Input contract "
            "does not carry is one the orchestrator has no way to send, so the check silently "
            "evaluates an absent value."
        ),
        scope=RuleScope.APP,
        name="PreflightMetadataContractParity",
        tier=EnforcementTier.WARN,
        category="preflight-gate",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.15.0",
        rationale=(
            "On the gate path metadata is rebuilt from the extraction input's "
            "model_dump, so a metadata key that is not a field on any entrypoint Input "
            "contract is silently absent — a defensive input.metadata.get(key, default) "
            "read then passes vacuously with the wrong config. No runtime signal can "
            "catch this class of silent drift; the static check is the only guard."
        ),
        short_description=(
            "A preflight_check metadata key is not declared on any entrypoint Input contract"
        ),
        full_description=(
            "The preflight gate does not forward the live UI form: it rebuilds "
            "``PreflightInput.metadata`` from the extraction input's ``model_dump()`` "
            "(``_config_from_snapshot``), so only fields declared on an entrypoint "
            "``Input`` contract survive. A key read inside ``preflight_check`` via "
            '``input.metadata.get("key", ...)`` or ``input.metadata["key"]`` that is '
            "absent from the selected convention-based entrypoint input contract is "
            "silently missing on the gate path, so a defensive ``.get(key, default)`` "
            "read passes vacuously with the wrong configuration (e.g. database scoping "
            "silently dropped).\n"
            "\n"
            "When dispatch cannot be narrowed, the existing union fallback applies; "
            "F019 reports unresolved contract definitions. "
            "Remediation: declare the key as a field on the extraction input contract "
            "(matching the UI form), or stop reading it in ``preflight_check``. Keys are "
            "compared to contract field names with underscore/hyphen normalization; field "
            "aliases are not treated as allowed because ``model_dump`` emits field names, "
            "not aliases. The rule does not fire when no entrypoint Input contract is "
            "resolvable or when a contract (or an in-repo ancestor) opts into extra keys "
            "via either ``model_config`` form: "
            '``ConfigDict(extra="allow")`` or ``{"extra": "allow"}``.'
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.SKILL,
            target="adopt-preflight-gate",
        ),
    ),
    RuleDefinition(
        id="F005",
        canonical_reference=(
            "atlan-mysql-app app/handler.py — the failed auth probe inside `preflight_check` "
            "logs at DEBUG and puts the customer-facing outcome in the PreflightCheck's typed "
            "error instead. The comment there states why: the SDK levels the verdict row "
            "itself, so a handler-authored WARNING duplicates the row."
        ),
        scope=RuleScope.APP,
        name="PreflightFailureLoggedAsWarning",
        tier=EnforcementTier.WARN,
        category="preflight-gate",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.24.0",
        rationale=(
            "The SDK emits one 'Preflight gate outcome' row per run and levels it "
            "from the verdict: ERROR when the run is blocked or the source is "
            "unverifiable, WARNING when a run proceeds with a failed check (FND-901). "
            "A handler WARNING about the same failure duplicates that row. The "
            "rule matches every WARNING in the handler's reach, so a recovery or "
            "progress line is flagged too: move it to INFO or DEBUG."
        ),
        short_description=(
            "logger.warning() inside preflight_check — duplicates the SDK's outcome row"
        ),
        full_description=(
            "A ``logger.warning(...)`` call inside a ``Handler.preflight_check`` "
            "override that reports a failure duplicates the row the SDK already "
            "emits. The rule does not read the message, so a WARNING about "
            "progress or recovery is flagged as well. The SDK owns "
            "preflight outcome logging: it emits one ``Preflight gate outcome`` row "
            "per run, levelled from the verdict (ERROR when the run is blocked or the "
            "source is unverifiable, WARNING when a run proceeds with a failed check) "
            "and stamped with ``failure.audience`` from the typed error.\n"
            "\n"
            "Remediation: express the failure through the typed check result — "
            "``PreflightCheck(passed=False, error=<AppError>.to_failure_details())`` — "
            "and delete the warning; use INFO/DEBUG for non-failure progress. "
            "``warning`` and the deprecated ``warn`` alias are both matched, on any "
            "receiver named like a logger (``logger``, ``log``, ``self._log``, "
            "``logging``). Supported class handlers, module callbacks, and directly "
            "resolvable helpers are scanned; dynamic dispatch requires behavioral evidence."
        ),
        rule_interactions=(
            "Meets E004 on a broad catch inside the gate's reach. A best-effort "
            "cleanup helper called from preflight_check (close a client, release a "
            "session) that catches Exception cannot log at WARNING (this rule), and "
            "DEBUG does not clear E004 even through a redaction helper. Use "
            "logger.error (or logger.critical) with the exception routed through a redaction helper "
            "(safe_traceback, sanitize_cause_repr), or return the failure as typed "
            "data. A probe arm that already returns a typed PreflightCheck clears "
            "E004 with no log at all (FND-2628). Found in FND-2569."
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.SKILL,
            target="adopt-preflight-gate",
        ),
    ),
)


_CONTRACT_RULES = (
    RuleDefinition(
        id="F006",
        canonical_reference=(
            "atlan-metabase-app app/handler.py — `async def preflight_check(self, input: "
            "PreflightInput) -> PreflightOutput`, both types imported from "
            "application_sdk.handler.contracts. The gate and the setup UI both read the "
            "result through those types, so a legacy dict return drifts from both at once."
        ),
        name="PreflightHandlerContract",
        scope=RuleScope.APP,
        tier=EnforcementTier.BLOCK,
        category="preflight-gate",
        orthogonal_gate="tests",
        since="0.27.0",
        short_description="Declare SDK PreflightInput and PreflightOutput on every supported handler.",
        full_description="Declare SDK PreflightInput and PreflightOutput on every supported handler.",
        rationale="Customer impact: Missing types and legacy output dictionaries hide contract drift from both UI and workflow consumers.",
        remediation_reference=RemediationReference(
            kind=RemediationKind.SKILL,
            target="adopt-preflight-gate",
        ),
    ),
    RuleDefinition(
        id="F007",
        canonical_reference=(
            "atlan-openapi-app app/handler.py — every failed row is built from a typed error "
            "that sets both message and suggested_action, e.g. "
            "`SpecUrlRequiredError(message=..., suggested_action='Set spec_url to the OpenAPI "
            "spec's HTTPS URL ...').to_failure_details()`, so the blocked customer reads a "
            "next step, not only a reason."
        ),
        name="PreflightFailureAction",
        scope=RuleScope.APP,
        tier=EnforcementTier.BLOCK,
        category="preflight-gate",
        orthogonal_gate="tests",
        since="0.27.0",
        short_description="Provide nonblank failure messages and audience-appropriate suggested actions.",
        full_description=(
            "Every error that reaches a failed preflight check carries a nonblank "
            "``message`` and ``suggested_action``.  The SDK's generic leaves (for "
            "example ``RateLimitedError``, ``SourceUnavailableError``, "
            "``DependencyUnavailableError``, ``InternalError``) ship no default "
            "action, so the app supplies it — as a class default on its own "
            "subclass or at the construction site.\n"
            "\n"
            "Write the action for the error's ``audience`` (ADR 0013): customer-facing "
            "text the customer can act on for ``USER``; an engineer-facing remediation "
            "for the connector owners for ``APP_OWNER``; an operator hint for platform "
            "on-call for ``PLATFORM``.  The finding message names the resolved class "
            "and its audience.  Some surfaces forward the action without filtering by "
            "audience, so keep internal file paths and exception text out of it."
        ),
        rationale="Customer impact: A typed error with no action still leaves a blocked workflow without a usable next step.",
        remediation_reference=RemediationReference(
            kind=RemediationKind.SKILL,
            target="adopt-preflight-gate",
        ),
    ),
    RuleDefinition(
        id="F008",
        canonical_reference=(
            "atlan-mysql-app app/handler.py — the auth probe returns a NOT_READY verdict "
            "carrying the typed error for a definitive source state, and raises only the "
            "retryable SOURCE_UNAVAILABLE leaf `transient_failure` classifies for a server "
            "blip (`raise transient from e`). Its tests/unit/test_preflight_conformance.py "
            "`recoverable_transient` scenario asserts the raise, and a clean READY from a "
            "later run against the recovered source."
        ),
        name="PreflightExpectedFailureRaised",
        scope=RuleScope.APP,
        tier=EnforcementTier.WARN,
        category="preflight-gate",
        orthogonal_gate="tests",
        since="0.27.0",
        short_description=(
            "Return verdicts for source states; raise only retryable, non-deprecated transients."
        ),
        full_description=(
            "An expected failure of the source — bad credentials, a missing grant, an "
            "absent object — is a verdict: return it as a failed PreflightCheck carrying "
            "the typed error. The one thing a handler may raise is a transient — the "
            "source could not be asked this time — as a retryable leaf whose category is "
            "SOURCE_UNAVAILABLE (it did not answer), RATE_LIMITED (it answered 429) or "
            "TIMEOUT (the probe overran). The gate records that raise as an unverifiable "
            "source (a NOT_READY output, row classified source_unverifiable). A hard gate "
            "retries SOURCE_UNAVAILABLE and RATE_LIMITED and blocks only if they persist "
            "to its final attempt, each under its own reason; it never blocks on TIMEOUT. "
            "Returning a SOURCE_UNAVAILABLE, RATE_LIMITED or TIMEOUT transient instead, as "
            "the only failed evidence of a NOT_READY verdict, is flagged too: the source said nothing, so there is no verdict to "
            "return, and the outcome row would record one. A transient on an advisory "
            "check is not a verdict either way: it stays a failed row on a READY output. "
            "Compute that is cold, warming or queued is not a transient to raise: report it "
            "from Handler.warmup. Never raise DEPENDENCY_UNAVAILABLE, "
            "RESOURCE_EXHAUSTED or CANCELLED leaves to make the gate fail open: the gate "
            "deprecated that idiom. A raise whose category or retryability the checker "
            "cannot read from the error class (or a literal ``retryable=``) stays flagged."
        ),
        rationale=(
            "The gate classifies by who raised: anything the handler raises is its "
            "statement about the source. A retryable SOURCE_UNAVAILABLE, RATE_LIMITED or "
            "TIMEOUT leaf is reported as an unverifiable source: TIMEOUT never blocks, and "
            "a hard gate retries the other two and blocks only if they persist to its "
            "final attempt. Any other raised failure loses the check "
            "row a returned verdict carries, and a raised fail-open category is a "
            "deprecated request the gate no longer honours as plumbing."
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.SKILL,
            target="adopt-preflight-gate",
        ),
    ),
    RuleDefinition(
        id="F009",
        canonical_reference=(
            "atlan-mysql-app app/handler.py — `_run_preflight_probes` writes each verdict "
            "next to the rows that justify it: NOT_READY carries the failed mandatory `auth` "
            "row (`checks=[auth_check]`), and READY carries the passed `auth` row plus the "
            "advisory connectivity row, which may fail without flipping the status. Status "
            "and rows are spelled together, so they cannot contradict each other."
        ),
        name="PreflightVerdictAggregation",
        scope=RuleScope.APP,
        tier=EnforcementTier.WARN,
        category="preflight-gate",
        orthogonal_gate="tests",
        since="0.27.0",
        short_description="Keep READY, PARTIAL and NOT_READY consistent with check outcomes.",
        full_description="Keep READY, PARTIAL and NOT_READY consistent with check outcomes.",
        rationale="Advisory failures must not become mandatory blocks and a successful status must not hide failed checks.",
        remediation_reference=RemediationReference(
            kind=RemediationKind.SKILL,
            target="adopt-preflight-gate",
        ),
    ),
    RuleDefinition(
        id="F010",
        canonical_reference=(
            "atlan-metabase-app app/connector.py — the `extract_metadata` @entrypoint "
            "constructs no PreflightInput of its own and leaves preflight to the SDK gate, so "
            "on the workflow path the gate's input (the selected entrypoint plus resolved "
            "credentials) is the only PreflightInput the handler receives. None of the three "
            "reference apps builds a PreflightInput "
            "inside an @entrypoint."
        ),
        name="PreflightGateInputParity",
        scope=RuleScope.APP,
        tier=EnforcementTier.WARN,
        category="preflight-gate",
        orthogonal_gate="tests",
        since="0.27.0",
        short_description="Preserve the selected entrypoint and supply routable credentials before the gate.",
        full_description="Preserve the selected entrypoint and supply routable credentials before the gate.",
        rationale="The injected gate runs before workflow-body normalization, so a UI check can succeed while the gate sees different inputs.",
        remediation_reference=RemediationReference(
            kind=RemediationKind.SKILL,
            target="adopt-preflight-gate",
        ),
    ),
    RuleDefinition(
        id="F011",
        canonical_reference=(
            "atlan-openapi-app app/handler.py — the probe is awaited through "
            "`OpenAPIApiClient(timeout=...)`, an async client constructed with a deadline "
            "sized from `input.timeout_seconds`; no synchronous driver call runs on the event "
            "loop and no executor wait is left without a deadline."
        ),
        name="PreflightBlockingProbe",
        scope=RuleScope.APP,
        tier=EnforcementTier.WARN,
        category="preflight-gate",
        orthogonal_gate="tests",
        since="0.27.0",
        short_description="Keep source probes awaitable and bounded across every connection phase.",
        full_description="Keep source probes awaitable and bounded across every connection phase.",
        rationale="Blocking I/O or unbounded executor waits can outlive the gate and stall worker activities.",
        rule_interactions=(
            "Applied together with P031. P031 moves asyncio.to_thread / "
            "run_in_executor(None, ...) onto the SDK's run_in_thread; on a preflight "
            "path that is the module-level "
            "application_sdk.execution.heartbeat.run_in_thread, because Handler has "
            "no run_in_thread and App.run_in_thread raises outside a @task. On a "
            "preflight path, give the moved call its deadline in the same edit: "
            "run_in_thread(fn, arg, offload_timeout=...) sized from the remaining "
            "preflight budget, which F011 recognises. Only the module-level "
            "function takes offload_timeout; the App and task-context wrappers pass "
            "every keyword to fn. On an SDK without offload_timeout, wrap the await "
            "in asyncio.wait_for(..., timeout=...) or async with "
            "asyncio.timeout(...) instead. Either deadline frees the caller, not "
            "the thread, so fn still needs a driver-level connect, socket or "
            "statement timeout. Swapping without a deadline leaves F011 firing on "
            "the new line."
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.SKILL,
            target="adopt-preflight-gate",
        ),
    ),
    RuleDefinition(
        id="F012",
        canonical_reference=(
            "atlan-mysql-app app/handler.py — `preflight_check` bounds the probes with "
            "`asyncio.wait_for(self._run_preflight_probes(input, deadline), "
            "timeout=deadline)`, where `deadline = _probe_deadline(input.timeout_seconds)` is "
            "80% of the budget the gate hands in (no deadline when the gate supplies none). "
            "No floor or margin is added on top of "
            "`input.timeout_seconds`, so the probe gives up before the gate cancels it; that "
            "timeout argument is the site F012 grades."
        ),
        name="PreflightBudgetOverride",
        scope=RuleScope.APP,
        tier=EnforcementTier.WARN,
        category="preflight-gate",
        orthogonal_gate="tests",
        since="0.27.0",
        short_description="Keep probe and retry deadlines inside the remaining gate budget.",
        full_description="Keep probe and retry deadlines inside the remaining gate budget.",
        rationale="Floors, extra margins and equal nested timeout boundaries turn healthy probes into timeout races.",
        remediation_reference=RemediationReference(
            kind=RemediationKind.SKILL,
            target="adopt-preflight-gate",
        ),
    ),
    RuleDefinition(
        id="F013",
        canonical_reference=(
            "atlan-mysql-app app/handler.py — `_run_preflight_probes` (which "
            "`preflight_check` runs under `asyncio.wait_for`) closes its SQLClient in a "
            "`finally: await client.close()`, so cleanup is awaited and runs on every exit "
            "path, including the typed-failure early return."
        ),
        name="PreflightCancellationCleanup",
        scope=RuleScope.APP,
        tier=EnforcementTier.WARN,
        category="preflight-gate",
        orthogonal_gate="tests",
        since="0.27.0",
        short_description="Release owned preflight resources without blocking the event loop.",
        full_description="Release owned preflight resources without blocking the event loop.",
        rationale="Cancellation of an await does not terminate a driver thread or release its resources.",
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="docs/preflight-guide.md",
        ),
    ),
    RuleDefinition(
        id="F014",
        canonical_reference=(
            "atlan-openapi-app app/handler.py — failed rows carry `exc.to_failure_details()`, "
            "never `str(exc)` or a traceback, so the redacted and capped `cause_repr` is all "
            "that leaves the handler; tests/unit/test_handler.py pins that a presigned URL's "
            "signature does not reach the check row."
        ),
        name="PreflightFailureExposure",
        scope=RuleScope.APP,
        tier=EnforcementTier.WARN,
        category="preflight-gate",
        orthogonal_gate="tests",
        since="0.27.0",
        short_description="Keep raw exception and credential values out of preflight outputs and logs.",
        full_description="Keep raw exception and credential values out of preflight outputs and logs.",
        rationale="Typed wire fields and traceback locals are independent channels through which secrets can escape.",
        remediation_reference=RemediationReference(
            kind=RemediationKind.SKILL,
            target="adopt-preflight-gate",
        ),
    ),
    RuleDefinition(
        id="F015",
        canonical_reference=(
            "application_sdk/execution/_temporal/preflight_gate.py — the deprecated-alias "
            "block at the end of it. The five symbols PR #3685 renamed that the SDK still "
            "serves resolve as aliases that warn. Their notices name v3.40.0, which has "
            "already shipped: removal is deferred until the apps still on them migrate, and "
            "no release is scheduled for it. An import of one is working code that will "
            "break when that removal lands, not a current incompatibility. Correct looks "
            "like the replacement each deprecation notice names."
        ),
        name="PreflightRemovedGateContract",
        scope=RuleScope.APP,
        tier=EnforcementTier.WARN,
        category="preflight-gate",
        orthogonal_gate="tests",
        since="0.27.0",
        short_description="Migrate off the renamed gate-classification helpers.",
        full_description="Migrate off the renamed gate-classification helpers.",
        rationale="SDK PR #3685 renamed the old gate contract. The five affected symbols the SDK still serves are deprecated aliases. Their notices name v3.40.0, which has already shipped; removal is deferred until the apps still on them migrate, with no release scheduled. A hit is working code that will break when that removal lands, not proof of current incompatibility — WARN, not BLOCK.",
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="docs/preflight-guide.md",
        ),
    ),
    RuleDefinition(
        id="F016",
        canonical_reference=(
            "atlan-openapi-app tests/unit/test_preflight_conformance.py — each app-owned "
            "scenario (healthy, mandatory_failure, recoverable_transient and the rest) "
            "is a test that drives the real "
            "`OpenAPIConnectorHandler.preflight_check` and is registered with "
            '`@pytest.mark.preflight_conformance(rule="F016", scenario=...)`. The marker, '
            "not the file's presence, is what counts as a defined scenario. "
            "atlan-metabase-app registers the same matrix once per `@entrypoint` "
            "through a module-level `entrypoint_matrix(scenario)` parametrize helper; "
            "entrypoints that share one input contract need it only once between them. "
            "The SDK-owned hung_probe, cancellation_cleanup and budget_retry inject a "
            "probe in place of the handler; an app owes them only below SDK 3.65.0."
        ),
        name="PreflightBehaviorContract",
        scope=RuleScope.APP,
        tier=EnforcementTier.WARN,
        category="preflight-gate",
        orthogonal_gate="tests",
        since="0.27.0",
        short_description="Define every required preflight scenario for each distinct entrypoint input contract.",
        full_description=(
            "Every scenario in the F016 matrix must be defined, once for each "
            "distinct input contract the app's ``@entrypoint`` methods take, as a "
            "pytest-collected test under "
            "``tests/unit/`` (the tier the test gate always runs) marked "
            '``preflight_conformance(rule="F016", scenario=..., entrypoint=...)`` '
            "that calls ``assert_preflight_result`` from "
            "``conformance.preflight_testing`` (and ``assert_probe_lifetime`` for "
            "hung_probe, cancellation_cleanup and budget_retry) as a statement of "
            "the test body or of a top-level loop over a non-empty literal. The "
            "reader accepts the shapes the reference apps use and reports anything "
            "else rather than modelling it. A registration on a test that does not "
            "run (skip, a true skipif or xfail condition, no runnable parametrized "
            "case), a declared-unsupported one, a case whose entrypoint argument "
            "differs from its marker, and one outside the accepted shapes do not "
            "define the scenario. A scenario drives the handler with one input "
            "contract, so entrypoints whose first parameter resolves to the same "
            "declaration (through imports, rebindings and string annotations, as "
            "the contract ledger reads it) share the matrix: a registration for any "
            "of them covers all, and a missing scenario is reported once, under the "
            "first by name. An entrypoint whose contract does not resolve owes the "
            "matrix on its own; an app with no ``@entrypoint`` owes it once, for "
            "``default``. hung_probe, cancellation_cleanup and budget_retry "
            "test the SDK's preflight runner rather than the app, and the SDK proves "
            "them once in its own suite through its scenario harness: an app whose "
            "``uv.lock`` resolves atlan-application-sdk 3.65.0 or later is not asked "
            "for them, and a registration it keeps for one is left ungraded. Below "
            "that release, or with no lock F016 can read, they stay required. This "
            "rule checks the matrix is defined; whether the tests "
            "pass is the test gate's measure, and conformance never executes them. "
            "WARN while the fleet registers its scenarios; promoted to BLOCK once "
            "it has."
        ),
        rationale="Customer impact: Static shape checks cannot prove verdict semantics, probe coverage, recovery, or resource lifetime, so each scenario must exist as a test the test gate runs. A missing scenario is a behaviour nothing verifies.",
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="docs/preflight-guide.md",
        ),
    ),
    RuleDefinition(
        id="F019",
        canonical_reference=(
            "atlan-mysql-app app/handler.py — every PreflightOutput in "
            "`_run_preflight_probes` spells its checks list inline, from PreflightCheck "
            "constructions or a same-class helper (`_check_connectivity`), never an "
            "accumulator, so static analysis resolves every row and its mandatory/advisory "
            "role. The comment above the NOT_READY return cites F019 as the reason."
        ),
        name="PreflightAnalysisCoverage",
        scope=RuleScope.APP,
        tier=EnforcementTier.WARN,
        category="preflight-gate",
        orthogonal_gate="tests",
        since="0.27.0",
        short_description="Report unresolved preflight dispatch and contracts instead of a clean result.",
        full_description=(
            "Report unresolved preflight dispatch and contracts instead of a clean "
            "result. Two kinds of gap are reported, and only one of them is "
            "clearable by executing tests. A *value-level* gap — a computed "
            "aggregation or an unresolvable row inside one, an expanded failure "
            "constructor, an unresolved error expression, a dynamic ``passed`` — "
            "names one property ``assert_preflight_result`` asserts, and each "
            "clears on its own: it is dropped once the F016 scenarios that exercise "
            "that property are defined for every input contract, which its message "
            "names, whatever else the matrix still lacks. A failed row's typed "
            "details need mandatory_failure, advisory_failure and "
            "persistent_failure; a passed row's empty error needs healthy; a "
            "dynamic ``passed`` needs all four; the verdict of a computed "
            "aggregation or an unreadable row also needs mixed_resources, "
            "recoverable_transient and extraction_fallback. The test gate proves "
            "those assertions hold. A "
            "*structural* gap — an unparsed "
            "file, a preflight_check the analysis never resolved, a dynamically "
            "bound callback, an input contract class that is not in the registry — "
            "stands regardless of how many scenarios are defined, because a test "
            "does not tell the analysis what it failed to read; clear those by making "
            "the code statically resolvable."
        ),
        rationale="An undiscovered handler or unresolved contract must not be mistaken for conforming code.",
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="docs/preflight-guide.md",
        ),
    ),
    RuleDefinition(
        id="F020",
        canonical_reference=(
            "atlan-metabase-app app/qualified_names.py — its inline conformance "
            "directives name a live rule id (P028) and carry a written "
            "justification. A directive that cited P034 now cites F003 the same way, "
            "justification kept; the id is the only part that changes."
        ),
        name="RetiredPreflightSuppression",
        scope=RuleScope.APP,
        tier=EnforcementTier.WARN,
        category="preflight-gate",
        orthogonal_gate="tests",
        since="0.32.0",
        short_description="A conformance suppression cites a retired preflight id (P032-P035, P047, F017, F018).",
        full_description=(
            "The preflight rules moved from the P-series to the F-series: P032-P035 "
            "became F001-F004 and P047 became F005. F017 and F018 were retired "
            "with no replacement. The suppression parser matches "
            "ids as plain strings, so a ``# conformance: ignore[...]`` directive that "
            "still cites a retired id suppresses nothing and the renamed rule fires "
            "with no hint why. Cite the new id named in the message, keeping the "
            "justification, or delete the directive if the finding it covered is "
            "gone or its rule was retired."
        ),
        rationale=(
            "Customer impact: a reviewed, justified carve-out silently turns into an "
            "unexplained finding on the next conformance run, and the developer has "
            "no signal that the stale directive is the cause."
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="docs/preflight-guide.md",
        ),
    ),
    RuleDefinition(
        id="F021",
        canonical_reference=(
            "atlan-mysql-app app/handler.py — every failed check in "
            "`_run_preflight_probes` carries a leaf the hard gate blocks on: "
            "`PreflightAuthError` (an AuthError subclass) for a rejected login. A "
            "hard-mode app that types a failed check as an AppTimeoutError has a "
            "gate that records would_block on it and never blocks."
        ),
        name="HardGateNonBlockingVerdict",
        scope=RuleScope.APP,
        tier=EnforcementTier.WARN,
        category="preflight-gate",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.66.0",
        short_description=(
            "A hard-mode app types a failed preflight check in a category the hard gate never blocks on"
        ),
        full_description=(
            "In an app that declares "
            "``preflight_posture = Posture(gate_mode=PreflightGateMode.HARD)``, or "
            'the deprecated ``preflight_gate_mode = "hard"`` (or '
            "``PreflightGateMode.HARD``), flags a failed ``PreflightCheck(error=...)``, "
            "or a ``PreflightOutput`` that is not READY with an aggregate ``error=``, "
            "whose typed error is in a category a hard gate proceeds on: anything "
            "outside the SDK's blocking policy "
            "(``application_sdk.preflight.policy.BLOCKING``), such as TIMEOUT, "
            "DEPENDENCY_UNAVAILABLE, RESOURCE_EXHAUSTED, CANCELLED, ALREADY_EXISTS, "
            "DATA_INTEGRITY or UNIMPLEMENTED. When that failure is the verdict's "
            "attributed one, the hard gate lets the run proceed and records only "
            "``would_block``, so the app's hard posture never blocks on it. The "
            "error resolves from ``X(...)``, ``X(...).to_failure_details()`` or "
            "``FailureDetails(category=FailureCategory.X, ...)``, with ``X`` an SDK "
            "leaf or an app class deriving from one; an error the analysis cannot "
            "resolve is not flagged.\n"
            "\n"
            "INTERNAL is exempt. A NOT_READY carrying ``InternalError`` comes from "
            'the "classify, else fall back to ``InternalError``" pattern: an '
            "unclassified failure is the app's bug, not the customer's, so "
            "proceeding is the intended outcome. Classify the failure if it should "
            "block.\n"
            "\n"
            "Remediation: when the signal is deterministic and the customer can act "
            "on it, raise a leaf in a blocking category (AuthError, "
            "AppPermissionDeniedError, InvalidInputError, PreconditionError, "
            "NotFoundError; SourceUnavailableError and RateLimitedError block on the "
            "gate's final attempt). Otherwise accept that the gate warns and "
            "proceeds, and suppress the line with a justification saying so. At "
            "runtime the gate logs one warning per app and entrypoint when a hard "
            "gate proceeds on a NOT_READY verdict because of its category."
        ),
        rationale=(
            "Customer impact: a hard gate is the app's promise that a run against a "
            "source it cannot use is stopped before extraction. A check typed in a "
            "category the gate never blocks on breaks that promise silently: the "
            "run proceeds, fails later on the same fault, and the only trace is a "
            "would_block row nobody reads before release."
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="docs/preflight-guide.md",
        ),
    ),
)

_GUIDE_BASE = (
    "https://github.com/atlanhq/application-sdk/blob/main/"
    "packages/conformance/conformance/docs/preflight-guide.md"
)

RULES = tuple(
    rule.model_copy(
        update={
            "full_description": (
                f"{rule.full_description}\n\n"
                f"[Investigation, remediation and verification guide]({_GUIDE_BASE}#{rule.id.lower()})."
            )
        }
    )
    for rule in _EXISTING_RULES + _CONTRACT_RULES
)
