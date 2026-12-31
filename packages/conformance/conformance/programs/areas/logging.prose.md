---
kind: responsibility
name: logging-area
description: >
  Maintains the current L-series violation-set and drives remediation of
  logging conformance findings.  Mechanical fixes (method renames, kwarg
  additions, format-string rewrites) are applied automatically; judgment
  fixes (factory swaps, print replacements, complex rewrites) are proposed
  and routed to residue for human review.
---

### Maintains

The current set of unsuppressed L-series (logging) conformance findings in
the working tree, as reported by `suite.runner --series L`.

#### violations-logging

The fingerprint-set of all unsuppressed FAILING L-series results.  Extends to
include WARNING results in strict mode.

This facet's fingerprint moves when any L-series finding is resolved (fixed or
suppressed with justification) or when new ones appear.  An unchanged
fingerprint-set across loop iterations is the oscillation signal.

Postcondition (deterministic validator — never render-attested):

> `atlan-application-sdk-conformance detect --repo . --series L` exits 0
> (zero unsuppressed FAILING results) after all remediable findings are
> processed.  In strict mode, additionally: the `atlan/summary.warning` count
> in the SARIF output is 0 (zero unsuppressed WARNING results).

### Requires

- `scope` — repository root path.
- `mode` — `"default"` or `"strict"`.
- `rule_ids` — optional list of exact rule IDs (propagated from the
  top-level entry). Forwarded verbatim into every runner invocation this
  area makes — the loop's detect calls and the suggest-only
  `detect-violations` calls alike — so a `--rule`-scoped run stays scoped
  here rather than silently widening to the whole series at this hop.

### Continuity

Input-driven: re-render when any `*.py` file or `pyproject.toml` under `scope`
changes.  In the Claude Code skill path the skill caller drives re-invocation
on demand rather than watching the filesystem.

### Execution

```prose
call detect-fix-recheck
  scope: scope
  series: "L"
  rule_ids: rule_ids
  mode: mode
  max_attempts: 5
```

### Fix Prescription

_Read by `remediate-finding` when `finding.area == "logging"`._

Consult the finding's `hint` and `message`, then read the actual source lines
around `finding.line` in `finding.file` before proposing a fix.

#### Pre-raise carve-out — one edit clears L004, E005 and L009

A `logger.warning(...)` / `logger.error(...)` inside an `except` that sits
within the three statements before a `raise` in the same block is an **L009
site**, and the same line is usually reported by L004 and E005 as well.  The
test: L009 also reports the line, or, reading the code, the call is one of
the three statements immediately preceding a `raise` in the same statement
list (a `raise` inside a nested `if`/`with` does not count).  A
`raise HTTPException(...)` (fastapi/starlette) is never an L009 site: the
framework answers the request from it without logging it, so the log is the
only server-side record; resolve L004/E005 there as usual.

At an L009 site, **do not enrich the log**: add neither `exc_info=True` nor
the sanitized `sanitize_cause_repr(exc)` / `safe_traceback(exc)` arguments.
Enriching clears L004 and E005 but leaves L009 standing, and the L009 fix
then deletes the line that was just enriched: a block-tier fix gets undone
by a later warn-tier one, churning the same lines through two PRs.  Apply
L009's resolution in the same edit instead, in this order:

1. **Delete the log line** when the exception has an upstream record (L009
   below says what counts; for anything raised out of an `@task` method on a
   v3 SDK worker, the SDK's `activity.ended` ERROR record is that record; on
   a v2 app, confirm the caller logs it).  Deleting it may leave the handler
   as a bare `except ...: raise`; that is fine only because the upstream
   record still holds the failure.
2. **Otherwise downgrade it to a sanitized DEBUG**, binding the redacted
   cause and traceback to locals, and keep the raise: a bare `raise`, or a
   classified typed error raised in its place.

   ```python
   from application_sdk.errors import safe_traceback, sanitize_cause_repr

   try:
       connect()
   except ConnectionError as exc:
       cause = sanitize_cause_repr(exc)
       trace = safe_traceback(exc)
       logger.debug("connect failed: %s\n%s", cause, trace)
       raise
   ```

