"""Backwards-compatibility / deprecation rule definitions (B-series).

The B-series governs the *deprecation lifecycle* across the fleet — both sides of
it:

* **Consumer side (B001, scope ``app``)** — an app keeps using an SDK symbol the
  SDK has marked deprecated.  Driven by a committed manifest generated from SDK
  source, so every future deprecation fans out as a fleet-wide signal with no
  per-app work (BLDX-1418).  B007 extends the consumer side to *third-party*
  APIs the manifest cannot carry: daft-only DataFrame calls that are dead on the
  daft-less SDK runtime, where readers return pandas.  The dividing line is
  ownership — an SDK symbol belongs in the manifest (including an enum member,
  via the ``__deprecated_members__`` convention), and only what the SDK does not
  own gets hand-coded.
* **Authoring side (B002/B003/B004, scope ``sdk``)** — the SDK must declare its
  deprecations correctly: each notice names a replacement and a removal version
  (B002), no deprecation outlives its promised removal version (B003), and a
  docstring deprecation claim is backed by a real marker (B004).
* **Contract compat (B005/B006, scope ``both``)** — entrypoint contract fields
  are permanent: no removal, no type change.  B005 detects the violation against
  the committed ledger; B006 fires when the ledger is stale (a live field not yet
  recorded).

Rule-id stability: B-ids are a permanent public contract (exposed in SARIF
``help_uri`` and referenced by inline ``# conformance: ignore[Bxxx]``
suppressions).  An id never migrates, changes, or gets reused.
"""

from __future__ import annotations

from conformance.suite.schema.catalog import (
    RemediationKind,
    RemediationReference,
    RuleDefinition,
)
from conformance.suite.schema.disposition import (
    EnforcementTier,
    FixLocus,
    RuleScope,
)

