"""Logging rule definitions (L-series)."""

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

RULES: tuple[RuleDefinition, ...] = (
    RuleDefinition(
        id="L001",
        canonical_reference=(
            "atlan-metabase-app app/connector.py — `extract_collections` logs "
            '"extract_collections: wrote %d records" with `len(records)` passed '
            "positionally, and every other @task in the file logs the same way. One "
            "template per line, so every run of that line groups together in "
            "ClickHouse."
        ),
        scope=RuleScope.BOTH,
        name="FStringInLogMessage",
        tier=EnforcementTier.BLOCK,
        category="log-format",
        autofixable=True,
        orthogonal_gate="tests",
        since="0.4.0",
        rationale=(
            "%-style message bodies are the fleet-wide logging convention: one consistent "
            "call-site style keeps log statements legible and reviewable, and the SDK's "
            "loguru bridge renders the values in. Beyond consistency, %-style now carries "
            "a real performance guarantee: the SDK adapter short-circuits before interpolation "
            "when the level is filtered, so __str__ is never called on the arguments — the "
            "same laziness stdlib logging provides for free. f-strings always evaluate "
            "eagerly at the call site regardless of level, so they pay the formatting cost "
            "even when the record is never emitted. "
            "Customer impact: during a tenant incident the on-call groups and counts log "
            "records by message template; an f-string explodes one failure signature into "
            "thousands of unique strings, so the signal that would localise the customer's "
            "outage cannot be found or trended, extending time-to-resolution."
        ),
        short_description="f-string in log message — breaks log grouping and aggregation",
        full_description=(
            "Using an f-string creates a unique message string per call, breaking log\n"
            "grouping and aggregation in Grafana/ClickHouse.  It also always evaluates\n"
            "eagerly — __str__ / __format__ is called on every interpolated value even\n"
            "when the level is filtered and the record is never emitted.  %-style avoids\n"
            "both: the SDK adapter's _is_enabled guard short-circuits before interpolation,\n"
            "so argument __str__ is skipped entirely for filtered levels.  Rewrite as\n"
            "%-style message body: embed context directly in the format string, do not\n"
            "move values to kwargs.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L002",
        canonical_reference=(
            "atlan-mysql-app app/handler.py — `get_logger(__name__)` at module scope, "
            "imported from application_sdk.observability.logger_adaptor. No shipped app/ "
            "module in the three reference apps calls logging.getLogger, "
            "structlog.get_logger, or loguru's logger; the test files that do sit outside "
            "what this rule scans."
        ),
        scope=RuleScope.BOTH,
        name="NonCanonicalLoggerFactory",
        tier=EnforcementTier.BLOCK,
        category="log-format",
        autofixable=True,
        orthogonal_gate="tests",
        since="0.4.0",
        rationale=(
            "The SDK adapter (application_sdk.observability.logger_adaptor.get_logger) "
            "is the only sanctioned way to obtain a logger. It injects Temporal context "
            "(workflow_id, run_id, activity_type) as top-level indexed columns in "
            "ClickHouse/Grafana and routes records through OTel. Direct use of "
            "logging.getLogger(), structlog.get_logger(), or loguru's logger bypasses "
            "all of this — correlation IDs are lost and records may not reach the "
            "observability store. Promoted from warn to block (CNCT-108, parent "
            "CNCT-93): rolled-own loggers strip correlation_id/workflow context/source "
            "provenance, making those lines unfindable on the tenant UI. "
            "Customer impact: when a customer's workflow fails, the Workflow Center shows "
            "'No error logs available' for the step even though the app logged everything — "
            "the customer waits while support hunts for records that were never indexed "
            "under the run."
        ),
        short_description=(
            "Non-canonical logger factory — use "
            "`from application_sdk.observability.logger_adaptor import get_logger`"
        ),
        full_description=(
            "Every module must obtain its logger via the SDK adapter::\n"
            "\n"
            "    from application_sdk.observability.logger_adaptor import get_logger\n"
            "    logger = get_logger(__name__)\n"
            "\n"
            "Direct use of ``logging.getLogger()``, ``structlog.get_logger()``, or\n"
            "``from loguru import logger`` bypasses the adapter that:\n"
            "\n"
            "* injects Temporal context fields (``workflow_id``, ``run_id``,\n"
            "  ``activity_type``, ``task_queue``, ``attempt``) as top-level indexed\n"
            "  columns in ClickHouse/Grafana;\n"
            "* routes log records through OTel so they appear in the observability\n"
            "  store;\n"
            "* enforces the project's five-level model\n"
            "  (DEBUG/INFO/WARNING/ERROR/CRITICAL).\n"
            "\n"
            "Adapter definition files are exempt — the file that defines\n"
            "``AtlanLoggerAdapter`` or ``get_logger`` itself is skipped.  Dev\n"
            "harnesses are exempt too: files under ``scripts/`` and\n"
            "``run_dev*.py`` never run inside a workflow, so the provenance\n"
            "argument does not apply (test files are already excluded by\n"
            "discovery).  So is a nested package whose own ``pyproject.toml`` does\n"
            "not depend on ``atlan-application-sdk``, and a file that opens with\n"
            "``# Databricks notebook source``: neither can import the adapter.  Block-tier since CNCT-108 (parent CNCT-93): a\n"
            "rolled-own logger loses correlation IDs and source provenance,\n"
            "making its records unfindable on the tenant UI.\n"
            "\n"
            "The finding is file-level and reported on line 1, or on the first\n"
            "line after a shebang and/or PEP 263 coding line (a coding line 2 also\n"
            "skips a plain comment or blank line 1), so a\n"
            "``# conformance: ignore[L002] reason`` directive on that line\n"
            "suppresses it.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L003",
        canonical_reference=(
            "No reference app passes `extra={}`. Context travels positionally in the "
            '%-style body — atlan-metabase-app app/utils.py, `to_epoch_ms`: "Datetime %r '
            'did not match format %r", dt_str, fmt.'
        ),
        scope=RuleScope.BOTH,
        name="ExtraKwargsWrongFramework",
        tier=EnforcementTier.WARN,
        category="log-format",
        autofixable=True,
        since="0.4.0",
        rationale=(
            "Whether kwargs land in indexed top-level fields or an unindexed nested dict "
            "depends on the framework. The wrong form routes context where aggregation "
            "queries can't reach — present in the record but invisible to GROUP BY/filter."
        ),
        short_description="extra={} used where framework expects direct kwargs (or vice versa)",
        full_description=(
            "Whether ``extra={}`` is correct depends on the logging framework.  For\n"
            "structlog and loguru, ``extra={}`` is usually wrong — the data lands in an\n"
            "unindexed nested dict invisible to aggregation queries.  Framework-dependent\n"
            "classification; the checker must detect the active framework first.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L004",
        canonical_reference=(
            "atlan-metabase-app app/handler.py — `test_auth` and `_read_filters` log "
            "warning(..., exc_info=True) inside their except blocks, so the trace rides "
            "with the message. The rule inspects warning and error calls only; "
            "`_authentication_check` logs at DEBUG through sanitize_cause_repr() with no "
            "exc_info, a deliberate no-traceback boundary."
        ),
        scope=RuleScope.BOTH,
        name="ExceptBlockMissingExcInfoLog",
        tier=EnforcementTier.BLOCK,
        category="missing-traceback",
        autofixable=True,
        orthogonal_gate="tests",
        since="0.4.0",
        rationale=(
            "Same failure as E005 at the logging layer: the message appears in the stream "
            "but the stack trace is absent, so every postmortem hitting this pattern must "
            "reproduce the failure to find root cause. "
            "Customer impact: root-causing a customer-reported failure now requires "
            "reproducing it against their source system — often impossible without their "
            "data — so the incident stays open for days instead of being read off the trace."
        ),
        rule_interactions=(
            "ruff BLE001 and the sanitized form: BLE001 accepts a broad except "
            "only when the handler logs with exc_info or re-raises, so the "
            "sanitized no-exc_info log this rule prescribes at a credential catch "
            "trips it. Narrow the except to what the try raises (E004). A catch "
            "that genuinely must stay broad is left as it is and reported for a "
            "person to decide: never suppress BLE001, and never add exc_info=True "
            "to satisfy it, which would leak the credentials this exemption protects. "
            "L009 and E005 at a pre-raise log: a warning/error within the three "
            "statements before a raise in the same block is also an L009 site (and "
            "usually E005). Enriching it clears L004 and E005 but not L009, whose fix "
            "then deletes the line. Apply L009's resolution instead: delete the line "
            "when the exception has an upstream record (which may leave a bare raise), "
            "otherwise downgrade it to a sanitized DEBUG through locals. Never reduce "
            "the handler to a bare raise without an upstream record. That one edit "
            "clears L004, E005 and L009 together."
        ),
        short_description="logger.warning/error in except block without exc_info=True",
        full_description=(
            "Logging an exception without ``exc_info=True`` produces a message with no\n"
            "stack trace — the root cause is invisible.  Add ``exc_info=True`` to\n"
            "``logger.warning()`` / ``logger.error()`` calls within an except block,\n"
            "unless the call uses the redaction boundary below, or it is a later\n"
            "status-only call that does not expose the raw exception after this same\n"
            "handler logged its caught exception's sanitized traceback.  ``.exception()``\n"
            "is exempt.\n"
            "\n\nExempt: calls whose arguments flow through a recognised redaction\n"
            "helper\n"
            "(redact*/sanitiz*/safe_traceback/safe_exception*/scrub_secret*/mask_secret*)\n"
            "—\n"
            "these mark a deliberate no-traceback boundary where exc_info=True\n"
            "would serialize the raw exception past the sanitizer and can leak\n"
            "credentials (JDBC URLs, Authorization headers, OAuth bodies). A later\n"
            "status-only warning/error call that does not expose the raw exception\n"
            "also needs no duplicate trace after a prior straight-line call at the\n"
            "same level or higher (an ERROR is not covered by a WARNING, which a\n"
            "``LOG_LEVEL=ERROR`` filter drops) has logged that same exception's\n"
            "sanitized traceback — inline, as ``safe_traceback(e)``, or through a\n"
            "local assigned from it earlier in the handler. A cause-only sanitizer,\n"
            "a trace for a different exception, or a trace inside a different\n"
            "handler does not satisfy this condition."
            "\n\n**Fixing it well**\n\n"
            '* At a catch around credential resolution, auth or a JDBC/driver call, raw ``exc_info=True`` can print a connection string or password held in the exception: log the sanitized traceback instead, as the reference apps do — ``logger.error("... failed: %s", safe_traceback(e))``, with ``sanitize_cause_repr(e)`` for the message.\n\n'
            "* The sanitized form carries no ``exc_info``, so ruff BLE001 (in ruff's default rule set) flags it when the catch is a broad ``except Exception``. Narrow the catch to what the ``try`` actually raises, as E004 prescribes, and the sanitized log stands as it is. Where the catch genuinely must stay broad, leave the site as it is and report it for a person to decide; do not suppress BLE001. Never add ``exc_info=True`` here to quiet BLE001, and never re-raise ``from e`` for the same reason: the chained cause carries the raw exception to whichever log prints it next. An app that selects ``TRY`` or ``ALL`` also gets TRY400 on the sanitized call, narrowed or not: report that site the same way.\n\n"
            "* Everywhere else, ``exc_info=True`` on the existing log call is the fix.\n\n"
            '* A site that already logs a sanitized traceback (``redact_secrets("".join(traceback.format_exception(exc)))`` passed to the logger) delivers the rationale: leave it.\n\n'
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L005",
        canonical_reference=(
            "atlan-mysql-app app/client.py — `provide_token` reports through "
            "`logger.debug`, never print(); no print() exists under app/ in any of the "
            "three reference apps. The repo's pyproject.toml backs this with T201 in "
            "the lint select, ignored only for `.github/**/*.py`, where a CI script's "
            "stdout is the point."
        ),
        scope=RuleScope.BOTH,
        name="PrintInProductionCode",
        tier=EnforcementTier.WARN,
        category="log-format",
        autofixable=True,
        since="0.4.0",
        rationale=(
            "print() bypasses the logging adapter entirely: no level, no correlation ID, "
            "no structured fields, no OTel forwarding. In containers, stdout may route to a "
            "different sink or interleave with structured lines, invisible to observability."
        ),
        short_description="print() in production code — bypasses logging framework",
        full_description=(
            "``print()`` produces no level, no structured fields, no correlation IDs.\n"
            "In production services, output may go to stdout unformatted, be lost, or\n"
            "interleave with structured log lines.  Acceptable in CLI scripts, test/debug\n"
            'scripts, and ``if __name__ == "__main__":`` blocks.\n'
            "\n\nExempt: standalone scripts/CLIs — files with a shebang or an\n"
            "if __name__ == '__main__' guard. For those,\n"
            "stdout is the user interface, not a logging bypass."
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L006",
        canonical_reference=(
            "atlan-metabase-app app/extracts/process.py — the per-dashboard skip inside "
            "`process_assets` logs at DEBUG. INFO belongs to the run's lifecycle, not to "
            "one iteration of it."
        ),
        scope=RuleScope.BOTH,
        name="InfoInTightLoop",
        tier=EnforcementTier.WARN,
        category="log-level",
        autofixable=True,
        since="0.4.0",
        rationale=(
            "Per-item INFO in a large loop emits O(N) records at the level operators "
            "monitor, drowning lifecycle signals in noise and inflating storage cost. INFO "
            "is for milestones; per-item progress belongs at DEBUG."
        ),
        short_description="logger.info() inside a tight loop — generates excessive log volume",
        full_description=(
            "Per-item INFO logging in a large loop drowns meaningful signals and\n"
            "degrades performance.  INFO is for lifecycle milestones, not per-item\n"
            "events.  Use DEBUG per-item and INFO for the loop summary.  The checker\n"
            "should inspect whether the loop is clearly bounded (≤10 items) before\n"
            "flagging.  A throttled progress log is a milestone and is not flagged:\n"
            "the body of an ``if`` inside the innermost loop whose test is a modulo\n"
            "counter (``n % N == 0``) or an elapsed-time threshold\n"
            "(``time.monotonic() - last >= S``).  A counter bumped in batches may use\n"
            "``n % N < step`` when ``step`` is what the loop adds to ``n``, or when\n"
            "both sides are integer literals or constants of the same module and the\n"
            "window lets in at most half of ``N``; or\n"
            "``if seen >= EVERY: ...; seen = 0``, with ``EVERY`` known the same way to\n"
            "be at least 2.  Under ``or``, every other disjunct\n"
            "must be a throttle or a one-shot ``==`` comparison such as\n"
            "``done == total`` — not one against a string/``None``/``bool`` literal\n"
            "or a field of the loop item, which can hold on every iteration.  A\n"
            "time difference read from the loop item itself is a per-item filter,\n"
            "not a throttle. A completion summary in the ``else`` suite of the\n"
            "outermost active loop also runs only once on natural exhaustion and is\n"
            "skipped after ``break``; an inner-loop ``else`` repeated by an outer\n"
            "loop is still per-item.\n"
            "A terminal summary followed by a ``return`` that exits the function, or\n"
            "by ``workflow.continue_as_new(...)`` outside a ``try`` with handlers, is\n"
            "not flagged either.  Expressions, assignments, and ``if``/``with``\n"
            "blocks containing no ``break``, ``continue``, ``return``, ``raise``,\n"
            "``try``, nested loop or nested scope may sit between the log and that\n"
            "``return``.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L007",
        canonical_reference=(
            "No reference app calls logger.critical(). The top severity in use is ERROR at "
            "a boundary — atlan-mysql-app app/handler.py, `test_auth`. There is no "
            "CRITICAL sink behind the adaptor, so the level only costs a reader their "
            "filter."
        ),
        scope=RuleScope.BOTH,
        name="LoggerCriticalUsage",
        tier=EnforcementTier.WARN,
        category="log-level",
        autofixable=True,
        since="0.4.0",
        rationale=(
            "ADR-0011 codifies exactly four levels (DEBUG/INFO/WARNING/ERROR) — there is no "
            "CRITICAL. Fatal conditions are communicated through process exit codes and "
            "Temporal workflow failure, not a log level, so a CRITICAL record adds a fifth "
            "level nothing in the stack is built to consume. Use ERROR (with exc_info=True) "
            "and let the failure propagate."
        ),
        short_description="logger.critical() — CRITICAL is not a meaningful level here",
        full_description=(
            "CRITICAL is not a meaningful level in distributed systems — every service\n"
            'failure is "critical" from some perspective.  Use ERROR and handle severity\n'
            "through alerting rules on the observability platform.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L008",
        canonical_reference=(
            'atlan-mysql-app app/client.py — `provide_token` logs "IAM token refreshed '
            'for connection (length: %d)", len(token). The argument is cheap, and %-style '
            "defers interpolation until the level is known to be enabled."
        ),
        scope=RuleScope.BOTH,
        name="UnguardedExpensiveDebug",
        tier=EnforcementTier.WARN,
        category="log-performance",
        autofixable=True,
        since="0.4.0",
        rationale=(
            "Python evaluates all function arguments before calling the log method, so an "
            "expensive expression in a log argument — json.dumps(big), obj.serialize(), a "
            "comprehension — runs unconditionally even when the level is filtered. "
            "The SDK adapter's _is_enabled guard short-circuits %-style __str__ interpolation "
            "for simple object args, but it fires inside the method, after Python has already "
            "evaluated every argument expression. Calls with expensive argument expressions "
            "still need an explicit guard."
        ),
        short_description="Expensive computation in logger.debug() argument — evaluates eagerly",
        full_description=(
            "Python evaluates all arguments before calling the log method, so expensive\n"
            "expressions in log arguments run on every call regardless of level:\n"
            "\n"
            "    logger.debug('snapshot: %s', json.dumps(big_dict))  # json.dumps always runs\n"
            "\n"
            "Note: the SDK adapter's _is_enabled guard does skip %-style __str__ calls for\n"
            "simple object args (logger.debug('x: %s', obj) — obj.__str__ not called when\n"
            "filtered).  But that guard fires inside the method, after Python has evaluated\n"
            "the argument expressions.  When the expensive work is in the expression itself,\n"
            "an explicit level guard is still required::\n"
            "\n"
            "    if logger.isEnabledFor(logging.DEBUG):\n"
            "        logger.debug('snapshot: %s', json.dumps(big_dict))\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L009",
        canonical_reference=(
            "atlan-metabase-app app/connector.py — `transform_data` raises "
            "MissingTypenameInputError and `_build_client` raises "
            "MetabaseCredentialInputError, with no log line before either. The raise is "
            "the record; whichever handler catches it logs it once."
        ),
        scope=RuleScope.BOTH,
        name="WarnThenRaiseDuplication",
        tier=EnforcementTier.WARN,
        category="log-noise",
        autofixable=True,
        since="0.4.0",
        rationale=(
            "Logging immediately before re-raising creates two records for one event (raise "
            "site + handler), inflating error counts and making 'how many times did this "
            "fail?' unanswerable without dedup logic."
        ),
        rule_interactions=(
            "L004 and E005 at a pre-raise log: inside an except, the same "
            "warning/error line is usually also reported by L004 (block) and E005, "
            "whose fix is to enrich it with exc_info=True or safe_traceback(exc). "
            "Do not enrich an L009 site; resolve it here in one edit, which clears "
            "all three: delete the line when the exception has an upstream record "
            "(exc_info=True or the safe_traceback form; for anything raised out of "
            "an @task on a v3 SDK worker, the SDK's activity.ended ERROR record), "
            "otherwise downgrade it to a sanitized DEBUG through locals. Deleting may "
            "leave a bare raise; never reduce the handler to one without an upstream "
            "record. v2 apps and non-activity paths (handlers, preflight) have no "
            "SDK record: confirm the caller logs it, or keep the sanitized DEBUG."
        ),
        short_description="logger.warning/error immediately before raise — duplicate log records",
        full_description=(
            "Logging an error immediately before re-raising creates duplicate records in\n"
            "the log stream, inflating error counts in dashboards.  Acceptable only\n"
            "when adding context not available to the caller.  Otherwise: just re-raise.\n"
            "The checker exempts the provable form of that context: outside any\n"
            "``except`` handler, a log whose non-constant value arguments share no\n"
            "name or attribute with the arguments of the ``raise Err(...)`` it\n"
            "precedes.  A bare ``raise``, constant-only arguments, or any log inside\n"
            "a handler (an L004/E005 site) still fires.\n"
            "A ``raise HTTPException(...)`` (fastapi/starlette) is exempt anywhere:\n"
            "the framework never logs it, so the preceding log is the only record.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L010",
        canonical_reference=(
            "atlan-mysql-app app/client.py — `get_iam_role_token` logs the role ARN, host "
            "and user, reports the external ID only as `bool(external_id)`, and never "
            "logs the value of the token it returns. Log that a credential was used, "
            "never the credential."
        ),
        scope=RuleScope.BOTH,
        name="CredentialInLogOutput",
        tier=EnforcementTier.BLOCK,
        category="security",
        autofixable=True,
        orthogonal_gate="tests",
        since="0.4.0",
        rationale=(
            "Log aggregation stores records in plaintext accessible to more people and "
            "systems than the credential store. A credential value in a log is a persistent "
            "exposure that survives rotation and is indexed for search. "
            "Customer impact: the value leaked is the customer's own source-system "
            "credential — one occurrence in a tenant is a reportable security incident and "
            "can obligate the customer to rotate production database access, regardless of "
            "whether it was ever exploited."
        ),
        short_description="Credential/secret value in log output — security vulnerability",
        full_description=(
            "Credentials in log output are a security vulnerability — logs are often\n"
            "stored in plaintext in log aggregation systems, accessible to more people\n"
            "than the credential store.  Requires human security review before marking\n"
            "acceptable.  Logging a credential *name* is acceptable; logging a\n"
            "credential *value* is CRITICAL.\n"
            "\n\nExempt: arguments assigned a redaction placeholder in the module\n"
            '(e.g. password = "[REDACTED]" if creds.get("password") else None) —\n'
            "logging them is a presence indicator, not a value leak.\n"
            "\n"
            "Also exempt: a resource identifier some source APIs call a token\n"
            "(Mode's report_token / collection_token).  A `<noun>_token` argument is\n"
            "silent only when BOTH hold: the noun is not an auth word (access, auth,\n"
            "bearer, refresh, id, session, reset, secret, bot, hook, webhook, service,\n"
            "user, personal, password, sso, …; bare `token` never qualifies), AND the\n"
            "same function interpolates that name as a URL path segment\n"
            '(f"/reports/{report_token}/queries").  A secret usually travels in a\n'
            "header or query parameter; the ones that ride in a path (webhook, bot\n"
            "and service URLs) carry an auth word, so the guard errs toward firing.\n"
            "A resource token that is only logged — never part of a path — still\n"
            "fires; log a name beside it, or drop it."
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L011",
        canonical_reference=(
            "atlan-metabase-app app/extracts/databases.py — `fetch_databases_summaries` "
            'logs "Failed to fetch databases: %s" with the status as an argument, so the '
            "template stays constant across every failure."
        ),
        scope=RuleScope.BOTH,
        name="StringConcatenationInLog",
        tier=EnforcementTier.BLOCK,
        category="log-format",
        autofixable=True,
        since="0.4.0",
        rationale=(
            "Same convention as L001: string concatenation is an ad-hoc alternative to the "
            "standard %-style message body. It reads worse at the call site and breaks "
            "fleet-wide consistency for no benefit; rewrite as a %-style message body. "
            "Customer impact: same failure surface as L001 — concatenated values fragment "
            "the message template, so the log signature an on-call needs to find and count "
            "a customer-affecting failure never groups in the aggregation store."
        ),
        short_description="String concatenation in log message — breaks log grouping",
        full_description=(
            "Like f-strings (L001), string concatenation embeds values into the message\n"
            "string in a way that breaks log grouping.  Rewrite as %-style message body.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L012",
        canonical_reference=(
            "atlan-openapi-app app/api_client.py — `_parse_zip` logs "
            '"extracted spec from ZIP file=%s", name: the ZIP member\'s name travels '
            "positionally in the %-style body, where a stdlib caller would reach for "
            'extra={"name": ...}, a reserved LogRecord attribute. The SDK adaptor '
            "(application_sdk/observability/logger_adaptor.py) injects the Temporal "
            "context itself, so no caller-supplied key is needed."
        ),
        scope=RuleScope.BOTH,
        name="StdlibExtraReservedKeyCollision",
        tier=EnforcementTier.BLOCK,
        category="log-crash",
        autofixable=True,
        since="0.4.0",
        rationale=(
            "stdlib's Logger.makeRecord() raises KeyError when an extra={} key collides "
            "with a LogRecord attribute, propagating to the caller's logger.info() site and "
            "crashing it. The 22 forbidden keys include natural choices: name, message, "
            "module, args, filename. "
            "Customer impact: the crash detonates on the first code path that logs with the "
            "colliding key — typically an error path exercised only in production — so a "
            "customer run dies with a KeyError raised by its own logging call instead of "
            "reporting the original problem."
        ),
        short_description="extra={} key collides with stdlib LogRecord attribute — crashes caller",
        full_description=(
            "stdlib's ``Logger.makeRecord()`` raises ``KeyError`` if any key in\n"
            "``extra={}`` matches a ``LogRecord`` attribute.  This crash propagates\n"
            "directly to the caller — NOT caught by ``handleError()``.  The 22 forbidden\n"
            "keys include: ``name``, ``message``, ``module``, ``args``, ``filename``,\n"
            "``process``, ``thread``.  Applies to stdlib only.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L013",
        canonical_reference=(
            "atlan-openapi-app app/api_client.py — the module-level logger comes from "
            "`get_logger`, which accepts the SDK adaptor's kwargs. No shipped app/ module "
            "in the three reference apps creates a stdlib logging.Logger, and it is the "
            "stdlib one that raises TypeError on arbitrary kwargs."
        ),
        scope=RuleScope.BOTH,
        name="StdlibArbitraryKwargs",
        tier=EnforcementTier.BLOCK,
        category="log-crash",
        autofixable=True,
        since="0.4.0",
        rationale=(
            "stdlib logger.info() raises TypeError immediately for any kwarg outside its "
            "short allowlist. The most common breakage when migrating from structlog (which "
            "accepts arbitrary kwargs) — call sites look identical but fail at runtime. "
            "Customer impact: any customer run that reaches the miswritten call site crashes "
            "with a TypeError from the logging layer — a latent landmine on every code path "
            "tests did not execute, detonating first in the tenant."
        ),
        short_description="Arbitrary kwargs in stdlib logger — raises TypeError immediately",
        full_description=(
            "stdlib ``logger.info()`` only accepts ``exc_info``, ``extra``,\n"
            "``stack_info``, and ``stacklevel``.  Any other kwarg raises ``TypeError``\n"
            "and crashes the caller.  Very common when migrating from structlog/loguru.\n"
            "Applies to stdlib only.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L014",
        canonical_reference=(
            "atlan-metabase-app app/api_types.py — one factory, `get_logger`, in every "
            "module. structlog is not a dependency of any reference app, so no call site "
            "can shadow the message with an `event=` kwarg."
        ),
        scope=RuleScope.BOTH,
        name="StructlogEventKwargOverwrite",
        tier=EnforcementTier.WARN,
        category="log-format",
        autofixable=True,
        since="0.4.0",
        rationale=(
            "In structlog the first positional arg is the message (stored as 'event'). "
            "Passing event= as a keyword silently replaces the message with the domain "
            "value, corrupting both message and field in one call."
        ),
        short_description="event= kwarg in structlog silently overwrites the log message",
        full_description=(
            "In structlog, the first positional argument is stored as the ``event`` key\n"
            "— it IS the log message.  Passing ``event=`` as a keyword argument silently\n"
            "overwrites the message with the domain value.  Rename the domain field to\n"
            "avoid collision.  Applies to structlog only.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L015",
        canonical_reference=(
            "atlan-metabase-app app/run_dev.py — `main()` awaits "
            "`run_dev_combined(MetabaseApp, example_input=...)`; the module imports "
            "asyncio, the SDK launcher and the app's own connector and handler: no "
            "`logging`, no dictConfig. Handler "
            "configuration belongs to the SDK runtime; an app calling dictConfig is "
            "reaching past it."
        ),
        scope=RuleScope.BOTH,
        name="DictConfigDisableExistingLoggers",
        tier=EnforcementTier.WARN,
        category="log-config",
        autofixable=True,
        since="0.4.0",
        rationale=(
            "dictConfig() defaults disable_existing_loggers=True, silently disabling every "
            "logger created before the call. SDK components create loggers at import — before "
            "any app dictConfig() — so a misconfigured call makes all library logging vanish "
            "with no error."
        ),
        short_description="dictConfig without disable_existing_loggers=False silently kills loggers",
        full_description=(
            "``logging.config.dictConfig()``'s ``disable_existing_loggers`` defaults to\n"
            "``True``, which silently disables all loggers created before the call.  This\n"
            'is the most common source of "why is my logging not working?".  Always set\n'
            '``"disable_existing_loggers": False``.  Applies to stdlib only.\n'
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L016",
        canonical_reference=(
            "atlan-openapi-app app/run_dev.py — the dev entrypoint boots the SDK runtime "
            "and never calls logging.basicConfig(). The first caller wins and every later "
            "call is a silent no-op, which is why the SDK owns this exactly once."
        ),
        scope=RuleScope.BOTH,
        name="BasicConfigNoopAfterFirstCall",
        tier=EnforcementTier.WARN,
        category="log-config",
        autofixable=True,
        since="0.4.0",
        rationale=(
            "basicConfig() is silently ignored if the root logger already has handlers. "
            "Multiple calls rely on import order to decide which wins; the rest are silently "
            "dropped."
        ),
        short_description="Multiple basicConfig() calls — second+ are silent no-ops",
        full_description=(
            "``logging.basicConfig()`` is silently ignored if the root logger already\n"
            "has handlers.  Multiple calls across the codebase mean whichever runs first\n"
            "wins; the rest are dropped silently.  Flag any codebase with more than one\n"
            '``basicConfig()`` call outside ``if __name__ == "__main__":`` blocks.\n'
            "Applies to stdlib only.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L017",
        canonical_reference=(
            "atlan-metabase-app app/handler.py — `test_auth` logs warning(..., "
            "exc_info=True). The level is chosen for the site and exc_info is explicit; "
            "logger.exception() would have pinned it to ERROR regardless."
        ),
        scope=RuleScope.BOTH,
        name="LoggerExceptionUsage",
        tier=EnforcementTier.WARN,
        category="log-level",
        autofixable=True,
        since="0.4.0",
        rationale=(
            "logger.exception() is rejected outright. ADR-0011 restricts logging to four "
            "levels with exc_info=True as the sanctioned way to attach a traceback; "
            "logger.exception() implies a distinct level, reads sys.exc_info() implicitly "
            "(empty/stale outside an active except block), and overlaps the explicit "
            "exc_info rules. Use logger.error(..., exc_info=True) instead."
        ),
        rule_interactions=(
            "ruff G201 is this rule's inverse: it rewrites logger.error(..., "
            "exc_info=True) to logger.exception(...). L021 requires every app's ruff "
            "config to ignore G201, so the replacement this rule prescribes lints clean. "
            "logger.warning(..., exc_info=True) satisfies G201 and this rule either way."
        ),
        short_description="logger.exception() used — use logger.error(..., exc_info=True) instead",
        full_description=(
            "``logger.exception()`` is not a sanctioned logging method in this project.\n"
            "ADR-0011 restricts app logging to four levels (DEBUG/INFO/WARNING/ERROR) and\n"
            "``exc_info=True`` is the canonical way to attach a traceback.  Beyond that,\n"
            "``logger.exception()`` reads ``sys.exc_info()`` implicitly — capturing\n"
            "nothing (or a stale exception) when called outside an active except block.\n"
            "Replace every call site with ``logger.error(..., exc_info=True)``.\n"
            "\n"
            "ruff G201 flags that replacement and asks for ``logger.exception()``\n"
            "back; it is in ruff's default rule set, so it is on in any config that\n"
            "only extends the defaults.  The policy wins: L021 requires the app's\n"
            'ruff config to turn it off with ``extend-ignore = ["G201"]``.\n'
            "\n"
            "Checker note: the ``AtlanLoggerAdapter``'s own ``exception()`` shim is\n"
            "exempt — it exists only to satisfy third-party Temporal callers and\n"
            "immediately delegates to ``self.error(..., exc_info=True)``.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L018",
        canonical_reference=(
            'atlan-metabase-app app/connector.py — `filter_data` logs "filter_data: '
            'include=%s, exclude=%s" with the two filters as positional arguments to '
            "the %-style template, not as kwargs. Kwargs on an application log call "
            "land in an unindexed blob and never reach the message a reader greps."
        ),
        scope=RuleScope.BOTH,
        name="KwargsInApplicationLogCalls",
        tier=EnforcementTier.WARN,
        category="log-format",
        autofixable=True,
        since="0.4.0",
        rationale=(
            "The adapter auto-injects Temporal context (workflow/run/activity IDs) as the "
            "only top-level indexed columns in ClickHouse/Grafana. App kwargs land in an "
            "unindexed JSON blob aggregation can't reach — context belongs in the message "
            "body via %-style."
        ),
        short_description="kwargs in application log calls — use %-style message body instead",
        full_description=(
            "Arbitrary kwargs in log calls are an anti-pattern in this project.\n"
            "Framework context (Temporal fields, correlation IDs) is auto-injected by\n"
            "the logging adapter; all other kwargs land in an unindexed JSON blob\n"
            "invisible in the log stream.  Embed context directly in the message body\n"
            "using %-style formatting.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L019",
        canonical_reference=(
            "atlan-metabase-app app/handler.py — the module-level logger is used directly "
            "and no reference app calls logger.bind(). Workflow/run correlation is "
            "injected by the adaptor, so there is no bound logger to discard by accident."
        ),
        scope=RuleScope.BOTH,
        name="DiscardedBindResult",
        tier=EnforcementTier.WARN,
        category="log-config",
        autofixable=True,
        since="0.4.0",
        rationale=(
            "structlog and loguru bind() returns a *new* logger with the bound context — "
            "the original is unchanged. A bare call (result not assigned) constructs the "
            "context and immediately discards it; the log call that follows has no extra "
            "context attached."
        ),
        short_description="logger.bind() result discarded — bind() returns a new logger",
        full_description=(
            "``structlog`` and ``loguru`` ``bind()`` returns a *new* bound logger;\n"
            "the original is unchanged.  A bare ``logger.bind(key=value)`` expression\n"
            "discards the result, so the context is never attached to any log call.\n"
            "Assign the result: ``log = logger.bind(key=value)``.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L020",
        canonical_reference=(
            "atlan-metabase-app app/connector.py — `process_metabaseprocess` spells its "
            "empty-host warning logger.warning(...), and no shipped app/ module in the "
            "three reference apps calls .warn(). The repo's pyproject.toml also selects "
            "LOG009, so ruff rejects a regression at edit time."
        ),
        scope=RuleScope.BOTH,
        name="DeprecatedLoggingWarn",
        tier=EnforcementTier.WARN,
        category="log-format",
        autofixable=True,
        since="0.4.0",
        rationale=(
            "logging.warn() is a long-deprecated alias for logging.warning(). It emits "
            "DeprecationWarning at import time in newer Python versions and will be removed. "
            "The fix is a trivial rename."
        ),
        short_description="logger.warn() is deprecated — use logger.warning() instead",
        full_description=(
            "``logger.warn()`` / ``logging.warn()`` is a deprecated alias for\n"
            "``logger.warning()`` that will be removed in a future Python version.\n"
            "Rename every call site to ``logger.warning(...)``.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L021",
        canonical_reference=(
            "atlan-metabase-app pyproject.toml — `select` lists G001, G003, G004, T201 "
            "and LOG009 one per line, with a comment on why G002 is deliberately absent; "
            'with `extend-ignore = ["G201"]` added, as every app needs, it is the shape '
            "this rule asks for. A config that keeps the defaults and only adds "
            '`extend-select = ["G001", "G003", "G004", "T201", "LOG009"]` needs the same ignore.'
        ),
        rule_interactions=(
            "L017 is why G201 must be ignored: G201 demands logger.exception(...) over "
            "logger.error(..., exc_info=True), the exact inverse of L017. "
            "L001 and L011 box in the order of this fix. G004 and G003 are the "
            "ruff twins of those rules, so enabling them while L001/L011 findings "
            "are still open makes the repo's pre-commit ruff hook fail on every "
            "open call site, and the L021 change goes red on its own. Land L021 "
            "with or after the L001/L011 fixes, and run "
            "`ruff check --select G003,G004` first. L020 (`logger.warn()`) is ruff "
            "G010, which L021 does not require, so it does not belong in this "
            "pre-scan. T201 overlaps L005 but is broader: it also flags intentional "
            "print() in tests/ and in .github/**/*.py CLI scripts, which a "
            "per-file-ignores entry scopes out (atlan-mysql-app pyproject.toml); "
            "the checker does not read per-file-ignores, so that entry still "
            "satisfies L021. Found in a consumer app during an auto-fixable "
            "remediation run (FND-2493)."
        ),
        scope=RuleScope.BOTH,
        name="MissingLoggingLintRules",
        tier=EnforcementTier.WARN,
        category="log-config",
        autofixable=True,
        since="0.4.0",
        rationale=(
            "The conformance suite catches logging anti-patterns at review time; ruff "
            "catches the same issues at edit time and in pre-commit. The two are "
            "complementary — ruff gives faster feedback in the IDE, conformance gives "
            "auditable SARIF output. Without the ruff rules enabled, engineers get no "
            "in-editor signal for L001/L005/L011/L020 equivalents."
        ),
        short_description=(
            "pyproject.toml ruff config is missing logging lint rules (G001, G003, "
            "G004, T201, LOG009) or does not ignore G201"
        ),
        full_description=(
            "The project's ``[tool.ruff.lint]`` ``select`` / ``extend-select`` must\n"
            "cover the following rules (or their category prefixes, or ``ALL``):\n"
            "\n"
            "* ``G001`` — ``logging.warn()`` deprecated (overlaps L020)\n"
            "* ``G003`` — string concatenation in log message (overlaps L011)\n"
            "* ``G004`` — f-string in log message (overlaps L001)\n"
            "* ``T201`` — ``print()`` statement (overlaps L005)\n"
            "* ``LOG009`` — ``logging.warn()`` deprecated (overlaps L020)\n"
            "\n"
            "A rule is covered if its full ID, any prefix (e.g. ``G`` covers all\n"
            "``G``-prefixed rules), or ``ALL`` appears in ``select`` or\n"
            "``extend-select`` and is not in ``ignore`` / ``extend-ignore``.\n"
            "\n"
            "``G201`` must be ignored.  It demands ``.exception(...)`` over\n"
            "``.error(..., exc_info=True)`` — the exact inverse of conformance L017\n"
            "(LoggerExceptionUsage) — so with it on, ruff and the conformance suite\n"
            "contradict each other on every except-block log call.  ruff's default\n"
            "rule set includes ``G201`` from 0.16, so a config with no ``select``\n"
            "key has it on, as does any ``select`` reaching it through ``G``, ``G2``\n"
            "or ``ALL``; a ``select`` that leaves it out today turns it on the day\n"
            "someone adds ``G``.  So every app ignores it explicitly: add\n"
            '``extend-ignore = ["G201"]`` (an ignore of ``G201`` or a prefix of it\n'
            "in ``ignore`` / ``extend-ignore`` counts).\n"
            "\n"
            "Self-check exemption: ``pyproject.toml`` files whose\n"
            "``[project].name`` starts with ``atlan-application-sdk`` are skipped\n"
            "(the SDK's own tooling config is managed separately).\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
    RuleDefinition(
        id="L022",
        canonical_reference=(
            "atlan-openapi-app app/api_client.py — `_parse_zip` catches a ZIP "
            "entry that does not parse, logs `skipping file in ZIP` at WARNING "
            "with exc_info=True and moves on to the next entry: the failure is "
            "handled, so the record is a WARNING. atlan-mysql-app app/handler.py "
            "`test_auth` is the contrast: it logs at ERROR and returns "
            "AuthOutput(status=AuthStatus.FAILED, ...), so the failure reaches "
            "the caller and the record stays at ERROR."
        ),
        rule_interactions=(
            "E007 (ErrorToReturnValue) and E020 (HttpFailureToEmptyReturn) "
            "judge what the handler returns; L022 judges only the level. A "
            "handler that logs at ERROR and returns None can draw both: fix "
            "the return first, because a handler that now raises or returns a "
            "failure result clears L022 too. L009 (WarnThenRaiseDuplication) "
            "never meets L022 on the same line: L022 skips every handler that "
            "contains a raise. L004 still applies after the downgrade, so keep "
            "exc_info=True on the WARNING."
        ),
        scope=RuleScope.BOTH,
        name="HandledFailureLoggedAtError",
        tier=EnforcementTier.WARN,
        category="log-level",
        autofixable=True,
        since="0.60.0",
        rationale=(
            "ERROR means the operation failed. The customer-facing log view "
            "filters at ERROR, so a failure the code caught and recovered from "
            "— a best-effort close, a cache miss, a fallback taken — reads to "
            "the customer as a failed run. A handler that neither raises, "
            "exits, nor returns a failure result has handled the exception; "
            "its record belongs at WARNING, which is what graceful degradation "
            "is for."
        ),
        short_description=(
            "logger.error() in an except block that neither raises nor returns "
            "a failure — log the handled failure at WARNING"
        ),
        full_description=(
            "Flags ``logger.error(...)`` (and ``logging.error(...)``) whose\n"
            "innermost enclosing ``except`` handler does none of these:\n"
            "\n"
            "* contains a ``raise`` (anywhere in the handler, conditional or not);\n"
            "* calls ``sys.exit``, ``os._exit``, ``exit`` or ``quit``;\n"
            "* returns a failure result — a call or dict literal carrying\n"
            "  ``success=False``, ``state='failed'``,\n"
            "  ``status=<Enum>.FAILURE|FAILED|ERROR``,\n"
            "  ``status=PreflightStatus.NOT_READY``, any\n"
            "  ``status=AuthStatus.<member>`` other than ``SUCCESS`` (the SDK\n"
            "  contract's ``is_success`` is False for each), or a\n"
            "  ``status_code`` of 500 or more, as a number or as\n"
            "  ``status.HTTP_5xx_...`` / ``HTTPStatus.<member>``. A call to a module-level\n"
            "  helper, bound nowhere else in the module, counts only when its sole normal\n"
            "  return is such a failure result; an ``async`` helper counts only\n"
            "  when awaited. A ``to_failure_details()`` payload also counts, and\n"
            "  a returned tuple counts when any of its items is a failure result,\n"
            "  such as ``return None, err.to_failure_details()``.\n"
            "* returns a nonzero integer status from a function whose every call\n"
            "  sends its result to a process exit, such as\n"
            "  ``raise SystemExit(asyncio.run(main()))``.\n"
            "\n"
            "Returning ``False``, ``None`` or a default value does not count as a\n"
            "failure result: the caller gets a sentinel it may ignore, so the\n"
            "handler has absorbed the failure.\n"
            "\n"
            "Fix: change ``.error(`` to ``.warning(`` and keep ``exc_info=True``.\n"
            "When the handled failure can repeat at high rate (a per-record\n"
            "pipeline path), rate-limit the record as well.  When the failure\n"
            "is in fact fatal but surfaces later (collected and raised after\n"
            "other work completes), keep ERROR and suppress with a reason.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/logging.prose.md",
        ),
    ),
)
