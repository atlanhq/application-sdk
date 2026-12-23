# Symbols: Removal and Rename Process

The counterpart to [`env-vars.md`](env-vars.md), for the same reason and with a
sharper failure mode.

When you remove or rename an env var the SDK reads, a deployment still setting
the old name silently no-ops — bad, but the process survives. When you remove or
rename a **symbol**, every app that imports it stops importing at all. There is
no degraded mode: `ImportError` at collection, CI red across the fleet, on the
next routine lock refresh, with no warning anyone could have read beforehand.

That is not hypothetical. SDK 3.36.0 shipped
[#3685](https://github.com/atlanhq/application-sdk/pull/3685), which reshaped
`application_sdk/execution/_temporal/preflight_gate.py`. Nine names went away
with no deprecated aliases and no removal-version notice, and fifteen connector
repos stopped collecting tests (FND-2388).

The interesting part of that incident is that #3685 followed the deprecation
discipline everywhere *except* module-level Python symbols. It kept
`PREFLIGHT_GATE_MODE_ENV` as an import shim. It added `ATLAN_PREFLIGHT_GATE_MODE`
to `_REMOVED_ENV_VARS` exactly as `env-vars.md` prescribes. It gave the
behaviour change a `DEPRECATED_FAIL_OPEN_REMOVED_IN = "3.40.0"` horizon. It even
added a `__deprecated_members__` entry to `PreflightStatus`. So this was not
ignorance of the rule — there was a written, enforced process for removing an
**env var** and no equivalent for removing a **symbol**. This document is that
equivalent.

---

## The rule

> **You may not remove a name that was not already marked deprecated in the
> previous release.**

That is the whole policy, and it is checked mechanically by
`.github/scripts/check_symbol_removals.py` (the **Symbol Removal Check**
workflow), which compares the importable surface at `HEAD` against the surface
at the last stable `v*` tag.

> **Status: blocking, through SDK Gate.** `sdk-gate.yaml` runs
> `Symbol Removal Check` on every pull request and merge-queue entry, and the
> required `SDK Gate` check fails when it fails. A PR that removes an
> un-deprecated public name cannot merge until it restores the name as a
> deprecated alias or declares the break (see
> [Deliberate breaks](#deliberate-breaks)). It ran advisory from 2026-09-19:
> FND-4653 documented it as a required check but changed only the docs, so a
> red run still did not stop a merge until FND-5739 put it under SDK Gate.
>
> `.github/scripts/tests/test_required_contexts.py` holds the docs to this: it
> fails when a doc calls a check required that neither the `main` ruleset
> (its checked-in `REQUIRED_CONTEXTS`) nor SDK Gate blocks on.

Note what the rule does *not* say. It does not say "do not remove things" — the
SDK has to be able to shed surface. It says removal is a **two-step** operation
with a release boundary in the middle, exactly like every env var removal already
is.

Note also what you do **not** have to maintain: there is no registry of excused
removals, no allowlist, no annotation file. Turning a name into a deprecated
alias keeps the name *present in the tree*, and the gate is satisfied by its
presence. The excuse cannot drift away from the code, because the excuse **is**
the code.

### What the gate does not cover

It guards the **shape** of the surface, not its semantics. It does not compare
default *values* — changing `mode: PreflightGateMode = PreflightGateMode.SOFT`
to `mode: PreflightGateMode | None = None` produces no finding, because the
parameter still exists and still has a default. Nor does it see a changed return
type, a narrowed exception contract, or any behavioural change behind an
unchanged signature.

That is deliberate: the SDK changes defaults often and on purpose, and a gate
that argued about every one would be noise nobody reads. But treat it as a blind
spot, not as coverage. A default-value change alters behaviour for every caller
who never passed the argument, and a green run means only that no name vanished
and no signature narrowed — never that the behaviour is unchanged.

The [override check](#overridable-methods) is the exception: for methods apps
override, it does compare defaults and return types.

---

## How to deprecate, by symbol kind

Three markers, because Python gives a decorator nothing to attach to in two of
the three cases. All three are machine-readable: the conformance suite's
`gen-deprecations` scan records them into `deprecated_symbols.json`, which ships
with the conformance package, which every app's CI already runs. So a correctly
marked deprecation turns into a fleet-wide **B001** nudge with zero per-app work
— carrying your own migration text.

`application_sdk._deprecation` holds the SDK's helpers for all of them:
`deprecated` (re-exported from `typing_extensions`), `deprecated_module_getattr`
and `warn_deprecated`. Write removal versions as a full `X.Y.Z` (`4.0.0`, not
`4.0`).

### A function, method or class → `@deprecated`

```python
from typing_extensions import deprecated

@deprecated(
    "resolve_gate_attempts is deprecated; use gate_attempts, which returns "
    "(attempts, complaint) and leaves the logging to its caller — will be "
    "removed in v3.40.0."
)
def resolve_gate_attempts(raw: object) -> int:
    """Resolve an app's declared gate attempts.

    .. deprecated:: 3.37
        Use :func:`gate_attempts`. Will be removed in v3.40.0.
    """
    attempts, complaint = gate_attempts(raw)
    if complaint:
        logger.warning("preflight_gate_max_attempts: %s; using %d", complaint, attempts)
    return attempts
```

Keep the body working by delegating to the replacement. An alias that raises is
not an alias — it is the same break with a better error message, and it belongs
in a `feat!:` commit (see [Deliberate breaks](#deliberate-breaks)).

Use the decorator rather than a `warnings.warn` in the body: type checkers only
see the decorator. The manifest still records a public def whose *first*
statement (after the docstring and any local imports) is an unconditional
`DeprecationWarning`, so a hand-written one is not lost to B001. A warn behind
an `if`, or later in the body, deprecates a parameter or a mode and is not
recorded as the def itself — see the parameter section below.

### An enum member → `__deprecated_members__`

A decorator cannot reach a member: it is an assignment in a class body.

```python
class DataframeType(str, Enum):
    __deprecated_members__: ClassVar[dict[str, str]] = {
        "daft": "DataframeType.daft is deprecated; use DataframeType.pandas — "
                "will be removed in v4.0.0.",
    }

    pandas = "pandas"
    daft = "daft"
```

The dunder name keeps `EnumMeta` from reading the mapping as a member, and the
`ClassVar` annotation marks it as class metadata for ruff's RUF012. See
`application_sdk/common/types.py`.

### A module-level constant → `_DEPRECATED_CONSTANTS` + `deprecated_module_getattr`

A constant can carry neither marker above, so the vehicle is a module
`__getattr__` (PEP 562). It fires on *access*, so an app that never touches the
name pays nothing, and the warning names the caller's own line rather than this
module's import. Build it with the shared factory in
`application_sdk._deprecation`; do not hand-write one.

```python
from typing import TYPE_CHECKING

from application_sdk import _deprecation

#: name -> (replacement, why). The factory formats each entry into one notice:
#: "<name> is deprecated; use <replacement> instead — <why>. Will be removed
#: in v<remove_in>."
_DEPRECATED_CONSTANTS: dict[str, tuple[str, str]] = {
    "UNVERIFIABLE_CHECK_NAME": (
        "application_sdk.handler.contracts.UNVERIFIABLE_CHECK_NAME",
        "the same constant, at the module that now owns it",
    ),
}

if TYPE_CHECKING:
    # __getattr__ can only be typed -> object; this restores the real type for
    # type checkers without binding the name at runtime.
    UNVERIFIABLE_CHECK_NAME: str

__getattr__ = _deprecation.deprecated_module_getattr(
    __name__, _DEPRECATED_CONSTANTS, remove_in="4.0.0"
)
```

By default the value is imported from the replacement's dotted path, which fits
a name that moved. Pass `resolve=` when it does not: a function from the name to
its value, `_deprecation.lazy_resolver(_LAZY)` for a `_LAZY` map of
`(module, attribute)`, or a lambda returning a private binding. A module whose
`__getattr__` also serves lazy exports passes them as `fallback=`; a name in the
table warns, and any other name goes to the fallback without a warning. A table
value may also be a complete notice string, for a name with nothing to replace
it; it is emitted qualified by the module name.

Four constraints make this readable by the tooling, and all four matter:

- The mapping must be named **`_DEPRECATED_CONSTANTS`** and be a dict literal at
  module level. Both the surface gate and `gen-deprecations` read its keys
  statically.
- **`__getattr__ = …deprecated_module_getattr(…)`** must be a plain module-level
  assignment. The mapping alone serves nothing; recording its keys without the
  shim would tell apps a name is importable when accessing it raises
  `AttributeError`.
- **`remove_in` is a string literal** and a full `X.Y.Z`. B002/B003 read the
  removal version from it, and the factory rejects `"4.0"`.
- Do **not** also re-export the old name at module scope. A real binding resolves
  before `__getattr__` ever runs, so the alias never fires and the consumer gets
  no migration signal at all.

`tests/unit/test_deprecation.py` fails if a module next to a
`_DEPRECATED_CONSTANTS` table defines `def __getattr__` itself.

#### Two removal versions in one module

A module has one table and one `remove_in`. When it already serves aliases
with one horizon and you deprecate more names with another, do not move
`remove_in`: that changes the date on every name already in the table. Write
each new entry as one complete notice string that names its own version:

```python
_DEPRECATED_CONSTANTS: dict[str, _deprecation.DeprecatedName] = {
    "GATE_RETRY": (  # takes remove_in below
        "gate_retry_policy(GATE_ATTEMPTS_DEFAULT)",
        "the policy built from an app's declared attempts",
    ),
    "GATE_BLOCKING_CATEGORIES": (  # one string, not a tuple
        "GATE_BLOCKING_CATEGORIES is deprecated; use "
        "application_sdk.preflight.policy.BLOCKING instead — the gate's "
        "published category policy (FND-4100). Will be removed in v4.0.0."
    ),
}
```

`gen-deprecations` keeps a notice's own removal version and adds `remove_in`
only to a notice that has none. A string entry has no dotted replacement, so
the factory cannot import the value from it: list each such name in a `_LAZY`
map of `(module, attribute)` and resolve it with
`_deprecation.lazy_resolver(_LAZY)`. The symbol gate reads the same map to
follow each name to its definition. `execution/_temporal/preflight_gate.py`
does both (FND-4122).

### A deprecated parameter, default or mode → `warn_deprecated`

A way of calling something is not a symbol, so no marker above applies. Warn
where the deprecated path runs, through the same helper the factory uses:

```python
from application_sdk import _deprecation

if raise_on_error is None:
    _deprecation.warn_deprecated(
        "get_deployment_secret() without raise_on_error",
        "raise_on_error=True for a typed SecretStoreError",
        "4.0.0",
        note="it returns None for a store failure as well as a missing key",
    )
```

Its `stacklevel` means what it means to `warnings.warn` called from the same
place. B002/B003 rebuild the notice from the literal arguments, so pass them as
literals; put the run-time detail (the class, the value, the app) in `note`.
It returns the notice it emitted, so a site that pairs the warning with a
logged WARNING logs that same text:

```python
message = _deprecation.warn_deprecated(
    "DatabaseSpec.connector_config_name",
    "the connector_config_name ClassVar of the test class",
    "4.0.0",
    note=f"{type(self).__name__}: drop it from database_spec()",
    stacklevel=3,
)
logger.warning("%s", message)
```

Do not write a new `warnings.warn(..., DeprecationWarning)` in `application_sdk/`.
`tests/unit/test_no_hand_rolled_deprecation_warnings.py` fails on one; its
list of older hand-written sites only shrinks.

#### Deleting a deprecated parameter at its horizon

The Symbol Removal Check lets you delete a parameter that the base release
deprecated this way. It reads the deprecation from the base release's source.
A parameter counts as deprecated only when one notice
(`warn_deprecated(...)` or `warnings.warn(..., DeprecationWarning)`) meets
both conditions:

1. **It runs only when the caller passed the parameter.** The notice sits under
   an `if` whose whole test is false at the parameter's own default: either
   `<param> is not <default>`, comparing against the same expression as the
   default (`p=None` with `p is not None`, or `p=_UNSET` with `p is not
   _UNSET`), or a bare `<param>` whose default is a falsy literal (`None`,
   `False`, `0`, `""`). A notice inside a `lambda` or generator expression
   doesn't count, because it runs only if something calls it later.
2. **It names the parameter as a whole word.** For `warn_deprecated`, that is
   the first argument (`name`). For `warnings.warn`, it is the message. The
   replacement and the note do not count, because they name what to use
   instead.

```python
if state_store is not None:
    _deprecation.warn_deprecated(
        "create_app_handler_service(state_store=...)",
        "DaprCredentialVault",
        "4.0.0",
        note="the parameter is ignored",
    )
```

Anything else gets no excuse:

- A notice under `if <param> is None:` deprecates *leaving the parameter out*
  (the `raise_on_error` example above). Callers were told to start passing the
  parameter, so it stays.
- A notice under `if <param> is not None and <more>:` deprecates one form of
  the value. The parameter stays.

Only deleting the parameter is excused. Making a deprecated parameter
keyword-only or positional-only, or removing its default, still blocks: until
the parameter is gone, existing calls must keep working. Each deleted
parameter is excused only on the symbols that carried the notice in the base
release, including the package re-exports of those symbols.

A docstring `.. deprecated::` on the parameter adds nothing here. The gate and
the manifest read the notice in the code, not the docstring.

---

## Every notice names a replacement and a removal version

Not style — enforced. **B002** flags a notice missing either, and **B003** flags
one whose stated removal version the SDK has already passed. Pick a horizon far
enough out that a connector on a quarterly upgrade cadence actually sees the
warning; the preflight-gate aliases used `v3.40.0` against a `3.37` deprecation,
which is a reasonable default shape.

When the horizon arrives, delete the alias. The surface gate stays quiet, because
the base release it compares against had the name marked.

---

## Private symbols are not covered by any of this

An underscore-prefixed module or name carries **no** compatibility promise, and
nothing in this document applies to it. Rename and delete freely.

That is a decision, recorded on FND-2388, not an accident. The alternative —
treating whatever the fleet happens to import as public — would freeze
`application_sdk/execution/_temporal/` permanently because fifteen repos reached
into it, and would tax every internal refactor thereafter.

The boundary was always declared. The capability manifest generator skips
`_`-prefixed module paths by construction, which is why
`docs/agents/sdk-capabilities.md` has never listed a single `preflight_gate`
symbol. Python simply enforces none of it: a leading underscore is a convention
with no runtime meaning, and `from pkg._private import thing` works exactly as
well as any other import. So the enforcement is **B008 `PrivateModuleImport`**,
which runs in consumer apps and flags any import or attribute use reaching an
`_`-prefixed module or name the app does not own — in `tests/` as much as in
`app/`, because all fifteen repos FND-2388 wedged broke in `tests/`.

**B008 is not SDK-specific, and deliberately so.** The SDK is where this bit us,
but nothing about the failure was particular to it: `pandas._libs`,
`daft.io.iceberg._iceberg` and `temporalio.api._grpc` are all exactly as free to
change under an app, with the same absence of warning. An app sits at the leaf
of the dependency chain — everything it imports belongs to somebody else — so
the rule is "nothing foreign and private", not "nothing of the SDK's". Measured
across 37 connector repos: 138 findings, 125 of them SDK and 13 other
third-party.

An app's **own** privates are never flagged. It publishes no surface and owes no
compatibility promise, so how it organises its internals is its own business.

That asymmetry is why B008 is the only app-side piece of this standard.
Everything else here — the deprecation markers, the manifest, the removal gate —
is a promise made by whoever *owns* a surface. An app owns none, so it has
nothing to deprecate and no manifest to keep.

The two halves are a pair, and the split is the design:

| | Public name | Private name |
|---|---|---|
| **SDK deletes it** | Surface gate **blocks** the PR | Surface gate **reports** it, never blocks |
| **App imports it** | Fine | **B008** reports it |

The SDK keeps the right to change its internals; apps get told, once, to stop
depending on them.

Where an app genuinely needs something only a private symbol provides, that is a
gap in the package worth raising — not routing around. Say so in the
suppression: `# conformance: ignore[B008] no public equivalent — tracked in
<issue>`.

---

## A module's surface is its `__all__`

Every public module under `application_sdk/` (outside `testing/`) declares
`__all__`, and `tests/unit/test_module_all_declared.py` fails one that does
not. `__all__` lists what the module defines on purpose: its classes,
functions and constants, plus any re-export it keeps deliberately.

This matters to the gate. A module **without** `__all__` publishes every
`application_sdk` import it binds, so moving code out of it, or tidying an
import, reads as a removal. A module **with** `__all__` publishes only its
definitions and the names `__all__` lists. Its other imports are
implementation details, and you may drop them freely.

FND-4259 added `__all__` to the 190 public modules that had none. About 1,000
imported names dropped out of the surface:

- **No importer anywhere.** A sweep of every non-archived atlanhq repo found
  no importer for nearly all of them. They still import today. The gate reported
  them as advisory (below), and from the next release on they are not surface.
- **Imported by apps, kept declared.** Fifteen stay listed in `__all__`. Nine
  are re-exports their module keeps on purpose: each is marked in the source,
  served by its package, or pinned by a test (`contracts.types.MaxItems`,
  `credentials.utils.parse_credentials_extra`). The other six share a name with
  an export of a parent package (`errors.base.FailureCategory` and
  `errors.FailureCategory`, `contracts.storage.FileReference` and
  `contracts.FileReference`). B001 matches `from <package> import X` against
  a deprecated `X` in any submodule of that package. A deprecated alias in the
  submodule would therefore flag the canonical package import in every app.
- **Imported by apps, deprecated.** Ten names became `_DEPRECATED_CONSTANTS`
  aliases of their home, removed in v4.0.0. They are listed in
  `docs/upgrade-guide-v3.md` under "Names a module only imported".

Before you deprecate a name a module only imports, check that no parent
package exports the same name, for the B001 reason above.

The gate tells the two `__all__` cases apart:

- A module that had **no** `__all__` at the base release, and now declares one
  that leaves out an import it still binds, gets an **advisory** finding
  (`undeclared`). The name still imports, so nothing breaks. This is how a
  module states its surface for the first time.
- A module that **already** declared `__all__` gets no such pass. Taking a name
  out of an existing `__all__` is a blocking removal, even if the import stays.
  Otherwise "unlist it now, delete it next release" would remove a declared
  name with no deprecation cycle.

When you add a module, give it an `__all__`. When a split leaves a module
re-exporting what moved out, decide whether that re-export is surface. If it
is, list it in `__all__`. If it is not, leave it out.

---

## Deliberate breaks

Sometimes an alias is genuinely impossible, or the symbol is so new that nobody
can have adopted it. Those are allowed. They just have to be *declared*, so the
release automation prices them correctly:

```
feat!: drop the legacy gate contract

BREAKING CHANGE: resolve_gate_attempts is removed; use gate_attempts.
```

`release-version-bump.yaml` reads conventional commits (`feat` → minor, `fix` →
patch, `!` / `BREAKING CHANGE` → major). #3685's subject was a plain
`fix(preflight):`, which is how a fleet-breaking change rode out on a minor bump
with no changelog breaking note. A declared break relaxes the surface gate's
blocking findings to advisory. An override break also needs a Migration section in the PR
body (see [Overridable methods](#overridable-methods)).

Put the `!` in the **PR title**. This repo squash-merges with the title as the
commit subject and a blank body, so the gate reads only the title's first line:
on the PR, and in the merge queue, where it reads the squash commit's subject
(the title plus ` (#N)`). A `BREAKING CHANGE:` trailer in the PR body alone does
not declare the break.

Declaring a break is a real decision with a real cost — a major bump gates every
consumer's upgrade. Prefer the alias.

---

## Overridable methods

Connector apps subclass a handful of SDK classes and override their methods:
`BaseClient`, `BaseSQLClient`, `Handler`, `DefaultHandler`, `App`,
`BaseMetadataExtractor`, `SqlMetadataExtractor`, `SqlApp` and
`QueryBasedTransformer`. The list, with the fleet evidence for each, is
`.github/scripts/override_surface.json`. For these, a caller-safe change can
still break every override. 3.63.0 added a keyword-only
`follow_redirects: bool = False` to `BaseClient.execute_http_get_request`. No
call broke, but every app that overrode the method failed pyright
(`reportIncompatibleMethodOverride`) on its next SDK bump.

So the Symbol Removal Check also compares, against the last release, every
public method (except `__init__`) that a listed class has, inherited methods
and each `@overload` included. Each of these fails it:

- a new parameter of any kind, with or without a default;
- a removed or renamed parameter;
- a changed parameter kind, or reordered positional parameters;
- a default that appears, disappears or changes value;
- a parameter type that widens (`str` → `str | None`);
- a return type that narrows (`X | None` → `X`);
- a switch between sync and async, or between instance, static, class and
  property methods.

Adding a method, editing a docstring or the body, narrowing a parameter type and
widening a return type pass. A type rewrite the AST cannot rank (`Any` →
`object`, a type → a `TypeVar`) passes too, so a green run is not a type check.

Prefer not to break overrides: add a new method, or a setting on the class,
instead of a parameter. If the break is deliberate, it needs **both**:

1. a `!` in the PR title (see [Deliberate breaks](#deliberate-breaks)), which
   cuts a major and makes the generated CHANGELOG list the change as
   **BREAKING:** with a link to the PR; and
2. a `## Migration` section in the PR body that, for each break the check
   reported, names the method **with its class** (`BaseClient.close`, not
   `close`: `BaseSQLClient.close` is a different method) and what changed in it
   (each parameter involved; for a change with no parameter, the new return
   type, `async`, or the new binding), and says how an overriding app updates
   its signature. A note that names only the method fails the check: it gives
   apps nothing to act on.

```
feat(clients)!: let execute_http_get_request follow same-host redirects

## Migration

BaseClient.execute_http_get_request takes a new keyword-only
`follow_redirects: bool = False`. Apps that override it add the same
parameter to the override (all overloads) and pass it through to `super()`.
```

In the merge queue the PR body is gone, so there the `!` title alone passes;
the PR run has already required the Migration section.

When apps start overriding methods of another SDK class, add it to
`override_surface.json` with its evidence. If a listed class moves or is
renamed, update its entry: the check stops with exit code 2 rather than silently
dropping a class it cannot find.

---

## Checklist when removing or renaming a symbol

1. Add the deprecation marker for the symbol's kind (above), with a replacement
   and a removal version in the notice.
2. Keep the old name working by delegating to the replacement.
3. Regenerate the deprecated-symbol manifest so B001 fans it out:
   ```sh
   uv run atlan-application-sdk-conformance gen-deprecations
   ```
   (`packages/conformance/tests/test_deprecations_manifest.py` fails your PR
   until you do.)
4. Refresh the capability manifest if the symbol is public:
   ```sh
   uv run poe regen-capabilities
   ```
5. Confirm the surface gate is clean:
   ```sh
   python3 .github/scripts/check_symbol_removals.py check --repo .
   ```
6. Update any docs that reference the old name, and mention the deprecation in
   the PR description so it lands in the changelog. Once the manifest lists the
   name, the `check-docs-deprecated-imports` pre-commit hook fails every
   Markdown code example that still uses it (`docs/standards/documentation.md`).
7. When the removal version arrives, delete the alias and its manifest entry in
   one PR. For a parameter, delete the parameter and its notice together (see
   [Deleting a deprecated parameter at its
   horizon](#deleting-a-deprecated-parameter-at-its-horizon)).

## Checklist when the gate fails your PR

Read the job summary — it lists every name, with the tier.

- **Blocking, and you meant to keep compatibility** → add the alias (step 1
  above). This is the normal outcome.
- **Blocking, and the break is deliberate** → declare it in the commit subject.
- **An override break** (`BaseClient.execute_http_get_request — new parameter
  ...`) → keep the signature if you can; otherwise declare the break in the PR
  title and add a `## Migration` section to the PR body that names the method
  with its class and the parameters (or new return type) the finding lists
  (see [Overridable methods](#overridable-methods)).
- **Advisory** → nothing is required. It is telling you an SDK private that some
  app may be importing has gone; B008 is what moves those apps off it. An
  advisory `undeclared` finding means a module's first `__all__` left out an
  import it still binds (see [A module's surface is its
  `__all__`](#a-modules-surface-is-its-__all__)).
- **You believe it is a false positive** → say so on the PR rather than working
  around it. The gate has no suppression mechanism on purpose; a surface gate
  you can silence per-line is a surface gate that gets silenced.