Never reduce the handler to a bare `raise` without an upstream record, even
when the log line carries nothing the exception does not: on a path whose
caller does not log the exception, that deletes the only record of the
failure.  Keep the sanitized DEBUG instead.

Both of these clear L004, E005 and L009 together: L004 and E005 inspect
only `warning`/`error` calls, L009 matches only `warning`/`error`, and L008
flags only `repr`/`str`/serialisation calls in a DEBUG argument, so the
sanitizer calls do not trip it.  Say in the edit description which of the
two you applied, and for a deletion, what the upstream record is.

#### Credential-boundary contraindication — read before adding `exc_info=True`

The raw exception from a database driver, an HTTP client or an auth call can
embed credentials: a JDBC URL carrying a password, an `Authorization` header
or HMAC, connection properties, an OAuth response body.  `exc_info=True`
serialises the traceback *separately*, so it bypasses whatever redaction the
message itself performs — adding it at such a site **creates a leak that was
not there before**.  A production security review over the fleet remediation
(FND-57) found exactly this shape in five connector repos.

None of this applies at a pre-raise L009 site: there the line is deleted or
downgraded (the carve-out above), never enriched, with or without a
sanitizer.

Before adding `exc_info=True` (L004, and the L005/L017 rewrites that add it),
ask what the caught exception can carry.  If the `try` wraps a connect, an
authenticate, a token refresh, or any request whose URL, headers or body hold
a secret, **do not add it**.  Log through a redaction helper instead:

```python
from application_sdk.errors import redact_secrets, sanitize_cause_repr

logger.error("connect failed: %s", sanitize_cause_repr(exc))
```

**Keep the stack, redacted.** The one-line form above drops the traceback,
which is the defect L004/E005 exist to fix — a postmortem is back to
reproducing the failure against the customer's source. When the stack is
worth having (anything past a single, well-understood connect call), log
the redacted traceback alongside the redacted cause:

```python
from application_sdk.errors import safe_traceback, sanitize_cause_repr

logger.error("connect failed: %s\n%s", sanitize_cause_repr(exc), safe_traceback(exc))
```

`safe_traceback` formats the full chain (frames, `__cause__`, `__context__`)
and runs it through the same redaction as `redact_secrets`, so the frames
survive and the URL userinfo and secret query params do not. It is a
recognised sanitizer name, so the call clears the rule the same way.

**This clears the rule, and needs no suppression** — L004 accepts a log call
whose arguments flow through a sanitizer as a deliberate no-traceback
boundary (`suite/checks/_ast_common/_sanitizers.py`).  Recognition is **by
name**: the callable must contain `redact`, `sanitiz`, `scrub_secret`,
`mask_secret`, `safe_traceback` or `safe_exception` (`safe_exception_frames`),
or the argument must be a variable named
for redacted output (`safe_traceback`, `redacted`, `sanitized`, `masked`,
`scrubbed`).  The `application_sdk.errors` helpers above are public API and
already match; an app-local helper named `clean_message` redacts correctly
and still leaves the finding standing.  Only the log call's own arguments are
inspected, so a sanitizer used elsewhere in the handler does not exempt it.

Never propose an inline `ignore[...]` here: a suppression records that the
rule was skipped, the sanitized form records that the credential was handled.