RULES: tuple[RuleDefinition, ...] = (
    RuleDefinition(
        id="B001",
        canonical_reference=(
            "atlan-openapi-app app/connector.py — imports come from the public SDK surface "
            "(application_sdk.app, application_sdk.contracts, application_sdk.errors). "
            "What counts as deprecated is not a judgement call: it is the manifest this "
            "rule reads, regenerated from SDK source by `gen-deprecations`."
        ),
        scope=RuleScope.APP,
        name="DeprecatedSdkSymbolUsage",
        tier=EnforcementTier.WARN,
        category="deprecated-symbol-usage",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.5.0",
        rationale=(
            "A symbol the SDK has marked deprecated is on a removal path: code that "
            "imports, subclasses, or calls it will break at the next major SDK bump. "
            "Surfacing that consumption now — while the deprecation notice still "
            "carries the SDK's own migration guidance — turns every future SDK "
            "deprecation into a fleet-wide nudge with zero per-app configuration "
            "(BLDX-1418). The deprecated set is a committed manifest generated from "
            "SDK source, so apps need neither the SDK source nor any local list. WARN "
            "because the migration changes call shapes (signatures, return types) and "
            "needs human judgement, not a blind swap."
        ),
        short_description=(
            "Imports, subclasses, or calls an SDK symbol the SDK has marked deprecated"
        ),
        full_description=(
            "Flags app consumption of any symbol recorded in the deprecated-symbol\n"
            "manifest the SDK ships with this conformance package (BLDX-1418).  Four\n"
            "surfaces are matched, name-anchored within an ``application_sdk`` import\n"
            "context:\n"
            "\n"
            "* importing a deprecated class/function "
            "(``from application_sdk.x import Foo``);\n"
            "* subclassing a deprecated base "
            "(``class MyExtractor(BaseMetadataExtractor)``);\n"
            "* calling a deprecated method by attribute (``obj.upload_to_atlan(...)``);\n"
            "* reading a deprecated enum member (``DataframeType.daft``), which the\n"
            "  SDK marks with a ``__deprecated_members__`` mapping in the enum's\n"
            "  class body — the convention that exists because ``@deprecated``\n"
            "  cannot attach to a member.  Matching is module-aware through the enum\n"
            "  class, so an app's own same-named enum is never flagged.\n"
            "\n"
            "The finding carries the SDK's migration guidance from the deprecation\n"
            "notice so the fix is concrete.  Complements E013 ``LegacyAtlanErrorRaise``\n"
            "(which owns the ``raise AtlanError`` site); B001 owns import / construct /\n"
            "subclass, so the two never double-report.\n"
            "\n"
            "A method call is matched only when its receiver is provably the class\n"
            "that owns the deprecated method (FND-6220): the class itself, an\n"
            "instance built from it, ``self`` in an app class whose method\n"
            "resolution order reaches it before any app class that defines the\n"
            "name, a parameter or variable annotated\n"
            "with it, or a value reached through an SDK accessor the manifest types\n"
            "(``get_infrastructure().state_store`` is a ``StateStore``).  So\n"
            "``storage.list_keys()`` on an object store is never a\n"
            "``StateStore.list_keys`` finding, and an app's own method of a\n"
            "deprecated name is never reported.\n"
            "\n"
            "Coverage limits (intentional, low-false-positive at WARN): deprecated\n"
            "*parameters* / *modes* are out of scope.  A receiver whose class cannot\n"
            "be proven is not matched: an unannotated parameter, ``self`` inside a\n"
            "mixin with no SDK base, an object from a third-party module, a class\n"
            "with a third-party base listed before the SDK one.  These, and\n"
            "re-export aliasing, are false negatives.  A finding is suppressible\n"
            "with ``# conformance: ignore[B001]``.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.SKILL,
            target="migrate-deprecated-symbols",
        ),
    ),
    RuleDefinition(
        id="B002",
        scope=RuleScope.SDK,
        name="MalformedDeprecationNotice",
        tier=EnforcementTier.BLOCK,
        category="deprecation-hygiene",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.5.0",
        rationale=(
            "A deprecation notice exists to migrate callers off a symbol before it is "
            "removed. To do that it must answer two questions: what to use instead, "
            "and by when the symbol disappears. A notice missing either is a dead end "
            "— callers see 'deprecated' with no path forward, and B001 cannot carry a "
            "migration hint to the fleet. Enforcing 'names a replacement AND a removal "
            "version' on the SDK's own notices keeps the whole deprecation pipeline "
            "actionable. Customer impact: an app on a symbol whose notice names no "
            "replacement or date gets no usable warning, and its next upgrade past "
            "the removal breaks it. BLOCK since the SDK reached zero findings "
            "(FND-4300): application_sdk._deprecation.warn_deprecated builds a "
            "conforming notice from its arguments, so a new one is cheap to get right."
        ),
        short_description=(
            "A deprecation notice must name both a migration target and a removal "
            "version"
        ),
        full_description=(
            "Flags a ``@deprecated(...)`` or ``DeprecationWarning`` notice in SDK\n"
            "source whose message does not name *both*:\n"
            "\n"
            "* a **migration target** — what to use instead "
            "(``use X`` / ``Use X instead`` / ``Migrate to Y``); and\n"
            "* a **removal version** — when it goes away "
            "(``will be removed in v4.0``).\n"
            "\n"
            "Both are required so every deprecation is self-describing and B001 can\n"
            "propagate concrete guidance to consumers.  Every notice is checked: a\n"
            "``@deprecated`` message, a ``warnings.warn(..., DeprecationWarning)``\n"
            "(a message held in a local variable or built from a module-level string\n"
            "constant is read too), a ``warn_deprecated(...)`` call, an enum's\n"
            "``__deprecated_members__`` and a ``_DEPRECATED_CONSTANTS`` shim.\n"
        ),
    ),
    RuleDefinition(
        id="B003",
        scope=RuleScope.SDK,
        name="OverdueDeprecationRemoval",
        tier=EnforcementTier.WARN,
        category="deprecation-hygiene",
        autofixable=False,
        since="0.5.0",
        rationale=(
            "A deprecation that promises 'removed in v4.0' is a commitment. If the SDK "
            "is already at or past that version and the symbol is still present, the "
            "deprecation has silently become permanent: dead-weight code, a broken "
            "promise to callers, and a removal that will now surprise people whenever "
            "it finally lands. Comparing each notice's stated removal version against "
            "the SDK's own [project].version makes overdue removals visible the moment "
            "they expire. Detect-only: removing a public symbol (or re-scheduling it) "
            "is a human decision routed to residue, never an automated edit."
        ),
        short_description=(
            "A deprecation's stated removal version has already been reached by the SDK"
        ),
        full_description=(
            "Flags a marked deprecation whose ``removed in vX`` version is <= the\n"
            "SDK's current ``[project].version``.  The symbol was promised gone by now\n"
            "but is still present.  The fix — removing the public symbol or pushing the\n"
            "removal version out — is a human call, so this is detect-only and routes\n"
            "to residue in the remediation loop.  When the SDK version cannot be\n"
            "determined the check is skipped (overdue-ness is undecidable).\n"
        ),
    ),
    RuleDefinition(
        id="B004",
        scope=RuleScope.SDK,
        name="UnmarkedDeprecationClaim",
        tier=EnforcementTier.BLOCK,
        category="deprecation-hygiene",
        autofixable=False,
        since="0.5.0",
        rationale=(
            "A docstring that says 'Deprecated: use X instead' communicates intent to "
            "a human reader but enforces nothing: no runtime DeprecationWarning, no "
            "@deprecated, and — critically — nothing the manifest can pick up, so B001 "
            "never warns the fleet. The claim and the mechanism have drifted apart. "
            "Flagging a deprecation claim that lacks a real marker closes that gap so "
            "every stated deprecation is also a detectable one. Detect-only: which "
            "marker to add (decorator vs warning) is a small design choice for the "
            "author, routed to residue with a concrete suggestion. Customer impact: "
            "the manifest never lists the symbol, so B001 never warns the apps that "
            "use it, and they break on the release that removes it. BLOCK since the "
            "SDK reached zero findings (FND-4300)."
        ),
        short_description=(
            "A symbol's docstring claims deprecation but it carries no @deprecated / "
            "DeprecationWarning marker"
        ),
        full_description=(
            "Flags a function / method / class whose docstring opens with\n"
            "``Deprecated:`` (or carries a ``.. deprecated::`` directive) at the\n"
            "docstring's own indentation but has no\n"
            "machine-readable marker — no ``@deprecated`` decorator and no\n"
            "``DeprecationWarning`` emitted from ``__init__`` / ``__init_subclass__``.\n"
            "Such a claim is invisible to consumers and to B001.  Detect-only: the\n"
            "remediation loop routes it to residue with a suggestion to add a marker.\n"
            "\n"
            "Scoped to real symbol docstrings (not, e.g., a field literally named\n"
            "``deprecated``), biased toward low false positives at WARN.\n"
        ),
    ),
    RuleDefinition(
        id="B005",
        canonical_reference=(
            "atlan-metabase-app contract_schema.lock.json — the ledger records each "
            "entrypoint contract field and its type. `atlan-application-sdk-conformance "
            "ledger-guard` enforces it append-only between the base ref and HEAD, so a "
            "removal or a retype is refused there rather than discovered by a customer."
        ),
        rule_interactions=(
            "ledger-guard is append-only: a recorded type cannot change and an entry "
            "cannot be deleted — only the status may move, and never straight from "
            "`active` to `sunset`; `required` may relax but never tighten, and a "
            "required entry cannot join a contract the base ref records. That is "
            "why `sunset` is "
            "the retirement path rather than a retype or a delete. P001 also bears "
            "on this: it refuses `Any` on a contract field, so replacing `Any` in "
            "place with a concrete type is required and no longer counts as a break "
            "here — a constructor change off `Any` is still a break."
        ),
        terminal_state=(
            "Five shapes are NOT breaks and do not fire: a field whose ledger status "
            "is `sunset` (the retirement marker — `deprecated` still requires the "
            "field to be present), an INHERITED field the SDK retired (absent "
            "because an SDK contract the class still inherits from, directly or "
            "through in-repo bases, dropped it and the SDK's own bundled ledger "
            "records it `sunset` on that contract with the same name and type — a "
            "field the app or an in-repo base declared under another type, or one "
            "lost by leaving the SDK base, still fires; a removed app field with "
            "the SDK field's exact name and type cannot be told apart from it and "
            "is excused too), a "
            "type that was WIDENED (including nested "
            "containers), an INHERITED field whose base class changed the type, and "
            "a move OFF `Any` that keeps the same outer shape (`Any` replaced in "
            "place; a type alias declared at the top level of the same module, "
            "including a chain of such aliases, or a public SDK type alias bound by "
            "`from application_sdk… import X` (such as `FilterMap`), is expanded "
            "to its target before "
            "the comparison, a generic alias taking its subscript's arguments "
            "(`BoundedDict[str, str]`) or `Any` for each parameter when used bare "
            "— the ledger side is not expanded, and an alias "
            "declared under `if TYPE_CHECKING:` / `try`, as a string, or as a "
            "plain `X = <name>` such as `Ident = str` is not recognised, an alias "
            "whose name is bound more than once anywhere in the file (in any "
            "scope, even a function local), or any alias in a file with a "
            "`from x import *`, is not expanded, and a "
            "chain that expands past a size budget is compared unexpanded). To "
            "retire a field "
            "deliberately, mark it `deprecated` in source, regenerate and merge "
            "that; mark it `sunset` in a later PR. To add a field callers must "
            "eventually send, add it with a default and migrate callers; a new "
            "entrypoint contract may declare required fields freely. Before "
            "treating a removal as dead code, grep the whole repo — including "
            "scripts/ and *.sh JSONPath args like $.extract.outputs.<field> — for "
            "readers the contract does not know about."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.BOTH,
        name="NonAdditiveContractChange",
        tier=EnforcementTier.BLOCK,
        category="contract-backwards-compatibility",
        autofixable=True,
        since="0.7.0",
        rationale=(
            "Entrypoint contract fields are a serialization promise to every deployed "
            "consumer. Removing a field or changing its type silently corrupts payloads "
            "that already encode the old shape — the damage is invisible until runtime. "
            "The only valid operations on an existing entrypoint field are: mark it "
            "deprecated (keep it, discourage use), mark a deprecated field sunset "
            "(keep it, stop consuming), or leave it unchanged — never active straight "
            "to sunset, which gives callers no deprecation window. A field added to "
            "an existing contract must have a default, and an existing field must "
            "keep the default it has: a caller's saved config or DAG node that "
            "predates the field does not send it. The requiredness check turns no "
            "passing repo red when it ships: a ledger written before it records no "
            "requiredness, so until a repo regenerates it can fire only on a field "
            "the ledger lacks, which B006 already blocks. A rename must be "
            "expressed as "
            "deprecate/sunset the old field + add a new field. The committed "
            "contract_schema.lock.json ledger (append-only, regenerated in-PR) "
            "provides the baseline so the check is single-checkout and offline. "
            "BLOCK from day 0: backwards-compat is a property that must already hold; "
            "there is no warn-first window. "
            "Customer impact: deployed tenants keep emitting the old payload shape after "
            "the app upgrades under them, so the customer's first run on the new version "
            "fails or silently mis-parses — a break they hit with zero changes on their side."
        ),
        short_description=(
            "An entrypoint contract field was removed, had its type changed, was "
            "sunset without first being deprecated, or became required on an "
            "existing contract"
        ),
        full_description=(
            "Fires when a ledger entry for an entrypoint contract field is either:\n"
            "\n"
            "* **absent from the live contract** — the field was removed (a rename is\n"
            "  caught here: the old name is gone); or\n"
            "* **present with a different canonical type** — the field's annotation\n"
            "  changed (e.g. ``str`` → ``int``, or ``Optional[str]`` → ``str``); or\n"
            "* **marked ``sunset`` in source while the ledger records anything else**\n"
            "  — ``gen-contract-ledger`` records ``sunset`` only over ``deprecated``\n"
            "  and keeps ``active`` otherwise, so a ledger ``active`` means the\n"
            "  deprecation step was skipped (mark the field ``deprecated`` first),\n"
            "  and a ledger ``deprecated`` means it was not regenerated, or was\n"
            "  hand-edited, since the source moved.  A hand-edited ledger that\n"
            "  writes ``sunset`` directly is what ``ledger-guard`` reports against\n"
            "  the base ref; or\n"
            "* **required in source while the ledger records it not required** —\n"
            "  required means Pydantic v2's: no default, ``Optional`` or not.  A field\n"
            "  had its default removed, or was added to a contract the ledger already\n"
            "  records without one: ``gen-contract-ledger`` never records ``required``\n"
            "  moving from ``false`` to ``true``, and records a field new to a\n"
            "  recorded contract ``false``.  Before regeneration such a new field is\n"
            "  reported here alongside B006, since regenerating does not clear it.\n"
            "  Callers that predate the field — a saved workflow config, another\n"
            "  app's DAG node — do not send it, so their first run on the new version\n"
            "  fails validation.  Add the field with a default and migrate callers;\n"
            "  a contract new to the ledger may declare required fields freely.  An\n"
            "  entry with ``required`` unknown (a ledger written before the key\n"
            "  existed) is not checked, and its first regeneration records the\n"
            "  source's requiredness as the baseline.  A field inherited from an SDK\n"
            "  contract the app's repo does not contain is not checked either: the\n"
            "  SDK's own B005 run guards it.  ``ledger-guard`` refuses the same two\n"
            "  moves in a hand-edited ledger against the base ref.\n"
            "\n"
            "Type comparison uses canonical normalized strings: ``Optional[X]`` and\n"
            "``X | None`` are equivalent, as are ``List[X]`` and ``list[X]``, so\n"
            "purely syntactic rewrites do not trigger a false positive.\n"
            "\n"
            "Field resolution walks the full base-class chain, not just the\n"
            "contract's own body: a field inherited from an in-repo base class, or\n"
            "from an SDK-provided mixin such as ``PublishInputMixin``, is tracked\n"
            "exactly like one declared directly on the contract. Composing a\n"
            "contract from a mixin (the documented pattern) does not require\n"
            "redeclaring the mixin's fields to stay ledger-protected.\n"
            "\n"
            "The same resolution means an app ledger records fields its contract\n"
            "only inherits from an SDK template (``ExtractionInput`` and the rest)\n"
            "or an SDK contract base (``Input``, ``Output``, ``PublishInputMixin``).\n"
            "When the SDK deliberately retires one, it marks the field ``sunset``\n"
            "in its own ledger — the SDK repo's root ``contract_schema.lock.json``,\n"
            "which this package ships as package data. A missing field\n"
            "that ledger records ``sunset`` on an SDK contract the app contract\n"
            "still inherits from is not reported: the SDK's own B005 run guards\n"
            "that field, and the app did not remove it and cannot restore it.\n"
            "The app's ledger entry is left as it is.\n"
            "\n"
            "Only entrypoint contracts are gated — Input/Output classes bound to an\n"
            "``@entrypoint``-decorated method or an undecorated ``async def run``\n"
            "on a class that subclasses, directly or through in-repo bases, ``App``\n"
            "or an SDK App template imported from ``application_sdk`` (``SqlApp``,\n"
            "``BaseMetadataExtractor``, ...).  ``@task``\n"
            "boundary contracts are explicitly excluded: tasks are internal and may\n"
            "evolve with breaking changes.\n"
            "\n"
            "The ledger is append-only and machine-generated, so regeneration can\n"
            "only *add* — it can never launder a removal.  To retire a field: mark\n"
            "it ``deprecated`` in the Pkl widget definition, regenerate the\n"
            "contract, run ``gen-contract-ledger`` to record the new status, and\n"
            "commit the updated ledger in the same PR.  Once that has merged, mark\n"
            "it ``sunset`` the same way in a later PR.  ``ledger-guard`` refuses an\n"
            "``active`` → ``sunset`` move between the base ref and HEAD as well,\n"
            "which also catches a hand-edited ledger.  The order is enforced per\n"
            "merge, not per release: both checks see one checkout or one base ref,\n"
            "not the tags in between.\n"
            "\n"
            "A field keeps its recorded type for life: the ledger keys entries by\n"
            "contract and field name, so a retype cannot be recorded under the same\n"
            "name. To change a type deliberately, either revert it, or retire the\n"
            "field (``sunset``) and add a new field under a new name with the new\n"
            "type, moving producers to it. Replacing an untyped object\n"
            "(``dict[str, Any]``) with a model is such a retype — a model can require\n"
            "keys or value types that payloads already in flight do not carry — and\n"
            "not the in-place\n"
            "``Any`` replacement P001 mandates, which keeps the outer shape.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.PRESCRIPTION,
            target="programs/areas/deprecation.prose.md",
        ),
    ),
    RuleDefinition(
        id="B006",
        canonical_reference=(
            "atlan-metabase-app contract_schema.lock.json — one `fields` entry per "
            "entrypoint contract field, regenerated by `atlan-application-sdk-conformance "
            "gen-contract-ledger`. A field missing from the ledger means the ledger was "
            "not regenerated after contract/app.pkl changed, not that the field is wrong."
        ),
        rule_interactions=(
            "The finding may anchor on generated output (app/generated/**), which is "
            "not editable — a hand-edit is erased by the next regeneration and turns "
            "the freshness gate red. Fix contract/*.pkl instead, then run the repo's "
            "OWN generate task: a bare `pkl eval` skips the post-processing step and "
            "rewrites unrelated generated files. Diff atlan.yaml afterwards, which "
            "regeneration can silently strip hand-written comments from."
        ),
        fix_locus=FixLocus.CONTRACT,
        scope=RuleScope.BOTH,
        name="StaleContractLedger",
        tier=EnforcementTier.BLOCK,
        category="contract-backwards-compatibility",
        autofixable=True,
        since="0.7.0",
        rationale=(
            "B005 can only guard removals and type changes against the committed "
            "ledger. If a new entrypoint field is not recorded in the ledger, B005 "
            "has a blind spot: the next PR that removes it will see no ledger entry "
            "and pass silently. B006 closes that gap — a live field not in the ledger "
            "means the ledger was not regenerated after the field was added. Because "
            "the generator is append-only (it can never delete entries or change a "
            "recorded type), regeneration is always safe: it can only add. BLOCK "
            "because a stale ledger defeats the backwards-compat guarantee. "
            "Customer impact: an unledgered field is one PR away from B005's customer-facing "
            "break shipping unnoticed — the removal that corrupts deployed tenants' payloads "
            "passes CI clean because the guard had nothing to compare against."
        ),
        short_description=(
            "An entrypoint contract field is missing from contract_schema.lock.json"
        ),
        full_description=(
            "Fires when a live entrypoint contract field has no corresponding entry in\n"
            "``contract_schema.lock.json``.  This means the ledger was not regenerated\n"
            "after the field was introduced. This includes fields introduced by\n"
            "inheritance — a field inherited from an in-repo base class or an\n"
            "SDK-provided mixin (e.g. ``PublishInputMixin``) is just as ledger-tracked\n"
            "as one declared directly on the contract, so adopting a new mixin can\n"
            "also trigger this on the fields it contributes.\n"
            "\n"
            "Regenerating is the whole fix for an inherited field: **do not redeclare\n"
            "the base's fields on the subclass to 'keep' them tracked.**  The\n"
            "generator resolves the full base-class chain and records an inherited\n"
            "field exactly like a declared one; a hand-copied redeclaration adds no\n"
            "protection and becomes a drift site the moment the base changes.\n"
            "\n"
            "Turning a module-level rebinding (``MyInput = AppInputContract``) into a\n"
            "subclass does raise this once per inherited field, and that is the rule\n"
            "working rather than a false positive: the subclass is a distinct wire\n"
            "surface, and it is the subclass's own entries that B005 consults if it\n"
            "later changes base and drops a field.  One regeneration clears all of\n"
            "them.  The rebinding itself is guarded too — it resolves to the class it\n"
            "names, so a pkl-generated contract exposed under a domain name is\n"
            "ledgered under the generated class's name rather than skipped (FND-2605).\n"
            "\n"
            "Fix: run the exact command the finding names — in a consumer app that is\n"
            "``uvx atlan-application-sdk-conformance==<version> gen-contract-ledger``,\n"
            "version-pinned to the checker that raised it — and commit the updated\n"
            "ledger in the same PR as the contract change.  Keep the pin.  CI runs\n"
            "``detect`` from an unpinned ``uvx`` install while a bare ``uv run``\n"
            "resolves the app's *locked* conformance dev dependency, and the\n"
            "generator's output depends on its version: the SDK contract-base field\n"
            "registry it reads grows as the SDK gains fields.  Regenerating with an\n"
            "older locked version therefore rewrites the ledger byte-identically and\n"
            "leaves the finding standing with no diff to commit — a dead end on a\n"
            "BLOCK-tier rule, which is what FND-607 hit.  In the SDK repo itself the\n"
            "suite is in-tree, so there the command is ``uv run\n"
            "atlan-application-sdk-conformance gen-contract-ledger``, which writes\n"
            "the repo-root ``contract_schema.lock.json`` from any directory in the\n"
            "checkout.\n"
            "\n"
            "The generator is append-only — it appends new live fields and refreshes\n"
            "``status`` from source but never deletes an entry or rewrites a recorded\n"
            "``type``.  Regenerating after a removal will therefore *not* launder the\n"
            "removal: B005 will still fire against the persisted ledger entry.\n"
            "\n"
            "Suppression: ``# conformance: ignore[B006] <reason>`` on the field line.\n"
            "Only appropriate when the contract is pre-deployment (no consumers) and\n"
            "the ledger will be regenerated before the first deploy.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.COMMAND,
            target="uvx atlan-application-sdk-conformance==<version> gen-contract-ledger",
            note="<version> is the version of the checker that raised the finding; "
            "copy the pinned command from the finding message verbatim (FND-607)",
        ),
    ),
    RuleDefinition(
        id="B007",
        canonical_reference=(
            "atlan-mysql-app app/mysql.py — `MySQLApp` transforms through SqlApp's "
            "transform tasks: raw records mapped by its `map_*` methods and serialised with "
            "the SDK's `entity_bytes`, with no DataFrame method called on them. The "
            "daft-only DataFrame calls this rule looks for (count_rows, to_pylist, .names) "
            "appear in no SDK-importing module of the three reference apps; "
            "daft was removed from the SDK in 3.20.0, so they are dead on any current "
            "runtime."
        ),
        scope=RuleScope.APP,
        name="DaftOnlyDataframeApiUsage",
        tier=EnforcementTier.WARN,
        category="daft-removal",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.18.0",
        rationale=(
            "The SDK's daft transformer engine is gone and its readers return pandas "
            "DataFrames, so daft-only DataFrame APIs — count_rows(), to_pylist(), "
            "the .names property — raise AttributeError on the frames apps actually "
            "receive. Locks crossed the 3.22 line via automated upgrades without "
            "anything exercising the real pipeline, so these calls sat as latent "
            "production breakage on main (a document-store connector hit all of them "
            "in fleet testing). These are third-party daft APIs, not SDK symbols, so "
            "the generated deprecated-symbol manifest (B001) cannot carry them — this "
            "rule encodes them directly. DataframeType.daft is deliberately NOT here: "
            "it is the SDK's own symbol and now carries a __deprecated_members__ "
            "marker, so B001 reports it from the generated manifest like every other "
            "SDK deprecation. WARN because matching is heuristic "
            "(attribute-name-anchored with pyarrow-receiver exemptions) and the "
            "pandas migration changes call shapes."
        ),
        short_description=(
            "Calls a daft-only DataFrame API (count_rows/to_pylist/.names) — dead on "
            "the daft-less SDK runtime"
        ),
        full_description=(
            "Flags daft-only DataFrame API usage in apps that consume the SDK\n"
            "(files importing ``application_sdk``), where SDK >= 3.22 readers\n"
            "return **pandas** frames and the ``[daft]`` extra installs nothing:\n"
            "\n"
            "* ``frame.count_rows()`` — daft-only; pandas uses ``len(frame)``;\n"
            "* ``frame.to_pylist()`` — daft-only on reader frames; pandas uses\n"
            '  ``frame.to_dict("records")``.  Receivers that are demonstrably\n'
            "  pyarrow Tables (bound from ``pa.Table.from_*`` / ``pa.table`` /\n"
            "  ``.to_arrow_table()``) are exempt — ``pyarrow.Table.to_pylist()``\n"
            "  is a real API;\n"
            "* ``frame.names`` — daft-only; pandas uses ``frame.columns``.  Only\n"
            "  simple-variable receivers are matched (``df.schema.names`` /\n"
            "  ``df.index.names`` are legitimate pyarrow/pandas chains and are\n"
            "  not flagged).\n"
            "\n"
            "``DataframeType.daft`` is **not** matched here.  It is the SDK's own\n"
            "symbol and was only hand-coded into this rule because nothing marked\n"
            "it; it now carries a ``__deprecated_members__`` entry and rides the\n"
            "generated manifest, so **B001** reports it — module-aware, and with\n"
            "the SDK's own migration text.  A second copy here would double-report\n"
            "one line and reopen the drift the manifest's byte-gate prevents.\n"
            "\n"
            "The failure class is latent: imports succeed and mocked unit tests\n"
            "pass; the AttributeError appears only when a real reader frame flows\n"
            "through the pipeline.  Fleet remediation guidance: do not fix these\n"
            "one CI cycle at a time — run the app's transforms locally against\n"
            "synthetic raw data (a template harness) and migrate every call in one\n"
            "pass.\n"
            "\n"
            "Matching is attribute-name-anchored: a same-named method on an\n"
            "unrelated object is a known false-positive risk, accepted at WARN.  Suppress with ``# conformance: ignore[B007]\n"
            "<reason>`` where the receiver is genuinely not an SDK reader frame.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.SKILL,
            target="migrate-off-daft",
        ),
    ),
    RuleDefinition(
        id="B008",
        canonical_reference=(
            "atlan-openapi-app app/connector.py — every third-party import names a "
            "public module: application_sdk.app, .contracts, .credentials, .errors, "
            ".observability and .outputs, plus msgspec and orjson. No module under the "
            "three reference apps' app/ directories imports an underscore-prefixed module "
            "or name it does not own."
        ),
        scope=RuleScope.APP,
        name="PrivateModuleImport",
        tier=EnforcementTier.WARN,
        category="sdk-private-surface",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.34.0",
        rationale=(
            "An underscore-prefixed module or name carries no compatibility "
            "promise from whoever owns it: its owner renames and deletes internals "
            "without a deprecation cycle. Python enforces none of this — a leading "
            "underscore is a convention with no runtime meaning — so the boundary "
            "holds only as long as nobody crosses it. Fifteen connector repos "
            "crossed the SDK's and stopped collecting tests when 3.36.0 reshaped "
            "application_sdk/execution/_temporal/preflight_gate.py; the two names "
            "with the widest blast radius, _GATE_BROKEN_CATEGORIES (nine repos) "
            "and _is_gate_broken (two), were both private and both imported from "
            "app test suites, most likely copied from the SDK's own tests "
            "(FND-2388). Nothing about that failure is specific to the SDK: "
            "pandas._libs, temporalio.api._grpc and pydantic._internal are equally "
            "free to change under an app, with the same absence of warning. An app "
            "sits at the leaf of the dependency chain, so everything it imports is "
            "somebody else's and the rule is 'nothing foreign and private' rather "
            "than 'nothing of the SDK's'. The app's OWN privates are never flagged "
            "— it owns no published surface, so how it organises its internals is "
            "its business. This is also the only app-side piece of the FND-2388 "
            "work, and deliberately so: deprecation manifests and removal gates are "
            "promises made by whoever owns a surface, and an app owns none. It is "
            "the consumer-side half of a pair — the SDK's surface-removal gate "
            "blocks deleting a PUBLIC name without a deprecation cycle but only "
            "reports deleting a private one, because freezing internals would tax "
            "every refactor, and B008 is what makes that split safe. WARN rather "
            "than BLOCK because the fleet has these imports today, and a BLOCK tier "
            "would turn a correct diagnosis into the fleet-wide red wall this whole "
            "line of work exists to prevent; revisit once the count nears zero."
        ),
        short_description=(
            "Imports or uses an underscore-prefixed module or name the app does "
            "not own — foreign internals change without a deprecation cycle"
        ),
        full_description=(
            "Flags any import or attribute use that reaches a private module or\n"
            "name the app does not own.  Six shapes are matched:\n"
            "\n"
            "* ``from application_sdk.execution._temporal.preflight_gate import X``\n"
            "  — a private component anywhere in the module path;\n"
            "* ``import application_sdk.execution._temporal.worker``;\n"
            "* ``from application_sdk.execution._temporal import preflight_gate``\n"
            "  — private component in the package being imported from;\n"
            "* ``from application_sdk.app.base import _helper`` — public module,\n"
            "  private name;\n"
            "* ``from pandas._libs import x`` — any third party, not just the SDK;\n"
            "* ``import application_sdk as sdk`` … ``sdk.execution._temporal.x``\n"
            "  — module-qualified use, where the import line itself is clean.\n"
            "\n"
            "**The app's own privates are never flagged.**  A relative import\n"
            "(``from ._helpers import x``) is own code by construction, and an\n"
            "absolute import rooted at one of the repo's own top-level packages\n"
            "(``app``, ``tests``, ``local``, …) is too.  An app publishes no\n"
            "surface and owes no compatibility promise, so how it organises its\n"
            "internals is its own business.  Dunders are never matched either.\n"
            "\n"
            "**Tests are in scope, and deliberately so.**  All fifteen repos\n"
            "FND-2388 wedged broke in ``tests/``, not in ``app/`` — no production\n"
            "code imported a removed name.  A rule that skipped test files would\n"
            "have reported nothing at all on the incident it exists for.\n"
            "\n"
            "**Remediation.**  Import the public equivalent, or test through the\n"
            "public behaviour rather than the internal helper — an app asserting\n"
            "on an SDK private is testing the SDK, which the SDK's own suite\n"
            "already does.  Where no public equivalent exists, that is a gap in\n"
            "the package worth raising rather than routing around; say so in the\n"
            "suppression: ``# conformance: ignore[B008] no public equivalent —\n"
            "tracked in <id>``.\n"
            "\n"
            "Coverage limit (intentional): a reach-through whose base is not a\n"
            "module alias bound in the same file — e.g. a private attribute on an\n"
            "object returned by a factory — is not matched, biased toward zero\n"
            "false positives.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.SKILL,
            target="migrate-deprecated-symbols",
        ),
    ),
    RuleDefinition(
        id="B009",
        canonical_reference=(
            "atlan-openapi-app tests/integration/conftest.py — every SDK import "
            "names a module the current SDK ships (application_sdk.testing."
            "integration.fixtures); nothing under the three reference apps' "
            "tests/ imports application_sdk.test_utils or another removed module."
        ),
        scope=RuleScope.APP,
        name="RemovedSdkImport",
        tier=EnforcementTier.WARN,
        category="sdk-removed-surface",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.57.0",
        rationale=(
            "A file that imports a module the SDK has removed fails at import. "
            "In tests/ that means the file never collects, so every test in it "
            "stops running, and the only signal is a collection error in a tier "
            "CI may not run on every PR — it reads as missing coverage rather "
            "than as a defect. Six connector e2e test files still import "
            "application_sdk.test_utils.e2e, which the v3.0.0 cut deleted, and "
            "none of their tests has run since (FND-4661). B001 cannot report "
            "this: it reads the deprecated-symbol manifest, and a symbol leaves "
            "that manifest when it is deleted at its horizon, which is exactly "
            "when an app still importing it breaks. B008 cannot either, because "
            "the module path is public. The rule reads a static registry of "
            "removed SDK modules, because detect runs without the app's own SDK "
            "installed and so cannot ask it whether a module still resolves. "
            "WARN rather than BLOCK because the fleet has these imports today "
            "and the fix is app-side; revisit once the count nears zero."
        ),
        short_description=(
            "Imports an application_sdk module the SDK has removed — the file "
            "fails at import, so its tests never collect"
        ),
        full_description=(
            "Flags an absolute import of a removed SDK module, or of any module\n"
            "beneath one.  Four shapes are matched:\n"
            "\n"
            "* ``from application_sdk.test_utils.e2e.base import BaseTest``;\n"
            "* ``import application_sdk.workflows.metadata_extraction.sql``;\n"
            "* ``from application_sdk.test_utils import e2e`` — the removed\n"
            "  module named as the imported member;\n"
            "* ``from application_sdk import workflows``.\n"
            "\n"
            "The registry lists each removed public module by its topmost removed\n"
            "package, with the first SDK release that no longer shipped it.  It\n"
            "is derived from the SDK's git history, and the conformance suite\n"
            "checks every entry against the SDK tree, so a module that comes back\n"
            "stops being flagged.\n"
            "\n"
            "**Not matched.**  An import inside a ``try`` whose handler catches\n"
            "``ImportError`` or ``ModuleNotFoundError`` is a deliberate probe that\n"
            "survives the module's absence.  ``importlib.import_module`` with a\n"
            "string is not an import statement.  A removed *name* inside a module\n"
            "that still exists is deprecated before removal, and B001 reports it\n"
            "while the deprecation lasts.\n"
            "\n"
            "**Remediation.**  The finding names the removal version and, where\n"
            "one exists, the replacement module.  Port the file to the\n"
            "replacement (``application_sdk.testing.e2e`` for the old e2e base),\n"
            "or delete it: it has not run since the module was removed, so check\n"
            "whether a newer file already covers it before porting.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/deprecation.prose.md",
        ),
    ),
    RuleDefinition(
        id="B010",
        canonical_reference=(
            "atlan-openapi-app app/handler.py — the app changes handler behaviour "
            "by subclassing DefaultHandler, never by assigning to the SDK; no module under "
            "the three reference apps' app/ or tests/ directories rebinds an "
            "attribute of anything imported from application_sdk."
        ),
        scope=RuleScope.APP,
        name="SdkGlobalRebind",
        tier=EnforcementTier.WARN,
        category="sdk-private-surface",
        autofixable=False,
        orthogonal_gate="tests",
        since="0.62.0",
        rationale=(
            "The SDK reads its own module globals and class attributes on the "
            "assumption that it set them. An app that rebinds one at import time "
            "depends on the SDK continuing to read that exact name, at that exact "
            "moment, in every process that serves the app, and none of that is a "
            "promise. Two connector apps changed request normalization this way: "
            "one extended application_sdk.handler.service._CREDENTIAL_KEYS with "
            "kerberos, the other replaced service._normalize_credentials with a "
            "wrapper. The SDK kept extra indirection layers only so both patches "
            "kept working, and a refactor that stopped reading either name would "
            "have broken the app with no error, because assigning a name nothing "
            "reads raises nothing. The patches also never reached the "
            "consolidated API host, which does not import that module, so the "
            "app already behaved differently there (FND-4688). B008 does not "
            "cover this: it reports private names only in some import shapes "
            "(not from application_sdk.handler import service), and a rebind of "
            "a public name is the same hazard. WARN rather than BLOCK because the "
            "fix is app-side: the SDK now reads an app's extra credential keys "
            "from its generated credential form, so the key-set patch can simply "
            "go, and the wrapper patch is a request shape to fix at its source."
        ),
        short_description=(
            "Rebinds or deletes an attribute of something imported from "
            "application_sdk — a runtime monkeypatch the SDK does not know about"
        ),
        full_description=(
            "Flags a statement that rebinds or deletes an attribute of anything\n"
            "the file imported from ``application_sdk``: a module, a class or any\n"
            "other object.  Matched shapes:\n"
            "\n"
            "* ``svc._CREDENTIAL_KEYS = ...`` after\n"
            "  ``import application_sdk.handler.service as svc``;\n"
            "* ``service._normalize_credentials = wrapper`` after\n"
            "  ``from application_sdk.handler import service``;\n"
            "* ``Handler.hook = patched`` after\n"
            "  ``from application_sdk.handler.base import Handler``;\n"
            "* augmented and annotated assignment, ``del``, ``for`` and ``with``\n"
            "  targets, and the ``setattr`` / ``delattr`` builtins on any of these.\n"
            "\n"
            "**Not matched.**  An attribute of an object the app built itself; a\n"
            "name a scope binds to something else (a parameter, a local\n"
            "assignment, a loop, ``with`` or comprehension variable), which\n"
            "shadows the import there;\n"
            "``monkeypatch.setattr`` and ``unittest.mock.patch`` in tests, which\n"
            "undo the change when the test ends; relative imports and imports of\n"
            "the app's own packages.\n"
            "\n"
            "**Remediation.**  For the two known patches: delete a rebind of\n"
            "``service._CREDENTIAL_KEYS`` (the SDK lifts every top-level field of\n"
            "the app's generated credential form into the credentials, on the\n"
            "worker and the API host alike), and replace a wrapper bound to\n"
            "``service._normalize_credentials`` by sending the fields the input\n"
            "contract declares.  Where the SDK offers no supported way to get the\n"
            "behaviour, raise the gap with the SDK and say so in the suppression:\n"
            "``# conformance: ignore[B010] no public hook — tracked in <id>``.\n"
        ),
        remediation_reference=RemediationReference(
            kind=RemediationKind.GUIDE,
            target="programs/areas/deprecation.prose.md",
        ),
    ),
)