**ruff BLE001 at a broad credential catch.** BLE001 (in ruff's default rule
set) accepts `except Exception` only when the handler logs with `exc_info`
or re-raises, so the sanitized form above trips it at a broad catch.  Narrow
the `except` to what the `try` actually raises (E004's fix), and the
sanitized log stands as it is.  Where the catch genuinely must stay broad,
leave the site as it is and report it for a person to decide: do not
suppress BLE001.  Do not add `exc_info=True` to quiet BLE001, and do not
re-raise `from exc` for that reason either: the chained cause carries the
raw exception to whichever log prints it next.  If the app selects `TRY` or
`ALL`, TRY400 also flags the sanitized `logger.error(...)`, narrowed or not;
report that site the same way.

**Mechanical rules** (`autofixable = true`, `classification = "mechanical"`):

- **L004 ExceptBlockMissingExcInfoLog** — add `exc_info=True` as a keyword
  argument to the log call inside the except block unless an earlier
  warning/error at the same level or higher in that same handler has already
  logged a sanitized traceback of the same caught exception, inline or through
  a local assigned from it. Later status-only calls that do not expose the raw
  exception need no duplicate trace; a lower-level prior log (a WARNING before
  an ERROR), a sanitized cause alone, a trace for a different exception, or a
  trace from a nested handler does not count.
  `logger.warning("msg")` → `logger.warning("msg", exc_info=True)`.
  If the call already has keyword arguments, append after them.

  **Carve-out — pre-raise logs.** If the call is within the three
  statements before a `raise` in the same block (an L009 site), do not add
  `exc_info=True` and do not switch to the sanitized `safe_traceback` form.
  Apply L009's resolution in the same edit, in this order: delete the line
  when there is an upstream record (which may leave a bare `raise`; never
  reduce the handler to one without that record); otherwise downgrade it to
  a sanitized DEBUG through locals (`cause = sanitize_cause_repr(exc)`,
  `trace = safe_traceback(exc)`, `logger.debug("...%s\n%s", cause, trace)`)
  and keep the raise.  That one edit
  clears L004, E005 and L009 together; enriching clears L004 and E005 only,
  and the later L009 fix deletes the enriched line.  See "Pre-raise
  carve-out" above.

  **Contraindication — redaction boundaries.** Never add `exc_info=True` when
  the call's arguments flow through a redaction helper (`redact*`, `sanitiz*`,
  `safe_traceback`, `safe_exception*`, `scrub_secret*`, `mask_secret*`) or an
  adjacent comment
  says traceback capture is omitted on purpose: driver/API exception text can
  embed credentials (JDBC URLs, Authorization headers, OAuth bodies), and the
  separately-serialized traceback bypasses the redaction the code performs.
  The checker exempts sanitizer-bearing calls; if a finding still appears at a
  commented boundary, route it to residue — do not "fix" it.

- **L007 LoggerCriticalUsage** — rename `.critical(` to `.error(`.  If the
  call site is inside an except block and has no `exc_info` kwarg, also add
  `exc_info=True`.  Outside an except block, rename only.
  `logger.critical("msg")` → `logger.error("msg")`.

- **L015 DictConfigDisableExistingLoggers** — in the dict literal argument
  to `logging.config.dictConfig()`, set `"disable_existing_loggers": False`.
  If the key is absent, add `"disable_existing_loggers": False` as an entry.
  If it is present as `True`, change the value to `False`.

- **L017 LoggerExceptionUsage** — rename `.exception(` to `.error(` and add
  `exc_info=True` if not already present.
  `logger.exception("msg")` → `logger.error("msg", exc_info=True)`.
  If `exc_info=False` is already present, leave it (the caller intentionally
  suppressed the traceback); rename the method only.
  ruff G201 flags the rewritten call and asks for `.exception(...)` back.  Do
  not follow it: confirm the repo's `[tool.ruff.lint]` has
  `extend-ignore = ["G201"]` (L021 requires it) and add it in the same change
  if it is missing.

- **L020 DeprecatedLoggingWarn** — simple rename: `.warn(` → `.warning(`.
  Also handles the module-level form: `logging.warn(` → `logging.warning(`.

**Judgment rules** (`classification = "judgment"`; route to residue):

- **L001 FStringInLogMessage** — rewrite the f-string as %-style.  Move each
  `{expr}` to a positional argument after the format string, replacing it with
  `%s` (use `%r` for repr, `%d` for clearly integer expressions).  For a
  single interpolation this is nearly mechanical; for complex nested
  expressions (conditional, method call, attribute chain) examine context and
  use `%s` with a clear string representation.  Never introduce `.format()`
  or concatenation as the replacement.

- **L002 NonCanonicalLoggerFactory** — swap to the canonical SDK adapter.
  Steps:
  1. Add `from application_sdk.observability.logger_adaptor import get_logger`
     to the import block if not present.
  2. Replace the non-canonical acquisition:
     - `logging.getLogger(name)` → `get_logger(name)`.
     - `structlog.get_logger(...)` → `get_logger(__name__)`.
     - `from loguru import logger` (direct import) → remove the import line;
       add `logger = get_logger(__name__)` at module level.
  3. Remove the now-unused `import logging` / `import structlog` line if no
     other usages remain in the file.
  Classification is always `"judgment"` — the import change affects the whole
  file and requires verifying that no other symbols from the removed import
  are still in use.  The finding is file-level: it sits on line 1, or on the
  first line after a shebang and/or coding line (a coding line 2 also skips a
  plain comment or blank line 1), and a suppression directive
  belongs on that same line.  The rule does not report a nested package whose own
  `pyproject.toml` does not depend on `atlan-application-sdk`; do not add the SDK
  to one to reach the adapter.  Nor does it report a Databricks notebook (first line
  `# Databricks notebook source`), which runs where the SDK is not installed.

- **L005 PrintInProductionCode** — replace `print(...)` with a logger call.
  Choose level from context:
  - Output that describes an error or exception → `logger.error(...)`.
  - Output that looks diagnostic / verbose → `logger.debug(...)`.
  - Default / informational → `logger.info(...)`.
  Rewrite any f-string or concatenation in the print argument to %-style in
  the logger call (applying the L001/L011 transform).  Ensure `get_logger` is
  imported and a module-level `logger` is present; add them if missing.

- **L011 StringConcatenationInLog** — rewrite string concatenation as
  %-style.  Identify alternating segments: literal strings become the static
  parts of the format string; non-literal expressions each become a `%s`
  positional arg.  `logger.info("User " + name + " connected")` →
  `logger.info("User %s connected", name)`.  For `str(expr)` wrappers, drop
  the `str()` call and use `%s` (Python's `%` will call `str()` implicitly).

- **L013 StdlibArbitraryKwargs** — move non-allowlist kwargs into the message
  body.  Allowlist: `{exc_info, extra, stack_info, stacklevel}`.  For each
  non-allowlist kwarg `key=value`: append `key=%s` to the format string and
  move `value` to a positional argument after the existing args.  If the
  message is not already %-style, first rewrite it (applying L001/L011
  transform) before appending context.
  `logger.info("Connected", host=host, port=port)` →
  `logger.info("Connected host=%s port=%s", host, port)`.

- **L021 MissingLoggingLintRules** — add the missing rule IDs to
  `[tool.ruff.lint]` in `pyproject.toml`.  Prefer extending `extend-select`
  (not `select`) to avoid clobbering existing selections.  The missing rule
  IDs are listed in the finding message.  Add them as additional strings in
  the `extend-select` list; create the key if absent.  Example addition for
  G001, G003, G004, T201, LOG009:
  ```toml
  [tool.ruff.lint]
  extend-select = ["G001", "G003", "G004", "T201", "LOG009"]
  ```
  If a category prefix already covers some rules (e.g. `"G"` covers all
  G-rules), add only the genuinely missing individual IDs.

  **Turn `G201` off.** `G201` demands `.exception(...)` over
  `.error(..., exc_info=True)` — the exact inverse of conformance L017
  (LoggerExceptionUsage) — and ruff's default rule set includes it, so a
  config with no `select` key has it on, as does a `select` with `"G"` or
  `"ALL"`.  When the finding names G201, add it to the ignores:
  ```toml
  [tool.ruff.lint]
  extend-select = ["G001", "G003", "G004", "T201", "LOG009"]
  extend-ignore = ["G201"]
  ```
  Then run `ruff check --select G201 .` against the config: it must report
  nothing.  Pin the five rules individually rather than adding `"G"`; a
  repo that already selects `"G"` keeps it and gains the ignore.  Do not
  replace `extend-select` with a narrow `select` to get rid of G201 — that
  silently drops every default rule the repo lints with today.

  **Land it with or after the L001/L011 fixes, not before.** Enabling
  `G004`/`G003` while those findings are still open turns every one of
  them into a pre-commit `ruff` failure, so the L021 edit goes red on its own.
  Run `ruff check --select G003,G004 .` first; if it reports
  anything, fix those call sites in the same change (or order L021 after the
  L-series cleanup). L020 (`logger.warn()`) is ruff G010, which L021 does
  not require, so it does not belong in this pre-scan.

  **Scope `T201` away from tests and CLI scripts.** `print()` in `tests/`
  (pytest diagnostics, a manual `__main__` runner) and in `.github/**/*.py`
  scripts whose stdout is their output is intentional. Do not delete those
  prints; add a per-file ignore (the checker does not read
  `per-file-ignores`, so this still clears L021):
  ```toml
  [tool.ruff.lint.per-file-ignores]
  "tests/**/*.py" = ["T201"]
  ".github/**/*.py" = ["T201"]  # CLI scripts — print() is intentional stdout
  ```
  Run `ruff check --select T201 .` and cover only the directories it actually
  flags outside `app/`.

  **Expect formatter churn when the repo had no `[tool.ruff]` table.**
  Adding the first `[tool.ruff.*]` table makes ruff infer its target version
  from `requires-python`, and `ruff format` may then rewrite unrelated code
  (e.g. multi-context `with a, b:` into parenthesised form). That diff is a
  side effect of the config, not scope creep: keep it, and call it out in the
  PR description as formatting-only.

- **L003 ExtraKwargsWrongFramework** — the call passes `extra={...}`, so the
  context lands in an unindexed nested dict that aggregation queries cannot
  see.  Move every key into the `%`-style message body as a positional
  argument and delete the `extra=` kwarg:
  `logger.info("sync done", extra={"rows": n})` →
  `logger.info("sync done rows=%d", n)`.  No reference app passes `extra={}`
  at all — `atlan-metabase-app app/utils.py`'s `to_epoch_ms` logs
  `"Datetime %r did not match format %r", dt_str, fmt`.  Keep `exc_info`,
  `stack_info` and `stacklevel`; those are not context kwargs.

- **L006 InfoInTightLoop** — per-item `logger.info()` in a large loop emits
  one record per item and drowns lifecycle milestones.  Change per-item calls
  to `logger.debug(...)` and, when the outcome is worth an INFO, keep or add
  one summary after the loop (`logger.info("processed %d assets, %d skipped", total, skipped)`).
  A standalone INFO immediately followed by an unconditional `break` from the
  loop is already an at-most-once terminal summary; keep it there rather than
  moving or demoting it.  So is one followed by `workflow.continue_as_new(...)`,
  which ends the run, unless an enclosing `except` could catch it.  A throttled
  progress INFO stays too: `n % N == 0`, `n % N < step` where the loop does
  `n += step`, an elapsed-time test, or `if seen >= EVERY:` whose body resets
  `seen` to 0.  Define `EVERY` in the same module: the check has to read its value,
  and an imported one still fires.  An INFO at the end of a conditional branch immediately
  followed by an unconditional `return` from the same function is also terminal;
  this does not apply when a `finally: continue` overrides the return.  Plain
  expressions, assignments, and `if`/`with` blocks that contain no `break`,
  `continue`, `return`, `raise`, `try`, nested loop or nested scope (`def`/`class`) may sit between that INFO
  and the `return` (a follow-up `if missing: logger.warning(...)` is fine).  A break
  summary can repeat in an unbounded enclosing loop, while a return exits the
  function.  A completion summary in the `else` suite of the outermost active
  `for`, `async for` or `while` loop runs at most once on natural exhaustion (and
  is skipped after `break`).  An inner-loop `else` under an unbounded outer loop
  repeats and is still per-item.  Mirror `atlan-metabase-app
  app/extracts/process.py`, where the per-dashboard skip inside `process_assets`
  logs at DEBUG.  Do not simply delete a per-item call: the record is still
  wanted at DEBUG.  A throttled progress log is already a milestone and is
  not reported: an INFO in the body of an `if` inside the loop whose test is
  a modulo counter (`if count % 1000 == 0:`) or an elapsed-time threshold
  (`if time.monotonic() - last_log >= 600:`), optionally `or`-ed with an `==`
  final check (`or completed == total`).  The `else` of such an `if` is still
  per-item, and so is an `or`-ed per-item filter: an `==` against a string,
  `None` or `bool` literal or a field of the loop item
  (`or item.status == "failed"`), or a time difference read from the loop item
  itself (`now - ts > 5` for `ts` in the loop).

- **L008 UnguardedExpensiveDebug** — an argument to `logger.debug()` is
  computed before the call, so it runs at every level.  Prefer making the
  argument cheap and letting `%`-style defer the interpolation
  (`logger.debug("payload %s", obj)` rather than
  `logger.debug("payload " + json.dumps(obj))`); where the expression is
  genuinely costly — a `json.dumps` of a large structure, a joined
  comprehension — wrap the call in `if logger.isEnabledFor(logging.DEBUG):`.
  `atlan-mysql-app app/client.py`'s `provide_token` shows the cheap form:
  `"IAM token refreshed for connection (length: %d)", len(token)`.

- **L009 WarnThenRaiseDuplication** — a bare `logger.warning()` or
  `logger.error()` statement sits within three statements of a `raise`, so the
  same failure is recorded twice: here, and again wherever the exception is
  finally handled.  The cost is inflated error counts on the dashboard, not a
  lost record.

  **Deleting the log line is the ideal end state and the wrong default.**  It
  is only correct if the exception really *is* recorded upstream — and these
  same repos carry open E002/E004/E007/E014 findings, which are precisely
  handlers that swallow without logging.  Delete into one of those and the
  failure becomes invisible, with every gate still green: no test covers it,
  and `no_new_findings` will not see it because the swallow was already there.

  So establish the caller first.  **If you can show the exception is logged
  upstream**, delete the call.  "Logged upstream" means the handler that
  catches this type logs it with the traceback: `exc_info=True`, or the
  sanitized-traceback form (`safe_traceback(exc)`, see the credential section
  above).  That is the shape `atlan-metabase-app app/connector.py`'s
  `transform_data` has, raising `MissingTypenameInputError` with no log line
  before it (as does `_build_client` for `MetabaseCredentialInputError`).

  **On a v3 SDK, anything raised out of an `@task` method has an upstream
  record.**  The SDK's activity log interceptor, which every v3 worker installs, catches every
  exception that leaves an activity and logs an `activity.ended` record at
  ERROR with `exc_info=True`
  (`application_sdk/execution/_temporal/interceptors/log.py`).  Every v3 SDK
  has an equivalent record: before 3.6.0 the default worker installed a
  failure-logging interceptor that logged "Temporal activity failed" at ERROR
  with `exc_info=True`.  On a v2 app, establish the caller as for any
  non-activity path.  The one
  exception is a preflight-gate block, which it logs at WARNING without a
  traceback.  So when the `raise` propagates out of the task (nothing between
  it and the task boundary catches and swallows it), deleting the pre-raise
  log loses nothing.  **Non-activity paths have no such record.**  For a
  handler method, preflight, or a helper called from them, check that the
  caller really logs the exception; if you cannot show it, keep a sanitized
  DEBUG.

  **If you cannot** show an upstream record (no handler in the repo, or the
  handler swallows), do not delete: **downgrade the level** to
  `logger.debug(...)`, passing the exception only through
  `sanitize_cause_repr(exc)` / `safe_traceback(exc)` bound to locals, never
  raw `exc` or `exc_info=True`.  The rule matches only `warning` and `error`,
  so a DEBUG line clears the finding, stops inflating the error count, and
  keeps the local detail for whoever debugs it.  The sanitized DEBUG also
  clears L004 and E005 at the same site, which inspect only `warning`/`error`.

  Keep the line at its current level only when it carries context the
  exception genuinely cannot (a loop index, the URL being retried) — then the
  honest fix is to move that context into the exception and delete the log.
  Say in the edit description which of the three cases you found.

  The checker already exempts the provable form of that context, so a log
  that matches it is never reported: outside any `except` handler, a log
  whose non-constant value arguments share no name or attribute with the
  arguments of the `raise Err(...)` right after it (`logger.error("bad
  connection: keys=%s", list(connection.keys()))` before
  `raise RequestInvalid("Connection is missing required properties")`).
  Inside a handler the same line is still an L009 site, and the pre-raise
  carve-out above applies unchanged.

  A `raise HTTPException(...)` from fastapi or starlette is exempt wherever it
  sits, handler or not: the framework turns it into a response and never logs
  it, so the line before it is the only server-side record.  Keep that log.

- **L010 CredentialInLogOutput** — BLOCK, and a security finding.  Log the
  credential's *name* or *type*, never its value: drop the offending argument
  or replace it with a non-secret descriptor
  (`logger.info("using credential %s", cred_name)`), and never a length, a
  prefix or a mask of the value itself.  `atlan-mysql-app app/client.py`'s
  `get_iam_role_token` logs the role ARN, host and user, reports the external
  ID only as `bool(external_id)`, and never logs the token's value.  **Always route to residue and never auto-apply**, whatever
  the mode: a human confirms every credential-shaped change.

  **Resource identifiers named `*_token` are not credentials — do not delete
  them from logs.**  Some source APIs call their resource ids tokens (Mode's
  `report_token`, `collection_token`: the slugs in its public URLs).  The
  checker already stays silent on a `<noun>_token` the same function
  interpolates as a URL path segment (`f"/reports/{report_token}/queries"`), so
  a finding that remains on such a name means the function logs it without
  using it as a path.  The human confirms it is an id, not a secret; then keep
  a non-token descriptor in the line (the resource's *name*) and drop the id
  only if the name carries enough to debug with.  Never rename the variable
  to dodge the suffix match (`report_token` → `report_id`): that moves the
  measurement, not the risk.

- **L012 StdlibExtraReservedKeyCollision** — BLOCK.  A key in `extra={}`
  collides with a stdlib `LogRecord` attribute (`message`, `module`, `name`,
  `args`, …), which raises `KeyError` inside `Logger.makeRecord()` and crashes
  the caller — this is a live runtime break, not a style point.  Rename the
  key (`module` → `source_module`), or better, move the context into the
  `%`-style body as L003 prescribes and drop `extra=` entirely.
  `atlan-openapi-app app/api_client.py`'s `_parse_zip` passes the ZIP member's
  `name` positionally (`"extracted spec from ZIP file=%s", name`) rather than as
  `extra={"name": ...}`; the SDK adaptor
  (`application_sdk/observability/logger_adaptor.py`) injects the Temporal
  context itself.

- **L014 StructlogEventKwargOverwrite** — a structlog call passes `event=`,
  which *is* structlog's message key, so the domain value silently replaces
  the log message.  Rename the domain field (`event=` → `event_type=` or the
  name the payload actually means).  structlog is not a dependency of any
  reference app; `atlan-metabase-app app/api_types.py` uses the one canonical
  `get_logger` factory, which is the end state to migrate toward.

- **L016 BasicConfigNoopAfterFirstCall** — `logging.basicConfig()` is called
  more than once across the repo, and every call after the first is a silent
  no-op, so which configuration wins depends on import order.  Remove the
  app's calls: the SDK runtime owns handler configuration exactly once.
  `atlan-openapi-app app/run_dev.py` boots the runtime and calls it never.
  If a script genuinely runs outside the SDK runtime, consolidate to a single
  call in that entrypoint and say so in the edit description.

- **L018 KwargsInApplicationLogCalls** — arbitrary kwargs on an application
  log call land in an unindexed blob and never reach the message a reader
  greps.  Append each to the `%`-style template and pass the value
  positionally: `logger.info("connected", host=h, port=p)` →
  `logger.info("connected host=%s port=%d", h, p)`.  Mirror
  `atlan-metabase-app app/connector.py`'s `filter_data`
  (`"filter_data: include=%s, exclude=%s"`).  `exc_info`, `stack_info` and
  `stacklevel` are allowed and must be left alone.

- **L019 DiscardedBindResult** — `logger.bind(...)` returns a *new* bound
  logger and the result is thrown away, so the context is never attached.
  Assign it and use the bound logger for the calls that need the context
  (`log = logger.bind(run_id=rid)`).  Where the context is already injected by
  the SDK adaptor — workflow and run correlation always is — the honest fix is
  to delete the `bind()` call instead; no reference app calls it, and
  `atlan-metabase-app app/handler.py` uses the module-level logger directly.

- **L022 HandledFailureLoggedAtError** — a `logger.error()` sits in an
  `except` handler that has no `raise`, no process-exit call, and no return of
  a failure result (a call or dict carrying `success=False`,
  `status=<Enum>.FAILURE|FAILED|ERROR`, any `status=AuthStatus.<member>` other
  than `SUCCESS` (the SDK contract's `is_success` is False for each), or a 5xx
  `status_code`, written `500`, `status.HTTP_500_INTERNAL_SERVER_ERROR` or
  `HTTPStatus.INTERNAL_SERVER_ERROR`). A
  call to a module-level helper, bound nowhere else in the module, counts only when its
  sole normal return is such a failure result; an `async` helper counts only
  when awaited. A nonzero integer status counts only when every call of the
  enclosing function sends its result to a process exit, such as
  `raise SystemExit(asyncio.run(main()))`; plain `return 1` remains a
  sentinel. Otherwise the code recovered and the customer
  log view — which filters at ERROR — shows a failed run that did not fail.
  Change `.error(` to `.warning(` and keep
  every argument, `exc_info=True` included (L004 still applies):
  `logger.error("close failed", exc_info=True)` →
  `logger.warning("close failed", exc_info=True)`.  Mirror
  `atlan-openapi-app app/api_client.py`'s `_parse_zip`, which logs an
  unparseable ZIP entry at WARNING and moves on.  Leave the level alone and
  fix the return instead when the handler should have reported the failure:
  if E007 or E020 also fires on the handler, apply that fix first — a handler
  that now raises or returns a failure result (`atlan-mysql-app
  app/handler.py`'s `test_auth` returns `AuthOutput(status=AuthStatus.FAILED,
  ...)`) keeps its ERROR and clears L022.  When the handler records the
  failure and the run fails later (the exception is collected and raised
  after other work completes), or the failure loses data the run cannot
  recover, keep ERROR and route the site to residue with a suggested
  `# conformance: ignore[L022] <why the operation failed>` directive.

**Suppress outcome (strict mode only, WARNING-tier findings)**:

When `mode == "strict"` and `finding.disposition == "warning"`, the model may
propose a suppression instead of a fix if it judges the pattern a legitimate
exception for this specific site (e.g. an L005 `print()` inside a
`__main__` guard that the checker could not statically detect as exempt, or an
L006 loop that is provably bounded to ≤10 items via a literal collection).
The suppression edit is an inline directive on the line above the violation:

```
# conformance: ignore[LXXX] <concise justification, 8–40 words>
```

The justification must describe *why* the pattern is acceptable here, not
merely that the rule is being suppressed.  Route every suppression to residue
for human audit regardless.
